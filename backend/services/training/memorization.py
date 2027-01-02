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
import time
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer
from sqlalchemy.orm.exc import StaleDataError

from backend.database import utcnow
from backend.models import (
    BackgroundJob, Dataset, TrainingRun, TrainingSample,
)
from backend.services.training import storage
from backend.services.training.memorization_matching import (
    BLOCK_SIZE,
    CORPUS_STREAM_CHUNK,
    MemorizationMatch,
    StreamingMemorizationAccumulator,
    compute_memorization_sync,
    match_memorization_corpus_streaming,
    resolve_memorization_corpus,
)
from backend.services.training.sample_scoring import (
    compute_and_persist_trajectories,
    detect_raced_additions,
    persist_v2_5_trajectories,
    score_samples_laion_cpu_optional,
    score_samples_v2_5_gpu,
)
from backend.services.training.sync import run_commit_lock
from backend.services.training.trajectories import (
    _DECODE_SLICE,
    _decode_blobs_float32,
    _is_valid_blob,
    _normalize_rows,
)
from backend.services.training.types import DEFAULT_MEMORIZATION_THRESHOLD
from backend.workers.job_queue import job_queue
from backend.workers.progress import broadcaster

logger = logging.getLogger(__name__)

MEMORIZATION_JOB_TYPE = "training_memorization"

__all__ = [
    "BLOCK_SIZE",
    "CORPUS_STREAM_CHUNK",
    "DEFAULT_MEMORIZATION_THRESHOLD",
    "MEMORIZATION_JOB_TYPE",
    "MemorizationMatch",
    "StreamingMemorizationAccumulator",
    "_DECODE_SLICE",
    "_decode_blobs_float32",
    "_embed_missing_samples",
    "_is_valid_blob",
    "_normalize_rows",
    "compute_memorization_sync",
    "enqueue_memorization_check",
    "match_memorization_corpus_streaming",
    "resolve_memorization_corpus",
    "run_memorization_check_job",
]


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
    ran_update = False
    for (snap_id, snap_rel, snap_fname, snap_mtime), blob in zip(snapshots, blobs):
        if not _is_valid_blob(blob):
            failed_count += 1
            continue
        mtime_cond = (
            TrainingSample.source_mtime_ns.is_(None)
            if snap_mtime is None
            else TrainingSample.source_mtime_ns == snap_mtime
        )
        ran_update = True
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

    if ran_update:
        await db.commit()
    db.expire_all()
    if job_id:
        job_queue.raise_if_cancelled(job_id)
    return (embedded_count, failed_count)


def _build_failure_summary(
    *,
    embed_failed: int,
    v2_5_failed: int,
    v2_5_total: int,
    v2_5_error: str | None = None,
) -> str | None:
    parts: list[str] = []
    if embed_failed > 0:
        parts.append(f"{embed_failed} sample(s) failed CLIP embedding")
    if v2_5_error:
        parts.append(f"Aesthetic V2.5 scoring failed: {v2_5_error}")
    elif v2_5_failed > 0:
        parts.append(f"{v2_5_failed}/{v2_5_total} sample(s) failed Aesthetic V2.5 scoring")
    return "; ".join(parts) if parts else None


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


