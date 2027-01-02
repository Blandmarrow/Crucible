"""Pure-NumPy, torch-free CLIP embedding decoding and checkpoint trajectory math.

Computes per-checkpoint CLIP memorization, style-centroid alignment, mode-collapse
(`clip_inter_prompt_sim`), step-to-step / step-0 drift, and optional LAION / V2.5
aesthetic summary trajectories without importing torch.
"""
from __future__ import annotations

import math
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from backend.services import content_grouping

_DECODE_SLICE = 4096
_TRAJ_DECIMALS = 4

__all__ = [
    "_DECODE_SLICE",
    "TrajectorySampleInput",
    "_decode_blobs_float32",
    "_is_valid_blob",
    "_normalize_rows",
    "compute_checkpoint_trajectories_sync",
    "filter_raced_trajectories",
]


@dataclass(frozen=True)
class TrajectorySampleInput:
    """Sample metadata aligned row-for-row with `sample_vectors`."""

    sample_id: str
    step: int
    prompt_index: int
    nn_cosine: float | None = None


def _is_valid_blob(blob: Any) -> bool:
    """True when `blob` is a 1536-byte finite float16 CLIP ViT-L/14 vector."""
    if not isinstance(blob, (bytes, bytearray, memoryview)):
        return False
    if len(blob) != content_grouping.VECTOR_BYTES:
        return False
    return bool(np.isfinite(np.frombuffer(blob, dtype=np.float16)).all())


def _decode_blobs_float32(blobs: Sequence[bytes]) -> np.ndarray:
    """Decode float16 CLIP blobs into an `(N, 768)` float32 matrix in slices."""
    n = len(blobs)
    dim = content_grouping.VECTOR_BYTES // 2
    if n == 0:
        return np.empty((0, dim), dtype=np.float32)
    out = np.empty((n, dim), dtype=np.float32)
    for start in range(0, n, _DECODE_SLICE):
        end = min(start + _DECODE_SLICE, n)
        raw = b"".join(blobs[start:end])
        out[start:end] = np.frombuffer(raw, dtype=np.float16).reshape(end - start, dim)
    return out


