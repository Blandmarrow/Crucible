"""The analyst's vision check (M12 follow-up batch F1): does this model, on this server,
see images?

One call: Crucible draws a small image of one shape in one colour on a white or yellow
background, each picked at random, and asks the model to name the shape's colour, the shape
and the background's colour. Eighteen combinations, so a model that cannot see passes by
guessing one time in eighteen; a logprobs pass does not count, since a model that cannot
see can still answer "yes". The verdict is stored per model in
`openai_providers.vision_probe`, and `analyst_images.image_gate` reads it as one of the
gates an image must pass (decision 21's batch F amendment, ruling 2).

**The background catches a model that sees colours darker** (the user's ruling of
2026-12-12, after Gemma 4 12B in LM Studio named white as black and yellow as olive yet
passed): a strong red, green or blue keeps its name when darkened, white and yellow do
not. A verdict from the two-word check before it carries no `check` key, so
`schemas.openai_provider` reads it as never checked (`VISION_CHECK_VERSION`).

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
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from backend.ml import yes_no_logprobs
from backend.ml.chat_stream import ChatStreamError
from backend.models import OpenAIProvider
from backend.schemas.openai_provider import (
    VISION_CHECK_VERSION,
    VisionProbeOut,
    provider_is_billed,
    provider_sends_images,
)
from backend.services import chat_runner, yes_no_call
from backend.services.probe_round import ProbeInconclusive, round_trip
from backend.services.threshold_service import get_thresholds

logger = logging.getLogger(__name__)

PROBE_PROMPT = (
    "What colour is the shape in this image, what shape is it, and what colour is the "
    "background? Answer with three words: the shape's colour, the shape, then the "
    "background's colour."
)
# The colours drawn, and the words that name each shape. A model may say "disc" for a
# circle or "rectangle" for a square; it fails only by naming the wrong one, or two.
COLOURS: dict[str, tuple[int, int, int]] = {
    "red": (220, 20, 20),
    "green": (20, 160, 20),
    "blue": (20, 40, 220),
}
# The backgrounds, and the words that name each. Neither shares a word with COLOURS, so
# the answer is read in any order ("a red square on white"). Both change name when seen
# darker (black, grey; olive, mustard), which is what they are here to catch.
BACKGROUNDS: dict[str, tuple[int, int, int]] = {
    "white": (255, 255, 255),
    "yellow": (250, 220, 30),
}
BACKGROUND_WORDS: dict[str, frozenset[str]] = {
    "white": frozenset({"white", "whitish"}),
    "yellow": frozenset({"yellow", "yellowish", "lemon"}),
}
SHAPE_WORDS: dict[str, frozenset[str]] = {
    "circle": frozenset({"circle", "circles", "circular", "disc", "disk", "oval", "ellipse", "round", "dot"}),
    "square": frozenset({"square", "squares", "rectangle", "rectangular"}),
    "triangle": frozenset({"triangle", "triangles", "triangular"}),
}
# The shape fills this box in a 256x256 image; the fake LLM's classifier reads the same
# box, and the background from a corner (backend/tests/fake_llm.py).
SIZE = 256
BOX = (64, 64, 192, 192)
ANSWER_SHOWN = 60
# The most the whole check may take. A module constant so a test can shorten it.
PROBE_TOTAL_S = 300.0

_probing: set[tuple[str, str]] = set()


def draw_probe_image(colour: str, shape: str, background: str = "white") -> str:
    """The probe image as a JPEG data URL, built in memory (no asset in the repo)."""
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (SIZE, SIZE), BACKGROUNDS[background])
    draw = ImageDraw.Draw(img)
    fill = COLOURS[colour]
    x0, y0, x1, y1 = BOX
    if shape == "circle":
        draw.ellipse(BOX, fill=fill)
    elif shape == "square":
        draw.rectangle(BOX, fill=fill)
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


def read_answer(text: str, colour: str, shape: str, background: str) -> bool:
    """Whether the answer names the drawn colour, shape and background, and no other of
    each. A colour outside both lists ("black") is not counted, but a model that names the
    white background black has named no background, and fails."""
    words = set(re.findall(r"[a-z]+", text.lower()))
    colours = {c for c in COLOURS if c in words}
    shapes = {s for s, names in SHAPE_WORDS.items() if words & names}
    backgrounds = {b for b, names in BACKGROUND_WORDS.items() if words & names}
    return colours == {colour} and shapes == {shape} and backgrounds == {background}


def _pick() -> tuple[str, str, str]:
    """The colour, shape and background to draw, at random (a test patches this)."""
    return secrets.choice(list(COLOURS)), secrets.choice(list(SHAPE_WORDS)), secrets.choice(list(BACKGROUNDS))


async def _verdict(cfg, model: str) -> tuple[bool, str]:
    """The one call; (ok, detail) for a verdict, or `ProbeInconclusive`."""
    colour, shape, background = _pick()
    drawn = f"{colour} {shape} on {background}"
    try:
        text, result = await round_trip(cfg, model, messages(draw_probe_image(colour, shape, background)),
                                        label="Vision check")
    except ChatStreamError as exc:
        if exc.kind == "rejected":
            return False, "The server refused a request with an image: " + chat_runner.scrub(str(exc), cfg.api_key)
        raise ProbeInconclusive(f"The call failed ({exc.kind}): {chat_runner.scrub(str(exc), cfg.api_key)}") from exc
    # A server may write a reasoning model's thinking into the reply ("red... not a square,
    # a circle"): only the answer after it is read, or a model that sees would name two
    # shapes and fail.
    after = yes_no_logprobs.answer_after_thinking(text)
    answer = " ".join((after or "").split())
    if not answer and result.finish_reason == "length":
        raise ProbeInconclusive(
            "The reply was cut off by the provider's Max tokens before it answered. "
            "Raise Max tokens and check again.")
    if not answer:
        return False, f"The model gave no answer for a {drawn}."
    if read_answer(answer, colour, shape, background):
        return True, f"Passed: the model named the {drawn}."
    shown = answer if len(answer) <= ANSWER_SHOWN else answer[:ANSWER_SHOWN].rstrip() + "…"
    return False, f'The model answered "{shown}" for a {drawn}.'


async def probe(db: AsyncSession, provider_id: str, model: str | None) -> VisionProbeOut:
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
    cfg = chat_runner.provider_snapshot(row)
    key = (row.id, model)
    if key in _probing:
        raise HTTPException(status_code=409, detail="A check of this model is already running.")
    # Taken before the first await, so a double-click cannot slip a second check in.
    _probing.add(key)
    try:
        if cfg.billed:
            # One call: the image, the question and a full-length reply.
            estimate = yes_no_call.IMAGE_TOKENS + chat_runner.estimate_tokens(len(PROBE_PROMPT)) + cfg.max_tokens
            settings = await get_thresholds(db)
            used = await chat_runner.billed_used(db)
            if used + estimate > settings.analyst_daily_budget_tokens:
                raise HTTPException(status_code=409, detail=(
                    f"Checking could use about {estimate:,} tokens, and {used:,} of today's "
                    f"{settings.analyst_daily_budget_tokens:,} are used. Raise the daily budget in "
                    "Settings → Analyst, or check tomorrow."))
        # End the read transaction: the call can take minutes.
        await db.commit()
        try:
            ok, detail = await asyncio.wait_for(_verdict(cfg, model), PROBE_TOTAL_S)
        except asyncio.TimeoutError:
            raise ProbeInconclusive(
                f"The model took longer than {PROBE_TOTAL_S:g} s. Check again when the server is less busy."
            ) from None
    except ProbeInconclusive as exc:
        logger.info("Vision check: provider %s, model %s: no verdict", cfg.id, model)
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    finally:
        _probing.discard(key)

    # `check` marks which question the verdict answered (VISION_CHECK_VERSION).
    entry = {"ok": ok, "check": VISION_CHECK_VERSION,
             "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "detail": detail}
    logger.info("Vision check: provider %s, model %s: %s", cfg.id, model, "passed" if ok else "failed")
    row = await db.get(OpenAIProvider, provider_id, populate_existing=True)
    # Store only against the server that was checked: an edit to the address, to whether
    # it bills, or to the images switch while the call ran leaves this verdict stale.
    if row is not None and (row.base_url, provider_is_billed(row), provider_sends_images(row)) == (
            cfg.base_url, cfg.billed, sends_images):
        probes = dict(row.vision_probe or {})  # a copy: an in-place edit is not seen as a change
        probes[model] = entry
        row.vision_probe = probes
        await db.commit()
    return VisionProbeOut(model=model, **entry)
