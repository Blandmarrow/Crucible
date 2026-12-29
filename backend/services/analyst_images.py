"""Images in the analyst chat (M12 follow-up batch F): the gates an image must pass before
its pixels leave the machine, and the payload that carries them.

**The gates** (decision 21's batch F amendment, ruling 1). `image_gate` is their one
reader, and says which is shut, so the chat can tell the user why an image did not go:

- the chat's **Images** category (`effective_privacy`: off for a billed provider, on for a
  free one, and in a set saved before batch F it follows Captions);
- the provider's **Send images** switch (`provider_sends_images`), which the caption check
  reads too;
- the model's **vision check** (`vision_verdict`, services/vision_probe.py): never
  checked and failed are told apart, since the first wants a click and the second a
  different model.

The caps of ruling 8 are the fourth gate: 8 per message (`MAX_ATTACHED_IMAGES`, F2), and
`VIEW_PER_CALL` and `VIEW_PER_REPLY` for `view_images` (F3).

**The payload** is made by `encode_for_chat`: the stored path is proven inside the
datasets folder first (the bytes leave the machine), then `encode_data_url` opens it
through `open_rgb` (EXIF orientation applied) and re-encodes it as a JPEG whose long side
is at most the provider's `max_image_px` (ruling 9). The re-encode carries no metadata, so
no EXIF or GPS block goes with it. Pixels go only through `analyst_context.build_context`
and `render_tool_result`, CLAUDE.md's invariant. See docs/dev/analyst/images.md.
"""
import asyncio
import json
import logging
import math
from typing import Literal

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.config import settings
from backend.ml import openai_compat_captioner
from backend.models import Image
from backend.schemas.chat import MAX_ATTACHED_IMAGES
from backend.schemas.openai_provider import provider_sends_images, vision_probe_capped_px, vision_verdict
from backend.utils import contained_path

logger = logging.getLogger(__name__)

ImageGateReason = Literal["no_provider", "privacy", "send_images", "unchecked", "failed", "capped_by_probe"]

# Default per-image token count when no matching Check vision measurement is stored,
# and the resolution up to which it stays flat. The caption check's figure,
# `yes_no_call.IMAGE_TOKENS`, is kept equal by a test: importing it here would close an
# import cycle through chat_runner, which imports this module.
IMAGE_TOKENS = 1000
# How an image counts in a character estimate (`CHARS_PER_TOKEN` is 4).
IMAGE_CHARS = IMAGE_TOKENS * 4
DEFAULT_IMAGE_PX = 1024
# Sanity bounds for Check vision's measured `image_tokens`: values below the floor
# indicate a server that omitted image tokens from `usage.prompt_tokens`; values above
# the ceiling guard against corrupted usage reports.
MIN_MEASURED_IMAGE_TOKENS = 32
MAX_MEASURED_IMAGE_TOKENS = 65_536
MIN_PROBE_IMAGE_PX = 128
MAX_PROBE_IMAGE_PX = 4096
# Cap on linear upward fallback scaling above `DEFAULT_IMAGE_PX` so an uncapped
# "don't downscale" `max_image_px` setting never starves chat history.
MAX_FALLBACK_IMAGE_TOKENS = 4_000


def probe_image_px(max_image_px: int | None) -> int:
    """Square side length Check vision draws and compares against: matches
    `max_image_px` clamped to `[MIN_PROBE_IMAGE_PX, MAX_PROBE_IMAGE_PX]` (128..4096) so
    an uncapped setting neither OOMs Pillow nor leaves a stored measurement unusable."""
    px = int(max_image_px or 0) or DEFAULT_IMAGE_PX
    return min(max(px, MIN_PROBE_IMAGE_PX), MAX_PROBE_IMAGE_PX)


def fallback_image_tokens(max_image_px: int | None) -> int:
    """Default per-image token estimate when no matching measurement is stored: flat
    `IMAGE_TOKENS` up to `DEFAULT_IMAGE_PX` (1024), scaled linearly upward above it up to
    `MAX_FALLBACK_IMAGE_TOKENS` (4,000)."""
    px = int(max_image_px or 0)
    if px <= DEFAULT_IMAGE_PX:
        return IMAGE_TOKENS
    return min(math.ceil(IMAGE_TOKENS * px / DEFAULT_IMAGE_PX), MAX_FALLBACK_IMAGE_TOKENS)


