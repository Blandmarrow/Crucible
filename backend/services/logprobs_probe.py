"""The analyst's logprobs probe (M12 phase 5b): can this model, on this server, answer a
yes/no question about an image in a way whose log-odds can be read?

The caption check asks "does this image show: <caption>?" and reads `log P(yes) - log P(no)`
from the first answer token's logprobs (`backend/ml/yes_no_logprobs.py`). Servers differ on
whether they return logprobs at all, and a reasoning model may think before it answers. The
probe asks once, with a small synthetic image, and stores the verdict per model in
`openai_providers.logprobs_probe`, modelled on `services/tool_probe.py`.

**Attempts.** (a) Thinking off (`THINKING_OFF`, a few tokens). A server that rejects those
extra fields with a 4xx gets the same request once more without them. (b) A reply that was
cut off or showed thinking is asked again with room to think (`CAP_THINKING`, no extra
fields), and the verdict says `thinking: "on"`; otherwise `"off"`.

**A verdict or nothing.** Stored: a pass (the log-odds read), a server that returned no
logprobs, a reply that was no yes or no, and a plain request the server rejects with a 4xx.
Not stored (`ProbeInconclusive`, 502): a timeout, a connection error, a 5xx, a 401/403/404/
429, a reply still cut off at `CAP_THINKING`, or the whole probe passing `PROBE_TOTAL_S`.

**It sends an image**, so it is refused (409) unless the provider's send-images switch is on
(`provider_sends_images`): images go only to a provider the user has allowed them to. It is
a real call and follows the chat's rules like the tool probe does: a shared slot
(`llm_limiter`), `make_client`, usage in `llm_usage` with no chat, the daily budget for a
billed provider, one probe of a model at a time, and error text scrubbed of the key.
"""
import asyncio
import base64
import io
import logging
import math
from datetime import datetime, timezone

import openai
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from backend.ml import openai_compat_captioner, yes_no_logprobs
from backend.models import LlmUsage, OpenAIProvider
from backend.schemas.openai_provider import LogprobsProbeOut, provider_is_billed, provider_sends_images
from backend.services import chat_runner, llm_limiter
from backend.services.threshold_service import get_thresholds

logger = logging.getLogger(__name__)

PROBE_CAPTION = "a red circle"
# What one call may take, whatever the provider's Max tokens: the cap, the question, and a
# generous allowance for the image's tokens.
_IMAGE_TOKENS = 1000
# The most the whole probe may take (a reasoning model given room to think is slow). A
# module constant so a test can shorten it.
PROBE_TOTAL_S = 300.0

_probing: set[tuple[str, str]] = set()


class ProbeInconclusive(Exception):
    """No verdict; nothing is stored. The message is safe to show (scrubbed of the key)."""


class _Rejected(Exception):
    """The server answered a request with a 4xx that is about the request itself."""


def _probe_image_url() -> str:
    """A 256x256 white image with a red circle, built in memory (no asset in the repo)."""
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (256, 256), "white")
    ImageDraw.Draw(img).ellipse((64, 64, 192, 192), fill=(220, 20, 20))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    img.close()
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


async def _record_usage(cfg, response, estimate_in: int) -> None:
    from backend.database import AsyncSessionLocal

    usage = getattr(response, "usage", None)
    tokens_in = getattr(usage, "prompt_tokens", None)
    tokens_out = getattr(usage, "completion_tokens", None)
    estimated = tokens_in is None or tokens_out is None
    async with AsyncSessionLocal() as s:
        s.add(LlmUsage(
            day=chat_runner.local_day(), chat_id=None, message_id=None, provider_id=cfg.id,
            tokens_in=tokens_in if tokens_in is not None else estimate_in,
            tokens_out=tokens_out if tokens_out is not None else 1,
            estimated=estimated, billed=cfg.billed,
        ))
        await s.commit()


async def _ask(cfg, model: str, url: str, extra: dict | None, cap: int):
    """One non-streaming call. Returns the first choice. A 400/422 raises `_Rejected`; any
    other failure raises `ProbeInconclusive`. Its usage is recorded however it ends."""
    messages = yes_no_logprobs.messages(url, PROBE_CAPTION)
    estimate_in = _IMAGE_TOKENS + chat_runner.estimate_tokens(len(yes_no_logprobs.SYSTEM + yes_no_logprobs.QUESTION))
    response = None
    sent = False
    refused = False  # a 4xx: the server turned the request away before doing the work
    try:
        async with llm_limiter.slot(cfg.id, cfg.max_concurrent):
            client = openai_compat_captioner.make_client(cfg.base_url, cfg.api_key, cfg.timeout_s)
            if client is None:
                raise ProbeInconclusive("The openai package is not installed on this server.")
            try:
                sent = True
                response = await client.chat.completions.create(
                    model=model, messages=messages, max_tokens=cap, temperature=0,
                    logprobs=True, top_logprobs=20, extra_body=extra or None)
            finally:
                await client.close()
    except openai.APIStatusError as exc:
        text = chat_runner.scrub(str(exc), cfg.api_key)
        refused = 400 <= exc.status_code < 500
        if exc.status_code in (400, 422):
            raise _Rejected(text) from exc
        raise ProbeInconclusive(f"The call failed (HTTP {exc.status_code}): {text}") from exc
    except openai.APIError as exc:  # a timeout or a connection error
        raise ProbeInconclusive(f"The call failed: {chat_runner.scrub(str(exc), cfg.api_key)}") from exc
    finally:
        # A reply is recorded; a call that failed after it was sent counts only where it
        # may have been billed (a 4xx is refused before it costs anything).
        if response is not None or (cfg.billed and sent and not refused):
            try:
                await asyncio.shield(_record_usage(cfg, response, estimate_in))
            except Exception:  # noqa: BLE001 — never mask the probe's own outcome
                logger.error("Logprobs probe: could not record usage for provider %s", cfg.id, exc_info=True)
    choices = getattr(response, "choices", None) or []
    if not choices:
        raise ProbeInconclusive("The server's reply had no choices.")
    return choices[0]


