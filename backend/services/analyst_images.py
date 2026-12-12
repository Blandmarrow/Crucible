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

The caps of ruling 8 (8 per message, 4 per `view_images` call, 8 per reply) are the fourth
gate and arrive with attachments (F2) and `view_images` (F3).

**The payload** is made by `encode_for_chat`: the stored path is proven inside the
datasets folder first (the bytes leave the machine), then `encode_data_url` opens it
through `open_rgb` (EXIF orientation applied) and re-encodes it as a JPEG whose long side
is at most the provider's `max_image_px` (ruling 9). The re-encode carries no metadata, so
no EXIF or GPS block goes with it. Pixels go only through `analyst_context.build_context`
and `render_tool_result`, CLAUDE.md's invariant. See docs/dev/analyst/images.md.
"""
import asyncio
from typing import Literal

from backend.config import settings
from backend.ml import openai_compat_captioner
from backend.schemas.openai_provider import provider_sends_images, vision_verdict
from backend.services import yes_no_call
from backend.utils import contained_path

ImageGateReason = Literal["no_provider", "privacy", "send_images", "unchecked", "failed"]

# What one image counts for in the context meter and a billed budget's pre-check; the
# server's own usage still decides the budget (ruling 12). The caption check's figure.
IMAGE_TOKENS = yes_no_call.IMAGE_TOKENS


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
