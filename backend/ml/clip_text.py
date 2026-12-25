"""A text query as a CLIP vector, comparable to the stored `Image.clip_embedding` (M12 batch
G): the look-for run orders its images by it, and never cuts any (ruling 12).

The model is the `aesthetic` registry entry's CLIP ViT-L/14, the one that wrote the stored
vectors (`aesthetic_scorer.build_clip_vit_l14`, QuickGELU), so the two sides share a space.
The tokenizer and `encode_text` follow the watermark prompts' template
(`aesthetic_scorer._precompute_watermark_text_features`). The phrase goes in bare: G1 found
"a photo of …" no better (docs/dev/analyst/look-for-measurement.md).

The encode runs on the GPU thread under a lease by default, like every other CUDA call
(PM-035). When `on_cpu=True` (`ThresholdSettings.clip_text_on_cpu`, Decision 24), it builds
QuickGELU CLIP ViT-L/14 explicitly on CPU on the default CPU executor (zero VRAM, never
touching CUDA or `model_manager`) and frees it once overlapping encodes finish.
"""
from __future__ import annotations

import asyncio
from collections import OrderedDict
import functools
import gc
import threading

import numpy as np

from backend.ml import device as _device


_BATCH_SIZE = 128

# Bounded in-memory LRU cache of encoded CLIP text phrases, keyed by `(device_key, phrase)`
# so GPU and CPU vectors (`clip_text_on_cpu`) stay separate and reruns that change only
# strictness, example images, or enabled groups skip loading CLIP altogether.
# 2,048 * 768 * 4 bytes ~= 6 MB peak RAM.
PHRASE_CACHE_MAX = 2048
_phrase_cache: OrderedDict[tuple[str, str], np.ndarray] = OrderedDict()
_cache_lock = threading.Lock()


def clear_phrase_cache() -> None:
    """Drop all cached CLIP phrase vectors (used by tests and benchmarks)."""
    with _cache_lock:
        _phrase_cache.clear()


async def _cache_device_key(on_cpu: bool) -> str:
    """Namespace cached vectors by execution device without touching CUDA when `on_cpu=True`."""
    if on_cpu:
        return "cpu"
    try:
        return await _device.get_device_off_loop()
    except ImportError:
        # Torch-free CI tests mock `run_on_gpu` without installing torch.
        return "default"


def _freeze_vec(vec: np.ndarray) -> np.ndarray:
    arr = np.array(vec, dtype=np.float32, copy=True)
    arr.flags.writeable = False
    return arr


def _cache_get(device_key: str, phrase: str) -> np.ndarray | None:
    key = (device_key, phrase)
    with _cache_lock:
        vec = _phrase_cache.get(key)
        if vec is not None:
            _phrase_cache.move_to_end(key)
        return vec


def _cache_put_many(device_key: str, items: list[tuple[str, np.ndarray]]) -> None:
    with _cache_lock:
        for phrase, vec in items:
            key = (device_key, phrase)
            _phrase_cache[key] = _freeze_vec(vec)
            _phrase_cache.move_to_end(key)
        while len(_phrase_cache) > PHRASE_CACHE_MAX:
            _phrase_cache.popitem(last=False)


def _encode_batch_sync(
    phrases: list[str], model_entry: dict, *, device: str | None = None
) -> np.ndarray:
    import open_clip
    import torch

    tokenizer = open_clip.get_tokenizer("ViT-L-14")
    dev = device if device is not None else _device.get_device()
    chunks: list[np.ndarray] = []
    with torch.no_grad():
        for start in range(0, len(phrases), _BATCH_SIZE):
            tokens = tokenizer(phrases[start:start + _BATCH_SIZE]).to(dev)
            feats = model_entry["clip"].encode_text(tokens)
            norms = feats.norm(dim=-1, keepdim=True).clamp(min=1e-12)
            feats = feats / norms
            chunks.append(feats.float().cpu().numpy())
    return np.concatenate(chunks, axis=0)


def _encode_sync(
    phrase: str, model_entry: dict, *, device: str | None = None
) -> np.ndarray:
    return _encode_batch_sync([phrase], model_entry, device=device)[0]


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


# Parallel refcounted lifecycle for opt-in CPU text encoding (`on_cpu=True`): builds one
# fp32 QuickGELU ViT-L-14 on CPU, shares it across overlapping CPU encodes, and frees it
# with `gc.collect()` once the last overlapping encode finishes.
_cpu_in_flight = 0
_cpu_model: dict | None = None
_cpu_state_lock: asyncio.Lock | None = None
_cpu_state_lock_loop: asyncio.AbstractEventLoop | None = None