def _measured_image_tokens(provider, model: str | None, max_image_px: int) -> int | None:
    """Stored Check vision `image_tokens` for `model` on `provider` when its recorded
    `max_image_px` still matches `probe_image_px(max_image_px)` and falls inside sanity
    bounds, else None."""
    if not model:
        return None
    expected_probe_px = probe_image_px(max_image_px)
    stored = getattr(provider, "vision_probe", None)
    entry = stored.get(model) if isinstance(stored, dict) else None
    if isinstance(entry, dict) and entry.get("ok") is True:
        measured = entry.get("image_tokens")
        entry_px = entry.get("max_image_px")
        if (
            isinstance(measured, int) and not isinstance(measured, bool)
            and isinstance(entry_px, int) and not isinstance(entry_px, bool)
            and entry_px == expected_probe_px
            and MIN_MEASURED_IMAGE_TOKENS <= measured <= MAX_MEASURED_IMAGE_TOKENS
        ):
            return measured
    return None


def image_tokens_for(provider, model: str | None) -> int:
    """Resolved per-image token estimate for `model` on `provider`: the measured value
    stored by Check vision when `probe_image_px(max_image_px)` still matches, else
    `fallback_image_tokens`."""
    if provider is None:
        return IMAGE_TOKENS
    px = int(getattr(provider, "max_image_px", None) or DEFAULT_IMAGE_PX)
    measured = _measured_image_tokens(provider, model, px)
    if measured is not None:
        return measured
    return fallback_image_tokens(px)


def _sent_size(width: int | None, height: int | None, max_image_px: int) -> tuple[int, int] | None:
    """`(w, h)` actually sent by `encode_data_url` (downscaled so long edge <=
    `max_image_px`, never upscaled), or None when dimensions are missing or non-positive."""
    if not width or not height or width <= 0 or height <= 0:
        return None
    long_side = max(width, height)
    if long_side <= max_image_px:
        return int(width), int(height)
    scale = max_image_px / long_side
    return max(1, round(width * scale)), max(1, round(height * scale))


def image_tokens_for_size(
    provider, model: str | None, width: int | None, height: int | None,
) -> int:
    """Per-image token estimate for one image with stored `(width, height)`.

    Crucible never upscales smaller images, so pricing a 512 px image at a 2048 px or
    4096 px measurement/fallback would over-charge it:
    - When a matching measurement `measured` exists: compact models (`<= IMAGE_TOKENS`)
      keep `measured`; heavier models (`> IMAGE_TOKENS`) scale down by sent pixel area
      relative to `probe_image_px(max_image_px)^2`, floored at `IMAGE_TOKENS` (1,000) so
      flat-cost models like Gemini (~1,089 tokens at any size) are never under-counted.
    - When unmeasured: `fallback_image_tokens` is evaluated at the sent long side.
    - When dimensions are missing or non-positive: falls back to `image_tokens_for`."""
    if provider is None:
        return IMAGE_TOKENS
    px = int(getattr(provider, "max_image_px", None) or DEFAULT_IMAGE_PX)
    sent = _sent_size(width, height, px)
    if sent is None:
        return image_tokens_for(provider, model)
    sent_w, sent_h = sent
    measured = _measured_image_tokens(provider, model, px)
    if measured is not None:
        if measured <= IMAGE_TOKENS:
            return measured
        ref_px = probe_image_px(px)
        area_ratio = min(1.0, (sent_w * sent_h) / (ref_px * ref_px))
        return max(IMAGE_TOKENS, math.ceil(measured * area_ratio))
    return fallback_image_tokens(max(sent_w, sent_h))

# `view_images` defaults (batch F3, Decision 25 Step 4): `VIEW_PER_CALL` is the default
# sample page size when a call omits `limit`, `VIEW_PER_REPLY` is the billed per-reply
# default, and `VIEW_RESERVE_MAX_IMAGES` caps the upfront context-window reservation so
# high user-configured image limits never starve chat history. Active per-send caps live
# on `Sizing` (`ThresholdSettings.analyst_{local,billed}_max_images_per_reply`).
VIEW_PER_CALL = 4
VIEW_PER_REPLY = 8
VIEW_RESERVE_MAX_IMAGES = 8

# What the model is told when an attachment's pixels do not go (ruling 3), by gate.
NOT_SHOWN = {
    "no_provider": "this chat has no provider",
    "privacy": "images are not shared in this chat",
    "send_images": "this provider is not set to receive images",
    "unchecked": "this model has not passed Crucible's vision check",
    "failed": "this model failed Crucible's vision check",
    "capped_by_probe": "this model only passed Check vision at 256 px — lower Max image size in Settings and check again",
}


