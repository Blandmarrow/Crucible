import asyncio
import base64
from dataclasses import dataclass
import logging

from PIL import Image

from backend.ml.image_utils import preprocess_for_caption

logger = logging.getLogger(__name__)

STYLE_PROMPTS = {
    "detailed": "Describe this image in rich detail, covering subjects, setting, lighting, style, and mood.",
    "short": "Briefly describe this image in one or two sentences.",
    "tags": "List the key elements in this image as comma-separated tags.",
    "booru": "Describe this image using booru-style tags (e.g. 1girl, solo, long_hair). Output only comma-separated tags.",
}


def _encode_image(image_path: str, max_px: int, target_w: int | None, target_h: int | None) -> str:
    img = preprocess_for_caption(image_path, target_w, target_h)
    try:
        if max(img.width, img.height) > max_px:
            ratio = max_px / max(img.width, img.height)
            resized = img.resize((int(img.width * ratio), int(img.height * ratio)), Image.Resampling.LANCZOS)
            img.close()
            img = resized
        buf = __import__("io").BytesIO()
        img.save(buf, format="JPEG", quality=90)
    finally:
        img.close()
    return base64.b64encode(buf.getvalue()).decode()


def encode_data_url(image_path: str, side: int) -> str:
    """The image as a JPEG data URL with its long side at most `side`, made exactly as the
    caption-agreement measurement made it (`backend/scripts/caption_agreement.py::_data_url`:
    `open_rgb`, `thumbnail`, quality 90), so the caption check sends the image the
    recommended configuration was measured on. Synchronous: the caller runs it in the
    default executor (CPU work). `_encode_image` stays as it is for captioning."""
    from backend.ml.image_utils import open_rgb

    img = open_rgb(image_path)
    try:
        img.thumbnail((side, side))
        buf = __import__("io").BytesIO()
        img.save(buf, format="JPEG", quality=90)
    finally:
        img.close()
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def make_client(base_url: str, api_key: str, timeout_s: float):
    """One `AsyncOpenAI` client for a whole caption job (M10 T2), or None when the
    `openai` package is missing (it is not in the CI requirements).

    max_retries=0: the SDK defaults to 2 and retries timeouts, so the configured
    timeout would silently be a 3x ceiling. One attempt is what the UI promises.
    The cost is losing automatic 429/5xx backoff for cloud providers — acceptable,
    since a failed image is recoverable by re-running with the Uncaptioned-only
    scope, and a 429 gets its own headline telling the user to lower Max concurrent
    requests (PM-023).

    The caller owns the client and closes it (`async with` or `await client.close()`)
    after every request it sent has settled. Tests replace this function: the SDK
    is built on `httpx2`, so an `httpx` transport cannot stand in for it.
    """
    try:
        from openai import AsyncOpenAI
    except ImportError:
        logger.error("openai package not installed; run: pip install openai>=1.0")
        return None
    return AsyncOpenAI(base_url=base_url, api_key=api_key or "no-key", timeout=timeout_s, max_retries=0)


@dataclass(frozen=True)
class CaptionResult:
    """Structured output from an OpenAI-compatible caption call (PM-005 safe)."""

    text: str
    truncated: bool = False


def _caption_text(resp, model_name: str) -> CaptionResult:
    """The caption text out of a chat completion, with truncation metadata and
    the two diagnoses a bare string cannot carry logged on the way."""
    if not resp.choices:
        logger.warning("Provider returned no choices (choices=%r); returning empty caption", resp.choices)
        return CaptionResult("")
    choice = resp.choices[0]
    text = (choice.message.content or "").strip()
    finish_reason = getattr(choice, "finish_reason", None)
    truncated = finish_reason == "length"
    if not text:
        # The router counts this as a failure; what it cannot see from a bare ""
        # is *why*. A reasoning model that spends its whole budget thinking comes
        # back finish_reason="length" with the text in `reasoning_content` — a
        # provider extension the SDK carries as an extra field, hence getattr.
        has_reasoning = bool(getattr(choice.message, "reasoning_content", None))
        logger.warning(
            "Model '%s' returned an empty caption (finish_reason=%r, reasoning_content=%s). "
            "If this is a reasoning model it may have spent its whole budget thinking — "
            "raise Max tokens in Settings → LLM Providers.",
            model_name, finish_reason, "present" if has_reasoning else "absent",
        )
    elif truncated:
        logger.warning(
            "Model '%s' hit its token limit mid-caption (finish_reason='length'); the caption "
            "is truncated. Raise Max tokens in Settings → LLM Providers.",
            model_name,
        )
    return CaptionResult(text=text, truncated=truncated)


async def caption_image(
    image_path: str,
    base_url: str,
    api_key: str,
    model_name: str,
    style: str = "detailed",
    custom_prompt: str = "",
    max_px: int = 1024,
    max_tokens: int = 2048,
    target_w: int | None = None,
    target_h: int | None = None,
    timeout_s: float = 300.0,
    client=None,
) -> CaptionResult:
    """Caption one image. `client` is the job's shared client from `make_client`;
    without one, a client is built for this call and closed after it.

    The request is async, so a job's hard cancel aborts it rather than leaving a
    thread waiting on the socket. The encode is CPU work and stays on the default
    pool, here in `caption_image` where the GPU thread guard expects it.
    """
    prompt = custom_prompt or STYLE_PROMPTS.get(style, STYLE_PROMPTS["detailed"])
    own_client = client is None
    if own_client:
        client = make_client(base_url, api_key, timeout_s)
        if client is None:
            return CaptionResult("")
    try:
        b64 = await asyncio.get_running_loop().run_in_executor(
            None, _encode_image, image_path, max_px, target_w, target_h
        )
        resp = await client.chat.completions.create(
            model=model_name,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                        {"type": "text", "text": prompt},
                    ],
                }
            ],
            max_tokens=max_tokens,
        )
    finally:
        if own_client:
            await client.close()
    return _caption_text(resp, model_name)