def _has_logprobs(choice) -> bool:
    logprobs = getattr(choice, "logprobs", None)
    return bool(getattr(logprobs, "content", None))


async def _verdict(cfg, model: str) -> tuple[bool, str, str | None]:
    """Run the attempts; (ok, detail, thinking) for a verdict, or `ProbeInconclusive`."""
    url = _probe_image_url()
    thinking = "off"
    try:
        try:
            choice = await _ask(cfg, model, url, yes_no_logprobs.THINKING_OFF, yes_no_logprobs.CAP_OFF)
        except _Rejected:
            # The server may not know the thinking-off fields; the plain request is the test.
            choice = await _ask(cfg, model, url, None, yes_no_logprobs.CAP_OFF)
        result = yes_no_logprobs.read_yes_no(choice)
        if yes_no_logprobs.thinking_seen(result):
            thinking = "on"
            choice = await _ask(cfg, model, url, None, yes_no_logprobs.CAP_THINKING)
            result = yes_no_logprobs.read_yes_no(choice)
    except _Rejected as exc:
        return False, f"The server rejected the request: {exc}", None
    if result.logodds is not None:
        p_yes = 1 / (1 + math.exp(-result.logodds))
        return True, f"P(yes) {p_yes:.2f}, thinking {thinking}", thinking
    if result.finish == "length":
        raise ProbeInconclusive(
            f"The reply was still cut off after {yes_no_logprobs.CAP_THINKING} tokens of thinking. "
            "Check again, or use a model that answers without thinking.")
    if not _has_logprobs(choice):
        return False, "The server returned no logprobs.", thinking
    return False, "The model did not answer yes or no.", thinking


async def probe(db: AsyncSession, provider_id: str, model: str | None) -> LogprobsProbeOut:
    """Probe one model on one provider and store the verdict. Raises HTTPException:
    404 no provider, 422 no model, 409 images switched off, a probe of it already running
    or a billed daily budget that could not cover it, 502 no verdict."""
    row = await db.get(OpenAIProvider, provider_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Provider not found")
    model = (model or row.default_model or "").strip()
    if not model:
        raise HTTPException(status_code=422, detail="Choose a model to check: this provider has no default model.")
    sends_images = provider_sends_images(row)
    if not sends_images:
        raise HTTPException(status_code=409, detail=(
            "This provider is not set to receive images. Turn on Send images for it first."))
    cfg = chat_runner.provider_snapshot(row)
    key = (row.id, model)
    if key in _probing:
        raise HTTPException(status_code=409, detail="A check of this model is already running.")
    # Taken before the first await, so a double-click cannot slip a second probe in.
    _probing.add(key)
    try:
        if cfg.billed:
            # Three calls at most: two short, one with room to think.
            estimate = 3 * _IMAGE_TOKENS + 2 * yes_no_logprobs.CAP_OFF + yes_no_logprobs.CAP_THINKING
            settings = await get_thresholds(db)
            used = await chat_runner.billed_used(db)
            if used + estimate > settings.analyst_daily_budget_tokens:
                raise HTTPException(status_code=409, detail=(
                    f"Checking could use about {estimate:,} tokens, and {used:,} of today's "
                    f"{settings.analyst_daily_budget_tokens:,} are used. Raise the daily budget in "
                    "Settings → Analyst, or check tomorrow."))
        # End the read transaction: the calls can take minutes.
        await db.commit()
        try:
            ok, detail, thinking = await asyncio.wait_for(_verdict(cfg, model), PROBE_TOTAL_S)
        except asyncio.TimeoutError:
            raise ProbeInconclusive(
                f"The model took longer than {PROBE_TOTAL_S:g} s. Check again when the server is less busy."
            ) from None
    except ProbeInconclusive as exc:
        logger.info("Logprobs probe: provider %s, model %s: no verdict", cfg.id, model)
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    finally:
        _probing.discard(key)

    entry = {"ok": ok, "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
             "detail": detail, "thinking": thinking}
    logger.info("Logprobs probe: provider %s, model %s: %s", cfg.id, model, "passed" if ok else "failed")
    row = await db.get(OpenAIProvider, provider_id, populate_existing=True)
    # Store only against the server that was probed: an edit to the address, to whether it
    # bills, or to the images switch while the probe ran leaves this verdict stale.
    if row is not None and (row.base_url, provider_is_billed(row), provider_sends_images(row)) == (
            cfg.base_url, cfg.billed, sends_images):
        probes = dict(row.logprobs_probe or {})  # a copy: an in-place edit is not seen as a change
        probes[model] = entry
        row.logprobs_probe = probes
        await db.commit()
    return LogprobsProbeOut(model=model, **entry)
