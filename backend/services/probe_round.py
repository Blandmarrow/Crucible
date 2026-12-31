"""One streamed call for a per-model probe, shared by the tool-call probe (`tool_probe.py`)
and the vision check (`vision_probe.py`).

It is the chat's own path (`chat_stream.stream_chat`), so a model that passes a probe has
passed on the request shape the chat will send. It follows the chat's rules: it holds one
of the provider's shared slots (`llm_limiter`), builds its client with `make_client`, uses
the chat's two time limits, and records the call in `llm_usage` with no chat (so a billed
one counts toward today's budget) under the rule a chat reply follows
(`chat_runner._execute`): whenever the stream opened or text arrived, or, for a billed
provider, once the request was sent and not refused. See docs/dev/analyst/tools.md
§ The probe.
"""
import asyncio
import contextlib
import contextvars
import json
import logging

from fastapi import HTTPException

from backend.ml import openai_compat_captioner
from backend.ml.chat_stream import ChatStreamError, StreamResult, stream_chat
from backend.services import analyst_images, chat_runner, llm_limiter

logger = logging.getLogger(__name__)

_held_slot_keys: contextvars.ContextVar[frozenset[tuple[str, str]]] = contextvars.ContextVar(
    "probe_held_slot_keys", default=frozenset(),
)


class ProbeInconclusive(Exception):
    """The probe could not reach a verdict; nothing is stored. The message is safe to
    show: it has been scrubbed of the key."""

    def __init__(self, message: str = "", *, hold_off: bool = False):
        super().__init__(message)
        self.hold_off = bool(hold_off)


class ProbeInconclusiveHTTP(HTTPException):
    """HTTP 502 wrapper around `ProbeInconclusive`, carrying `hold_off` so chat
    auto-probing holds off only on model-side inconclusive endings."""

    def __init__(self, detail: str, *, hold_off: bool = False):
        super().__init__(status_code=502, detail=detail)
        self.hold_off = bool(hold_off)


def _slot_key(cfg) -> tuple[str, str]:
    return (getattr(cfg, "id", "") or "", getattr(cfg, "base_url", "") or "")


def is_slot_held(cfg) -> bool:
    """True when the current async task already holds a probe slot for `cfg`."""
    return _slot_key(cfg) in _held_slot_keys.get()


@contextlib.asynccontextmanager
async def hold_probe_slot(cfg):
    """Acquire one interactive `llm_limiter` slot before a probe's `PROBE_TOTAL_S`
    deadline starts, recording it in a ContextVar so `round_trip` and `yes_no_call.ask`
    reuse the held slot without changing their call signatures or deadlocking."""
    key = _slot_key(cfg)
    if key in _held_slot_keys.get():
        yield
        return
    async with llm_limiter.slot(
        cfg.id, cfg.max_concurrent, base_url=cfg.base_url, priority=llm_limiter.INTERACTIVE,
    ):
        token = _held_slot_keys.set(_held_slot_keys.get() | {key})
        try:
            yield
        finally:
            _held_slot_keys.reset(token)


async def _record_usage(cfg, result: StreamResult | None, prompt_chars: int, text: str) -> None:
    tokens_in = result.tokens_in if result is not None else None
    tokens_out = result.tokens_out if result is not None else None
    tokens_cached = result.tokens_cached if result is not None else None
    estimated = tokens_in is None or tokens_out is None
    if tokens_in is None:
        tokens_in = chat_runner.estimate_tokens(prompt_chars)
    if tokens_out is None:
        tokens_out = chat_runner.estimate_tokens(len(text))
    await chat_runner.record_llm_usage(
        provider_id=cfg.id,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        tokens_cached=tokens_cached,
        estimated=estimated,
        billed=cfg.billed,
        source="chat",
    )


def request_chars(
    messages: list[dict], tools: list[dict] | None = None, *, image_tokens: int = analyst_images.IMAGE_TOKENS,
) -> int:
    """The request's size in characters, for a usage estimate when the server reports none.
    Images count as `image_tokens * 4` rather than their base64 bytes."""
    return analyst_images.request_chars(messages, image_tokens=image_tokens) + (
        sum(len(json.dumps(t, ensure_ascii=False)) for t in tools) if tools else 0
    )


async def round_trip(
    cfg, model: str, messages: list[dict], *, tools: list[dict] | None = None,
    label: str = "Probe", max_tokens: int | None = None,
) -> tuple[str, StreamResult]:
    """One streamed call; (text, result). Raises `ChatStreamError` as the stream does.
    Its usage is recorded however it ends."""
    parts: list[str] = []
    opened = sent = refused = False
    result: StreamResult | None = None

    def on_send() -> None:
        nonlocal sent
        sent = True

    def on_open() -> None:
        nonlocal opened
        opened = True

    wait_s = chat_runner.first_token_limit(cfg)
    limit_tokens = cfg.max_tokens if max_tokens is None else max_tokens
    try:
        slot_cm = (
            contextlib.nullcontext()
            if is_slot_held(cfg)
            else llm_limiter.slot(
                cfg.id, cfg.max_concurrent, base_url=cfg.base_url, priority=llm_limiter.INTERACTIVE,
            )
        )
        async with slot_cm:
            client = openai_compat_captioner.make_client(cfg.base_url, cfg.api_key, wait_s)
            if client is None:
                raise ChatStreamError("fatal", "The openai package is not installed on this server.", opened=False)
            try:
                result = await stream_chat(
                    client, model=model, messages=messages, max_tokens=limit_tokens,
                    first_token_s=wait_s, idle_s=chat_runner.idle_limit(cfg),
                    on_text=parts.append, on_open=on_open, on_send=on_send, tools=tools,
                )
            finally:
                await client.close()
    except ChatStreamError as exc:
        opened = opened or exc.opened
        refused = exc.refused
        raise
    finally:
        if opened or parts or (cfg.billed and sent and not refused):
            try:
                est_chars = request_chars(
                    messages, tools, image_tokens=getattr(cfg, "image_tokens", analyst_images.IMAGE_TOKENS),
                )
                await asyncio.shield(_record_usage(cfg, result, est_chars, "".join(parts)))
            except Exception:  # noqa: BLE001 — never mask the probe's own outcome
                logger.error("%s: could not record usage for provider %s", label, cfg.id, exc_info=True)
    return "".join(parts), result


async def plain_control_succeeds(
    cfg, model: str, *, label: str = "Probe control",
) -> bool:
    """Send a minimal plain-text request (no tools, no images, no logprobs) to tell a
    provider/key-level 4xx (e.g. bad API key) apart from a capability rejection.
    Returns True only when the plain call completes without error."""
    cap = min(max(1, int(getattr(cfg, "max_tokens", 0) or 16)), 16)
    try:
        await round_trip(
            cfg,
            model,
            [{"role": "user", "content": "Reply with OK."}],
            tools=None,
            label=label,
            max_tokens=cap,
        )
    except Exception:  # noqa: BLE001 — any failure means the provider/key itself failed
        return False
    return True
