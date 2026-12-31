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
billed provider, one probe of a model at a time, and error text scrubbed of the key. The
call itself is `services/yes_no_call.py`, which the caption check job shares.
"""
import asyncio
import base64
import io
import logging
import math
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from backend.ml import yes_no_logprobs
from backend.models import OpenAIProvider
from backend.schemas.openai_provider import LogprobsProbeOut, provider_is_billed, provider_sends_images
from backend.services import chat_runner, llm_limiter, yes_no_call
from backend.services.probe_round import (
    ProbeInconclusive,
    ProbeInconclusiveHTTP,
    hold_probe_slot,
    plain_control_succeeds,
)
from backend.services.threshold_service import get_thresholds

logger = logging.getLogger(__name__)

PROBE_CAPTION = "a red circle"
# What one call may take: the cap (clamped to cfg.max_tokens), the question, and a
# generous allowance for the image's tokens.
_IMAGE_TOKENS = yes_no_call.IMAGE_TOKENS
# The most the whole probe may take (a reasoning model given room to think is slow). A
# module constant so a test can shorten it; otherwise scales up with `cfg.timeout_s`.
_DEFAULT_PROBE_TOTAL_S = 300.0
PROBE_TOTAL_S = _DEFAULT_PROBE_TOTAL_S


def _probe_total_s(cfg) -> float:
    """Effective total probe timeout: honors shortened monkeypatched values in tests,
    otherwise uses `max(PROBE_TOTAL_S, float(cfg.timeout_s))`."""
    if PROBE_TOTAL_S < _DEFAULT_PROBE_TOTAL_S:
        return float(PROBE_TOTAL_S)
    return max(float(PROBE_TOTAL_S), float(getattr(cfg, "timeout_s", 0.0) or 0.0))


def _caps(cfg) -> tuple[int, int]:
    """(off_cap, think_cap) clamped to the provider's `max_tokens` ceiling."""
    ceiling = max(1, int(cfg.max_tokens))
    return (
        min(yes_no_logprobs.CAP_OFF, ceiling),
        min(yes_no_logprobs.CAP_THINKING, ceiling),
    )

_probing: set[tuple[str, str]] = set()


def _probe_image_url() -> str:
    """A 256x256 white image with a red circle, built in memory (no asset in the repo)."""
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (256, 256), "white")
    ImageDraw.Draw(img).ellipse((64, 64, 192, 192), fill=(220, 20, 20))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    img.close()
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


async def _ask(cfg, model: str, url: str, extra: dict | None, cap: int):
    """One call through `yes_no_call.ask`, usage recorded however it ends. A 400/422 raises
    `yes_no_call.Rejected`; any other failure raises `ProbeInconclusive`."""
    try:
        return await yes_no_call.ask(
            cfg, model, url, PROBE_CAPTION, extra, cap,
            record_usage=True, priority=llm_limiter.INTERACTIVE,
        )
    except yes_no_call.CallFailed as exc:
        if exc.status is not None:
            raise ProbeInconclusive(f"The call failed (HTTP {exc.status}): {exc}", hold_off=False) from exc
        if exc.kind == "unavailable":
            raise ProbeInconclusive(str(exc), hold_off=False) from exc
        raise ProbeInconclusive(f"The call failed: {exc}", hold_off=(exc.kind == "timeout")) from exc
    except yes_no_call.NoChoices as exc:
        raise ProbeInconclusive(str(exc), hold_off=False) from exc


def _has_logprobs(choice) -> bool:
    logprobs = getattr(choice, "logprobs", None)
    return bool(getattr(logprobs, "content", None))


