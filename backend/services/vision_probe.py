"""The analyst's vision check (M12 follow-up batch F1): does this model, on this server,
see images?

Primary call plus at most one second call (mutually exclusive): Crucible draws a square
image at the provider's `max_image_px` (clamped to 128..4096 px) showing one shape in one
colour, picked at random from three of each, and asks the model to name both. Nine
combinations, so a model that cannot see passes by guessing one time in nine; a logprobs
pass does not count, since a model that cannot see can still answer "yes". If a large
image (> 256 px) is rejected or overflows context, the check retries once at 256 px. On a
primary pass with server-reported `tokens_in`, the check measures `image_tokens` alongside
`max_image_px`, and when `drawn_px > 512` runs a bounded secondary 512 px call to classify
`vision_regime` and `recommended_batch_mode` inside `openai_providers.vision_probe[model]`.
`analyst_images.image_gate` reads the verdict as one of the gates an image must pass
(decision 21's batch F amendment, ruling 2), and `analyst_images.image_tokens_for` reads
the measured token count.

**The chat's own request shape.** The call goes through `probe_round.round_trip`, the
streamed path the chat uses, with one user turn whose content is the image part, then the
question: the order the logprobs probe proved on local servers. No tools, no system
message, no temperature, the provider's Max tokens.

**The answer is read past any thinking** the server wrote into the reply
(`yes_no_logprobs.answer_after_thinking`, the cut the caption check uses), so a model that
reasons "red... not a square, a circle" before it answers is judged on its answer.

**A verdict or nothing.** Stored: a pass, a wrong or empty answer, and a server that
refuses the request with a `rejected` 4xx (often "this model does not take images"; the
stored detail carries the server's message). Not stored (`ProbeInconclusive`, 502): any
other failure, a reply cut off at Max tokens before it answered, or the whole check
passing `PROBE_TOTAL_S`. A reply still thinking when Max tokens ran out is the cut-off
case, not a wrong answer.

**It sends an image**, so it is refused (409) unless the provider's send-images switch is
on, and follows the other probes' rules: one check of a model at a time, the daily budget
for a billed provider, usage in `llm_usage` with no chat, error text scrubbed of the key.
See docs/dev/analyst/images.md.
"""
import asyncio
import base64
import io
import logging
import re
import secrets
import time
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from backend.ml import yes_no_logprobs
from backend.ml.chat_stream import ChatStreamError
from backend.models import OpenAIProvider
from backend.schemas.openai_provider import VisionProbeOut, provider_is_billed, provider_sends_images
from backend.services import analyst_images, chat_runner, vision_batching
from backend.services.probe_round import (
    ProbeInconclusive,
    ProbeInconclusiveHTTP,
    hold_probe_slot,
    plain_control_succeeds,
    round_trip,
)
from backend.services.threshold_service import get_thresholds

logger = logging.getLogger(__name__)

PROBE_PROMPT = (
    "What colour is the shape in this image, and what shape is it? "
    "Answer with two words: the colour, then the shape."
)
# The colours drawn, and the words that name each shape. A model may say "disc" for a
# circle or "rectangle" for a square; it fails only by naming the wrong one, or two.
COLOURS: dict[str, tuple[int, int, int]] = {
    "red": (220, 20, 20),
    "green": (20, 160, 20),
    "blue": (20, 40, 220),
}
SHAPE_WORDS: dict[str, frozenset[str]] = {
    "circle": frozenset({"circle", "circles", "circular", "disc", "disk", "oval", "ellipse", "round", "dot"}),
    "square": frozenset({"square", "squares", "rectangle", "rectangular"}),
    "triangle": frozenset({"triangle", "triangles", "triangular"}),
}
# Default drawing size (for callers that omit `size`). The shape fills the middle half
# (`size // 4` margin on each side); the fake LLM's classifier reads the same proportional
# box (`backend/tests/fake_llm.py`).
SIZE = 256
ANSWER_SHOWN = 60
# The most the whole check may take. A module constant so a test can shorten it;
# otherwise scales up with `cfg.timeout_s`.
_DEFAULT_PROBE_TOTAL_S = 300.0
PROBE_TOTAL_S = _DEFAULT_PROBE_TOTAL_S


