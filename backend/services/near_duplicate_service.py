"""Read-only CPU near-duplicate search over stored CLIP image vectors (Decision 25 Step 7).

Compares stored L2-normalized CLIP ViT-L/14 embeddings (`Image.clip_embedding`) in chunked
float32 matrix blocks on the default CPU executor (never GPU, pure numpy, torch-free):

- **Default video scoping (`across_videos=False`):** extracted video frames
  (`source_video_id IS NOT NULL`) are compared only within the same source video, while
  non-frame images (`source_video_id IS NULL`) are compared within the given scope.
  Passing `across_videos=True` compares every candidate in scope in one chunked pool.
- **Keep selection (`keep_by`):** picks one `keep` image per connected component
  (`blur_score` sharpest default, or `aesthetic_score`, `resolution`, `earliest`), with
  all remaining members marked `extra`.
- **Chaining-drift diagnostics:** Union-Find components can chain `A ~ B ~ C` where `A`
  and `C` are no longer alike. Every multi-image group computes its weakest intra-group
  pair (`min_pair_cos`), flagging drift whenever `min_pair_cos < similarity_min` so the
  analyst sees both the largest group size and any end-to-end drift.
- **pHash is advisory only:** Hamming distance via `technical_scorer.POPCNT` is computed
  beside sample extras when both images carry equal-length hex pHashes, never used as a
  filter gate.

No router imports (`test_router_import_guard.py`). See `docs/dev/analyst/tool-catalog.md`.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime

import numpy as np
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import indexed_by
from backend.ml.technical_scorer import POPCNT
from backend.models import Image
from backend.services import content_grouping
from backend.services.dataset_service import STATS_SCAN_INDEX
from backend.services.gate_flags import is_under_rejects

__all__ = [
    "BLOCK_SIZE",
    "DEFAULT_SIMILARITY_MIN",
    "KEEP_BY_OPTIONS",
    "MAX_POOL_SIZE",
    "SIMILARITY_MIN_CEIL",
    "SIMILARITY_MIN_FLOOR",
    "NearDupGroup",
    "NearDupMember",
    "NearDupResult",
    "compute_near_duplicates_sync",
    "find_near_duplicates",
    "phash_distance",
]

# Starting threshold from Decision 25's measurement on 9,154 video frames (0.96 all
# true near-dupes in sampled pairs; calibrated across additional datasets in Step 7).
DEFAULT_SIMILARITY_MIN = 0.96
SIMILARITY_MIN_FLOOR = 0.50
SIMILARITY_MIN_CEIL = 1.0

KEEP_BY_OPTIONS = ("blur_score", "aesthetic_score", "resolution", "earliest")

# Stream partition size and chunked matmul tile (1024x1024 float32 ≈ 4 MB per block).
PAGE_SIZE = 2000
BLOCK_SIZE = 1024
# Safety ceiling for a single all-pairs bucket (~312M pairs, float32 BLAS matmul).
MAX_POOL_SIZE = 25_000
# Compute exact all-pairs min/max inside groups up to this size; sample beyond it.
_EXACT_PAIRWISE_GROUP_MAX = 512
# Float32 rounding tolerance so identical L2-normalized vectors (self-dot down to ~0.9999992)
# match at similarity_min=1.0 without false-matching distinct images.
_MATCH_EPS = 1e-6
# Float32 rounding tolerance so exact threshold ties do not false-flag chaining drift.
_DRIFT_EPS = 1e-4
_EPOCH = datetime(1970, 1, 1)


@dataclass(frozen=True)
class _Candidate:
    image_id: str
    filename: str
    phash: str | None
    source_video_id: str | None
    source_timestamp_ms: int | None
    blur_score: float | None
    aesthetic_score: float | None
    aesthetic_model: str | None
    width: int | None
    height: int | None
    created_at: datetime | None
    in_rejects: bool = False


@dataclass(frozen=True)
class NearDupMember:
    image_id: str
    filename: str
    part: str  # "keep" | "extra"
    cos_to_keep: float
    phash_dist: int | None
    blur_score: float | None
    aesthetic_score: float | None
    width: int | None
    height: int | None
    source_timestamp_ms: int | None
    created_at: datetime | None = None


@dataclass(frozen=True)
class NearDupGroup:
    group_index: int
    members: tuple[NearDupMember, ...]
    min_pair_cos: float
    max_pair_cos: float
    min_to_keep_cos: float
    drifted: bool

    @property
    def keep(self) -> NearDupMember:
        return self.members[0]

    @property
    def extras(self) -> tuple[NearDupMember, ...]:
        return self.members[1:]

    @property
    def size(self) -> int:
        return len(self.members)


@dataclass(frozen=True)
class NearDupResult:
    total_candidates: int
    skipped_flagged: int
    with_vector: int
    missing_vector: int
    similarity_min: float
    across_videos: bool
    keep_by: str
    include_flagged: bool
    groups: tuple[NearDupGroup, ...]
    total_extras: int
    total_grouped: int
    largest_group_size: int
    largest_group_min_cos: float | None
    drifted_group_count: int
    worst_drift_cos: float | None
    mixed_aesthetic_models: tuple[str, ...]
    error: str | None = None


def phash_distance(h1: str | None, h2: str | None) -> int | None:
    """Exact Hamming distance between two equal-length hex pHash strings, or None."""
    if not h1 or not h2 or len(h1) != len(h2):
        return None
    try:
        b1 = np.frombuffer(bytes.fromhex(h1), dtype=np.uint8)
        b2 = np.frombuffer(bytes.fromhex(h2), dtype=np.uint8)
    except ValueError:
        return None
    if b1.size == 0 or b1.size != b2.size:
        return None
    return int(POPCNT[b1 ^ b2].sum())


def _is_finite_blob(blob: bytes | None) -> bool:
    if blob is None or len(blob) != content_grouping.VECTOR_BYTES:
        return False
    return bool(np.isfinite(np.frombuffer(blob, np.float16)).all())


def _decode_and_normalise(blobs: list[bytes]) -> tuple[np.ndarray, np.ndarray]:
    """Decode float16 CLIP blobs in slices, L2-normalize into float32, and return
    `(vectors, valid_mask)` where zero-norm or non-finite rows are marked False."""
    n = len(blobs)
    dim = content_grouping.VECTOR_BYTES // 2
    if n == 0:
        return np.empty((0, dim), dtype=np.float32), np.zeros(0, dtype=bool)
    x = np.empty((n, dim), dtype=np.float32)
    step = 4096
    for start in range(0, n, step):
        end = min(start + step, n)
        raw = b"".join(blobs[start:end])
        x[start:end] = np.frombuffer(raw, np.float16).reshape(end - start, dim)
        blobs[start:end] = [b""] * (end - start)
    blobs.clear()
    norms = np.linalg.norm(x, axis=1)
    valid = np.isfinite(norms) & (norms > 0.0)
    if valid.any():
        x[valid] /= norms[valid, None]
    return x, valid


class _UnionFind:
    """Iterative Disjoint Set Union (path halving + union by rank) safe for large chains."""

    __slots__ = ("parent", "rank")

    def __init__(self, n: int) -> None:
        self.parent = list(range(n))
        self.rank = [0] * n

    def find(self, i: int) -> int:
        parent = self.parent
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return
        rank = self.rank
        if rank[ra] < rank[rb]:
            ra, rb = rb, ra
        self.parent[rb] = ra
        if rank[ra] == rank[rb]:
            rank[ra] += 1


def _earliest_key(c: _Candidate) -> tuple:
    ts_missing = c.source_timestamp_ms is None
    ts_val = c.source_timestamp_ms if c.source_timestamp_ms is not None else 0
    created = c.created_at if c.created_at is not None else _EPOCH
    return (ts_missing, ts_val, created, c.filename, c.image_id)


def _keep_sort_key(c: _Candidate, keep_by: str) -> tuple:
    """Lower tuple wins the `keep` slot inside a near-duplicate group.
    Images under `rejects/` always rank after accepted images."""
    rejected = c.in_rejects
    blur_missing = c.blur_score is None
    blur_neg = -(c.blur_score or 0.0)
    early = _earliest_key(c)
    if keep_by == "aesthetic_score":
        return (rejected, c.aesthetic_score is None, -(c.aesthetic_score or 0.0), blur_missing, blur_neg, early)
    if keep_by == "resolution":
        has_dims = c.width is not None and c.height is not None and c.width > 0 and c.height > 0
        pixels = (c.width * c.height) if has_dims else 0
        return (rejected, not has_dims, -pixels, blur_missing, blur_neg, early)
    if keep_by == "earliest":
        return (rejected, early)
    # Default: sharpest (`blur_score`), then earliest.
    return (rejected, blur_missing, blur_neg, early)


def _union_bucket(
    x: np.ndarray,
    indices: list[int],
    uf: _UnionFind,
    similarity_min: float,
    block_size: int,
) -> None:
    """Find all pairs in `indices` with cosine >= `similarity_min` via chunked float32
    matrix multiplication and union them in `uf`."""
    m = len(indices)
    if m < 2:
        return
    sub = x[indices]
    thresh = np.float32(similarity_min - _MATCH_EPS)
    for i0 in range(0, m, block_size):
        i1 = min(i0 + block_size, m)
        xi = sub[i0:i1]
        for j0 in range(i0, m, block_size):
            j1 = min(j0 + block_size, m)
            row_roots = np.fromiter(
                (uf.find(indices[k]) for k in range(i0, i1)),
                dtype=np.int64,
                count=i1 - i0,
            )
            col_roots = (
                row_roots
                if i0 == j0
                else np.fromiter(
                    (uf.find(indices[k]) for k in range(j0, j1)),
                    dtype=np.int64,
                    count=j1 - j0,
                )
            )
            r0 = int(row_roots[0])
            if (row_roots == r0).all() and (i0 == j0 or (col_roots == r0).all()):
                continue

            sims = xi @ sub[j0:j1].T
            mask = sims >= thresh
            if i0 == j0:
                mask = np.triu(mask, k=1)
            active_rows = np.flatnonzero(mask.any(axis=1))
            if not active_rows.size:
                continue

            # `col_roots[c]` stays a member of `col_nodes[c]`'s component (Union-Find only
            # merges), so `col_roots[c] == ra` guarantees `a` and `col_nodes[c]` are already
            # connected and skips redundant Python union calls in bulk.
            for r in active_rows.tolist():
                a = indices[i0 + r]
                ra = uf.find(a)
                hit_cols = np.flatnonzero(mask[r] & (col_roots != ra))
                if hit_cols.size:
                    for c in hit_cols.tolist():
                        uf.union(a, indices[j0 + c])
                    new_root = uf.find(a)
                    col_roots[hit_cols] = new_root
                    if i0 == j0:
                        col_roots[r] = new_root


def _group_pair_bounds(gx: np.ndarray, keep_pos: int, cos_to_keep: np.ndarray) -> tuple[float, float]:
    """Return `(min_pair_cos, max_pair_cos)` across all pairs in a group."""
    k = gx.shape[0]
    if k <= _EXACT_PAIRWISE_GROUP_MAX:
        gram = gx @ gx.T
        tri = gram[np.triu_indices(k, k=1)]
        return (
            float(np.clip(tri.min(), -1.0, 1.0)),
            float(np.clip(tri.max(), -1.0, 1.0)),
        )
    # Deterministic subset covering keep, the farthest member from keep, and evenly
    # spaced indices so very large chained components never allocate an O(k^2) matrix.
    extras_mask = np.ones(k, dtype=bool)
    extras_mask[keep_pos] = False
    farthest_pos = int(np.where(extras_mask)[0][np.argmin(cos_to_keep[extras_mask])])
    pick = sorted(
        set(np.linspace(0, k - 1, _EXACT_PAIRWISE_GROUP_MAX - 2, dtype=int).tolist())
        | {keep_pos, farthest_pos}
    )
    sub = gx[pick]
    gram = sub @ sub.T
    tri = gram[np.triu_indices(len(pick), k=1)]
    extra_cos = cos_to_keep[extras_mask]
    lo = min(float(tri.min()), float(extra_cos.min()))
    hi = max(float(tri.max()), float(extra_cos.max()))
    return float(np.clip(lo, -1.0, 1.0)), float(np.clip(hi, -1.0, 1.0))


def compute_near_duplicates_sync(
    candidates: list[_Candidate],
    blobs: list[bytes],
    *,
    total_candidates: int,
    skipped_flagged: int,
    pre_missing_vector: int,
    similarity_min: float = DEFAULT_SIMILARITY_MIN,
    across_videos: bool = False,
    keep_by: str = "blur_score",
    include_flagged: bool = False,
    block_size: int = BLOCK_SIZE,
    max_pool_size: int = MAX_POOL_SIZE,
    mixed_aesthetic_models: tuple[str, ...] = (),
) -> NearDupResult:
    """Pure-NumPy CPU grouping over pre-read candidates and CLIP embedding blobs."""
    x_all, valid_mask = _decode_and_normalise(blobs)
    zero_norm_dropped = int((~valid_mask).sum())
    missing_vector = pre_missing_vector + zero_norm_dropped

    if zero_norm_dropped:
        valid_positions = np.flatnonzero(valid_mask).tolist()
        cands = [candidates[i] for i in valid_positions]
        x = x_all[valid_mask]
    else:
        cands = candidates
        x = x_all

    with_vector = len(cands)
    if with_vector == 0:
        return NearDupResult(
            total_candidates=total_candidates,
            skipped_flagged=skipped_flagged,
            with_vector=0,
            missing_vector=missing_vector,
            similarity_min=similarity_min,
            across_videos=across_videos,
            keep_by=keep_by,
            include_flagged=include_flagged,
            groups=(),
            total_extras=0,
            total_grouped=0,
            largest_group_size=0,
            largest_group_min_cos=None,
            drifted_group_count=0,
            worst_drift_cos=None,
            mixed_aesthetic_models=mixed_aesthetic_models,
        )

    # Partition into comparison buckets.
    buckets: list[list[int]]
    if across_videos:
        buckets = [list(range(with_vector))]
    else:
        by_video: dict[str | None, list[int]] = {}
        for idx, c in enumerate(cands):
            by_video.setdefault(c.source_video_id, []).append(idx)
        buckets = list(by_video.values())

    max_bucket = max((len(b) for b in buckets), default=0)
    if max_bucket > max_pool_size:
        hint = (
            "Leave across_videos=false for video frames or narrow the scope with filter_number."
            if across_videos
            else "Narrow the scope with filter_number (for example by subfolder, score range, or label)."
        )
        return NearDupResult(
            total_candidates=total_candidates,
            skipped_flagged=skipped_flagged,
            with_vector=with_vector,
            missing_vector=missing_vector,
            similarity_min=similarity_min,
            across_videos=across_videos,
            keep_by=keep_by,
            include_flagged=include_flagged,
            groups=(),
            total_extras=0,
            total_grouped=0,
            largest_group_size=0,
            largest_group_min_cos=None,
            drifted_group_count=0,
            worst_drift_cos=None,
            mixed_aesthetic_models=mixed_aesthetic_models,
            error=(
                f"A single comparison pool has {max_bucket:,} images with CLIP vectors, "
                f"above the {max_pool_size:,}-image pairwise limit. {hint}"
            ),
        )

    uf = _UnionFind(with_vector)
    for bucket in buckets:
        _union_bucket(x, bucket, uf, similarity_min, block_size)

    components: dict[int, list[int]] = {}
    for idx in range(with_vector):
        root = uf.find(idx)
        components.setdefault(root, []).append(idx)

    raw_groups: list[NearDupGroup] = []
    for comp in components.values():
        if len(comp) < 2:
            continue
        keep_idx = min(comp, key=lambda idx: _keep_sort_key(cands[idx], keep_by))
        keep_pos = comp.index(keep_idx)
        gx = x[comp]
        cos_to_keep = np.clip(gx @ x[keep_idx], -1.0, 1.0)
        min_pair_cos, max_pair_cos = _group_pair_bounds(gx, keep_pos, cos_to_keep)
        keep_c = cands[keep_idx]

        keep_member = NearDupMember(
            image_id=keep_c.image_id,
            filename=keep_c.filename,
            part="keep",
            cos_to_keep=1.0,
            phash_dist=0 if keep_c.phash else None,
            blur_score=keep_c.blur_score,
            aesthetic_score=keep_c.aesthetic_score,
            width=keep_c.width,
            height=keep_c.height,
            source_timestamp_ms=keep_c.source_timestamp_ms,
            created_at=keep_c.created_at,
        )
        extra_members: list[NearDupMember] = []
        for pos, idx in enumerate(comp):
            if idx == keep_idx:
                continue
            ec = cands[idx]
            extra_members.append(NearDupMember(
                image_id=ec.image_id,
                filename=ec.filename,
                part="extra",
                cos_to_keep=float(cos_to_keep[pos]),
                phash_dist=phash_distance(keep_c.phash, ec.phash),
                blur_score=ec.blur_score,
                aesthetic_score=ec.aesthetic_score,
                width=ec.width,
                height=ec.height,
                source_timestamp_ms=ec.source_timestamp_ms,
                created_at=ec.created_at,
            ))
        extra_members.sort(key=lambda m: (-m.cos_to_keep, m.filename, m.image_id))
        min_to_keep = min(m.cos_to_keep for m in extra_members)
        drifted = min_pair_cos < (similarity_min - _DRIFT_EPS)
        raw_groups.append(NearDupGroup(
            group_index=0,
            members=(keep_member, *extra_members),
            min_pair_cos=min_pair_cos,
            max_pair_cos=max_pair_cos,
            min_to_keep_cos=min_to_keep,
            drifted=drifted,
        ))

    raw_groups.sort(key=lambda g: (-g.size, -g.max_pair_cos, g.keep.filename, g.keep.image_id))
    groups = tuple(
        NearDupGroup(
            group_index=idx,
            members=g.members,
            min_pair_cos=g.min_pair_cos,
            max_pair_cos=g.max_pair_cos,
            min_to_keep_cos=g.min_to_keep_cos,
            drifted=g.drifted,
        )
        for idx, g in enumerate(raw_groups)
    )

    total_extras = sum(len(g.extras) for g in groups)
    total_grouped = sum(g.size for g in groups)
    largest_size = groups[0].size if groups else 0
    largest_min_cos = groups[0].min_pair_cos if groups else None
    drifted_groups = [g for g in groups if g.drifted]
    worst_drift = min((g.min_pair_cos for g in drifted_groups), default=None)

    return NearDupResult(
        total_candidates=total_candidates,
        skipped_flagged=skipped_flagged,
        with_vector=with_vector,
        missing_vector=missing_vector,
        similarity_min=similarity_min,
        across_videos=across_videos,
        keep_by=keep_by,
        include_flagged=include_flagged,
        groups=groups,
        total_extras=total_extras,
        total_grouped=total_grouped,
        largest_group_size=largest_size,
        largest_group_min_cos=largest_min_cos,
        drifted_group_count=len(drifted_groups),
        worst_drift_cos=worst_drift,
        mixed_aesthetic_models=mixed_aesthetic_models,
    )


async def _read_candidates(
    db: AsyncSession,
    dataset_id: str,
    *,
    include_flagged: bool,
    filter_params=None,
) -> tuple[list[_Candidate], list[bytes], int, int, int, tuple[str, ...]]:
    """Stream candidate metadata + CLIP blobs in one pass, skipping already-flagged
    duplicates when `include_flagged=False`."""
    cols = (
        Image.id,
        Image.filename,
        Image.clip_embedding,
        Image.phash,
        Image.source_video_id,
        Image.source_timestamp_ms,
        Image.blur_score,
        Image.aesthetic_score,
        Image.aesthetic_model,
        Image.width,
        Image.height,
        Image.created_at,
        Image.quality_flags,
        Image.subfolder,
    )
    if filter_params is not None:
        from backend.services.image_filters import _apply_image_filters

        stmt = _apply_image_filters(select(*cols), filter_params)
    else:
        stmt = indexed_by(
            select(*cols).where(Image.dataset_id == dataset_id),
            Image,
            STATS_SCAN_INDEX,
        )

    total_candidates = 0
    skipped_flagged = 0
    missing_vector = 0
    aesthetic_models: set[str] = set()
    rows: list[tuple[_Candidate, bytes]] = []

    stream = await db.stream(stmt.execution_options(yield_per=PAGE_SIZE))
    try:
        async for partition in stream.partitions(PAGE_SIZE):
            for (
                img_id, filename, blob, phash, vid_id, ts_ms,
                blur, aes, aes_model, width, height, created_at, qflags, subfolder,
            ) in partition:
                total_candidates += 1
                if not include_flagged and isinstance(qflags, dict) and qflags.get("is_duplicate") is True:
                    skipped_flagged += 1
                    continue
                if aes is not None and aes_model:
                    aesthetic_models.add(str(aes_model))
                if not _is_finite_blob(blob):
                    missing_vector += 1
                    continue
                rows.append((
                    _Candidate(
                        image_id=img_id,
                        filename=filename or "",
                        phash=phash,
                        source_video_id=vid_id,
                        source_timestamp_ms=ts_ms,
                        blur_score=blur,
                        aesthetic_score=aes,
                        aesthetic_model=aes_model,
                        width=width,
                        height=height,
                        created_at=created_at,
                        in_rejects=is_under_rejects(subfolder),
                    ),
                    blob,
                ))
    finally:
        await stream.close()

    rows.sort(key=lambda item: item[0].image_id)
    candidates = [item[0] for item in rows]
    blobs = [item[1] for item in rows]
    del rows
    mixed = tuple(sorted(aesthetic_models)) if len(aesthetic_models) > 1 else ()
    return candidates, blobs, total_candidates, skipped_flagged, missing_vector, mixed


async def find_near_duplicates(
    db: AsyncSession,
    dataset_id: str,
    *,
    similarity_min: float = DEFAULT_SIMILARITY_MIN,
    include_flagged: bool = False,
    across_videos: bool = False,
    keep_by: str = "blur_score",
    filter_params=None,
    block_size: int = BLOCK_SIZE,
    max_pool_size: int = MAX_POOL_SIZE,
) -> NearDupResult:
    """Read-only near-duplicate search over stored CLIP vectors for `dataset_id`."""
    candidates, blobs, total, skipped_flagged, pre_missing, mixed_models = await _read_candidates(
        db,
        dataset_id,
        include_flagged=include_flagged,
        filter_params=filter_params,
    )
    if total == 0:
        return NearDupResult(
            total_candidates=0,
            skipped_flagged=0,
            with_vector=0,
            missing_vector=0,
            similarity_min=similarity_min,
            across_videos=across_videos,
            keep_by=keep_by,
            include_flagged=include_flagged,
            groups=(),
            total_extras=0,
            total_grouped=0,
            largest_group_size=0,
            largest_group_min_cos=None,
            drifted_group_count=0,
            worst_drift_cos=None,
            mixed_aesthetic_models=(),
            error=(
                "No images match that filter."
                if filter_params is not None
                else "This dataset has no images yet."
            ),
        )

    checked = total - skipped_flagged
    if checked == 0:
        return NearDupResult(
            total_candidates=total,
            skipped_flagged=skipped_flagged,
            with_vector=0,
            missing_vector=0,
            similarity_min=similarity_min,
            across_videos=across_videos,
            keep_by=keep_by,
            include_flagged=include_flagged,
            groups=(),
            total_extras=0,
            total_grouped=0,
            largest_group_size=0,
            largest_group_min_cos=None,
            drifted_group_count=0,
            worst_drift_cos=None,
            mixed_aesthetic_models=(),
        )

    if not candidates:
        scope_text = "matching that filter" if filter_params is not None else "in this dataset"
        return NearDupResult(
            total_candidates=total,
            skipped_flagged=skipped_flagged,
            with_vector=0,
            missing_vector=pre_missing,
            similarity_min=similarity_min,
            across_videos=across_videos,
            keep_by=keep_by,
            include_flagged=include_flagged,
            groups=(),
            total_extras=0,
            total_grouped=0,
            largest_group_size=0,
            largest_group_min_cos=None,
            drifted_group_count=0,
            worst_drift_cos=None,
            mixed_aesthetic_models=mixed_models,
            error=(
                f"None of the {checked} unchecked images {scope_text} have a stored CLIP vector yet. "
                "The Quality page's CLIP embeddings check computes them."
            ),
        )

    result = await asyncio.get_running_loop().run_in_executor(
        None,
        lambda: compute_near_duplicates_sync(
            candidates,
            blobs,
            total_candidates=total,
            skipped_flagged=skipped_flagged,
            pre_missing_vector=pre_missing,
            similarity_min=similarity_min,
            across_videos=across_videos,
            keep_by=keep_by,
            include_flagged=include_flagged,
            block_size=block_size,
            max_pool_size=max_pool_size,
            mixed_aesthetic_models=mixed_models,
        ),
    )
    if result.with_vector == 0 and result.error is None:
        scope_text = "matching that filter" if filter_params is not None else "in this dataset"
        return NearDupResult(
            **{
                **result.__dict__,
                "error": (
                    f"None of the {checked} unchecked images {scope_text} have a usable stored CLIP vector. "
                    "The Quality page's CLIP embeddings check computes them."
                ),
            }
        )
    return result
