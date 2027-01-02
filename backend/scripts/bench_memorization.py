"""Torch-free CLIP memorization scale benchmark (streaming vs legacy + optional SQLite).

Measures wall time, `tracemalloc` peak memory, and process RSS peak/delta across
synthetic normalized float16 CLIP ViT-L/14 (768-dim, 1,536-byte) corpora up to
1,000,000+ vectors without ever materializing a full corpus array during streaming.

Run from the repo root with the project venv:

    python -m backend.scripts.bench_memorization
    python -m backend.scripts.bench_memorization --scales 10000,100000,500000,1000000 --samples 200
    python -m backend.scripts.bench_memorization --scales 10000,100000 --sqlite --json report.json

Keep any `--json` output files out of git.
"""
from __future__ import annotations

import argparse
import asyncio
import gc
import json
import math
import os
import platform
import shutil
import sys
import tempfile
import time
import tracemalloc
from collections.abc import Iterator, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import numpy as np
import psutil
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import backend.models  # noqa: F401 — register all ORM tables/indexes on Base
from backend.database import Base, utcnow
from backend.models import Dataset, Image, TrainingRun
from backend.services import content_grouping
from backend.services.training.memorization_matching import (
    _COSINE_DECIMALS,
    BLOCK_SIZE,
    CORPUS_STREAM_CHUNK,
    MemorizationMatch,
    StreamingMemorizationAccumulator,
    match_memorization_corpus_streaming,
)
from backend.services.training.trajectories import _decode_blobs_float32, _normalize_rows
from backend.services.training.types import DEFAULT_MEMORIZATION_THRESHOLD

VECTOR_BYTES = content_grouping.VECTOR_BYTES  # 1536
DIM = VECTOR_BYTES // 2  # 768
_MIB = float(1024 * 1024)
_PARITY_TOL = 1e-5
_DEFAULT_SCALES = "10000,100000,500000"
_DEFAULT_SAMPLES = 200
_DEFAULT_LEGACY_MAX = 100_000
_DEFAULT_SEED = 42


@dataclass(frozen=True)
class BenchmarkConfig:
    """Shared benchmark execution parameters."""

    scales: list[int]
    samples: int = _DEFAULT_SAMPLES
    chunk_size: int = CORPUS_STREAM_CHUNK
    block_size: int = BLOCK_SIZE
    legacy_max: int = _DEFAULT_LEGACY_MAX
    sqlite: bool = False
    keep_db: bool = False
    seed: int = _DEFAULT_SEED
    threshold: float = DEFAULT_MEMORIZATION_THRESHOLD


@dataclass(frozen=True)
class BenchmarkRow:
    """Single measured scale/mode observation."""

    scale: int
    mode: str
    wall_s: float
    throughput_vec_s: float
    tracemalloc_peak_mb: float
    rss_start_mb: float
    rss_peak_mb: float
    rss_delta_mb: float
    corpus_total: int
    corpus_embedded: int
    flagged_samples: int
    seed_wall_s: float | None = None
    db_size_mb: float | None = None
    db_path: str | None = None


def _rss_bytes(proc: psutil.Process) -> int:
    return int(proc.memory_info().rss)


def _make_row(
    scale: int,
    mode: str,
    wall_s: float,
    tm_peak: int,
    rss_start: int,
    rss_peak: int,
    corpus_total: int,
    corpus_embedded: int,
    matches: Sequence[MemorizationMatch],
    *,
    seed_wall_s: float | None = None,
    db_size_mb: float | None = None,
    db_path: str | None = None,
) -> BenchmarkRow:
    return BenchmarkRow(
        scale=scale,
        mode=mode,
        wall_s=round(wall_s, 6),
        throughput_vec_s=round(scale / wall_s, 1) if wall_s > 0.0 else 0.0,
        tracemalloc_peak_mb=round(tm_peak / _MIB, 2),
        rss_start_mb=round(rss_start / _MIB, 2),
        rss_peak_mb=round(rss_peak / _MIB, 2),
        rss_delta_mb=round(max(0, rss_peak - rss_start) / _MIB, 2),
        corpus_total=corpus_total,
        corpus_embedded=corpus_embedded,
        flagged_samples=sum(1 for m in matches if m.nn_flagged),
        seed_wall_s=round(seed_wall_s, 4) if seed_wall_s is not None else None,
        db_size_mb=round(db_size_mb, 3) if db_size_mb is not None else None,
        db_path=db_path,
    )