def _get_cpu_state_lock() -> asyncio.Lock:
    global _cpu_state_lock, _cpu_state_lock_loop
    loop = asyncio.get_running_loop()
    if _cpu_state_lock is None or _cpu_state_lock_loop is not loop:
        _cpu_state_lock = asyncio.Lock()
        _cpu_state_lock_loop = loop
    return _cpu_state_lock


def _load_clip_cpu_sync() -> dict:
    from backend.ml.aesthetic_scorer import build_clip_vit_l14

    model, _ = build_clip_vit_l14()
    return {"clip": model}


def _unload_clip_cpu_sync(model_entry: dict) -> None:
    # Do not mutate `model_entry`: a cancelled encode may still hold a local reference to
    # `model_entry["clip"]` on another worker thread until its current batch finishes.
    del model_entry
    gc.collect()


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


async def _run_with_clip_cpu(fn) -> np.ndarray:
    """Load QuickGELU CLIP ViT-L-14 on CPU on the default CPU executor, run
    `fn(model_dict, device='cpu')`, and free the CPU model once the last overlapping
    encode finishes. Never touches CUDA, `_device.get_device()`, or `model_manager`."""
    global _cpu_in_flight, _cpu_model
    loop = asyncio.get_running_loop()
    lock = _get_cpu_state_lock()
    async with lock:
        if _cpu_model is None:
            _cpu_model = await loop.run_in_executor(None, _load_clip_cpu_sync)
        model_entry = _cpu_model
        _cpu_in_flight += 1
    try:
        return await loop.run_in_executor(None, functools.partial(fn, model_entry, device="cpu"))
    finally:
        # Decrement and pop synchronously (no await) so a CancelledError cannot leak
        # `_cpu_in_flight` or pin `_cpu_model`, and run GC outside `lock`.
        _cpu_in_flight -= 1
        to_free: dict | None = None
        if _cpu_in_flight == 0 and _cpu_model is not None:
            to_free = _cpu_model
            _cpu_model = None
        if to_free is not None:
            await asyncio.shield(loop.run_in_executor(None, _unload_clip_cpu_sync, to_free))


async def encode_text(phrase: str, *, on_cpu: bool = False) -> np.ndarray:
    """The phrase's L2-normalised CLIP vector, float32, shape (768,). Raises whatever loading
    the model raises (torch or open_clip missing, weights unavailable); the caller decides
    what an unordered run means.

    **A model these calls loaded is unloaded again** once the last encode in flight ends,
    unless something else holds it by then: the run that follows sends its images to a
    vision model, often on the same GPU, and ruling 18 keeps CLIP out of its way. A model
    that was already resident stays, as its loader left it. When `on_cpu=True`, runs
    purely on CPU (zero VRAM). Results are cached in memory by `(device, phrase)` so
    repeated phrases skip loading CLIP."""
    dev_key = await _cache_device_key(on_cpu)
    cached = _cache_get(dev_key, phrase)
    if cached is not None:
        return cached.copy()
    runner = _run_with_clip_cpu if on_cpu else _run_with_clip
    vec = await runner(functools.partial(_encode_sync, phrase))
    _cache_put_many(dev_key, [(phrase, vec)])
    return np.array(vec, dtype=np.float32, copy=True)


async def encode_texts(phrases: list[str], *, on_cpu: bool = False) -> np.ndarray:
    """Batched L2-normalised CLIP text vectors, float32, shape (len(phrases), 768).

    Deduplicates repeated phrases and serves cached `(device, phrase)` hits without
    loading CLIP. Only uncached phrases run on the GPU thread (or CPU executor when
    `on_cpu=True`), and an empty list returns `(0, 768)` without loading any model."""
    if not phrases:
        return np.empty((0, 768), dtype=np.float32)
    dev_key = await _cache_device_key(on_cpu)
    unique = list(dict.fromkeys(phrases))
    hits: dict[str, np.ndarray] = {}
    missing: list[str] = []
    with _cache_lock:
        for p in unique:
            key = (dev_key, p)
            cached = _phrase_cache.get(key)
            if cached is not None:
                _phrase_cache.move_to_end(key)
                hits[p] = cached
            else:
                missing.append(p)
    if missing:
        runner = _run_with_clip_cpu if on_cpu else _run_with_clip
        encoded = await runner(functools.partial(_encode_batch_sync, missing))
        new_items = [(p, encoded[i]) for i, p in enumerate(missing)]
        _cache_put_many(dev_key, new_items)
        for p, v in new_items:
            hits[p] = v
    return np.stack([hits[p] for p in phrases]).astype(np.float32, copy=False)