def image_gate(provider, model: str | None, privacy: dict[str, bool]) -> ImageGateReason | None:
    """None when an image may be sent to `model` on `provider` under `privacy`, else the
    first gate that is shut, in the order the user would fix them."""
    if provider is None:
        return "no_provider"
    if not privacy.get("images"):
        return "privacy"
    if not provider_sends_images(provider):
        return "send_images"
    verdict = vision_verdict(provider, model)
    if verdict is None:
        return "unchecked"
    if verdict is False:
        return "failed"
    if vision_probe_capped_px(provider, model) is not None:
        return "capped_by_probe"
    return None


async def encode_for_chat(row, provider) -> str | None:
    """One image as a JPEG data URL at the provider's `max_image_px`, or None when its
    stored path is not inside the datasets folder (refused, and logged by the gate).
    A file that cannot be read raises as `open_rgb` does (`FileNotFoundError`,
    `PIL.UnidentifiedImageError`, `PIL.Image.DecompressionBombError`): a caller sending
    several images catches it per image, so one bad file does not fail the turn."""
    path = contained_path(row.file_path, settings.datasets_dir, context="analyst image", ident=row.id)
    if path is None:
        return None
    # Decoding and resizing is CPU work: the default pool, never the GPU thread.
    return await asyncio.get_running_loop().run_in_executor(
        None, openai_compat_captioner.encode_data_url, str(path), provider.max_image_px)


def image_part(url: str) -> dict:
    """The content part that carries one image in a chat message."""
    return {"type": "image_url", "image_url": {"url": url}}


async def check_attachable(
    db: AsyncSession, dataset_id: str, image_ids: list[str], *, strict: bool = True,
) -> tuple[list[str], list[str]]:
    """(the ids that are images of this dataset, once each and in order; the ones that
    are not). The send is `strict`: one that is not is a 422, so nothing is stored (an
    image from another dataset is refused, ruling 5). The preview drops them and names
    them, so the page can take an image deleted or moved since it was attached out of
    the draft, rather than every send failing on it."""
    ids = list(dict.fromkeys(image_ids))
    if len(ids) > MAX_ATTACHED_IMAGES:
        raise HTTPException(422, f"Attach at most {MAX_ATTACHED_IMAGES} images to one message.")
    if not ids:
        return [], []
    found = set((await db.execute(
        select(Image.id).where(Image.id.in_(ids), Image.dataset_id == dataset_id))).scalars().all())
    gone = [i for i in ids if i not in found]
    if gone and strict:
        n = len(gone)
        raise HTTPException(422, (
            f"{n} attached image{'s are' if n > 1 else ' is'} no longer in this chat's dataset. "
            "Remove it from the message and send again."))
    return [i for i in ids if i in found], gone


async def materialize(db: AsyncSession, messages: list[dict], provider) -> tuple[list[dict], set[int]]:
    """The request's messages with each image part (`schemas.chat.ImagePart`, dumped)
    turned into its pixels, at send time, and the numbers that could not be. A part whose
    image is gone, whose path is not inside the datasets folder or whose file cannot be
    read becomes a line saying so, so one bad file never fails the turn; nothing but a
    cancellation leaves this function. `messages` is changed in place."""
    unread: set[int] = set()
    for m in messages:
        content = m.get("content")
        if not isinstance(content, list):
            continue
        out = []
        for part in content:
            if part.get("type") != "image":
                out.append(part)
                continue
            n = part["number"]
            url = None
            try:
                row = await db.get(Image, part["image_id"])
                if row is not None:
                    url = await encode_for_chat(row, provider)
            except Exception:  # noqa: BLE001 — a missing or broken file is one image, not the turn
                logger.warning("Analyst image %s could not be read", part["image_id"], exc_info=True)
            if url:
                out.append(image_part(url))
            else:
                unread.add(n)
                out.append({"type": "text", "text": f"(image {n} could not be read)"})
        m["content"] = out
    return messages, unread


def request_chars(messages: list[dict], *, image_tokens: int = IMAGE_TOKENS) -> int:
    """A request's size in characters for a token estimate, counting each image as
    `image_tokens * 4` chars rather than its base64, which would read as tens of
    thousands of tokens."""
    image_chars = max(1, int(image_tokens)) * 4
    total = 0
    for m in messages:
        content = m.get("content")
        if isinstance(content, list):
            images = sum(1 for p in content if p.get("type") in ("image_url", "image"))
            rest = [p for p in content if p.get("type") not in ("image_url", "image")]
            total += len(json.dumps({**m, "content": rest}, ensure_ascii=False)) + images * image_chars
        else:
            total += len(json.dumps(m, ensure_ascii=False))
    return total
