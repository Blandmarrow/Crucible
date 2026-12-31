"""One yes/no question about an image, sent to an OpenAI-compatible server with logprobs on
(M12 phase 5b). Shared by the logprobs probe (`services/logprobs_probe.py`) and the caption
check job (`services/caption_check.py`); the question and the read are
`backend/ml/yes_no_logprobs.py`.

The call takes a slot of the provider's shared limit (`llm_limiter`), so a check, a probe, a
caption job and the chat never put more requests on one server than it allows. A caller
that sends many questions passes its own `client` (one connection pool for the whole job,
as caption jobs do); otherwise one is built and closed per call. `make_client` is reached by
module attribute so the test fixture's patch applies.

Errors are typed so each caller decides what they mean: `Rejected` is a 400/422 about the
request itself (a server that does not know the thinking-off fields), `CallFailed` is
anything else that went wrong in the call, `NoChoices` a reply with nothing in it.
`llm_limiter.SlotSkipped` (a stop before the request was sent) passes through untouched.
"""
import asyncio
import contextlib
import logging

import openai

from backend.ml import openai_compat_captioner, yes_no_logprobs
from backend.ml.chat_stream import cached_tokens, usage_tokens
from backend.services import chat_runner, llm_limiter, probe_round

logger = logging.getLogger(__name__)

# A generous allowance for an image's tokens, for a usage row when the server reports none.
IMAGE_TOKENS = 1000


class Rejected(Exception):
    """The server answered with a 400/422: the request itself was refused."""


class CallFailed(Exception):
    """The call failed for any other reason. `kind` is "status" (an HTTP error other than
    400/422, `status` set), "timeout", "connection" or "unavailable" (the openai package is
    not installed, so nothing was sent). The message is scrubbed of the key."""

    def __init__(self, message: str, *, status: int | None = None, kind: str = "connection"):
        super().__init__(message)
        self.status = status
        self.kind = kind


class NoChoices(Exception):
    """The server's reply had no choices."""


def _status_text(exc: openai.APIStatusError) -> str:
    """`str(exc)`, plus the server's own message where the SDK left it out. Gemini's
    OpenAI-compatible endpoint wraps its error in a list (`[{"error": {"message": …}}]`),
    which the SDK does not read, so the stored detail was a bare "Error code: 400" with
    Google's reason ("Unknown name "logprobs"") thrown away."""
    text = str(exc)
    body = getattr(exc, "body", None)
    if isinstance(body, list) and body:
        body = body[0]
    message = None
    if isinstance(body, dict):
        error = body.get("error", body)
        message = error.get("message") if isinstance(error, dict) else error
    if isinstance(message, str) and message.strip() and message not in text:
        text = f"{text}: {message.strip()[:300]}"
    return text


async def _record_usage(
    cfg,
    response,
    estimate_in: int,
    *,
    source: str = "chat",
    job_id: str | None = None,
) -> None:
    usage = getattr(response, "usage", None)
    tokens_in, tokens_out = usage_tokens(usage)
    estimated = tokens_in is None or tokens_out is None
    await chat_runner.record_llm_usage(
        provider_id=cfg.id,
        tokens_in=tokens_in if tokens_in is not None else estimate_in,
        tokens_out=tokens_out if tokens_out is not None else 1,
        tokens_cached=cached_tokens(usage),
        estimated=estimated,
        billed=cfg.billed,
        source=source,
        job_id=job_id,
    )


async def ask(cfg, model: str, url: str, text: str, extra: dict | None, cap: int, *,
              client=None, stop=None, record_usage: bool = False, question: str | None = None,
              priority: int = llm_limiter.BACKGROUND, usage_source: str = "chat",
              job_id: str | None = None):
    """Ask whether the image at `url` (a data URL) shows `text`, or ask `question` as
    written when given (the look-for job's). Returns the first choice of a non-streaming
    reply. `cfg` is a `chat_runner.provider_snapshot`. With `record_usage` the call is
    written to `llm_usage` however it ends: a reply always, a failure after the request was
    sent only for a billed provider, and never a 4xx, which is refused before it costs
    anything."""
    messages = yes_no_logprobs.messages(url, text, question)
    asked = question if question is not None else yes_no_logprobs.QUESTION.format(text=text)
    estimate_in = IMAGE_TOKENS + chat_runner.estimate_tokens(len(yes_no_logprobs.SYSTEM) + len(asked))
    response = None
    sent = False
    refused = False
    try:
        slot_cm = (
            contextlib.nullcontext()
            if probe_round.is_slot_held(cfg)
            else llm_limiter.slot(
                cfg.id, cfg.max_concurrent, base_url=cfg.base_url, priority=priority, stop=stop,
            )
        )
        async with slot_cm:
            own = client is None
            if own:
                client = openai_compat_captioner.make_client(cfg.base_url, cfg.api_key, cfg.timeout_s)
                if client is None:
                    raise CallFailed("The openai package is not installed on this server.", kind="unavailable")
            try:
                sent = True
                # No temperature, so the server's own setting for the model applies. The
                # score is read from the answer's logprobs, which temperature does not
                # change; a fixed 0 only made a thinking model think greedily, which some
                # (Qwen) are documented to loop under (the user's ruling of 2026-12-10).
                response = await client.chat.completions.create(
                    model=model, messages=messages, max_tokens=cap,
                    logprobs=True, top_logprobs=20, extra_body=extra or None)
            finally:
                if own:
                    await client.close()
    except openai.APIStatusError as exc:
        message = chat_runner.scrub(_status_text(exc), cfg.api_key)
        refused = 400 <= exc.status_code < 500
        if exc.status_code in (400, 422):
            raise Rejected(message) from exc
        raise CallFailed(message, status=exc.status_code, kind="status") from exc
    except openai.APITimeoutError as exc:
        raise CallFailed(chat_runner.scrub(str(exc), cfg.api_key), kind="timeout") from exc
    except openai.APIError as exc:  # a connection error
        raise CallFailed(chat_runner.scrub(str(exc), cfg.api_key), kind="connection") from exc
    finally:
        if record_usage and (response is not None or (cfg.billed and sent and not refused)):
            try:
                await asyncio.shield(
                    _record_usage(cfg, response, estimate_in, source=usage_source, job_id=job_id)
                )
            except Exception:  # noqa: BLE001 — never mask the call's own outcome
                logger.error("Yes/no call: could not record usage for provider %s", cfg.id, exc_info=True)
    choices = getattr(response, "choices", None) or []
    if not choices:
        raise NoChoices("The server's reply had no choices.")
    return choices[0]
