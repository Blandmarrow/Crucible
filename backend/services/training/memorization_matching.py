"""Pure-NumPy CLIP cosine nearest-neighbor matching and corpus resolution (M14-02).

Torch-free leaf collaborator for `backend/services/training/memorization.py`:
resolves linked training-corpus embeddings (`export -> version -> live`) and
runs chunked/streaming float32 cosine nearest-neighbor matching and single-pass
corpus-centroid accumulation over L2-normalized CLIP ViT-L/14 vectors.
"""
from __future__ import annotations

import asyncio
import inspect
import math
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import indexed_by
from backend.models import (
    DatasetExport,
    DatasetVersion,
    Image,
    TrainingRun,
    VersionImageState,
)
from backend.services import content_grouping
from backend.services.dataset_service import STATS_SCAN_INDEX
from backend.services.training.trajectories import (
    _is_valid_blob,
    _normalize_rows,
)
from backend.services.training.types import DEFAULT_MEMORIZATION_THRESHOLD
from backend.utils import chunked

BLOCK_SIZE = 1024
CORPUS_STREAM_CHUNK = 4096
# Cap SQLite IN (...) bind lists safely below SQLITE_MAX_VARIABLE_NUMBER (32766).
_SQL_IN_BATCH_CAP = 10_000
# 6 decimal places exceeds float16 CLIP precision (~1e-3) while eliminating float32
# binary rounding noise at decimal boundaries like 0.92 (float32(0.92) > 0.92).
_COSINE_DECIMALS = 6