async def _verdict(cfg, model: str, *, automatic: bool = False) -> tuple[bool, str, str | None]:
    """Run the attempts; (ok, detail, thinking) for a verdict, or `ProbeInconclusive`."""
    off_cap, think_cap = _caps(cfg)
    url = _probe_image_url()
    thinking = "off"
    try:
        try:
            choice = await _ask(cfg, model, url, yes_no_logprobs.THINKING_OFF, off_cap)
        except yes_no_call.Rejected:
            # The server may not know the thinking-off fields; the plain request is the test.
            choice = await _ask(cfg, model, url, None, off_cap)
        result = yes_no_logprobs.read_yes_no(choice)
        if yes_no_logprobs.thinking_seen(result):
            thinking = "on"
            choice = await _ask(cfg, model, url, None, think_cap)
            result = yes_no_logprobs.read_yes_no(choice)
    except yes_no_call.Rejected as exc:
        if automatic and not await plain_control_succeeds(cfg, model, label="Logprobs probe control"):
            raise ProbeInconclusive(
                f"The server rejected the request, and a plain request also failed: {exc}",
                hold_off=False,
            ) from exc
        return False, f"The server rejected the request: {exc}", None
    if result.logodds is not None:
        p_yes = 1 / (1 + math.exp(-result.logodds))
        return True, f"P(yes) {p_yes:.2f}, thinking {thinking}", thinking
    if result.finish == "length":
        if think_cap < yes_no_logprobs.CAP_THINKING:
            raise ProbeInconclusive(
                f"The reply was still cut off after {think_cap} tokens (capped by the provider's Max tokens). "
                "Raise Max tokens and check again, or use a model that answers without thinking.",
                hold_off=True,
            )
        raise ProbeInconclusive(
            f"The reply was still cut off after {think_cap} tokens of thinking. "
            "Check again, or use a model that answers without thinking.",
            hold_off=True,
        )
    if not _has_logprobs(choice):
        return False, "The server returned no logprobs.", thinking
    return False, "The model did not answer yes or no.", thinking


async def probe(
    db: AsyncSession, provider_id: str, model: str | None, *, automatic: bool = False,
) -> LogprobsProbeOut:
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
    from backend.services import llm_server

    gpu_busy = await llm_server.active_exclusive_gpu_reason_if_enabled(row.base_url, db)
    if gpu_busy is not None:
        raise HTTPException(
            status_code=409,
            detail=f"{row.name} is temporarily unloaded while {gpu_busy} is using the GPU. Try again when it finishes.",
        )
    cfg = chat_runner.provider_snapshot(row)
    key = (row.id, model)
    if key in _probing:
        raise HTTPException(status_code=409, detail="A check of this model is already running.")
    # Taken before the first await, so a double-click cannot slip a second probe in.
    _probing.add(key)
    try:
        if cfg.billed:
            # Three calls at most: two short, one with room to think.
            off_cap, think_cap = _caps(cfg)
            estimate = 3 * _IMAGE_TOKENS + 2 * off_cap + think_cap
            settings = await get_thresholds(db)
            used = await chat_runner.billed_used(db)
            if used + estimate > settings.analyst_daily_budget_tokens:
                raise HTTPException(status_code=409, detail=(
                    f"Checking could use about {estimate:,} tokens, and {used:,} of today's "
                    f"{settings.analyst_daily_budget_tokens:,} are used. Raise the daily budget in "
                    "Settings → Analyst, or check tomorrow."))
        # End the read transaction: the calls can take minutes.
        await db.commit()
        await llm_server.prepare_gpu_for_local_llm(cfg.base_url)
        total_s = _probe_total_s(cfg)
        async with hold_probe_slot(cfg):
            try:
                ok, detail, thinking = await asyncio.wait_for(
                    _verdict(cfg, model, automatic=automatic), total_s,
                )
            except asyncio.TimeoutError:
                raise ProbeInconclusive(
                    f"The model took longer than {total_s:g} s. Check again when the server is less busy.",
                    hold_off=True,
                ) from None
    except ProbeInconclusive as exc:
        logger.info("Logprobs probe: provider %s, model %s: no verdict", cfg.id, model)
        raise ProbeInconclusiveHTTP(str(exc), hold_off=exc.hold_off) from exc
    finally:
        _probing.discard(key)

    entry = {"ok": ok, "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
             "detail": detail, "thinking": thinking}
    logger.info("Logprobs probe: provider %s, model %s: %s", cfg.id, model, "passed" if ok else "failed")
    row = await db.get(OpenAIProvider, provider_id, populate_existing=True)
    # Store only against the server that was probed: an edit to the address, to whether it
    # bills, to the images switch, or to the API key while the probe ran leaves this verdict stale.
    if row is not None and (row.base_url, provider_is_billed(row), provider_sends_images(row), row.api_key or "") == (
            cfg.base_url, cfg.billed, sends_images, cfg.api_key):
        probes = dict(row.logprobs_probe or {})  # a copy: an in-place edit is not seen as a change
        probes[model] = entry
        row.logprobs_probe = probes
        await db.commit()
    return LogprobsProbeOut(model=model, **entry)
