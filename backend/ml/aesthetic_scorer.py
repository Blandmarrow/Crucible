import functools
import inspect
import logging
import math
import threading
from collections.abc import Awaitable, Callable
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn

from backend.ml import device as _device

logger = logging.getLogger(__name__)


class AestheticMLP(nn.Module):
    def __init__(self, input_size: int) -> None:
        super().__init__()
        self.layers = nn.Sequential(
            nn.Linear(input_size, 1024),
            nn.Dropout(0.2),
            nn.Linear(1024, 128),
            nn.Dropout(0.2),
            nn.Linear(128, 64),
            nn.Dropout(0.1),
            nn.Linear(64, 16),
            nn.Linear(16, 1),
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.layers(x)


def download_weights(dest: Path) -> None:
    from huggingface_hub import hf_hub_download
    logger.info("Downloading aesthetic predictor weights...")
    dest.parent.mkdir(parents=True, exist_ok=True)
    path = hf_hub_download(
        repo_id="camenduru/improved-aesthetic-predictor",
        filename="sac+logos+ava1-l14-linearMSE.pth",
    )
    import shutil
    shutil.copy(path, dest)
    logger.info("Aesthetic predictor weights saved to %s", dest)


class _SuppressNoWeightsFilter(logging.Filter):
    """Suppress open_clip's expected uninitialized-weights warning only on this
    thread while instantiating the meta skeleton right before loading the real checkpoint."""

    def __init__(self, thread_id: int) -> None:
        super().__init__()
        self._tid = thread_id

    def filter(self, record: logging.LogRecord) -> bool:
        return not (
            record.thread == self._tid
            and any(
                m in record.getMessage()
                for m in ("No pretrained weights loaded", "initialized partially")
            )
        )


def _assert_no_meta_tensors(model) -> None:
    """Fail loudly if any parameter or buffer was left on the `meta` device after loading."""
    unloaded = [
        name
        for name, tensor in (*model.named_parameters(), *model.named_buffers())
        if getattr(getattr(tensor, "device", None), "type", None) == "meta"
    ]
    if unloaded:
        raise RuntimeError(
            "CLIP ViT-L/14 build left unloaded meta tensors "
            f"({len(unloaded)}, e.g. {unloaded[:5]})"
        )


_CLIP_VIT_L14_CKPT: str | None = None


def _resolve_clip_vit_l14_checkpoint(open_clip, pretrained_cfg: dict) -> str:
    """Resolve and verify the immutable OpenAI ViT-L/14 checkpoint path once per process
    so repeated CLIP loads avoid redundant Hugging Face Hub HTTP checks."""
    global _CLIP_VIT_L14_CKPT
    cached = _CLIP_VIT_L14_CKPT
    if cached and Path(cached).is_file():
        return cached
    path = open_clip.download_pretrained(pretrained_cfg)
    if path and Path(path).is_file():
        _CLIP_VIT_L14_CKPT = path
    return path


def build_clip_vit_l14(*, quick_gelu: bool = True):
    """Build OpenAI's CLIP ViT-L/14 the way its weights were trained: the one place
    the app (and every script that must match its stored vectors) builds it.

    OpenAI trained these weights with QuickGELU. open_clip's plain `"ViT-L-14"`
    config uses `nn.GELU`, so `create_model_and_transforms("ViT-L-14",
    pretrained="openai")` silently runs the wrong activation in every layer of
    both towers. `force_quick_gelu=True` fixes that on every open_clip version
    `requirements.txt` allows, and loads the same checkpoint file.

    To avoid spending ~1.2 s filling 446 weight tensors with throwaway random numbers
    (and allocating a duplicate ~1.7 GB CPU copy) only to overwrite every tensor from
    the checkpoint, the skeleton is built on PyTorch's thread-local `meta` device and
    populated via `load_state_dict(..., strict=True, assign=True)`. Every parameter and
    buffer is then checked to ensure nothing remained on `meta`.

    The build is then checked, not trusted: a future open_clip that ignored the
    flag would otherwise reintroduce the mismatch with nothing to show for it.

    `quick_gelu=False` rebuilds the old, wrong model. It exists only for
    `scripts/clip_build_delta.py`, which measures what the fix changed; nothing
    in the app may pass it.

    Returns `(model, preprocess)` on the CPU in eval mode; the caller moves it.
    """
    import open_clip

    params = inspect.signature(open_clip.create_model_and_transforms).parameters
    if "load_weights" in params and "device" in params:
        pretrained_cfg = open_clip.get_pretrained_cfg("ViT-L-14", "openai")
        if pretrained_cfg is None:
            raise RuntimeError("open_clip has no pretrained config for ViT-L-14/openai")
        checkpoint_path = _resolve_clip_vit_l14_checkpoint(open_clip, pretrained_cfg)
        # open_clip 3.x logs through the root logger, 4.x through its own.
        loggers = (logging.getLogger(), logging.getLogger("open_clip.factory"))
        warn_filter = _SuppressNoWeightsFilter(threading.get_ident())
        for lg in loggers:
            lg.addFilter(warn_filter)
        try:
            with torch.device("meta"):
                model, _, preprocess = open_clip.create_model_and_transforms(
                    "ViT-L-14",
                    pretrained=checkpoint_path,
                    load_weights=False,
                    device="meta",
                    force_quick_gelu=quick_gelu,
                    image_mean=pretrained_cfg.get("mean"),
                    image_std=pretrained_cfg.get("std"),
                    image_interpolation=pretrained_cfg.get("interpolation"),
                    image_resize_mode=pretrained_cfg.get("resize_mode"),
                )
        finally:
            for lg in loggers:
                lg.removeFilter(warn_filter)

        state_dict = open_clip.factory.load_state_dict(
            checkpoint_path, device="cpu", weights_only=True,
        )
        state_dict = open_clip.factory.convert_state_dict(model, state_dict)
        if "logit_scale" in state_dict and model.logit_scale.ndim != state_dict["logit_scale"].ndim:
            state_dict["logit_scale"] = state_dict["logit_scale"].reshape(model.logit_scale.shape)
        # Safeguard: all 446 tensors in the loaded ViT-L-14/openai checkpoint are already
        # fp32, but cast any non-fp32 floating tensor so another checkpoint or version still
        # matches open_clip's default precision='fp32' build bit-for-bit.
        state_dict = {
            k: (v.float() if v.is_floating_point() and v.dtype != torch.float32 else v)
            for k, v in state_dict.items()
        }
        model.load_state_dict(state_dict, strict=True, assign=True)
        # Materialize the one non-persistent buffer (`attn_mask`, causal upper-triangular
        # -inf mask) that is not stored in the checkpoint.
        if (
            "attn_mask" in model._buffers
            and model._buffers["attn_mask"] is not None
            and model._buffers["attn_mask"].device.type == "meta"
        ):
            ctx = model.context_length
            mask = torch.empty(ctx, ctx, dtype=torch.float32, device="cpu")
            mask.fill_(float("-inf"))
            mask.triu_(1)
            model.register_buffer("attn_mask", mask, persistent=False)
        _assert_no_meta_tensors(model)
    else:
        model, _, preprocess = open_clip.create_model_and_transforms(
            "ViT-L-14", pretrained="openai", force_quick_gelu=quick_gelu,
        )

    kinds = {type(m).__name__ for m in model.modules()}
    if quick_gelu and ("QuickGELU" not in kinds or "GELU" in kinds):
        raise RuntimeError(
            "open_clip built CLIP ViT-L/14 without QuickGELU despite force_quick_gelu=True; "
            "its weights expect QuickGELU, so every CLIP embedding, LAION score and "
            "watermark score would be wrong. Check the installed open_clip_torch version."
        )
    if not quick_gelu and "QuickGELU" in kinds:
        raise RuntimeError("expected the plain-GELU CLIP build, but open_clip used QuickGELU")
    return model.eval(), preprocess


# ── Each check in two halves (M10 T5) ───────────────────────────────────────────
#
# `prepare_*` is the CPU half and runs on the default pool, a few images ahead
# (`backend/ml/prefetch.py`). It takes only the transform, never the model entry,
# and returns a CPU tensor: no `.to(device)` and no model, which
# `backend/tests/test_prefetch_halves.py` holds. `infer_*` is the GPU half and runs
# on the GPU thread. The `*_sync` functions compose the two for the callers that
# score one image at a time.


def prepare_clip(image_path: str, preprocess) -> torch.Tensor:
    """CPU half shared by the aesthetic, watermark and CLIP embedding checks:
    the open_clip `preprocess` of the image, batched to (1, 3, 224, 224)."""
    from backend.ml.image_utils import open_rgb
    img = open_rgb(image_path)
    try:
        return preprocess(img).unsqueeze(0)
    finally:
        img.close()


def prepare_clip_bytes(image_bytes: bytes, preprocess) -> torch.Tensor:
    """`prepare_clip` from raw bytes (`POST /quality/embed-references`)."""
    from backend.ml.image_utils import open_rgb_bytes
    img = open_rgb_bytes(image_bytes)
    try:
        return preprocess(img).unsqueeze(0)
    finally:
        img.close()


def infer_aesthetic(tensor: torch.Tensor, model_entry: dict) -> float:
    clip_model = model_entry["clip"]
    mlp = model_entry["mlp"]
    tensor = tensor.to(_device.get_device())

    with torch.no_grad(), _device.autocast_ctx():
        features = clip_model.encode_image(tensor)
        features = features / features.norm(dim=-1, keepdim=True)
        score = mlp(features.float()).item()

    return round(max(1.0, min(10.0, score)), 3)


def score_image_sync(image_path: str, model_entry: dict) -> float:
    return infer_aesthetic(prepare_clip(image_path, model_entry["preprocess"]), model_entry)


WATERMARK_PROMPTS = [
    "an image with text overlay, watermark, or logo",
    "a clean image without any text or watermark",
]


def _precompute_watermark_text_features(model_entry: dict) -> torch.Tensor:
    import open_clip
    tokenizer = open_clip.get_tokenizer("ViT-L-14")
    tokens = tokenizer(WATERMARK_PROMPTS).to(_device.get_device())
    with torch.no_grad():
        text_feats = model_entry["clip"].encode_text(tokens)
        text_feats = text_feats / text_feats.norm(dim=-1, keepdim=True)
    return text_feats


def infer_watermark(tensor: torch.Tensor, model_entry: dict,
                    text_features: torch.Tensor,
                    watermark_threshold: float = 0.6) -> dict:
    tensor = tensor.to(_device.get_device())
    with torch.no_grad(), _device.autocast_ctx():
        img_feats = model_entry["clip"].encode_image(tensor)
        img_feats = img_feats / img_feats.norm(dim=-1, keepdim=True)
        logits = (img_feats @ text_features.T) * 100.0
        probs = logits.softmax(dim=-1)[0]
    score = round(float(probs[0].item()), 4)
    from backend.services.reflag_service import RULE_BY_CHECK, evaluate_flag
    return {
        "watermark_score": score,
        "has_watermark": evaluate_flag(RULE_BY_CHECK["watermark"], score, watermark_threshold),
    }


def score_watermark_sync(image_path: str, model_entry: dict,
                          text_features: torch.Tensor,
                          watermark_threshold: float = 0.6) -> dict:
    return infer_watermark(
        prepare_clip(image_path, model_entry["preprocess"]), model_entry,
        text_features, watermark_threshold,
    )


async def score_images_watermark(
    image_paths: list[str],
    model_entry_dict: dict,
    job_id: str | None = None,
    watermark_threshold: float = 0.6,
    progress: Callable[[int], Awaitable[None]] | None = None,
) -> list[dict]:
    from backend.ml.prefetch import run_prefetched

    # A CUDA `encode_text`, so it goes to the GPU thread like every other GPU call
    # (PM-035). It used to run here on the event loop's thread, which built a
    # second set of CUDA handles and blocked the loop while it ran.
    text_feats = await _device.run_on_gpu(_precompute_watermark_text_features, model_entry_dict)
    results = await run_prefetched(
        image_paths,
        functools.partial(prepare_clip, preprocess=model_entry_dict["preprocess"]),
        functools.partial(
            infer_watermark, model_entry=model_entry_dict,
            text_features=text_feats, watermark_threshold=watermark_threshold,
        ),
        job_id=job_id, progress=progress,
        message="Watermark check", failure="Watermark scoring", log=logger,
    )
    # "Nothing measured", not a zero — the technical scorer's contract
    # (docs/dev/quality/scoring.md § The failure contract). A 0.0 here claimed the
    # image was confidently watermark-free about a file no decoder read, and it
    # inflated `score_coverage`. The flag stays False rather than None because
    # routers/quality.py folds it into a JSON flags dict where None is not
    # expressible.
    return [
        r if r is not None else {"watermark_score": None, "has_watermark": False}
        for r in results
    ]


def infer_clip_embedding(tensor: torch.Tensor, model_entry: dict) -> bytes:
    """Returns L2-normalized float16 numpy bytes, shape (768,) for ViT-L-14."""
    tensor = tensor.to(_device.get_device())
    with torch.no_grad():
        feats = model_entry["clip"].encode_image(tensor)
        feats = feats / feats.norm(dim=-1, keepdim=True)
    return feats[0].cpu().numpy().astype(np.float16).tobytes()


def extract_clip_embedding_sync(image_path: str, model_entry: dict) -> bytes:
    """Returns L2-normalized float16 numpy bytes, shape (768,) for ViT-L-14."""
    return infer_clip_embedding(prepare_clip(image_path, model_entry["preprocess"]), model_entry)


def extract_clip_embedding_from_bytes_sync(image_bytes: bytes, model_entry: dict) -> bytes:
    """Returns L2-normalized float16 numpy bytes from raw image bytes."""
    return infer_clip_embedding(
        prepare_clip_bytes(image_bytes, model_entry["preprocess"]), model_entry,
    )


async def extract_clip_embeddings_batch(
    image_paths: list[str],
    model_entry_dict: dict,
    job_id: str | None = None,
    progress: Callable[[int], Awaitable[None]] | None = None,
) -> list[bytes | None]:
    from backend.ml.prefetch import run_prefetched

    return await run_prefetched(
        image_paths,
        functools.partial(prepare_clip, preprocess=model_entry_dict["preprocess"]),
        functools.partial(infer_clip_embedding, model_entry=model_entry_dict),
        job_id=job_id, progress=progress,
        message="CLIP embeddings", failure="CLIP embedding", log=logger,
    )


async def score_images_batch(
    image_paths: list[str],
    model_handle,
    job_id: str | None = None,
    model: str = "laion",
    progress: Callable[[int], Awaitable[None]] | None = None,
) -> list[float | None]:
    """Score a batch with either aesthetic producer.

    One loop for both, chosen above it rather than duplicated: the SSE cadence,
    the `cancel_requested` check and the None-on-failure contract have each had
    to be fixed once already, and a second copy would be a second place to fix
    them. `model` is the marker that will be stored on every row this batch
    scores, so the value written and the code path run are one decision.

    `model_handle` is per-model, because the two loaders return different entry
    shapes on purpose: for "laion" it is `aesthetic`'s three-tenant
    `{"clip", "mlp", "preprocess"}` dict, for "v2_5" the plain `ModelEntry`
    itself (`.model` + `.processor`). The default keeps every existing caller
    unchanged.
    """
    from backend.ml.prefetch import run_prefetched

    if model == "v2_5":
        # Imported inside the branch so a LAION run never imports the package.
        from backend.ml.aesthetic_v2_5_scorer import infer_v2_5, prepare_v2_5
        prepare = functools.partial(prepare_v2_5, processor=model_handle.processor)
        infer = functools.partial(infer_v2_5, model_entry=model_handle)
    else:
        prepare = functools.partial(prepare_clip, preprocess=model_handle["preprocess"])
        infer = functools.partial(infer_aesthetic, model_entry=model_handle)

    # A failure is NULL, not 0.0 — the technical scorer's failure contract
    # (docs/dev/quality/scoring.md § The failure contract). `aesthetic_score` is a
    # 1–10 column, so 0.0 was not merely a wrong measurement but an out-of-range
    # one, and it sorted the failure to the bottom of every "worst first" view as
    # though it had been judged.
    return await run_prefetched(
        image_paths, prepare, infer,
        job_id=job_id, progress=progress,
        message="Scoring image", failure="Aesthetic scoring", log=logger,
    )


_LAION_WEIGHTS_FILENAME = "laion_aesthetic_sac_logos_ava1_l14.pth"
_CPU_LAION_MLP_LOCK = threading.Lock()
_CPU_LAION_MLP_CACHE: tuple[Path, int, AestheticMLP] | None = None


def _get_cpu_laion_mlp(weights_path: Path, *, download_if_missing: bool) -> AestheticMLP | None:
    """Load and cache CPU-only `AestheticMLP(768)` keyed by `(path, mtime_ns)`."""
    global _CPU_LAION_MLP_CACHE
    if not weights_path.is_file():
        if not download_if_missing:
            return None
        download_weights(weights_path)
        if not weights_path.is_file():
            return None

    mtime_ns = weights_path.stat().st_mtime_ns
    with _CPU_LAION_MLP_LOCK:
        cached = _CPU_LAION_MLP_CACHE
        if cached is not None and cached[0] == weights_path and cached[1] == mtime_ns:
            return cached[2]
        mlp = AestheticMLP(768)
        state = torch.load(weights_path, map_location="cpu", weights_only=True)
        mlp.load_state_dict(state)
        mlp.eval()
        _CPU_LAION_MLP_CACHE = (weights_path, mtime_ns, mlp)
        return mlp


def score_clip_embeddings_laion_cpu(
    embeddings: np.ndarray,
    *,
    download_if_missing: bool = False,
) -> list[float | None] | None:
    """Score cached 768-d CLIP ViT-L/14 embeddings with the LAION MLP strictly on CPU.

    Allocates 0 MB VRAM and never touches CUDA. Returns `None` when weights are not
    cached locally and `download_if_missing=False`. Clamps finite outputs to
    `[1.0, 10.0]` rounded to 3 decimals, and returns `None` per invalid/zero row.
    """
    from backend.config import settings

    arr = np.asarray(embeddings, dtype=np.float32)
    if arr.ndim != 2 or arr.shape[1] != 768:
        raise ValueError(f"Expected (N, 768) CLIP embeddings, got shape {arr.shape}")

    weights_path = settings.models_cache_dir / _LAION_WEIGHTS_FILENAME
    mlp = _get_cpu_laion_mlp(weights_path, download_if_missing=download_if_missing)
    if mlp is None:
        return None
    if arr.shape[0] == 0:
        return []

    norms = np.linalg.norm(arr, axis=1)
    valid = np.isfinite(norms) & (norms > 0.0) & np.isfinite(arr).all(axis=1)
    out: list[float | None] = [None] * arr.shape[0]
    if not valid.any():
        return out

    unit = np.ascontiguousarray(arr[valid] / norms[valid, None], dtype=np.float32)
    tensor = torch.from_numpy(unit)
    with torch.no_grad():
        preds = mlp(tensor).reshape(-1).tolist()

    for idx, raw in zip(np.flatnonzero(valid).tolist(), preds):
        fval = float(raw)
        if math.isfinite(fval):
            out[idx] = round(max(1.0, min(10.0, fval)), 3)
    return out