def _generate_samples(num_samples: int, seed: int, *, dim: int = DIM) -> tuple[list[str], np.ndarray]:
    """Generate deterministic float16-quantized unit float32 sample embeddings."""
    rng = np.random.default_rng(seed)
    raw = rng.standard_normal((num_samples, dim), dtype=np.float32)
    norms = np.linalg.norm(raw, axis=1, keepdims=True)
    raw /= np.where(norms > 0.0, norms, 1.0)
    sample_vecs = raw.astype(np.float16).astype(np.float32)
    return [f"sample_{idx:05d}" for idx in range(num_samples)], sample_vecs


def _iter_synthetic_corpus_chunks(
    num_corpus: int,
    chunk_size: int,
    seed: int,
    *,
    planted_samples: np.ndarray | None = None,
    dim: int = DIM,
) -> Iterator[tuple[list[str], list[bytes]]]:
    """Stream-generate deterministic normalized float16 CLIP blob chunks on the fly.

    Plants up to 4 near-duplicate vectors at corpus indices `0..k-1` so parity
    checks exercise both flagged (`cos > threshold`) and unflagged matches.
    Never allocates more than one chunk at a time.
    """
    rng = np.random.default_rng(seed + 1)
    num_planted = 0
    if planted_samples is not None and planted_samples.shape[0] > 0:
        num_planted = min(4, int(planted_samples.shape[0]), num_corpus)

    for start in range(0, num_corpus, chunk_size):
        count = min(chunk_size, num_corpus - start)
        vecs = rng.standard_normal((count, dim), dtype=np.float32)
        norms = np.linalg.norm(vecs, axis=1, keepdims=True)
        vecs /= np.where(norms > 0.0, norms, 1.0)

        if start < num_planted:
            for global_idx in range(start, min(num_planted, start + count)):
                local_idx = global_idx - start
                blended = 0.97 * planted_samples[global_idx] + 0.243 * vecs[local_idx]
                b_norm = float(np.linalg.norm(blended))
                if b_norm > 0.0:
                    vecs[local_idx] = blended / b_norm

        f16 = vecs.astype(np.float16)
        del vecs, norms
        raw = f16.tobytes()
        del f16
        chunk_blobs = [raw[o : o + VECTOR_BYTES] for o in range(0, len(raw), VECTOR_BYTES)]
        del raw
        yield [f"img_{idx:07d}" for idx in range(start, start + count)], chunk_blobs


def _run_streaming_in_memory(
    scale: int,
    sample_ids: Sequence[str],
    sample_vectors: np.ndarray,
    cfg: BenchmarkConfig,
    proc: psutil.Process,
) -> tuple[BenchmarkRow, list[MemorizationMatch], np.ndarray | None]:
    """Benchmark `StreamingMemorizationAccumulator` with on-the-fly chunk generation."""
    gc.collect()
    rss_start = _rss_bytes(proc)
    rss_peak = rss_start
    tracemalloc.start()
    try:
        t_init = time.perf_counter()
        acc = StreamingMemorizationAccumulator(
            sample_ids, sample_vectors, threshold=cfg.threshold, block_size=cfg.block_size
        )
        match_wall = time.perf_counter() - t_init

        for chunk_ids, chunk_blobs in _iter_synthetic_corpus_chunks(
            scale, cfg.chunk_size, cfg.seed, planted_samples=sample_vectors
        ):
            t0 = time.perf_counter()
            acc.add_blob_chunk(chunk_ids, chunk_blobs)
            match_wall += time.perf_counter() - t0
            del chunk_ids, chunk_blobs
            rss_peak = max(rss_peak, _rss_bytes(proc))

        t_fin = time.perf_counter()
        matches, centroid, corpus_embedded = acc.finalize()
        match_wall += time.perf_counter() - t_fin

        rss_peak = max(rss_peak, _rss_bytes(proc))
        _, tm_peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    row = _make_row(
        scale, "streaming", match_wall, tm_peak, rss_start, rss_peak,
        scale, corpus_embedded, matches,
    )
    return row, matches, centroid