def _probe_total_s(cfg) -> float:
    """Effective total probe timeout: honors shortened monkeypatched values in tests,
    otherwise uses `max(PROBE_TOTAL_S, float(cfg.timeout_s))`."""
    if PROBE_TOTAL_S < _DEFAULT_PROBE_TOTAL_S:
        return float(PROBE_TOTAL_S)
    return max(float(PROBE_TOTAL_S), float(getattr(cfg, "timeout_s", 0.0) or 0.0))

_probing: set[tuple[str, str]] = set()
# Module-level alias so tests can advance the probe's deadline clock without touching stdlib `time.monotonic`.
_monotonic = time.monotonic


def _probe_size(max_image_px: int | None) -> int:
    return analyst_images.probe_image_px(max_image_px)


def draw_probe_image(colour: str, shape: str, size: int = SIZE) -> str:
    """The probe image as a JPEG data URL, built in memory (no asset in the repo)."""
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (size, size), "white")
    draw = ImageDraw.Draw(img)
    fill = COLOURS[colour]
    margin = size // 4
    box = (margin, margin, size - margin, size - margin)
    x0, y0, x1, y1 = box
    if shape == "circle":
        draw.ellipse(box, fill=fill)
    elif shape == "square":
        draw.rectangle(box, fill=fill)
    else:  # a triangle, point up
        draw.polygon([((x0 + x1) // 2, y0), (x1, y1), (x0, y1)], fill=fill)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    img.close()
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def messages(url: str) -> list[dict]:
    return [{"role": "user", "content": [
        {"type": "image_url", "image_url": {"url": url}},
        {"type": "text", "text": PROBE_PROMPT},
    ]}]


def read_answer(text: str, colour: str, shape: str) -> bool:
    """Whether the answer names the drawn colour and shape, and no other of either."""
    words = set(re.findall(r"[a-z]+", text.lower()))
    colours = {c for c in COLOURS if c in words}
    shapes = {s for s, names in SHAPE_WORDS.items() if words & names}
    return colours == {colour} and shapes == {shape}


def _pick() -> tuple[str, str]:
    """The colour and shape to draw, at random (a test patches this)."""
    return secrets.choice(list(COLOURS)), secrets.choice(list(SHAPE_WORDS))


def _measure_tokens(tokens_in: int | None) -> int | None:
    if tokens_in is None:
        return None
    candidate = tokens_in - chat_runner.estimate_tokens(len(PROBE_PROMPT))
    if analyst_images.MIN_MEASURED_IMAGE_TOKENS <= candidate <= analyst_images.MAX_MEASURED_IMAGE_TOKENS:
        return candidate
    return None


async def _probe_512_tokens(cfg, model: str, *, timeout_s: float | None = None) -> int | None:
    """Optional second probe point at `512 px` to classify the model's vision-token regime.
    Never fails the primary vision verdict: any error, timeout, or omitted usage degrades
    cleanly to None, and error text is scrubbed of credentials before logging."""
    colour, shape = _pick()
    base_px = vision_batching.TWO_POINT_BASE_PX
    total_s = _probe_total_s(cfg)
    inner_timeout = timeout_s if timeout_s is not None else max(0.5, total_s / 2.0)
    try:
        url = await asyncio.get_running_loop().run_in_executor(None, draw_probe_image, colour, shape, base_px)
        _text, result = await asyncio.wait_for(
            round_trip(cfg, model, messages(url), label="Vision check (512px)"),
            timeout=inner_timeout,
        )
        return _measure_tokens(result.tokens_in)
    except asyncio.TimeoutError:
        logger.warning(
            "Vision check 512px second point timed out after %.1fs for provider %s, model %s",
            inner_timeout, cfg.id, model,
        )
        return None
    except Exception as exc:  # noqa: BLE001 — secondary measurement never invalidates primary pass
        logger.warning(
            "Vision check 512px second point failed for provider %s, model %s: %s",
            cfg.id, model, chat_runner.scrub(str(exc), cfg.api_key),
        )
        return None


async def _verdict(
    cfg, model: str, *, deadline: float | None = None, automatic: bool = False,
) -> tuple[bool, str, dict]:
    """Check at `max_image_px` (clamped 128..4096), retrying once at `SIZE` (256 px)
    when a larger image is rejected or overflows context. On a pass with valid token
    usage, runs a second `512 px` point (when `drawn_px > 512`) to classify the vision
    encoder into `low_ceiling` / `flat_cost` / `area_scaled` and store
    `image_tokens_512`, `vision_regime`, and `recommended_batch_mode`."""
    total_s = _probe_total_s(cfg)
    if deadline is None:
        deadline = _monotonic() + total_s
    colour, shape = _pick()
    drawn_px = _probe_size(cfg.max_image_px)
    fallback_from_px: int | None = None
    url = await asyncio.get_running_loop().run_in_executor(None, draw_probe_image, colour, shape, drawn_px)
    try:
        text, result = await round_trip(cfg, model, messages(url), label="Vision check")
    except ChatStreamError as exc:
        if drawn_px > SIZE and exc.kind in ("rejected", "context"):
            fallback_from_px = drawn_px
            drawn_px = SIZE
            url = await asyncio.get_running_loop().run_in_executor(None, draw_probe_image, colour, shape, SIZE)
            try:
                text, result = await round_trip(cfg, model, messages(url), label="Vision check")
            except ChatStreamError as exc2:
                if exc2.kind == "rejected":
                    if automatic and not await plain_control_succeeds(cfg, model, label="Vision check control"):
                        raise ProbeInconclusive(
                            "The server refused the request, and a plain request also failed: "
                            + chat_runner.scrub(str(exc2), cfg.api_key),
                            hold_off=False,
                        ) from exc2
                    return (
                        False,
                        "The server refused a request with an image: " + chat_runner.scrub(str(exc2), cfg.api_key),
                        {},
                    )
                raise ProbeInconclusive(
                    f"The call failed ({exc2.kind}): {chat_runner.scrub(str(exc2), cfg.api_key)}",
                    hold_off=(exc2.kind == "timeout"),
                ) from exc2
        elif exc.kind == "rejected":
            if automatic and not await plain_control_succeeds(cfg, model, label="Vision check control"):
                raise ProbeInconclusive(
                    "The server refused the request, and a plain request also failed: "
                    + chat_runner.scrub(str(exc), cfg.api_key),
                    hold_off=False,
                ) from exc
            return (
                False,
                "The server refused a request with an image: " + chat_runner.scrub(str(exc), cfg.api_key),
                {},
            )
        else:
            raise ProbeInconclusive(
                f"The call failed ({exc.kind}): {chat_runner.scrub(str(exc), cfg.api_key)}",
                hold_off=(exc.kind == "timeout"),
            ) from exc
    # A server may write a reasoning model's thinking into the reply ("red... not a square,
    # a circle"): only the answer after it is read, or a model that sees would name two
    # shapes and fail.
    after = yes_no_logprobs.answer_after_thinking(text)
    answer = " ".join((after or "").split())
    if not answer and result.finish_reason == "length":
        raise ProbeInconclusive(
            "The reply was cut off by the provider's Max tokens before it answered. "
            "Raise Max tokens and check again.",
            hold_off=True,
        )
    if not answer:
        return False, f"The model gave no answer for a {colour} {shape}.", {}
    if read_answer(answer, colour, shape):
        if fallback_from_px is not None:
            return (
                True,
                f"Passed: the model named the {colour} {shape} (at {SIZE} px; "
                f"{fallback_from_px:,} px failed, so tokens/image was not measured).",
                {
                    "probe_px": SIZE,
                    "capped_by_probe": True,
                    "failed_px": fallback_from_px,
                },
            )
        measured = _measure_tokens(result.tokens_in)
        if measured is None:
            return True, f"Passed: the model named the {colour} {shape}.", {}

        extra: dict = {"image_tokens": measured, "max_image_px": drawn_px}
        base_px = vision_batching.TWO_POINT_BASE_PX
        tok_512: int | None = None
        if drawn_px == base_px:
            tok_512 = measured
            extra["image_tokens_512"] = tok_512
            regime_info = vision_batching.classify_vision_regime(tok_512, measured, drawn_px)
        elif drawn_px > base_px:
            margin = min(5.0, total_s * 0.15)
            min_budget = min(1.0, total_s * 0.10)
            avail = deadline - _monotonic() - margin
            if avail >= min_budget:
                second_timeout = min(total_s / 2.0, avail)
                tok_512 = await _probe_512_tokens(cfg, model, timeout_s=second_timeout)
            else:
                logger.warning(
                    "Vision check skipping 512px second point (%.1fs left before deadline) "
                    "for provider %s, model %s",
                    max(0.0, deadline - _monotonic()), cfg.id, model,
                )
                tok_512 = None
            if tok_512 is not None:
                extra["image_tokens_512"] = tok_512
                regime_info = vision_batching.classify_vision_regime(tok_512, measured, drawn_px)
            else:
                # Secondary 512 px point unavailable: still classify low-ceiling accurately,
                # otherwise fall back safely to single_point / 1x1.
                regime_info = vision_batching.classify_vision_regime(measured, measured, base_px)
        else:
            # Provider max_image_px < 512: do not exceed max_image_px.
            regime_info = vision_batching.classify_vision_regime(measured, measured, drawn_px)

        extra["vision_regime"] = regime_info.regime
        extra["recommended_batch_mode"] = regime_info.recommended
        detail = (
            f"Passed: the model named the {colour} {shape} "
            f"(~{measured:,} tokens/image at {drawn_px:,} px)."
        )
        return True, detail, extra
    shown = answer if len(answer) <= ANSWER_SHOWN else answer[:ANSWER_SHOWN].rstrip() + "…"
    return False, f'The model answered "{shown}" for a {colour} {shape}.', {}


async def probe(
    db: AsyncSession, provider_id: str, model: str | None, *, automatic: bool = False,
) -> VisionProbeOut:
    """Check one model on one provider and store the verdict. Raises HTTPException:
    404 no provider, 422 no model, 409 images switched off, a check of it already running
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
    cfg = chat_runner.provider_snapshot(row, model)
    key = (row.id, model)
    if key in _probing:
        raise HTTPException(status_code=409, detail="A check of this model is already running.")
    # Taken before the first await, so a double-click cannot slip a second check in.
    _probing.add(key)
    try:
        if cfg.billed:
            prompt_tokens = chat_runner.estimate_tokens(len(PROBE_PROMPT))
            # First call at `max_image_px` (clamped), plus at most one second call: either
            # the `SIZE` (256 px) retry on rejection/overflow OR the `512 px` second point
            # when the primary call succeeds at `> 512 px`. The two are mutually exclusive.
            estimate = cfg.image_tokens + prompt_tokens + cfg.max_tokens
            if _probe_size(cfg.max_image_px) > SIZE:
                estimate += analyst_images.IMAGE_TOKENS + prompt_tokens + cfg.max_tokens
            settings = await get_thresholds(db)
            used = await chat_runner.billed_used(db)
            if used + estimate > settings.analyst_daily_budget_tokens:
                raise HTTPException(status_code=409, detail=(
                    f"Checking could use about {estimate:,} tokens, and {used:,} of today's "
                    f"{settings.analyst_daily_budget_tokens:,} are used. Raise the daily budget in "
                    "Settings → Analyst, or check tomorrow."))
        # End the read transaction: the call can take minutes.
        await db.commit()
        await llm_server.prepare_gpu_for_local_llm(cfg.base_url)
        total_s = _probe_total_s(cfg)
        async with hold_probe_slot(cfg):
            try:
                deadline = _monotonic() + total_s
                ok, detail, extra = await asyncio.wait_for(
                    _verdict(cfg, model, deadline=deadline, automatic=automatic), total_s
                )
            except asyncio.TimeoutError:
                raise ProbeInconclusive(
                    f"The model took longer than {total_s:g} s. Check again when the server is less busy.",
                    hold_off=True,
                ) from None
    except ProbeInconclusive as exc:
        logger.info("Vision check: provider %s, model %s: no verdict", cfg.id, model)
        raise ProbeInconclusiveHTTP(str(exc), hold_off=exc.hold_off) from exc
    finally:
        _probing.discard(key)

    entry: dict = {
        "ok": ok,
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "detail": detail,
        **extra,
    }
    logger.info("Vision check: provider %s, model %s: %s", cfg.id, model, "passed" if ok else "failed")
    row = await db.get(OpenAIProvider, provider_id, populate_existing=True)
    # Store only against the server that was checked: an edit to the address, to whether
    # it bills, to the images switch, or to the API key while the call ran leaves this verdict stale.
    if row is not None and (row.base_url, provider_is_billed(row), provider_sends_images(row), row.api_key or "") == (
            cfg.base_url, cfg.billed, sends_images, cfg.api_key):
        probes = dict(row.vision_probe or {})  # a copy: an in-place edit is not seen as a change
        probes[model] = entry
        row.vision_probe = probes
        await db.commit()
    return VisionProbeOut(model=model, **entry)
