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
from typing import Literal

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.config import settings
from backend.ml import openai_compat_captioner
from backend.models import Image
from backend.schemas.chat import MAX_ATTACHED_IMAGES
from backend.schemas.openai_provider import provider_sends_images, vision_verdict
from backend.utils import contained_path

logger = logging.getLogger(__name__)

ImageGateReason = Literal["no_provider", "privacy", "send_images", "unchecked", "failed"]

# What one image counts for in the context meter and a billed budget's pre-check; the
# server's own usage still decides the budget (ruling 12). The caption check's figure,
# `yes_no_call.IMAGE_TOKENS`, kept equal by a test: importing it here would close an
# import cycle through chat_runner, which imports this module.
IMAGE_TOKENS = 1000
# How an image counts in a character estimate (`CHARS_PER_TOKEN` is 4).
IMAGE_CHARS = IMAGE_TOKENS * 4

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


def request_chars(messages: list[dict]) -> int:
    """A request's size in characters for a token estimate, counting each image as
    `IMAGE_CHARS` rather than its base64, which would read as tens of thousands of
    tokens."""
    total = 0
    for m in messages:
        content = m.get("content")
        if isinstance(content, list):
            images = sum(1 for p in content if p.get("type") in ("image_url", "image"))
            rest = [p for p in content if p.get("type") not in ("image_url", "image")]
            total += len(json.dumps({**m, "content": rest}, ensure_ascii=False)) + images * IMAGE_CHARS
        else:
            total += len(json.dumps(m, ensure_ascii=False))
    return total