def _legacy_matmul_and_centroid(
    sample_ids: Sequence[str],
    sample_vectors: np.ndarray,
    corpus_ids: list[str],
    corpus_vectors: np.ndarray,
    cfg: BenchmarkConfig,
    sample_rss: Any,
) -> tuple[list[MemorizationMatch], np.ndarray | None]:
    """Reproduce pre-refactor full-matrix `_normalize_rows` + matmul + second `_normalize_rows`."""
    s_mat, s_valid = _normalize_rows(sample_vectors)
    c_mat, c_valid = _normalize_rows(corpus_vectors)
    sample_rss()

    valid_idx = np.flatnonzero(c_valid)
    num_samples = len(sample_ids)
    best_scores = np.full(num_samples, -np.inf, dtype=np.float32)
    if not s_valid.all():
        best_scores[~s_valid] = np.inf
    best_ids: list[str | None] = [None] * num_samples

    if valid_idx.size > 0 and bool(s_valid.any()):
        if valid_idx.size == c_mat.shape[0]:
            v_mat, v_ids = c_mat, corpus_ids
        else:
            v_mat = c_mat[valid_idx]
            v_ids = [corpus_ids[int(i)] for i in valid_idx.tolist()]

        blk = cfg.block_size
        for j0 in range(0, v_mat.shape[0], blk):
            j1 = min(j0 + blk, v_mat.shape[0])
            c_tile_t, c_tile_ids = v_mat[j0:j1].T, v_ids[j0:j1]
            for i0 in range(0, num_samples, blk):
                i1 = min(i0 + blk, num_samples)
                sims = s_mat[i0:i1] @ c_tile_t
                local_arg = np.argmax(sims, axis=1)
                local_max = sims[np.arange(i1 - i0), local_arg]
                cur_best = best_scores[i0:i1]
                better = local_max > cur_best
                tied = (local_max == cur_best) & np.isfinite(local_max)
                candidates = np.flatnonzero(better | tied)
                if candidates.size == 0:
                    continue
                cand_ties = sims[candidates] == local_max[candidates][:, None]
                tie_counts = cand_ties.sum(axis=1)
                for c_idx, r in enumerate(candidates.tolist()):
                    g_idx = i0 + r
                    if tie_counts[c_idx] == 1:
                        winner_id = c_tile_ids[int(local_arg[r])]
                    else:
                        winner_id = min(
                            c_tile_ids[int(col)] for col in np.flatnonzero(cand_ties[c_idx]).tolist()
                        )
                    if better[r]:
                        best_scores[g_idx] = local_max[r]
                        best_ids[g_idx] = winner_id
                    elif best_ids[g_idx] is None or winner_id < best_ids[g_idx]:
                        best_ids[g_idx] = winner_id
        sample_rss()
        del v_mat
    del c_mat, c_valid

    # Pre-refactor `trajectories.py` normalized the full corpus matrix a second time for centroid.
    c_mat2, c_valid2 = _normalize_rows(corpus_vectors)
    sample_rss()
    corpus_centroid: np.ndarray | None = None
    if bool(c_valid2.any()):
        src = c_mat2 if c_valid2.all() else c_mat2[c_valid2]
        raw_centroid = src.mean(axis=0, dtype=np.float64).astype(np.float32)
        c_norm = float(np.linalg.norm(raw_centroid))
        if math.isfinite(c_norm) and c_norm > 0.0:
            corpus_centroid = raw_centroid / c_norm
    del c_mat2, c_valid2

    matches: list[MemorizationMatch] = []
    for idx, sid in enumerate(sample_ids):
        best_id = best_ids[idx]
        if not s_valid[idx] or best_id is None:
            matches.append(MemorizationMatch(str(sid), None, None, False))
        else:
            cos = round(float(np.clip(best_scores[idx], -1.0, 1.0)), _COSINE_DECIMALS)
            matches.append(MemorizationMatch(str(sid), best_id, cos, bool(cos > cfg.threshold)))
    return matches, corpus_centroid


