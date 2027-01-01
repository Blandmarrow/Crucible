"""CLIP nearest-neighbor memorization check for LoRA training samples (M14-02).

Compares copied training sample embeddings (`TrainingSample.clip_embedding`) against
the linked training corpus (`Image.clip_embedding`) using chunked float32 cosine
similarity over L2-normalized CLIP ViT-L/14 vectors (768 float16s = 1536 bytes).

Design invariants:
- **Torch-free at module import time:** `backend.ml.aesthetic_scorer` and
  `backend.ml.model_manager` are imported lazily inside `_embed_missing_samples` only,
  keeping CI torch-free and passing `test_gpu_executor_guard.py` and
  `test_router_import_guard.py`.
- **Single GPU thread & model leases:** sample embedding loads `"aesthetic"` via
  `model_manager.load_aesthetic(...)`, acquires `model_manager.lease(entry)` with no
  intervening `await`, and delegates to `extract_clip_embeddings_batch`.
- **M14-02 corpus precedence:** linked `DatasetExport.image_ids` -> linked
  `DatasetVersion` present `VersionImageState.image_id` rows -> live dataset `Image`
  rows. Strict `cos > threshold` (default `0.92`) flags potential memorization.
"""
from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from backend.database import utcnow
from backend.models import (
    BackgroundJob, Dataset, DatasetExport, DatasetVersion,
    Image, TrainingCheckpoint, TrainingRun, TrainingSample, VersionImageState,
)
from backend.services.training import storage
from backend.services.training.sample_scoring import (
    compute_and_persist_trajectories,
    detect_raced_additions,
    score_samples_laion_cpu_optional,
    score_samples_v2_5_gpu,
)
from backend.services.training.trajectories import (
    _DECODE_SLICE,
    _decode_blobs_float32,
    _is_valid_blob,
    _normalize_rows,
)
from backend.services.training.types import DEFAULT_MEMORIZATION_THRESHOLD
from backend.utils import chunked
from backend.workers.job_queue import job_queue
from backend.workers.progress import broadcaster

logger = logging.getLogger(__name__)

MEMORIZATION_JOB_TYPE = "training_memorization"
BLOCK_SIZE = 1024
# 6 decimal places exceeds float16 CLIP precision (~1e-3) while eliminating float32
# binary rounding noise at decimal boundaries like 0.92 (float32(0.92) > 0.92).
_COSINE_DECIMALS = 6

