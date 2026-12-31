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
from __future__ import annotations

import asyncio
import base64
from collections.abc import Sequence
import io
import json
import logging
import math
from pathlib import Path
import statistics
from typing import TYPE_CHECKING, Literal

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.config import settings
from backend.ml import openai_compat_captioner
from backend.models import Dataset, Image, TrainingRun, TrainingSample
from backend.schemas.chat import MAX_ATTACHED_IMAGES
from backend.schemas.openai_provider import provider_sends_images, vision_probe_capped_px, vision_verdict
from backend.utils import contained_path

if TYPE_CHECKING:
    from backend.services.analyst_context.contracts import SampleImageItem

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


def _is_readable_image(path_str: str) -> bool:
    from backend.ml.image_utils import open_rgb

    try:
        im = open_rgb(path_str)
        im.close()
        return True
    except Exception:  # noqa: BLE001
        return False


def _build_training_contact_sheet(
    slots: Sequence[Path | None], *, sheet_px: int, gap: int = 4, jpeg_quality: int = 90,
) -> tuple[str, list[str]]:
    """Build a 2x2 contact sheet preserving exact `A1..B2` slot positions.

    When all slots are present, delegates to `vision_batching.build_contact_sheet`.
    When one or more slots are `None` (missing/unreadable), draws a dark `"Unavailable"`
    placeholder tile in those cells so remaining samples stay in their original slots."""
    from PIL import Image as PilImage, ImageDraw, ImageOps
    from backend.ml.image_utils import open_rgb
    from backend.services import vision_batching

    if not slots or len(slots) > 4:
        raise ValueError(f"Expected 1..4 slots for a 2x2 sheet, got {len(slots)}")
    if all(p is not None for p in slots):
        url, active_labels, _meta = vision_batching.build_contact_sheet(
            [str(p) for p in slots], 2, 2, sheet_px=sheet_px, gap=gap, jpeg_quality=jpeg_quality,
        )
        return url, active_labels

    cols, rows = 2, 2
    active_labels = vision_batching.grid_cell_labels(cols, rows)[:len(slots)]
    loaded: list[PilImage.Image | None] = []
    try:
        for p in slots:
            loaded.append(open_rgb(str(p)) if p is not None else None)
        present = [im for im in loaded if im is not None]
        if not present:
            raise ValueError("No readable images in contact sheet")

        ratios = [im.width / max(im.height, 1) for im in present]
        target_ar = min(max(float(statistics.median(ratios)), 0.4), 2.5)
        hdr = max(24, min(36, round(sheet_px * 0.03)))
        max_w = (sheet_px - gap * (cols + 1)) / cols
        max_h = max(32.0, (sheet_px - gap * (rows + 1)) / rows - hdr)
        cell_w = max_w
        cell_h = cell_w / target_ar
        if cell_h > max_h:
            cell_h = max_h
            cell_w = cell_h * target_ar
        cell_w_i, cell_h_i = max(32, int(round(cell_w))), max(32, int(round(cell_h)))

        sheet_w = cols * cell_w_i + gap * (cols + 1)
        sheet_h = rows * (cell_h_i + hdr) + gap * (rows + 1)
        canvas = PilImage.new("RGB", (sheet_w, sheet_h), (16, 16, 20))
        try:
            draw = ImageDraw.Draw(canvas)
            font = vision_batching._load_header_font(max(14, int(hdr * 0.68)))
            for idx, (im, label) in enumerate(zip(loaded, active_labels)):
                r, c = idx // cols, idx % cols
                x0 = gap + c * (cell_w_i + gap)
                y0 = gap + r * (cell_h_i + hdr + gap)
                img_y0 = y0 + hdr
                draw.rectangle((x0, y0, x0 + cell_w_i - 1, img_y0 - 1), fill=(24, 24, 30))
                draw.text((x0 + 8, y0 + max(2, (hdr - int(hdr * 0.72)) // 2)), label, fill=(255, 255, 255), font=font)
                if im is not None:
                    fitted = ImageOps.contain(im, (cell_w_i, cell_h_i), method=PilImage.Resampling.LANCZOS)
                    try:
                        off_x = x0 + (cell_w_i - fitted.width) // 2
                        off_y = img_y0 + (cell_h_i - fitted.height) // 2
                        canvas.paste(fitted, (off_x, off_y))
                    finally:
                        fitted.close()
                else:
                    draw.rectangle(
                        (x0, img_y0, x0 + cell_w_i - 1, img_y0 + cell_h_i - 1),
                        fill=(32, 32, 38), outline=(90, 90, 102),
                    )
                    msg = "Unavailable"
                    bbox = draw.textbbox((0, 0), msg, font=font)
                    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
                    draw.text(
                        (x0 + max(4, (cell_w_i - tw) // 2), img_y0 + max(4, (cell_h_i - th) // 2)),
                        msg, fill=(195, 195, 205), font=font,
                    )
            buf = io.BytesIO()
            canvas.save(buf, format="JPEG", quality=jpeg_quality)
        finally:
            canvas.close()
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii"), active_labels
    finally:
        for im in loaded:
            if im is not None:
                im.close()


async def materialize_training_samples(
    db: AsyncSession,
    ds: Dataset,
    sample_items: Sequence[SampleImageItem],
    provider,
) -> tuple[list[dict], int]:
    """Turn `SampleImageItem`s into chat message content parts (`text` + `image_url`),
    returning `(parts, encoded_image_count)` where `encoded_image_count` counts actual
    `{"type": "image_url", ...}` parts emitted.

    Enforces cross-dataset isolation (`TrainingRun.dataset_id == ds.id`) and validates
    every path via `backend.services.training.storage.resolve_sample_path`. Items sharing
    a non-None `sheet_group` are packed into `2x2` contact sheets on the default thread
    pool (never the GPU thread); standalone items (`sheet_group is None`) are encoded via
    `encode_data_url` on the default thread pool. Missing, out-of-tree, or unreadable
    samples emit a text notice without failing the turn, and inside a contact sheet render
    an `"Unavailable"` placeholder cell so remaining samples keep their `A1..B2` slots."""
    if not sample_items or provider is None:
        return [], 0

    from backend.services.training.storage import resolve_sample_path

    sample_ids = list(dict.fromkeys(item.sample_id for item in sample_items))
    rows = (await db.execute(
        select(TrainingSample)
        .join(TrainingRun, TrainingSample.run_id == TrainingRun.id)
        .where(
            TrainingSample.id.in_(sample_ids),
            TrainingRun.dataset_id == ds.id,
        )
    )).scalars().all()
    by_id = {row.id: row for row in rows}

    ds_folder = Path(ds.folder_path)
    max_px = getattr(provider, "max_image_px", None)
    sheet_px = min(1024, int(max_px or 1024))
    loop = asyncio.get_running_loop()

    def _safe_path(item: SampleImageItem) -> Path | None:
        row = by_id.get(item.sample_id)
        if row is None or not row.rel_path:
            return None
        try:
            resolved = resolve_sample_path(ds_folder, row.rel_path)
        except Exception:  # noqa: BLE001 — HTTPException(403), ValueError, or OSError
            logger.warning("Analyst training sample %s rejected by path guard", item.sample_id)
            return None
        if not resolved.is_file():
            return None
        return resolved

    def _build_sheet(slots: list[Path | None]) -> tuple[str, list[str]]:
        return _build_training_contact_sheet(slots, sheet_px=sheet_px)

    # Preserve input order while grouping items that share a non-None `sheet_group`.
    units: list[tuple[str | None, list[SampleImageItem]]] = []
    group_index: dict[str, int] = {}
    for item in sample_items:
        if item.sheet_group is None:
            units.append((None, [item]))
        else:
            idx = group_index.get(item.sheet_group)
            if idx is None:
                group_index[item.sheet_group] = len(units)
                units.append((item.sheet_group, [item]))
            else:
                units[idx][1].append(item)

    parts: list[dict] = []
    encoded_count = 0
    for group_name, group_items in units:
        if group_name is None:
            item = group_items[0]
            resolved = _safe_path(item)
            if resolved is None:
                parts.append({"type": "text", "text": f"(sample {item.label} could not be read)"})
                continue
            try:
                url = await loop.run_in_executor(
                    None, openai_compat_captioner.encode_data_url, str(resolved), max_px,
                )
            except Exception:  # noqa: BLE001 — broken file is one sample, not the turn
                logger.warning("Analyst training sample %s could not be read", item.sample_id, exc_info=True)
                parts.append({"type": "text", "text": f"(sample {item.label} could not be read)"})
                continue
            parts.append({"type": "text", "text": item.label})
            parts.append(image_part(url))
            encoded_count += 1
            continue

        # Contact sheet chunks (up to 4 items per 2x2 sheet, preserving slot indices).
        for start in range(0, len(group_items), 4):
            chunk = group_items[start:start + 4]
            resolved_slots: list[Path | None] = []
            for item in chunk:
                resolved = _safe_path(item)
                if resolved is None:
                    parts.append({"type": "text", "text": f"(sample {item.label} could not be read)"})
                resolved_slots.append(resolved)
            if not any(p is not None for p in resolved_slots):
                continue
            try:
                url, active_labels = await loop.run_in_executor(None, _build_sheet, resolved_slots)
            except Exception:  # noqa: BLE001 — isolate corrupt sample(s) while keeping slot positions
                logger.warning("Analyst training sample contact sheet %s failed; retrying readable items",
                               group_name, exc_info=True)
                filtered_slots: list[Path | None] = []
                for item, p in zip(chunk, resolved_slots):
                    if p is None:
                        filtered_slots.append(None)
                        continue
                    ok = await loop.run_in_executor(None, _is_readable_image, str(p))
                    if ok:
                        filtered_slots.append(p)
                    else:
                        parts.append({"type": "text", "text": f"(sample {item.label} could not be read)"})
                        filtered_slots.append(None)
                if not any(p is not None for p in filtered_slots):
                    continue
                resolved_slots = filtered_slots
                try:
                    url, active_labels = await loop.run_in_executor(None, _build_sheet, resolved_slots)
                except Exception:  # noqa: BLE001
                    logger.warning("Analyst training sample contact sheet %s failed after filtering",
                                   group_name, exc_info=True)
                    for item, p in zip(chunk, resolved_slots):
                        if p is not None:
                            parts.append({"type": "text", "text": f"(sample {item.label} could not be read)"})
                    continue
            legend = ", ".join(
                f"{cell}={it.label}" if slot is not None else f"{cell}={it.label} [unreadable]"
                for cell, it, slot in zip(active_labels, chunk, resolved_slots)
            )
            parts.append({"type": "text", "text": f"Contact sheet ({legend}):"})
            parts.append(image_part(url))
            encoded_count += 1

    return parts, encoded_count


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