def _run_legacy_baseline(
    scale: int,
    sample_ids: Sequence[str],
    sample_vectors: np.ndarray,
    cfg: BenchmarkConfig,
    proc: psutil.Process,
) -> tuple[BenchmarkRow, list[MemorizationMatch], np.ndarray | None]:
    """Measure the pre-refactor full-corpus memory and timing baseline."""
    gc.collect()
    rss_start = _rss_bytes(proc)
    rss_peak = rss_start

    def _sample_rss() -> None:
        nonlocal rss_peak
        rss_peak = max(rss_peak, _rss_bytes(proc))

    tracemalloc.start()
    try:
        # Phase A: materialize all 1,536-byte blobs in RAM like `resolve_memorization_corpus`.
        corpus_ids: list[str] = []
        corpus_blobs: list[bytes] = []
        for chunk_ids, chunk_blobs in _iter_synthetic_corpus_chunks(
            scale, cfg.chunk_size, cfg.seed, planted_samples=sample_vectors
        ):
            corpus_ids.extend(chunk_ids)
            corpus_blobs.extend(chunk_blobs)
            _sample_rss()

        # Phase B: time decode + full `_normalize_rows` + matmul + second `_normalize_rows`.
        t0 = time.perf_counter()
        corpus_vectors = _decode_blobs_float32(corpus_blobs)
        _sample_rss()
        corpus_blobs.clear()
        del corpus_blobs

        matches, centroid = _legacy_matmul_and_centroid(
            sample_ids, sample_vectors, corpus_ids, corpus_vectors, cfg, _sample_rss
        )
        wall_s = time.perf_counter() - t0
        del corpus_vectors, corpus_ids
        _sample_rss()
        _, tm_peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    row = _make_row(
        scale, "legacy", wall_s, tm_peak, rss_start, rss_peak,
        scale, scale, matches,
    )
    return row, matches, centroid


async def _run_sqlite_streaming_async(
    scale: int,
    sample_ids: Sequence[str],
    sample_vectors: np.ndarray,
    cfg: BenchmarkConfig,
    proc: psutil.Process,
) -> tuple[BenchmarkRow, list[MemorizationMatch], np.ndarray | None]:
    """Seed a throwaway SQLite DB and benchmark `match_memorization_corpus_streaming` (`live`)."""
    tmp_dir = Path(tempfile.mkdtemp(prefix="crucible_bench_mem_"))
    db_path = tmp_dir / f"bench_mem_{scale}.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_path.as_posix()}",
        connect_args={"check_same_thread": False},
        echo=False,
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _set_pragmas(dbapi_conn: Any, _record: Any) -> None:
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.close()

    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        t_seed0 = time.perf_counter()
        async with engine.begin() as conn:
            await conn.execute(text("PRAGMA journal_mode=WAL"))
            await conn.run_sync(Base.metadata.create_all)

        dataset_id, run_id, now = f"ds-bench-{scale}", f"run-bench-{scale}", utcnow()
        async with session_factory() as db:
            db.add_all([
                Dataset(
                    id=dataset_id, name=f"bench-mem-{scale}",
                    folder_path=str(tmp_dir / "dataset"), image_count=scale,
                ),
                TrainingRun(
                    id=run_id, dataset_id=dataset_id, name=f"bench-run-{scale}",
                    trainer="aitoolkit", status="completed",
                ),
            ])
            await db.commit()

        # Stream-insert image rows in chunks via SQLAlchemy Core so seeding stays constant-RAM.
        images_table = Image.__table__
        async with engine.begin() as conn:
            for chunk_ids, chunk_blobs in _iter_synthetic_corpus_chunks(
                scale, cfg.chunk_size, cfg.seed, planted_samples=sample_vectors
            ):
                rows = [
                    {
                        "id": img_id, "dataset_id": dataset_id, "filename": f"{img_id}.png",
                        "original_filename": f"{img_id}.png", "subfolder": "",
                        "file_path": f"/bench/{img_id}.png", "is_auto_named": False,
                        "created_at": now, "updated_at": now, "clip_embedding": blob,
                        "quality_flags": {}, "scores_stale": False,
                        "caption_text": "", "caption_style": "", "captioned_by": "",
                    }
                    for img_id, blob in zip(chunk_ids, chunk_blobs)
                ]
                await conn.execute(images_table.insert(), rows)
                del rows, chunk_ids, chunk_blobs

        # Checkpoint WAL outside the write transaction so steady-state reads and file size reflect data.
        async with engine.connect() as conn:
            auto_conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
            await auto_conn.execute(text("PRAGMA wal_checkpoint(TRUNCATE)"))

        seed_wall_s = time.perf_counter() - t_seed0
        db_size_mb = db_path.stat().st_size / _MIB if db_path.exists() else 0.0

        gc.collect()
        rss_start = _rss_bytes(proc)
        rss_peak = rss_start

        def _on_chunk(_processed: int, _total: int | None) -> None:
            nonlocal rss_peak
            rss_peak = max(rss_peak, _rss_bytes(proc))

        tracemalloc.start()
        try:
            async with session_factory() as db:
                tr_run_obj = await db.get(TrainingRun, run_id)
                assert tr_run_obj is not None
                t0 = time.perf_counter()
                source, corpus_total, corpus_embedded, matches, centroid = (
                    await match_memorization_corpus_streaming(
                        db, tr_run_obj, sample_ids, sample_vectors,
                        threshold=cfg.threshold, block_size=cfg.block_size,
                        chunk_size=cfg.chunk_size, on_chunk=_on_chunk,
                    )
                )
                wall_s = time.perf_counter() - t0
                if source != "live":
                    raise RuntimeError(f"Expected live corpus_source, got {source!r}")
            rss_peak = max(rss_peak, _rss_bytes(proc))
            _, tm_peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
    finally:
        await engine.dispose()
        if not cfg.keep_db:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    row = _make_row(
        scale, "sqlite_streaming", wall_s, tm_peak, rss_start, rss_peak,
        corpus_total, corpus_embedded, matches,
        seed_wall_s=seed_wall_s, db_size_mb=db_size_mb,
        db_path=str(db_path) if cfg.keep_db else None,
    )
    return row, matches, centroid