async def _require_live_run(db: AsyncSession, run_id: str) -> TrainingRun:
    fresh = (
        await db.execute(
            select(TrainingRun)
            .where(TrainingRun.id == run_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if fresh is None:
        raise RuntimeError("Training run was deleted during the CLIP check")
    return fresh


async def _commit_or_deleted(db: AsyncSession) -> None:
    try:
        await db.commit()
    except StaleDataError as exc:
        await db.rollback()
        raise RuntimeError("Training run was deleted during the CLIP check") from exc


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
        run = await _require_live_run(db, run_id)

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
        sampled_steps = sorted({int(s.step) for s in samples})

        await _emit_progress(
            job_id, run.dataset_id, done=total_samples, total=total_samples, percent=75.0,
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

        loop = asyncio.get_running_loop()
        sample_vectors = await loop.run_in_executor(None, _decode_blobs_float32, sample_blobs)
        sample_blobs.clear()
        job_queue.raise_if_cancelled(job_id)

        last_emit = 0.0

        async def _on_corpus_chunk(processed: int, total: int | None) -> None:
            nonlocal last_emit
            job_queue.raise_if_cancelled(job_id)
            now = time.monotonic()
            if not (total is not None and processed >= total) and (now - last_emit) < 0.25:
                return
            last_emit = now
            if total is not None:
                pct = 75.0 + min(processed / max(total, 1), 1.0) * 7.0
                msg = f"Comparing against corpus {processed:,}/{total:,}..."
            else:
                pct = 75.0 + 6.5 * (processed / (processed + CORPUS_STREAM_CHUNK))
                msg = f"Comparing against corpus ({processed:,} images scanned)..."
            await _emit_progress(
                job_id, run.dataset_id, done=processed,
                total=total if total is not None else processed, percent=pct, message=msg,
            )

        corpus_source, corpus_total, corpus_embedded, matches, corpus_centroid = (
            await match_memorization_corpus_streaming(
                db, run, sample_ids, sample_vectors,
                threshold=float(threshold), on_chunk=_on_corpus_chunk,
            )
        )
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
        known_sample_steps = {s.id: s.step for s in samples}
        match_by_id = {m.sample_id: m for m in matches}

        # Phase 3: commit CLIP match + CLIP/LAION trajectories first (before optional
        # V2.5 GPU scoring) so a V2.5 load/OOM failure never discards finished CLIP work.
        async with run_commit_lock(run_id):
            run = await _require_live_run(db, run_id)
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

            raced_steps.update(await detect_raced_additions(db, run_id, known_sample_steps))

            trajectories_updated, laion_aesthetic_scored, _ = await compute_and_persist_trajectories(
                db,
                run_id,
                valid_samples,
                {sid: m.nn_cosine for sid, m in match_by_id.items()},
                sample_vectors,
                corpus_vectors=None,
                sampled_steps=sampled_steps,
                raced_steps=raced_steps,
                corpus_centroid=corpus_centroid,
                laion_scores=laion_scores,
                v2_5_scores=None,
                clear_laion=(laion_scores is not None),
                clear_v2_5=False,
            )

            max_cosine = max(written_cosines) if written_cosines else None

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
                "v2_5_aesthetic_scored": 0,
                "v2_5_aesthetic_failed": 0,
                "trajectories_updated": trajectories_updated,
            }
            if embed_failed > 0:
                result_data["failed_count"] = embed_failed
                result_data["failure_summary"] = _build_failure_summary(
                    embed_failed=embed_failed, v2_5_failed=0, v2_5_total=0,
                )

            job_row = await db.get(BackgroundJob, job_id)
            if job_row is not None:
                job_row.total_items = total_samples
                job_row.done_items = total_samples
                job_row.result_data = result_data

            await _commit_or_deleted(db)

        # Release CLIP sample vectors and centroid before optional GPU V2.5 scoring.
        del sample_vectors, corpus_centroid

        # Phase 4–5: optional GPU Aesthetic V2.5 pass after CLIP results are safely committed.
        if score_aesthetic_v2_5 and valid_samples:
            job_queue.raise_if_cancelled(job_id)

            async def _v2_5_progress(done: int, total: int) -> None:
                pct = 82.0 + min(done / max(total, 1), 1.0) * 15.0
                await _emit_progress(
                    job_id, run.dataset_id, done=done, total=total, percent=pct,
                    message=f"Scoring samples with Aesthetic V2.5 {done:,}/{total:,}",
                )

            v2_5_scores: dict[str, float] = {}
            v2_5_error: str | None = None
            try:
                v2_5_scores = await score_samples_v2_5_gpu(
                    db, run, dataset_folder, valid_samples, job_id=job_id, progress=_v2_5_progress,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(
                    "training.memorization: Aesthetic V2.5 pass failed for run %s (job %s); keeping CLIP results",
                    run_id,
                    job_id,
                    exc_info=True,
                )
                raw_err = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
                v2_5_error = raw_err[:200]
            job_queue.raise_if_cancelled(job_id)
            v2_5_failed = max(0, len(valid_samples) - len(v2_5_scores))

            async with run_commit_lock(run_id):
                await _require_live_run(db, run_id)
                v2_5_raced = set(raced_steps)
                live_snaps = {
                    sid: (rel, fname, mtime)
                    for sid, rel, fname, mtime in (
                        await db.execute(
                            select(
                                TrainingSample.id,
                                TrainingSample.rel_path,
                                TrainingSample.source_filename,
                                TrainingSample.source_mtime_ns,
                            ).where(TrainingSample.run_id == run_id)
                        )
                    ).all()
                }
                for sample in valid_samples:
                    if live_snaps.get(sample.id) != sample_snaps[sample.id]:
                        v2_5_raced.add(sample.step)
                v2_5_raced.update(await detect_raced_additions(db, run_id, known_sample_steps))

                v2_5_ckpts_updated, v2_5_aesthetic_scored = await persist_v2_5_trajectories(
                    db, run_id, valid_samples, v2_5_scores, v2_5_raced,
                )
                result_data = {
                    **result_data,
                    "v2_5_aesthetic_scored": v2_5_aesthetic_scored,
                    "v2_5_aesthetic_failed": v2_5_failed,
                    "trajectories_updated": max(trajectories_updated, v2_5_ckpts_updated),
                }
                total_failed = embed_failed + v2_5_failed
                if total_failed > 0:
                    result_data["failed_count"] = total_failed
                    result_data["failure_summary"] = _build_failure_summary(
                        embed_failed=embed_failed,
                        v2_5_failed=v2_5_failed,
                        v2_5_total=len(valid_samples),
                        v2_5_error=v2_5_error,
                    )

                job_row = await db.get(BackgroundJob, job_id)
                if job_row is not None:
                    job_row.result_data = result_data

                await _commit_or_deleted(db)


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
