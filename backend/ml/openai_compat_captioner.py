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
            new_w = max(1, int(img.width * ratio))
            new_h = max(1, int(img.height * ratio))
            resized = img.resize((new_w, new_h), Image.Resampling.LANCZOS)
            img.close()
            img = resized
        buf = __import__("io").BytesIO()
        img.save(buf, format="JPEG", quality=90)
    finally:
        img.close()
    return base64.b64encode(buf.getvalue()).decode()


def encode_data_url(image_path: str, side: int) -> str:
    """The image as a JPEG data URL with its long side at most `side` (`open_rgb`,
    LANCZOS `thumbnail`, quality 90). Synchronous: the caller runs it in the default
    executor (CPU work). `_encode_image` stays as it is for captioning."""
    from backend.ml.image_utils import open_rgb

    img = open_rgb(image_path)
    try:
        img.thumbnail((side, side), Image.Resampling.LANCZOS)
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
    """Structured output from a caption call (PM-005 safe)."""

    text: str
    truncated: bool = False


def hit_token_limit(token_ids, max_new_tokens: int, eos_token_id=None) -> bool:
    """True when a local captioner's generated sequence reached `max_new_tokens`
    without ending on `eos_token_id` (when available). Works with torch tensors,
    numpy arrays, and plain Python sequences."""
    if hasattr(token_ids, "ndim"):
        seq = token_ids[0] if token_ids.ndim > 1 else token_ids
    elif isinstance(token_ids, (list, tuple)) and token_ids and isinstance(token_ids[0], (list, tuple)):
        seq = token_ids[0]
    else:
        seq = token_ids
    gen_len = int(seq.shape[-1]) if hasattr(seq, "shape") else len(seq)
    if gen_len < max_new_tokens:
        return False
    if eos_token_id is None or gen_len == 0:
        return True
    last = seq[-1]
    last_id = int(last.item()) if hasattr(last, "item") else int(last)
    if isinstance(eos_token_id, (list, tuple, set)):
        return last_id not in eos_token_id
    return last_id != int(eos_token_id)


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


def _http_status(exc: BaseException) -> int | None:
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return status
    resp = getattr(exc, "response", None)
    resp_status = getattr(resp, "status_code", None)
    return resp_status if isinstance(resp_status, int) else None


async def _record_caption_usage(
    *,
    provider_id: str | None,
    billed: bool,
    resp,
    prompt: str,
    source: str,
    job_id: str | None,
) -> None:
    from backend.ml.chat_stream import cached_tokens, usage_tokens
    from backend.services import analyst_images, chat_runner

    usage = getattr(resp, "usage", None) if resp is not None else None
    tokens_in, tokens_out = usage_tokens(usage)
    estimated = tokens_in is None or tokens_out is None
    estimate_in = analyst_images.IMAGE_TOKENS + chat_runner.estimate_tokens(len(prompt))
    if tokens_out is None:
        out_chars = 0
        if resp is not None and getattr(resp, "choices", None):
            msg = getattr(resp.choices[0], "message", None)
            out_chars = len(getattr(msg, "content", None) or "") + len(
                getattr(msg, "reasoning_content", None) or ""
            )
        estimate_out = max(1, chat_runner.estimate_tokens(out_chars)) if out_chars else 1
    else:
        estimate_out = tokens_out
    await chat_runner.record_llm_usage(
        provider_id=provider_id,
        tokens_in=tokens_in if tokens_in is not None else estimate_in,
        tokens_out=tokens_out if tokens_out is not None else estimate_out,
        tokens_cached=cached_tokens(usage),
        estimated=estimated,
        billed=billed,
        source=source,
        job_id=job_id,
    )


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
    provider_id: str | None = None,
    billed: bool = False,
    record_usage: bool = False,
    usage_source: str = "batch_job",
    job_id: str | None = None,
    temperature: float | None = None,
    disable_thinking: bool = False,
) -> CaptionResult:
    """Caption one image. `client` is the job's shared client from `make_client`;
    without one, a client is built for this call and closed after it.

    The request is async, so a job's hard cancel aborts it rather than leaving a
    thread waiting on the socket. The encode is CPU work and stays on the default
    pool, here in `caption_image` where the GPU thread guard expects it.

    With `record_usage=True`, writes an `LlmUsage` row in a `finally:` block via
    `asyncio.shield(chat_runner.record_llm_usage(...))` whenever a response was
    returned or a billed request was sent and not refused (4xx).
    """
    prompt = custom_prompt or STYLE_PROMPTS.get(style, STYLE_PROMPTS["detailed"])
    own_client = client is None
    if own_client:
        client = make_client(base_url, api_key, timeout_s)
        if client is None:
            return CaptionResult("")
    resp = None
    sent = False
    refused = False
    try:
        b64 = await asyncio.get_running_loop().run_in_executor(
            None, _encode_image, image_path, max_px, target_w, target_h
        )
        req_kwargs: dict = {
            "model": model_name,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                        {"type": "text", "text": prompt},
                    ],
                }
            ],
            "max_tokens": max_tokens,
        }
        if temperature is not None:
            req_kwargs["temperature"] = temperature
        extra_body = None
        if disable_thinking:
            from backend.ml import yes_no_logprobs

            extra_body = yes_no_logprobs.THINKING_OFF
        while True:
            call_kwargs = dict(req_kwargs)
            if extra_body is not None:
                call_kwargs["extra_body"] = extra_body
            try:
                sent = True
                resp = await client.chat.completions.create(**call_kwargs)
                break
            except Exception as exc:
                status = _http_status(exc)
                if extra_body is not None and status in (400, 422):
                    logger.info(
                        "Model '%s' rejected THINKING_OFF extra_body (HTTP %d); retrying without it",
                        model_name, status,
                    )
                    extra_body = None
                    continue
                refused = status is not None and 400 <= status < 500
                raise
    finally:
        try:
            if record_usage and (resp is not None or (billed and sent and not refused)):
                try:
                    await asyncio.shield(
                        _record_caption_usage(
                            provider_id=provider_id,
                            billed=billed,
                            resp=resp,
                            prompt=prompt,
                            source=usage_source,
                            job_id=job_id,
                        )
                    )
                except Exception:  # noqa: BLE001 — never mask the call's own outcome
                    logger.error(
                        "Caption call: could not record usage for provider %s",
                        provider_id,
                        exc_info=True,
                    )
        finally:
            if own_client:
                await client.close()
    return _caption_text(resp, model_name)