def _check_parity(
    comparison: str,
    scale: int,
    lhs_matches: Sequence[MemorizationMatch],
    lhs_centroid: np.ndarray | None,
    rhs_matches: Sequence[MemorizationMatch],
    rhs_centroid: np.ndarray | None,
    *,
    tol: float = _PARITY_TOL,
) -> dict[str, Any]:
    """Compare matches and corpus centroid between two runs within `tol`."""
    mismatches: list[str] = []
    max_cos_diff = 0.0

    if len(lhs_matches) != len(rhs_matches):
        mismatches.append(f"match count {len(lhs_matches)} != {len(rhs_matches)}")
    else:
        for lhs, rhs in zip(lhs_matches, rhs_matches):
            if lhs.sample_id != rhs.sample_id:
                mismatches.append(f"sample_id {lhs.sample_id!r} != {rhs.sample_id!r}")
                continue
            if lhs.nn_image_id != rhs.nn_image_id:
                mismatches.append(f"{lhs.sample_id}: nn_image_id {lhs.nn_image_id!r} != {rhs.nn_image_id!r}")
            if lhs.nn_flagged != rhs.nn_flagged:
                mismatches.append(f"{lhs.sample_id}: nn_flagged {lhs.nn_flagged} != {rhs.nn_flagged}")
            if (lhs.nn_cosine is None) != (rhs.nn_cosine is None):
                mismatches.append(f"{lhs.sample_id}: nn_cosine {lhs.nn_cosine} != {rhs.nn_cosine}")
            elif lhs.nn_cosine is not None and rhs.nn_cosine is not None:
                diff = abs(lhs.nn_cosine - rhs.nn_cosine)
                max_cos_diff = max(max_cos_diff, diff)
                if diff > tol:
                    mismatches.append(f"{lhs.sample_id}: nn_cosine diff {diff:.2e} > {tol:.1e}")

    max_centroid_diff: float | None = None
    if (lhs_centroid is None) != (rhs_centroid is None):
        mismatches.append("corpus_centroid presence mismatch")
    elif lhs_centroid is not None and rhs_centroid is not None:
        if lhs_centroid.shape != rhs_centroid.shape:
            mismatches.append(f"corpus_centroid shape {lhs_centroid.shape} != {rhs_centroid.shape}")
        else:
            max_centroid_diff = float(np.max(np.abs(lhs_centroid - rhs_centroid)))
            if max_centroid_diff > tol:
                mismatches.append(f"corpus_centroid max diff {max_centroid_diff:.2e} > {tol:.1e}")

    return {
        "comparison": comparison,
        "scale": scale,
        "passed": len(mismatches) == 0,
        "max_cosine_diff": max_cos_diff,
        "max_centroid_diff": max_centroid_diff,
        "mismatches": mismatches[:20],
    }


