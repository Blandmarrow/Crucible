import logging

from backend.ml.image_utils import preprocess_for_caption
from backend.ml import device as _device
from backend.ml.openai_compat_captioner import CaptionResult, hit_token_limit

logger = logging.getLogger(__name__)

_MAX_NEW_TOKENS = 512

STYLE_PROMPTS = {
    "detailed": "<image>describe this image in detail",
    "short": "<image>briefly describe this image",
    "tags": "<image>list the key elements of this image as comma-separated tags",
    "booru": "<image>describe this image using booru-style tags, comma separated",
}


def infer_sync(
    image_path: str,
    model_entry,
    prompt: str,
    target_w: int | None = None,
    target_h: int | None = None,
) -> CaptionResult:
    import torch
    model = model_entry.model
    processor = model_entry.processor

    img = preprocess_for_caption(image_path, target_w, target_h)
    _pg_dtype = _device.safe_dtype_for_device(torch.bfloat16)
    inputs = processor(text=prompt, images=img, return_tensors="pt").to(_device.get_device(), _pg_dtype)
    img.close()

    try:
        with torch.no_grad():
            generated_ids = model.generate(
                **inputs,
                max_new_tokens=_MAX_NEW_TOKENS,
                do_sample=False,
            )
        # Decode only the new tokens (skip the input prompt tokens)
        input_len = inputs["input_ids"].shape[-1]
        new_tokens = generated_ids[:, input_len:]
        eos_id = getattr(getattr(processor, "tokenizer", None), "eos_token_id", None)
        if eos_id is None:
            eos_id = getattr(getattr(model, "config", None), "eos_token_id", None)
        truncated = hit_token_limit(new_tokens, _MAX_NEW_TOKENS, eos_id)
        if truncated:
            logger.warning(
                "PaliGemma-2 hit max_new_tokens=%d without EOS; caption may be truncated (%s).",
                _MAX_NEW_TOKENS, image_path,
            )
        result = processor.batch_decode(new_tokens, skip_special_tokens=True)[0]
        return CaptionResult(text=result.strip(), truncated=truncated)
    except (torch.cuda.OutOfMemoryError, RuntimeError) as _e:
        if not _device.is_oom_error(_e):
            raise
        _device.empty_cache()
        raise RuntimeError("GPU out of memory during PaliGemma-2 inference")


async def caption_image(
    image_path: str,
    model_entry,
    style: str = "detailed",
    target_w: int | None = None,
    target_h: int | None = None,
) -> CaptionResult:
    prompt = STYLE_PROMPTS.get(style, STYLE_PROMPTS["detailed"])
    return await _device.run_on_gpu(infer_sync, image_path, model_entry, prompt, target_w, target_h)


async def caption_batch(
    image_paths: list[str],
    model_entry,
    style: str = "detailed",
    job_id: str | None = None,
    target_w: int | None = None,
    target_h: int | None = None,
) -> list[str]:
    import time
    from backend.workers.progress import broadcaster

    results = []
    total = len(image_paths)
    start_time = time.monotonic()

    for i, path in enumerate(image_paths):
        try:
            res = await caption_image(path, model_entry, style, target_w, target_h)
            caption = res.text if isinstance(res, CaptionResult) else res
        except Exception as e:
            logger.error("PaliGemma-2 failed on %s: %s", path, e)
            caption = ""
        results.append(caption)

        if job_id:
            elapsed = time.monotonic() - start_time
            throughput = round((i + 1) / elapsed, 2) if elapsed > 0 else 0
            vram_mb = _device.memory_reserved_mb()
            await broadcaster.emit(job_id, {
                "type": "progress", "job_id": job_id, "job_type": "caption",
                "status": "running", "done": i + 1, "total": total,
                "percent": round((i + 1) / total * 100, 1),
                "current_item": path.split("/")[-1],
                "message": f"PaliGemma-2: {i + 1}/{total}",
                "throughput_ips": throughput,
                "vram_used_mb": vram_mb,
            })

    return results
