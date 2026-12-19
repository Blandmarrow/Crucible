"""A text query as a CLIP vector, comparable to the stored `Image.clip_embedding` (M12 batch
G): the look-for run orders its images by it, and never cuts any (ruling 12).

The model is the `aesthetic` registry entry's CLIP ViT-L/14, the one that wrote the stored
vectors (`aesthetic_scorer.build_clip_vit_l14`, QuickGELU), so the two sides share a space.
The tokenizer and `encode_text` follow the watermark prompts' template
(`aesthetic_scorer._precompute_watermark_text_features`). The phrase goes in bare: G1 found
"a photo of …" no better (docs/dev/analyst/look-for-measurement.md).

The encode runs on the GPU thread under a lease, like every other CUDA call (PM-035).
"""
from __future__ import annotations

import asyncio
import functools

import numpy as np

from backend.ml import device as _device


_BATCH_SIZE = 128


def _encode_batch_sync(phrases: list[str], model_entry: dict) -> np.ndarray:
    import open_clip
    import torch

    tokenizer = open_clip.get_tokenizer("ViT-L-14")
    dev = _device.get_device()
    chunks: list[np.ndarray] = []
    with torch.no_grad():
        for start in range(0, len(phrases), _BATCH_SIZE):
            tokens = tokenizer(phrases[start:start + _BATCH_SIZE]).to(dev)
            feats = model_entry["clip"].encode_text(tokens)
            norms = feats.norm(dim=-1, keepdim=True).clamp(min=1e-12)
            feats = feats / norms
            chunks.append(feats.float().cpu().numpy())
    return np.concatenate(chunks, axis=0)


def _encode_sync(phrase: str, model_entry: dict) -> np.ndarray:
    return _encode_batch_sync([phrase], model_entry)[0]


# Encodes in flight, and whether one of them loaded the model. Two starts at once share
# one load: the last one out unloads it, so neither leaves CLIP resident for the other
# (the G2a review). `_state_lock` serialises entry checks against an active unload so a
# new caller cannot observe `is_loaded == True` on a model that is mid-unload and then
# reload it without unloading it afterwards.
_in_flight = 0
_loaded_here = False
_state_lock: asyncio.Lock | None = None
_state_lock_loop: asyncio.AbstractEventLoop | None = None


def _get_state_lock() -> asyncio.Lock:
    global _state_lock, _state_lock_loop
    loop = asyncio.get_running_loop()
    if _state_lock is None or _state_lock_loop is not loop:
        _state_lock = asyncio.Lock()
        _state_lock_loop = loop
    return _state_lock


async def _run_with_clip(fn) -> np.ndarray:
    """Load aesthetic CLIP if needed, run `fn(model_dict)` on the GPU thread under a lease,
    and unload CLIP once the last overlapping encode finishes if this module loaded it."""
    global _in_flight, _loaded_here
    from backend.ml.model_manager import ModelInUseError, model_manager

    lock = _get_state_lock()
    async with lock:
        if not model_manager.is_loaded("aesthetic"):
            _loaded_here = True
        _in_flight += 1
    try:
        entry = await model_manager.load_aesthetic()
        with model_manager.lease(entry):
            return await _device.run_on_gpu(functools.partial(fn, entry.model))
    finally:
        async with lock:
            _in_flight -= 1
            if _in_flight == 0 and _loaded_here:
                _loaded_here = False
                try:
                    await model_manager.unload("aesthetic")
                except ModelInUseError:
                    pass  # a scoring job took it meanwhile: it is that job's to unload


async def encode_text(phrase: str) -> np.ndarray:
    """The phrase's L2-normalised CLIP vector, float32, shape (768,). Raises whatever loading
    the model raises (torch or open_clip missing, weights unavailable); the caller decides
    what an unordered run means.

    **A model these calls loaded is unloaded again** once the last encode in flight ends,
    unless something else holds it by then: the run that follows sends its images to a
    vision model, often on the same GPU, and ruling 18 keeps CLIP out of its way. A model
    that was already resident stays, as its loader left it."""
    return await _run_with_clip(functools.partial(_encode_sync, phrase))


async def encode_texts(phrases: list[str]) -> np.ndarray:
    """Batched L2-normalised CLIP text vectors, float32, shape (len(phrases), 768).

    Deduplicates repeated phrases before running on the GPU thread under one model lease,
    and returns an empty (0, 768) array without touching `model_manager` when `phrases` is
    empty (so example-only custom content groups need no GPU at all)."""
    if not phrases:
        return np.empty((0, 768), dtype=np.float32)
    unique = list(dict.fromkeys(phrases))
    vecs = await _run_with_clip(functools.partial(_encode_batch_sync, unique))
    if len(unique) == len(phrases):
        return vecs
    idx_map = {p: i for i, p in enumerate(unique)}
    return np.stack([vecs[idx_map[p]] for p in phrases])