def run_benchmark(
    *,
    scales: Sequence[int],
    samples: int = _DEFAULT_SAMPLES,
    chunk_size: int = CORPUS_STREAM_CHUNK,
    block_size: int = BLOCK_SIZE,
    legacy_max: int = _DEFAULT_LEGACY_MAX,
    sqlite: bool = False,
    keep_db: bool = False,
    seed: int = _DEFAULT_SEED,
    threshold: float = DEFAULT_MEMORIZATION_THRESHOLD,
) -> dict[str, Any]:
    """Execute the configured benchmark matrix and return a JSON-serializable report."""
    ordered_scales = [int(s) for s in scales]
    if not ordered_scales or any(s <= 0 for s in ordered_scales):
        raise ValueError(f"scales must be positive integers, got {ordered_scales!r}")
    if samples <= 0 or chunk_size <= 0 or block_size <= 0 or legacy_max < 0:
        raise ValueError("samples, chunk_size, block_size must be > 0 and legacy_max >= 0")

    cfg = BenchmarkConfig(
        scales=ordered_scales, samples=samples, chunk_size=chunk_size,
        block_size=block_size, legacy_max=legacy_max, sqlite=sqlite,
        keep_db=keep_db, seed=seed, threshold=threshold,
    )
    proc = psutil.Process(os.getpid())
    sample_ids, sample_vectors = _generate_samples(cfg.samples, cfg.seed)

    rows: list[BenchmarkRow] = []
    parity_checks: list[dict[str, Any]] = []
    smallest_both = min((s for s in ordered_scales if s <= cfg.legacy_max), default=None)
    smallest_sqlite = min(ordered_scales) if cfg.sqlite else None

    for scale in ordered_scales:
        s_row, s_matches, s_centroid = _run_streaming_in_memory(
            scale, sample_ids, sample_vectors, cfg, proc
        )
        rows.append(s_row)

        if scale <= cfg.legacy_max:
            l_row, l_matches, l_centroid = _run_legacy_baseline(
                scale, sample_ids, sample_vectors, cfg, proc
            )
            rows.append(l_row)
            if scale == smallest_both:
                parity_checks.append(
                    _check_parity("streaming_vs_legacy", scale, s_matches, s_centroid, l_matches, l_centroid)
                )
            del l_matches, l_centroid
            gc.collect()

        if cfg.sqlite:
            q_row, q_matches, q_centroid = asyncio.run(
                _run_sqlite_streaming_async(scale, sample_ids, sample_vectors, cfg, proc)
            )
            rows.append(q_row)
            if scale == smallest_sqlite:
                parity_checks.append(
                    _check_parity("sqlite_vs_streaming", scale, q_matches, q_centroid, s_matches, s_centroid)
                )
            del q_matches, q_centroid
            gc.collect()

        del s_matches, s_centroid
        gc.collect()

    return {
        "config": {**asdict(cfg), "dim": DIM},
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "numpy": np.__version__,
            "cpu_count": os.cpu_count(),
        },
        "results": [asdict(r) for r in rows],
        "parity": {
            "checked": len(parity_checks) > 0,
            "passed": all(c["passed"] for c in parity_checks),
            "checks": parity_checks,
        },
    }


