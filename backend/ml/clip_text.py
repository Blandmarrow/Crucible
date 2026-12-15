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

import functools

import numpy as np

from backend.ml import device as _device


def _encode_sync(phrase: str, model_entry: dict) -> np.ndarray:
    import open_clip
    import torch

    tokens = open_clip.get_tokenizer("ViT-L-14")([phrase]).to(_device.get_device())
    with torch.no_grad():
        feats = model_entry["clip"].encode_text(tokens)
        feats = feats / feats.norm(dim=-1, keepdim=True)
    return feats[0].float().cpu().numpy()


async def encode_text(phrase: str) -> np.ndarray:
    """The phrase's L2-normalised CLIP vector, float32, shape (768,). Raises whatever loading
    the model raises (torch or open_clip missing, weights unavailable); the caller decides
    what an unordered run means.

    **A model this call loaded is unloaded again** once the phrase is encoded, unless
    something else holds it by then: the run that follows sends its images to a vision
    model, often on the same GPU, and ruling 18 keeps CLIP out of its way. A model that was
    already resident stays, as its loader left it."""
    from backend.ml.model_manager import ModelInUseError, model_manager

    was_loaded = model_manager.is_loaded("aesthetic")
    entry = await model_manager.load_aesthetic()
    try:
        with model_manager.lease(entry):
            return await _device.run_on_gpu(functools.partial(_encode_sync, phrase, entry.model))
    finally:
        if not was_loaded:
            try:
                await model_manager.unload("aesthetic")
            except ModelInUseError:
                pass  # a scoring job took it meanwhile: it is that job's to unload