def _normalize_rows(mat: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Return `(unit_float32_matrix, valid_row_mask)` with safe unit normalization."""
    arr = np.asarray(mat, dtype=np.float32)
    if arr.ndim != 2:
        raise ValueError(f"Expected 2D embedding matrix, got shape {arr.shape}")
    if arr.shape[0] == 0:
        return arr.copy(), np.zeros(0, dtype=bool)
    norms = np.linalg.norm(arr, axis=1)
    valid = np.isfinite(norms) & (norms > 0.0) & np.isfinite(arr).all(axis=1)
    out = np.zeros_like(arr, dtype=np.float32)
    if valid.any():
        out[valid] = arr[valid] / norms[valid, None]
    return out, valid


def _resolve_score_map(
    scores: Mapping[str, float | None] | None,
) -> dict[str, float]:
    """Normalize optional per-sample aesthetic scores into `{sample_id: finite_float}`."""
    if scores is None:
        return {}
    out: dict[str, float] = {}
    for sid, val in scores.items():
        if val is not None:
            fval = float(val)
            if math.isfinite(fval):
                out[str(sid)] = fval
    return out


def _build_step_prompt_vectors(
    samples_by_step: Mapping[int, list[tuple[int, TrajectorySampleInput]]],
    s_mat: np.ndarray,
    s_valid: np.ndarray,
) -> dict[int, dict[int, np.ndarray]]:
    """Build unit vectors per `(step, prompt_index)` from valid sample embeddings."""
    step_prompt_vecs: dict[int, dict[int, np.ndarray]] = {}
    for step, items in samples_by_step.items():
        grouped: dict[int, list[np.ndarray]] = {}
        for row_idx, sample in items:
            if s_valid[row_idx]:
                grouped.setdefault(sample.prompt_index, []).append(s_mat[row_idx])
        prompt_vecs: dict[int, np.ndarray] = {}
        for prompt_idx, vecs in grouped.items():
            if len(vecs) == 1:
                prompt_vecs[prompt_idx] = vecs[0]
            else:
                avg = np.mean(np.stack(vecs, axis=0), axis=0, dtype=np.float64).astype(np.float32)
                norm = float(np.linalg.norm(avg))
                if math.isfinite(norm) and norm > 0.0:
                    prompt_vecs[prompt_idx] = avg / norm
        step_prompt_vecs[step] = prompt_vecs
    return step_prompt_vecs


def _mean_prompt_delta(
    cur_vecs: Mapping[int, np.ndarray],
    ref_vecs: Mapping[int, np.ndarray],
) -> float | None:
    """Mean `1.0 - clip(dot, -1, 1)` over shared `prompt_index` unit vectors."""
    shared = sorted(set(cur_vecs) & set(ref_vecs))
    if not shared:
        return None
    deltas = [
        1.0 - float(np.clip(float(np.dot(cur_vecs[p], ref_vecs[p])), -1.0, 1.0))
        for p in shared
    ]
    return round(float(np.mean(deltas)), _TRAJ_DECIMALS)


def _resolve_corpus_centroid(
    sample_dim: int,
    corpus_vectors: np.ndarray | None,
    corpus_centroid: np.ndarray | None,
) -> np.ndarray | None:
    """Resolve a unit-normalized `(sample_dim,)` float32 corpus centroid.

    When `corpus_centroid` is supplied directly, validates and unit-normalizes it
    without touching `corpus_vectors` (zero corpus matrix allocation). Otherwise
    accumulates the centroid from `corpus_vectors` in `_DECODE_SLICE` chunks.
    """
    if corpus_centroid is not None:
        c = np.asarray(corpus_centroid, dtype=np.float32)
        if c.ndim != 1:
            raise ValueError(f"Expected 1D corpus_centroid vector, got shape {c.shape}")
        if c.shape[0] != sample_dim:
            raise ValueError(
                f"Embedding dim mismatch: samples={sample_dim}, corpus_centroid={c.shape[0]}"
            )
        if not np.isfinite(c).all():
            return None
        c_norm = float(np.linalg.norm(c))
        if not math.isfinite(c_norm) or c_norm <= 0.0:
            return None
        return (c / c_norm).astype(np.float32, copy=False)

    if corpus_vectors is None:
        return None

    arr = np.asarray(corpus_vectors)
    if arr.ndim != 2:
        raise ValueError(f"Expected 2D embedding matrix, got shape {arr.shape}")
    if arr.shape[0] == 0:
        return None
    if arr.shape[1] != sample_dim:
        raise ValueError(f"Embedding dim mismatch: samples={sample_dim}, corpus={arr.shape[1]}")

    centroid_sum = np.zeros(sample_dim, dtype=np.float64)
    centroid_count = 0
    for start in range(0, arr.shape[0], _DECODE_SLICE):
        end = min(start + _DECODE_SLICE, arr.shape[0])
        chunk = np.array(arr[start:end], dtype=np.float32, copy=True)
        finite_mask = np.isfinite(chunk).all(axis=1)
        if not finite_mask.any():
            continue
        if not finite_mask.all():
            chunk = chunk[finite_mask]
        norms = np.linalg.norm(chunk, axis=1)
        valid = np.isfinite(norms) & (norms > 0.0)
        if not valid.any():
            continue
        if valid.all():
            chunk /= norms[:, None]
            valid_chunk = chunk
        else:
            valid_chunk = chunk[valid]
            valid_chunk /= norms[valid, None]
        centroid_sum += valid_chunk.sum(axis=0, dtype=np.float64)
        centroid_count += int(valid_chunk.shape[0])

    if centroid_count == 0:
        return None
    raw_centroid = (centroid_sum / float(centroid_count)).astype(np.float32)
    c_norm = float(np.linalg.norm(raw_centroid))
    if math.isfinite(c_norm) and c_norm > 0.0:
        return raw_centroid / c_norm
    return None


def compute_checkpoint_trajectories_sync(
    samples: Sequence[TrajectorySampleInput],
    sample_vectors: np.ndarray,
    corpus_vectors: np.ndarray | None = None,
    *,
    corpus_centroid: np.ndarray | None = None,
    laion_scores: Mapping[str, float | None] | None = None,
    v2_5_scores: Mapping[str, float | None] | None = None,
    sampled_steps: Sequence[int] | None = None,
) -> dict[int, dict[str, float]]:
    """Compute per-checkpoint CLIP and aesthetic trajectory metrics in pure NumPy.

    `clip_step_delta` compares each sampled step against the previous **sampled**
    step (`sampled_steps`, defaulting to the steps present in `samples`), skipping
    weights-only checkpoints that have no samples. Passing a precomputed
    `corpus_centroid` avoids holding or normalizing a full `corpus_vectors` matrix.
    """
    if not samples:
        return {}

    s_mat, s_valid = _normalize_rows(sample_vectors)
    if s_mat.shape[0] != len(samples):
        raise ValueError(f"samples ({len(samples)}) != sample_vectors rows ({s_mat.shape[0]})")

    resolved_centroid = _resolve_corpus_centroid(s_mat.shape[1], corpus_vectors, corpus_centroid)

    laion_map = _resolve_score_map(laion_scores)
    v2_5_map = _resolve_score_map(v2_5_scores)

    samples_by_step: dict[int, list[tuple[int, TrajectorySampleInput]]] = {}
    for row_idx, sample in enumerate(samples):
        samples_by_step.setdefault(int(sample.step), []).append((row_idx, sample))

    step_prompt_vecs = _build_step_prompt_vectors(samples_by_step, s_mat, s_valid)
    ordered_sampled_steps = (
        sorted({int(st) for st in sampled_steps} | set(samples_by_step))
        if sampled_steps is not None
        else sorted(samples_by_step)
    )
    step_pos = {st: idx for idx, st in enumerate(ordered_sampled_steps)}
    step0_vecs = step_prompt_vecs.get(0)

    out: dict[int, dict[str, float]] = {}
    for step in sorted(samples_by_step):
        items = samples_by_step[step]
        metrics: dict[str, float] = {}

        nn_vals = [
            float(s.nn_cosine)
            for _, s in items
            if s.nn_cosine is not None and math.isfinite(float(s.nn_cosine))
        ]
        if nn_vals:
            metrics["clip_nn_mean"] = round(float(np.mean(nn_vals)), _TRAJ_DECIMALS)
            metrics["clip_nn_max"] = round(float(np.max(nn_vals)), _TRAJ_DECIMALS)

        valid_rows = [row_idx for row_idx, _ in items if s_valid[row_idx]]
        if resolved_centroid is not None and valid_rows:
            dots = np.clip(s_mat[valid_rows] @ resolved_centroid, -1.0, 1.0)
            metrics["clip_style_mean"] = round(float(np.mean(dots, dtype=np.float64)), _TRAJ_DECIMALS)

        if "clip_nn_max" in metrics and "clip_style_mean" in metrics:
            metrics["clip_memorization_gap"] = round(
                metrics["clip_nn_max"] - metrics["clip_style_mean"], _TRAJ_DECIMALS
            )

        p_vecs = step_prompt_vecs[step]
        if len(p_vecs) >= 2:
            mat = np.stack([p_vecs[k] for k in sorted(p_vecs)], axis=0)
            gram = np.clip(mat @ mat.T, -1.0, 1.0)
            tri_i, tri_j = np.triu_indices(len(p_vecs), k=1)
            metrics["clip_inter_prompt_sim"] = round(
                float(np.mean(gram[tri_i, tri_j], dtype=np.float64)), _TRAJ_DECIMALS
            )

        if step == 0:
            if p_vecs:
                metrics["clip_step0_delta"] = 0.0
        elif step0_vecs and p_vecs:
            step0_delta = _mean_prompt_delta(p_vecs, step0_vecs)
            if step0_delta is not None:
                metrics["clip_step0_delta"] = step0_delta

        pos = step_pos[step]
        if pos > 0 and p_vecs:
            prev_vecs = step_prompt_vecs.get(ordered_sampled_steps[pos - 1])
            if prev_vecs:
                step_delta = _mean_prompt_delta(p_vecs, prev_vecs)
                if step_delta is not None:
                    metrics["clip_step_delta"] = step_delta

        laion_vals = [laion_map[s.sample_id] for _, s in items if s.sample_id in laion_map]
        if laion_vals:
            metrics["laion_aesthetic_mean"] = round(float(np.mean(laion_vals)), _TRAJ_DECIMALS)
            metrics["laion_aesthetic_min"] = round(float(np.min(laion_vals)), _TRAJ_DECIMALS)

        v2_5_vals = [v2_5_map[s.sample_id] for _, s in items if s.sample_id in v2_5_map]
        if v2_5_vals:
            metrics["v2_5_aesthetic_mean"] = round(float(np.mean(v2_5_vals)), _TRAJ_DECIMALS)
            metrics["v2_5_aesthetic_min"] = round(float(np.min(v2_5_vals)), _TRAJ_DECIMALS)

        if metrics:
            out[step] = metrics

    return out


def filter_raced_trajectories(
    trajectories: Mapping[int, Mapping[str, float]],
    sampled_steps: Sequence[int],
    raced_steps: Collection[int],
) -> dict[int, dict[str, float]]:
    """Return a copy of `trajectories` dropping raced steps and invalid downstream deltas."""
    raced = {int(s) for s in raced_steps}
    if not raced:
        return {int(st): dict(metrics) for st, metrics in trajectories.items()}

    ordered = sorted({int(s) for s in sampled_steps} | {int(s) for s in trajectories} | raced)
    prev_by_step = {ordered[i]: ordered[i - 1] for i in range(1, len(ordered))}
    step0_raced = 0 in raced

    filtered: dict[int, dict[str, float]] = {}
    for step, metrics in trajectories.items():
        st = int(step)
        if st in raced:
            continue
        cleaned = dict(metrics)
        if step0_raced:
            cleaned.pop("clip_step0_delta", None)
        if prev_by_step.get(st) in raced:
            cleaned.pop("clip_step_delta", None)
        if cleaned:
            filtered[st] = cleaned
    return filtered