def format_report_table(report: dict[str, Any]) -> str:
    """Format a benchmark report as an aligned markdown table + parity summary."""
    cfg = report["config"]
    lines = [
        "CLIP Memorization Scale Benchmark",
        (
            f"Config: samples={cfg['samples']}, dim={cfg['dim']}, "
            f"chunk_size={cfg['chunk_size']}, block_size={cfg['block_size']}, "
            f"legacy_max={cfg['legacy_max']:,}, sqlite={cfg['sqlite']}, seed={cfg['seed']}"
        ),
        "",
        "|     Scale | Mode             |  Wall (s) |     Vec/s | Tracemalloc (MB) | RSS Delta (MB) | RSS Peak (MB) | Flagged |",
        "|----------:|:-----------------|----------:|----------:|-----------------:|---------------:|--------------:|--------:|",
    ]
    sqlite_notes: list[str] = []
    for row in report["results"]:
        lines.append(
            f"| {row['scale']:>9,} | {row['mode']:<16} | {row['wall_s']:>9.4f} | "
            f"{row['throughput_vec_s']:>9,.0f} | {row['tracemalloc_peak_mb']:>16.2f} | "
            f"{row['rss_delta_mb']:>14.2f} | {row['rss_peak_mb']:>13.2f} | "
            f"{row['flagged_samples']:>7d} |"
        )
        if row["mode"] == "sqlite_streaming":
            note = (
                f"SQLite (scale={row['scale']:,}): seed={row['seed_wall_s']:.2f}s, "
                f"db_size={row['db_size_mb']:.3f} MB"
            )
            if row.get("db_path"):
                note += f", kept={row['db_path']}"
            sqlite_notes.append(note)

    if sqlite_notes:
        lines.append("")
        lines.extend(sqlite_notes)

    parity = report["parity"]
    lines.append("")
    if not parity["checked"]:
        lines.append("Parity: SKIPPED (no scale <= legacy_max and sqlite=False)")
    else:
        status = "PASS" if parity["passed"] else "FAIL"
        details = []
        for chk in parity["checks"]:
            c_val = chk["max_centroid_diff"]
            c_diff = "n/a" if c_val is None else f"{c_val:.2e}"
            details.append(
                f"{chk['comparison']}@{chk['scale']:,} "
                f"(max_cos_diff={chk['max_cosine_diff']:.2e}, max_centroid_diff={c_diff})"
            )
        lines.append(f"Parity: {status} — {'; '.join(details)}")
        for chk in parity["checks"]:
            for msg in chk["mismatches"]:
                lines.append(f"  MISMATCH [{chk['comparison']}]: {msg}")

    return "\n".join(lines)


def _parse_scales(raw: str) -> list[int]:
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    if not parts:
        raise argparse.ArgumentTypeError("--scales must contain at least one positive integer")
    scales: list[int] = []
    for part in parts:
        try:
            val = int(part)
        except ValueError as exc:
            raise argparse.ArgumentTypeError(f"Invalid scale {part!r}: must be int") from exc
        if val <= 0:
            raise argparse.ArgumentTypeError(f"Invalid scale {val}: must be > 0")
        scales.append(val)
    return scales


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Benchmark CLIP memorization streaming vs legacy matching and optional SQLite.",
    )
    parser.add_argument("--scales", type=_parse_scales, default=_parse_scales(_DEFAULT_SCALES),
                        help=f"Comma-separated corpus sizes (default: {_DEFAULT_SCALES}).")
    parser.add_argument("--samples", type=int, default=_DEFAULT_SAMPLES,
                        help=f"Number of generated sample embeddings (default: {_DEFAULT_SAMPLES}).")
    parser.add_argument("--chunk-size", type=int, default=CORPUS_STREAM_CHUNK,
                        help=f"Corpus streaming chunk size (default: {CORPUS_STREAM_CHUNK}).")
    parser.add_argument("--block-size", type=int, default=BLOCK_SIZE,
                        help=f"Matmul tile block size (default: {BLOCK_SIZE}).")
    parser.add_argument("--legacy-max", type=int, default=_DEFAULT_LEGACY_MAX,
                        help=f"Skip legacy full-matrix baseline above this scale (default: {_DEFAULT_LEGACY_MAX}).")
    parser.add_argument("--sqlite", action="store_true",
                        help="Seed a throwaway SQLite DB and benchmark live match_memorization_corpus_streaming.")
    parser.add_argument("--keep-db", action="store_true",
                        help="Keep the temporary SQLite DB directory when --sqlite is set.")
    parser.add_argument("--json", dest="json_path", type=Path, default=None,
                        help="Optional output path for JSON benchmark report (do not commit output files).")
    parser.add_argument("--seed", type=int, default=_DEFAULT_SEED,
                        help=f"Deterministic RNG seed (default: {_DEFAULT_SEED}).")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    report = run_benchmark(
        scales=args.scales, samples=args.samples, chunk_size=args.chunk_size,
        block_size=args.block_size, legacy_max=args.legacy_max,
        sqlite=args.sqlite, keep_db=args.keep_db, seed=args.seed,
    )
    print(format_report_table(report))

    if args.json_path is not None:
        args.json_path.parent.mkdir(parents=True, exist_ok=True)
        args.json_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    if not report["parity"]["passed"]:
        print("ERROR: streaming vs baseline parity check failed.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