__all__ = [
    "BLOCK_SIZE",
    "DEFAULT_MEMORIZATION_THRESHOLD",
    "MEMORIZATION_JOB_TYPE",
    "MemorizationMatch",
    "_DECODE_SLICE",
    "_decode_blobs_float32",
    "_embed_missing_samples",
    "_is_valid_blob",
    "_normalize_rows",
    "compute_memorization_sync",
    "enqueue_memorization_check",
    "resolve_memorization_corpus",
    "run_memorization_check_job",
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


def _match_blobs_sync(
    sample_ids: Sequence[str],
    sample_blobs: Sequence[bytes],
    corpus_ids: Sequence[str],
    corpus_blobs: Sequence[bytes],
    *,
    threshold: float = DEFAULT_MEMORIZATION_THRESHOLD,
    block_size: int = BLOCK_SIZE,
) -> list[MemorizationMatch]:
    """Decode float16 CLIP blobs and run `compute_memorization_sync` on CPU."""
    return compute_memorization_sync(
        sample_ids,
        _decode_blobs_float32(sample_blobs),
        corpus_ids,
        _decode_blobs_float32(corpus_blobs),
        threshold=threshold,
        block_size=block_size,
    )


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


async def _emit_progress(
    job_id: str | None, dataset_id: str, *, done: int, total: int, percent: float, message: str
) -> None:
    if not job_id:
        return
    await broadcaster.emit(job_id, {
        "type": "progress",
        "job_id": job_id,
        "job_type": MEMORIZATION_JOB_TYPE,
        "dataset_id": dataset_id,
        "status": "running",
        "done": done,
        "total": total,
        "percent": round(max(0.0, min(percent, 100.0)), 1),
        "message": message,
    })


async def _embed_missing_samples(
    db: AsyncSession,
    run: TrainingRun,
    dataset_folder: Path,
    samples: list[TrainingSample],
    *,
    job_id: str | None = None,
    force_reembed: bool = False,
) -> tuple[int, int]:
    """Extract and persist CLIP ViT-L/14 embeddings for unembedded training samples.

    Lazily imports `aesthetic_scorer` and `model_manager` so this module stays
    torch-free at import time, leases `"aesthetic"` immediately after loading, and
    safely skips missing or out-of-tree files. Returns `(embedded_count, failed_count)`.
    """
    targets = [s for s in samples if force_reembed or not _is_valid_blob(s.clip_embedding)]
    if not targets:
        return (0, 0)

    valid_samples: list[TrainingSample] = []
    valid_paths: list[str] = []
    snapshots: list[tuple[str, str, str, int | None]] = []
    failed_count = 0

    for sample in targets:
        try:
            resolved = storage.resolve_sample_path(dataset_folder, sample.rel_path)
        except (HTTPException, ValueError, OSError):
            logger.warning("training.memorization: refusing out-of-tree path for sample %s: %r", sample.id, sample.rel_path)
            failed_count += 1
            continue
        if not resolved.is_file():
            logger.warning("training.memorization: sample image missing for sample %s: %s", sample.id, resolved)
            failed_count += 1
            continue
        valid_samples.append(sample)
        valid_paths.append(str(resolved))
        snapshots.append((sample.id, sample.rel_path, sample.source_filename, sample.source_mtime_ns))

    if not valid_samples:
        return (0, failed_count)

    # Lazy ML imports keep `memorization.py` torch-free at module import time.
    from backend.ml.aesthetic_scorer import extract_clip_embeddings_batch
    from backend.ml.model_manager import ModelInUseError, model_manager
    from backend.services.threshold_service import get_thresholds

    auto_unload = bool((await get_thresholds(db)).auto_unload_after_scoring)
    loop = asyncio.get_running_loop()

    async def _progress(done: int) -> None:
        pct = min(done / max(len(valid_paths), 1), 1.0) * 75.0
        await _emit_progress(
            job_id, run.dataset_id, done=done, total=len(valid_paths), percent=pct,
            message=f"Embedding training samples {done:,}/{len(valid_paths):,}",
        )

    entry = None
    blobs: list[bytes | None] = []
    try:
        entry = await model_manager.load_aesthetic(job_id=job_id, loop=loop, dataset_id=run.dataset_id)
        with model_manager.lease(entry):
            blobs = await extract_clip_embeddings_batch(
                valid_paths, entry.model, job_id=job_id, progress=_progress if job_id else None,
            )
    finally:
        if auto_unload and entry is not None:
            entry = None
            try:
                await model_manager.unload("aesthetic")
            except ModelInUseError:
                logger.info("Auto-unload after memorization: aesthetic leased elsewhere (job %s)", job_id)
            except Exception:
                logger.exception("Auto-unload of aesthetic failed after memorization (job %s)", job_id)

    embedded_count = 0
    for (snap_id, snap_rel, snap_fname, snap_mtime), blob in zip(snapshots, blobs):
        if not _is_valid_blob(blob):
            failed_count += 1
            continue
        mtime_cond = (
            TrainingSample.source_mtime_ns.is_(None)
            if snap_mtime is None
            else TrainingSample.source_mtime_ns == snap_mtime
        )
        res = await db.execute(
            update(TrainingSample)
            .where(
                TrainingSample.id == snap_id,
                TrainingSample.rel_path == snap_rel,
                TrainingSample.source_filename == snap_fname,
                mtime_cond,
            )
            .values(clip_embedding=bytes(blob))  # type: ignore[arg-type]
        )
        if (res.rowcount or 0) > 0:
            embedded_count += 1
        else:
            logger.info(
                "training.memorization: skipping stale embedding for sample %s (replaced or deleted during check)",
                snap_id,
            )

    if embedded_count > 0:
        await db.commit()
    db.expire_all()
    if job_id:
        job_queue.raise_if_cancelled(job_id)
    return (embedded_count, failed_count)


async def run_memorization_check_job(
    job_id: str,
    run_id: str,
    *,
    threshold: float = DEFAULT_MEMORIZATION_THRESHOLD,
    force_reembed: bool = False,
    score_aesthetic_v2_5: bool = False,
) -> None:
    """Background job body: embed missing training samples, match corpus, and update trajectories."""
    from backend.database import AsyncSessionLocal

    async with AsyncSessionLocal() as db:
        run = await db.get(TrainingRun, run_id)
        if run is None:
            raise ValueError(f"Training run {run_id} not found")
        dataset = await db.get(Dataset, run.dataset_id)
        if dataset is None:
            raise ValueError(f"Dataset {run.dataset_id} not found")
        dataset_folder = Path(dataset.folder_path)

        samples = list(
            (
                await db.execute(
                    select(TrainingSample)
                    .options(undefer(TrainingSample.clip_embedding))
                    .where(TrainingSample.run_id == run_id)
                    .order_by(TrainingSample.step, TrainingSample.prompt_index, TrainingSample.id)
                )
            ).scalars().all()
        )
        total_samples = len(samples)

        job_queue.raise_if_cancelled(job_id)
        await _emit_progress(
            job_id, run.dataset_id, done=0, total=total_samples, percent=0.0,
            message=f"Checking {total_samples:,} training sample(s)...",
        )

        newly_embedded, embed_failed = await _embed_missing_samples(
            db, run, dataset_folder, samples, job_id=job_id, force_reembed=force_reembed,
        )

        job_queue.raise_if_cancelled(job_id)
        db.expire_all()
        run = await db.get(TrainingRun, run_id)
        if run is None:
            raise ValueError(f"Training run {run_id} not found")

        samples = list(
            (
                await db.execute(
                    select(TrainingSample)
                    .options(undefer(TrainingSample.clip_embedding))
                    .where(TrainingSample.run_id == run_id)
                    .order_by(TrainingSample.step, TrainingSample.prompt_index, TrainingSample.id)
                )
            ).scalars().all()
        )
        all_ckpt_steps = list(
            (
                await db.execute(
                    select(TrainingCheckpoint.step)
                    .where(TrainingCheckpoint.run_id == run_id)
                    .order_by(TrainingCheckpoint.step.asc())
                )
            ).scalars().all()
        )
        total_samples = len(samples)

        await _emit_progress(
            job_id, run.dataset_id, done=total_samples, total=total_samples, percent=80.0,
            message="Comparing training samples against training corpus...",
        )

        valid_samples: list[TrainingSample] = []
        sample_ids: list[str] = []
        sample_blobs: list[bytes] = []
        unembedded_samples: list[TrainingSample] = []
        sample_snaps: dict[str, tuple[str, str, int | None]] = {}
        for sample in samples:
            sample_snaps[sample.id] = (sample.rel_path, sample.source_filename, sample.source_mtime_ns)
            if _is_valid_blob(sample.clip_embedding):
                valid_samples.append(sample)
                sample_ids.append(sample.id)
                sample_blobs.append(bytes(sample.clip_embedding))  # type: ignore[arg-type]
            else:
                unembedded_samples.append(sample)

        if total_samples > 0 and not valid_samples:
            raise RuntimeError(
                f"Memorization check failed: none of the {total_samples} sample(s) could be embedded "
                f"({embed_failed} failed)"
            )

        corpus_source, corpus_total, corpus_ids, corpus_blobs = await resolve_memorization_corpus(db, run)

        loop = asyncio.get_running_loop()

        def _decode_and_match() -> tuple[np.ndarray, np.ndarray, list[MemorizationMatch]]:
            s_vecs = _decode_blobs_float32(sample_blobs)
            c_vecs = _decode_blobs_float32(corpus_blobs)
            m_list = compute_memorization_sync(
                sample_ids, s_vecs, corpus_ids, c_vecs, threshold=float(threshold),
            )
            return s_vecs, c_vecs, m_list

        sample_vectors, corpus_vectors, matches = await loop.run_in_executor(None, _decode_and_match)
        job_queue.raise_if_cancelled(job_id)

        laion_list = await score_samples_laion_cpu_optional(sample_vectors)
        laion_scores: dict[str, float] | None = (
            {
                sid: float(val)
                for sid, val in zip(sample_ids, laion_list)
                if val is not None and math.isfinite(float(val))
            }
            if laion_list is not None
            else None
        )

        v2_5_scores: dict[str, float] | None = None
        v2_5_failed = 0
        if score_aesthetic_v2_5 and valid_samples:
            async def _v2_5_progress(done: int, total: int) -> None:
                pct = 82.0 + min(done / max(total, 1), 1.0) * 15.0
                await _emit_progress(
                    job_id, run.dataset_id, done=done, total=total, percent=pct,
                    message=f"Scoring samples with Aesthetic V2.5 {done:,}/{total:,}",
                )

            v2_5_scores = await score_samples_v2_5_gpu(
                db, run, dataset_folder, valid_samples, job_id=job_id, progress=_v2_5_progress,
            )
            job_queue.raise_if_cancelled(job_id)
            v2_5_failed = max(0, len(valid_samples) - len(v2_5_scores))
            if not v2_5_scores:
                job_row = await db.get(BackgroundJob, job_id)
                if job_row is not None:
                    job_row.result_data = {
                        **(job_row.result_data or {}),
                        "run_id": run_id,
                        "v2_5_aesthetic_scored": 0,
                        "v2_5_aesthetic_failed": v2_5_failed,
                    }
                    await db.commit()
                raise RuntimeError(
                    f"Aesthetic V2.5 scoring failed: none of the {len(valid_samples)} sample(s) "
                    f"could be scored with Aesthetic V2.5 ({v2_5_failed} failed)"
                )

        def _sample_cond(sample_id: str, snap: tuple[str, str, int | None]):
            rel, fname, mtime = snap
            mtime_cond = (
                TrainingSample.source_mtime_ns.is_(None)
                if mtime is None
                else TrainingSample.source_mtime_ns == mtime
            )
            return (
                TrainingSample.id == sample_id,
                TrainingSample.rel_path == rel,
                TrainingSample.source_filename == fname,
                mtime_cond,
            )

        match_by_id = {m.sample_id: m for m in matches}
        checked_written = 0
        flagged_written = 0
        written_cosines: list[float] = []
        raced_steps: set[int] = set()
        for sample in valid_samples:
            match = match_by_id[sample.id]
            res = await db.execute(
                update(TrainingSample)
                .where(*_sample_cond(sample.id, sample_snaps[sample.id]))
                .values(nn_image_id=match.nn_image_id, nn_cosine=match.nn_cosine, nn_flagged=match.nn_flagged)
            )
            if (res.rowcount or 0) > 0:
                checked_written += 1
                if match.nn_flagged:
                    flagged_written += 1
                if match.nn_cosine is not None:
                    written_cosines.append(match.nn_cosine)
            else:
                raced_steps.add(sample.step)
        for sample in unembedded_samples:
            res = await db.execute(
                update(TrainingSample)
                .where(*_sample_cond(sample.id, sample_snaps[sample.id]))
                .values(nn_image_id=None, nn_cosine=None, nn_flagged=False)
            )
            if (res.rowcount or 0) == 0:
                raced_steps.add(sample.step)

        raced_steps.update(
            await detect_raced_additions(
                db,
                run_id,
                all_ckpt_steps,
                {s.id: s.step for s in samples},
            )
        )

        trajectories_updated, laion_aesthetic_scored, v2_5_aesthetic_scored = (
            await compute_and_persist_trajectories(
                db,
                run_id,
                valid_samples,
                {sid: m.nn_cosine for sid, m in match_by_id.items()},
                sample_vectors,
                corpus_vectors,
                all_ckpt_steps,
                raced_steps,
                laion_scores=laion_scores,
                v2_5_scores=v2_5_scores,
                clear_v2_5=bool(score_aesthetic_v2_5),
            )
        )

        max_cosine = max(written_cosines) if written_cosines else None
        corpus_embedded = len(corpus_ids)

        run.memorization_checked_at = utcnow()
        run.memorization_corpus_source = corpus_source
        run.memorization_corpus_count = corpus_total
        run.memorization_corpus_embedded = corpus_embedded
        run.memorization_threshold = float(threshold)
        run.memorization_flagged_count = flagged_written

        result_data: dict[str, Any] = {
            "run_id": run_id,
            "checked": checked_written,
            "flagged": flagged_written,
            "threshold": float(threshold),
            "corpus_source": corpus_source,
            "corpus_total": corpus_total,
            "corpus_embedded": corpus_embedded,
            "corpus_missing_embeddings": max(0, corpus_total - corpus_embedded),
            "samples_newly_embedded": newly_embedded,
            "samples_embed_failed": embed_failed,
            "max_cosine": max_cosine,
            "laion_aesthetic_scored": laion_aesthetic_scored,
            "v2_5_aesthetic_scored": v2_5_aesthetic_scored,
            "v2_5_aesthetic_failed": v2_5_failed,
            "trajectories_updated": trajectories_updated,
        }

        job_row = await db.get(BackgroundJob, job_id)
        if job_row is not None:
            job_row.total_items = total_samples
            job_row.done_items = total_samples
            job_row.result_data = result_data

        await db.commit()


async def enqueue_memorization_check(
    db: AsyncSession,
    run_id: str,
    *,
    threshold: float = DEFAULT_MEMORIZATION_THRESHOLD,
    force_reembed: bool = False,
    score_aesthetic_v2_5: bool = False,
    label: str | None = None,
) -> BackgroundJob:
    """Create a `training_memorization` `BackgroundJob` and enqueue it on `job_queue`."""
    if not math.isfinite(threshold) or threshold < 0.0 or threshold > 1.0:
        raise ValueError(f"threshold must be between 0.0 and 1.0, got {threshold!r}")

    run = await db.get(TrainingRun, run_id)
    if run is None:
        raise LookupError(f"Training run {run_id} not found")

    sample_count = int(
        (await db.execute(select(func.count(TrainingSample.id)).where(TrainingSample.run_id == run_id))).scalar()
        or 0
    )

    job_config: dict[str, Any] = {
        "training_run_id": run_id,
        "threshold": float(threshold),
        "force_reembed": bool(force_reembed),
    }
    if score_aesthetic_v2_5:
        job_config["score_aesthetic_v2_5"] = True

    job = BackgroundJob(
        job_type=MEMORIZATION_JOB_TYPE,
        dataset_id=run.dataset_id,
        label=(label or f"CLIP memorization check — {run.name}")[:200],
        total_items=sample_count,
        config=job_config,
    )
    db.add(job)
    await db.commit()

    await job_queue.enqueue(
        job,
        run_memorization_check_job,
        run_id=run_id,
        threshold=float(threshold),
        force_reembed=bool(force_reembed),
        score_aesthetic_v2_5=bool(score_aesthetic_v2_5),
    )
    return job
