"""Pure-NumPy, torch-free CLIP embedding decoding and normalization helpers."""
from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import numpy as np

from backend.services import content_grouping

_DECODE_SLICE = 4096

__all__ = [
    "_DECODE_SLICE",
    "_decode_blobs_float32",
    "_is_valid_blob",
    "_normalize_rows",
]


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