__all__ = [
    "BLOCK_SIZE",
    "CORPUS_STREAM_CHUNK",
    "_COSINE_DECIMALS",
    "MemorizationMatch",
    "StreamingMemorizationAccumulator",
    "_fetch_embeddings_by_ids",
    "_live_memorization_corpus_stmt",
    "compute_memorization_sync",
    "match_memorization_corpus_streaming",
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


def _live_memorization_corpus_stmt(dataset_id: str):
    """Live dataset embedding scan pinned to `STATS_SCAN_INDEX` with no `ORDER BY`.

    Decision 15: pins the dataset-wide scan to `ix_images_dataset_id` so SQLite reads
    the table in rowid order without spilling 1,536-byte blobs into a TEMP B-TREE.
    Deterministic smallest-`Image.id` tie-breaking happens in `StreamingMemorizationAccumulator`.
    """
    return indexed_by(
        select(Image.id, Image.clip_embedding).where(Image.dataset_id == dataset_id),
        Image,
        STATS_SCAN_INDEX,
    )


class StreamingMemorizationAccumulator:
    """Single-pass streaming CLIP nearest-neighbor matcher and corpus-centroid accumulator.

    Normalizes incoming chunks in place without allocating a full-corpus matrix,
    breaks exact float32 cosine ties deterministically by lexicographically smallest
    `Image.id` (both within a chunk and across chunks), and accumulates the unit
    corpus centroid in `float64` for trajectory scoring.
    """

    def __init__(
        self,
        sample_ids: Sequence[str],
        sample_vectors: np.ndarray,
        *,
        threshold: float = DEFAULT_MEMORIZATION_THRESHOLD,
        block_size: int = BLOCK_SIZE,
    ) -> None:
        if block_size < 1:
            raise ValueError(f"block_size must be >= 1, got {block_size}")

        self._threshold = float(threshold)
        self._block_size = int(block_size)
        self._sample_ids = [str(sid) for sid in sample_ids]

        s_mat, s_valid = _normalize_rows(sample_vectors)
        if s_mat.shape[0] != len(self._sample_ids):
            raise ValueError(
                f"sample_ids ({len(self._sample_ids)}) != sample_vectors rows ({s_mat.shape[0]})"
            )
        self._s_mat = s_mat
        self._s_valid = s_valid
        self._has_valid_samples = bool(s_valid.any())
        self._dim = int(s_mat.shape[1])

        self._best_scores = np.full(len(self._sample_ids), -np.inf, dtype=np.float32)
        if not s_valid.all():
            self._best_scores[~s_valid] = np.inf
        self._best_ids: list[str | None] = [None] * len(self._sample_ids)

        self._centroid_sum = np.zeros(self._dim, dtype=np.float64)
        self._centroid_count = 0
        self._corpus_embedded = 0

    @property
    def corpus_embedded(self) -> int:
        """Number of valid finite corpus embeddings folded so far."""
        return self._corpus_embedded

    def add_blob_chunk(
        self,
        chunk_ids: Sequence[str],
        chunk_blobs: Sequence[Any],
    ) -> int:
        """Decode, validate, normalize in place, and fold one chunk of float16 CLIP blobs.

        Returns the count of valid finite blobs in this chunk (matching `_is_valid_blob`).
        """
        if len(chunk_ids) != len(chunk_blobs):
            raise ValueError(
                f"chunk_ids ({len(chunk_ids)}) != chunk_blobs ({len(chunk_blobs)})"
            )
        expected_bytes = content_grouping.VECTOR_BYTES
        dim = expected_bytes // 2
        if self._dim != dim:
            raise ValueError(
                f"Embedding dim mismatch: samples={self._dim}, corpus={dim}"
            )

        kept_ids: list[str] = []
        kept_blobs: list[bytes | bytearray | memoryview] = []
        for cid, blob in zip(chunk_ids, chunk_blobs):
            if isinstance(blob, (bytes, bytearray, memoryview)) and len(blob) == expected_bytes:
                kept_ids.append(str(cid))
                kept_blobs.append(blob)

        k = len(kept_blobs)
        if k == 0:
            return 0

        raw = b"".join(kept_blobs)
        kept_blobs.clear()
        buf = np.frombuffer(raw, dtype=np.float16).reshape(k, dim).astype(np.float32)
        del raw
        return self._process_float32_buffer(kept_ids, buf)

    def add_vector_chunk(
        self,
        chunk_ids: Sequence[str],
        chunk_vectors: np.ndarray,
    ) -> int:
        """Fold one chunk of float32 corpus vectors in `block_size` slices without mutating caller data."""
        arr = np.asarray(chunk_vectors)
        if arr.ndim != 2:
            raise ValueError(f"Expected 2D embedding matrix, got shape {arr.shape}")
        c_ids = [str(cid) for cid in chunk_ids]
        if arr.shape[0] != len(c_ids):
            raise ValueError(
                f"corpus_ids ({len(c_ids)}) != corpus_vectors rows ({arr.shape[0]})"
            )
        n = arr.shape[0]
        if n == 0:
            return 0
        if arr.shape[1] != self._dim:
            raise ValueError(
                f"Embedding dim mismatch: samples={self._dim}, corpus={arr.shape[1]}"
            )

        total_embedded = 0
        for j0 in range(0, n, self._block_size):
            j1 = min(j0 + self._block_size, n)
            buf = np.array(arr[j0:j1], dtype=np.float32, copy=True)
            total_embedded += self._process_float32_buffer(c_ids[j0:j1], buf)
        return total_embedded

    def _process_float32_buffer(self, chunk_ids: list[str], buf: np.ndarray) -> int:
        """Validate and L2-normalize an owned `(k, dim)` float32 buffer in place and fold it."""
        finite_mask = np.isfinite(buf).all(axis=1)
        embedded_in_chunk = int(finite_mask.sum())
        self._corpus_embedded += embedded_in_chunk
        if embedded_in_chunk == 0:
            return 0

        if not finite_mask.all():
            finite_pos = np.flatnonzero(finite_mask)
            buf = buf[finite_pos]
            chunk_ids = [chunk_ids[idx] for idx in finite_pos.tolist()]

        norms = np.linalg.norm(buf, axis=1)
        valid_mask = np.isfinite(norms) & (norms > 0.0)
        if valid_mask.all():
            buf /= norms[:, None]
            valid_ids = chunk_ids
            valid_buf = buf
        else:
            valid_pos = np.flatnonzero(valid_mask)
            if valid_pos.size == 0:
                return embedded_in_chunk
            valid_buf = buf[valid_pos]
            valid_buf /= norms[valid_pos, None]
            valid_ids = [chunk_ids[idx] for idx in valid_pos.tolist()]

        self._accumulate_normalized(valid_ids, valid_buf)
        return embedded_in_chunk

    def _accumulate_normalized(self, valid_ids: list[str], valid_buf: np.ndarray) -> None:
        """Update running float64 centroid and per-sample nearest neighbors."""
        num_valid = valid_buf.shape[0]
        if num_valid == 0:
            return

        self._centroid_sum += valid_buf.sum(axis=0, dtype=np.float64)
        self._centroid_count += num_valid

        if not self._has_valid_samples:
            return

        num_samples = len(self._sample_ids)
        block = self._block_size
        for j0 in range(0, num_valid, block):
            j1 = min(j0 + block, num_valid)
            c_tile_t = valid_buf[j0:j1].T
            c_tile_ids = valid_ids[j0:j1]

            for i0 in range(0, num_samples, block):
                i1 = min(i0 + block, num_samples)
                b = i1 - i0
                sims = self._s_mat[i0:i1] @ c_tile_t
                local_arg = np.argmax(sims, axis=1)
                local_max = sims[np.arange(b), local_arg]
                cur_best = self._best_scores[i0:i1]

                better = local_max > cur_best
                tied = (local_max == cur_best) & np.isfinite(local_max)
                candidates = np.flatnonzero(better | tied)
                if candidates.size == 0:
                    continue

                cand_scores = local_max[candidates]
                cand_ties = sims[candidates] == cand_scores[:, None]
                tie_counts = cand_ties.sum(axis=1)

                for c_idx, r in enumerate(candidates.tolist()):
                    g_idx = i0 + r
                    if tie_counts[c_idx] == 1:
                        winner_id = c_tile_ids[int(local_arg[r])]
                    else:
                        winner_id = min(
                            c_tile_ids[int(col)]
                            for col in np.flatnonzero(cand_ties[c_idx]).tolist()
                        )
                    if better[r]:
                        self._best_scores[g_idx] = local_max[r]
                        self._best_ids[g_idx] = winner_id
                    else:
                        prev_id = self._best_ids[g_idx]
                        if prev_id is None or winner_id < prev_id:
                            self._best_ids[g_idx] = winner_id

    def finalize(self) -> tuple[list[MemorizationMatch], np.ndarray | None, int]:
        """Return `(matches, unit_corpus_centroid, corpus_embedded)`."""
        matches: list[MemorizationMatch] = []
        for idx, sid in enumerate(self._sample_ids):
            best_id = self._best_ids[idx]
            if not self._s_valid[idx] or best_id is None:
                matches.append(MemorizationMatch(sid, None, None, False))
            else:
                cos = round(float(np.clip(self._best_scores[idx], -1.0, 1.0)), _COSINE_DECIMALS)
                matches.append(MemorizationMatch(sid, best_id, cos, bool(cos > self._threshold)))

        corpus_centroid: np.ndarray | None = None
        if self._centroid_count > 0:
            raw_centroid = (self._centroid_sum / float(self._centroid_count)).astype(np.float32)
            c_norm = float(np.linalg.norm(raw_centroid))
            if math.isfinite(c_norm) and c_norm > 0.0:
                corpus_centroid = raw_centroid / c_norm

        return matches, corpus_centroid, self._corpus_embedded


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

    Streams `corpus_vectors` through `StreamingMemorizationAccumulator` in `block_size`
    chunks (avoiding a full-matrix normalized copy), clamps dot products to `[-1.0, 1.0]`,
    rounds to 6 decimals so float32 noise never breaks exact threshold ties, and flags
    strict `cos > threshold` (M14-02).
    """
    if block_size < 1:
        raise ValueError(f"block_size must be >= 1, got {block_size}")

    s_ids = [str(sid) for sid in sample_ids]
    if not s_ids:
        return []

    acc = StreamingMemorizationAccumulator(
        s_ids, sample_vectors, threshold=threshold, block_size=block_size
    )
    c_ids = [str(cid) for cid in corpus_ids]
    if not c_ids:
        return _unmatched(s_ids)

    acc.add_vector_chunk(c_ids, corpus_vectors)
    matches, _, _ = acc.finalize()
    return matches


async def _fetch_embeddings_by_ids(
    db: AsyncSession, dataset_id: str, image_ids: Sequence[str]
) -> tuple[list[str], list[bytes]]:
    """Fetch valid 1536-byte `Image.clip_embedding` blobs for `image_ids` via PK lookups."""
    if not image_ids:
        return [], []
    pairs: list[tuple[str, bytes]] = []
    for batch in chunked(image_ids):
        rows = (
            await db.execute(
                select(Image.id, Image.dataset_id, Image.clip_embedding).where(
                    Image.id.in_(batch)
                )
            )
        ).all()
        for img_id, img_ds_id, blob in rows:
            if img_ds_id == dataset_id and _is_valid_blob(blob):
                pairs.append((str(img_id), bytes(blob)))
    pairs.sort(key=lambda item: item[0])
    return [img_id for img_id, _ in pairs], [blob for _, blob in pairs]


async def _notify_chunk(
    on_chunk: Callable[[int, int | None], Awaitable[None] | None] | None,
    processed: int,
    total: int | None,
) -> None:
    if on_chunk is None:
        return
    res = on_chunk(processed, total)
    if inspect.isawaitable(res):
        await res


async def _stream_ids_through_accumulator(
    db: AsyncSession,
    dataset_id: str,
    unique_ids: Sequence[str],
    acc: StreamingMemorizationAccumulator,
    *,
    chunk_size: int,
    on_chunk: Callable[[int, int | None], Awaitable[None] | None] | None,
) -> int:
    """Fetch `unique_ids` in PK-only batches, filter `dataset_id` in Python, and fold chunks."""
    loop = asyncio.get_running_loop()
    corpus_total = len(unique_ids)
    sql_batch_size = min(chunk_size, _SQL_IN_BATCH_CAP)
    processed = 0
    for batch in chunked(unique_ids, sql_batch_size):
        rows = (
            await db.execute(
                select(Image.id, Image.dataset_id, Image.clip_embedding).where(
                    Image.id.in_(batch)
                )
            )
        ).all()
        chunk_ids: list[str] = []
        chunk_blobs: list[Any] = []
        for img_id, img_ds_id, blob in rows:
            if img_ds_id == dataset_id and blob is not None:
                chunk_ids.append(str(img_id))
                chunk_blobs.append(blob)
        if chunk_ids:
            await loop.run_in_executor(None, acc.add_blob_chunk, chunk_ids, chunk_blobs)
        processed += len(batch)
        await _notify_chunk(on_chunk, processed, corpus_total)
    return corpus_total


async def match_memorization_corpus_streaming(
    db: AsyncSession,
    run: TrainingRun,
    sample_ids: Sequence[str],
    sample_vectors: np.ndarray,
    *,
    threshold: float = DEFAULT_MEMORIZATION_THRESHOLD,
    block_size: int = BLOCK_SIZE,
    chunk_size: int = CORPUS_STREAM_CHUNK,
    on_chunk: Callable[[int, int | None], Awaitable[None] | None] | None = None,
) -> tuple[str, int, int, list[MemorizationMatch], np.ndarray | None]:
    """Stream the M14-02 corpus (`export -> version -> live`) through `StreamingMemorizationAccumulator`.

    Returns `(corpus_source, corpus_total, corpus_embedded, matches, corpus_centroid)`
    while keeping peak RAM bounded to ~O(chunk_size) regardless of dataset size.
    """
    if chunk_size < 1:
        raise ValueError(f"chunk_size must be >= 1, got {chunk_size}")

    acc = StreamingMemorizationAccumulator(
        sample_ids, sample_vectors, threshold=threshold, block_size=block_size
    )

    if run.export_id:
        export_row = await db.get(DatasetExport, run.export_id)
        if export_row is not None and export_row.dataset_id == run.dataset_id and export_row.image_ids:
            unique_ids = list(dict.fromkeys(str(i) for i in export_row.image_ids if i))
            if unique_ids:
                corpus_total = await _stream_ids_through_accumulator(
                    db,
                    run.dataset_id,
                    unique_ids,
                    acc,
                    chunk_size=chunk_size,
                    on_chunk=on_chunk,
                )
                matches, corpus_centroid, corpus_embedded = acc.finalize()
                return ("export", corpus_total, corpus_embedded, matches, corpus_centroid)

    if run.version_id:
        version_row = await db.get(DatasetVersion, run.version_id)
        if version_row is not None and version_row.dataset_id == run.dataset_id:
            ver_stmt = select(VersionImageState.image_id).where(
                VersionImageState.version_id == run.version_id,
                VersionImageState.is_present.is_(True),
                VersionImageState.image_id.is_not(None),
            )
            seen: set[str] = set()
            unique_ids = []
            ver_result = await db.stream(ver_stmt)
            try:
                async for partition in ver_result.partitions(chunk_size):
                    for (raw_id,) in partition:
                        if not raw_id:
                            continue
                        sid = str(raw_id)
                        if sid not in seen:
                            seen.add(sid)
                            unique_ids.append(sid)
            finally:
                await ver_result.close()

            corpus_total = await _stream_ids_through_accumulator(
                db,
                run.dataset_id,
                unique_ids,
                acc,
                chunk_size=chunk_size,
                on_chunk=on_chunk,
            )
            matches, corpus_centroid, corpus_embedded = acc.finalize()
            return ("version", corpus_total, corpus_embedded, matches, corpus_centroid)

    loop = asyncio.get_running_loop()
    corpus_total = 0
    live_result = await db.stream(_live_memorization_corpus_stmt(run.dataset_id))
    try:
        async for partition in live_result.partitions(chunk_size):
            corpus_total += len(partition)
            chunk_ids: list[str] = []
            chunk_blobs: list[Any] = []
            for img_id, blob in partition:
                if blob is not None:
                    chunk_ids.append(str(img_id))
                    chunk_blobs.append(blob)
            if chunk_ids:
                await loop.run_in_executor(None, acc.add_blob_chunk, chunk_ids, chunk_blobs)
            await _notify_chunk(on_chunk, corpus_total, None)
    finally:
        await live_result.close()

    matches, corpus_centroid, corpus_embedded = acc.finalize()
    return ("live", corpus_total, corpus_embedded, matches, corpus_centroid)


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
