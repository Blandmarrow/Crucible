"""Pure-NumPy CLIP cosine nearest-neighbor matching and corpus resolution (M14-02).

Torch-free leaf collaborator for `backend/services/training/memorization.py`:
resolves linked training-corpus embeddings (`export -> version -> live`) and
runs chunked float32 cosine nearest-neighbor matching over L2-normalized CLIP
ViT-L/14 vectors.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import (
    DatasetExport,
    DatasetVersion,
    Image,
    TrainingRun,
    VersionImageState,
)
from backend.services.training.trajectories import (
    _is_valid_blob,
    _normalize_rows,
)
from backend.services.training.types import DEFAULT_MEMORIZATION_THRESHOLD
from backend.utils import chunked

BLOCK_SIZE = 1024
# 6 decimal places exceeds float16 CLIP precision (~1e-3) while eliminating float32
# binary rounding noise at decimal boundaries like 0.92 (float32(0.92) > 0.92).
_COSINE_DECIMALS = 6

__all__ = [
    "BLOCK_SIZE",
    "_COSINE_DECIMALS",
    "MemorizationMatch",
    "_fetch_embeddings_by_ids",
    "compute_memorization_sync",
    "resolve_memorization_corpus",
]


@dataclass(frozen=True)
class MemorizationMatch:
    """Nearest training-corpus neighbor for one `TrainingSample`."""

    sample_id: str
    nn_image_id: str | None
    nn_cosine: float | None
    nn_flagged: bool


def _unmatched(sample_ids: Sequence[str]) -> list[MemorizationMatch]:
    return [MemorizationMatch(str(sid), None, None, False) for sid in sample_ids]


def compute_memorization_sync(
    sample_ids: Sequence[str],
    sample_vectors: np.ndarray,
    corpus_ids: Sequence[str],
    corpus_vectors: np.ndarray,
    *,
    threshold: float = DEFAULT_MEMORIZATION_THRESHOLD,
    block_size: int = BLOCK_SIZE,
) -> list[MemorizationMatch]:
    """Pure-NumPy chunked float32 cosine nearest-neighbor search over CLIP vectors.

    Safely L2-normalizes both matrices, tiles matmul in `block_size` blocks, clamps
    dot products to `[-1.0, 1.0]`, rounds to 6 decimals so float32 noise never breaks
    exact threshold ties, and flags strict `cos > threshold` (M14-02).
    """
    if block_size < 1:
        raise ValueError(f"block_size must be >= 1, got {block_size}")

    s_ids = [str(sid) for sid in sample_ids]
    c_ids = [str(cid) for cid in corpus_ids]
    if not s_ids:
        return []

    s_mat, s_valid = _normalize_rows(sample_vectors)
    if s_mat.shape[0] != len(s_ids):
        raise ValueError(f"sample_ids ({len(s_ids)}) != sample_vectors rows ({s_mat.shape[0]})")
    if not c_ids:
        return _unmatched(s_ids)

    c_mat, c_valid = _normalize_rows(corpus_vectors)
    if c_mat.shape[0] != len(c_ids):
        raise ValueError(f"corpus_ids ({len(c_ids)}) != corpus_vectors rows ({c_mat.shape[0]})")
    if s_mat.shape[1] != c_mat.shape[1]:
        raise ValueError(f"Embedding dim mismatch: samples={s_mat.shape[1]}, corpus={c_mat.shape[1]}")

    if not c_valid.all():
        valid_pos = np.flatnonzero(c_valid).tolist()
        if not valid_pos:
            return _unmatched(s_ids)
        c_ids = [c_ids[idx] for idx in valid_pos]
        c_mat = c_mat[c_valid]

    matches: list[MemorizationMatch] = []
    num_samples, num_corpus = len(s_ids), len(c_ids)

    for i0 in range(0, num_samples, block_size):
        i1 = min(i0 + block_size, num_samples)
        b = i1 - i0
        s_block = s_mat[i0:i1]
        best_scores = np.full(b, -np.inf, dtype=np.float32)
        best_indices = np.full(b, -1, dtype=np.int64)
        row_idx = np.arange(b)

        for j0 in range(0, num_corpus, block_size):
            j1 = min(j0 + block_size, num_corpus)
            sims = s_block @ c_mat[j0:j1].T
            local_arg = np.argmax(sims, axis=1)
            local_max = sims[row_idx, local_arg]
            better = local_max > best_scores
            if better.any():
                best_scores[better] = local_max[better]
                best_indices[better] = j0 + local_arg[better]

        for offset in range(b):
            g_idx = i0 + offset
            best_pos = int(best_indices[offset])
            if not s_valid[g_idx] or best_pos < 0:
                matches.append(MemorizationMatch(s_ids[g_idx], None, None, False))
            else:
                cos = round(float(np.clip(best_scores[offset], -1.0, 1.0)), _COSINE_DECIMALS)
                matches.append(MemorizationMatch(s_ids[g_idx], c_ids[best_pos], cos, bool(cos > threshold)))

    return matches


async def _fetch_embeddings_by_ids(
    db: AsyncSession, dataset_id: str, image_ids: Sequence[str]
) -> tuple[list[str], list[bytes]]:
    """Fetch valid 1536-byte `Image.clip_embedding` blobs for `image_ids` in chunks."""
    if not image_ids:
        return [], []
    pairs: list[tuple[str, bytes]] = []
    for batch in chunked(image_ids):
        rows = (
            await db.execute(
                select(Image.id, Image.clip_embedding).where(
                    Image.dataset_id == dataset_id, Image.id.in_(batch)
                )
            )
        ).all()
        for img_id, blob in rows:
            if _is_valid_blob(blob):
                pairs.append((str(img_id), bytes(blob)))
    pairs.sort(key=lambda item: item[0])
    return [img_id for img_id, _ in pairs], [blob for _, blob in pairs]


async def resolve_memorization_corpus(
    db: AsyncSession, run: TrainingRun
) -> tuple[str, int, list[str], list[bytes]]:
    """Resolve the M14-02 training corpus embeddings: `export` -> `version` -> `live`."""
    if run.export_id:
        export_row = await db.get(DatasetExport, run.export_id)
        if export_row is not None and export_row.dataset_id == run.dataset_id and export_row.image_ids:
            unique_ids = list(dict.fromkeys(str(i) for i in export_row.image_ids if i))
            if unique_ids:
                emb_ids, emb_blobs = await _fetch_embeddings_by_ids(db, run.dataset_id, unique_ids)
                return ("export", len(unique_ids), emb_ids, emb_blobs)

    if run.version_id:
        version_row = await db.get(DatasetVersion, run.version_id)
        if version_row is not None and version_row.dataset_id == run.dataset_id:
            raw_ids = (
                await db.execute(
                    select(VersionImageState.image_id).where(
                        VersionImageState.version_id == run.version_id,
                        VersionImageState.is_present.is_(True),
                        VersionImageState.image_id.is_not(None),
                    )
                )
            ).scalars().all()
            unique_ids = list(dict.fromkeys(str(i) for i in raw_ids if i))
            emb_ids, emb_blobs = await _fetch_embeddings_by_ids(db, run.dataset_id, unique_ids)
            return ("version", len(unique_ids), emb_ids, emb_blobs)

    live_rows = (
        await db.execute(
            select(Image.id, Image.clip_embedding)
            .where(Image.dataset_id == run.dataset_id)
            .order_by(Image.id)
        )
    ).all()
    emb_ids: list[str] = []
    emb_blobs: list[bytes] = []
    for img_id, blob in live_rows:
        if _is_valid_blob(blob):
            emb_ids.append(str(img_id))
            emb_blobs.append(bytes(blob))
    return ("live", len(live_rows), emb_ids, emb_blobs)
