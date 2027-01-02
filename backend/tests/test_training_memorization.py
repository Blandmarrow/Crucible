"""Torch-free tests for M14-02 CLIP nearest-neighbor memorization check.

Covers:
- Pure-NumPy `compute_memorization_sync`: cosine accuracy, strict `> threshold`
  boundary, chunked tiling parity (`block_size=2`), empty sample/corpus handling,
  and zero-norm / non-finite vector safety.
- M14-02 corpus precedence against real `api_env` DB: `export` wins over `version`
  and `live` even when `version_dirty=True`, `version` fallback when no export,
  `live` fallback when neither export nor version is linked, and accurate
  `corpus_total` vs `corpus_embedded` accounting.
- End-to-end `enqueue_memorization_check` + `run_memorization_check_job` through
  the real `job_queue`: cached `clip_embedding` reuse, `force_reembed=True`,
  DB persistence of `TrainingSample.nn_*` and `TrainingRun.memorization_*`,
  structured `BackgroundJob.result_data`, empty-corpus completion, path safety
  in `_embed_missing_samples`, and torch-free module import.
"""
from __future__ import annotations

import asyncio
import math
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from sqlalchemy import select
from sqlalchemy.orm import undefer

from backend.models import (
    Dataset,
    DatasetExport,
    DatasetVersion,
    Image,
    TrainingCheckpoint,
    TrainingRun,
    TrainingSample,
    VersionImageState,
)
from backend.services import content_grouping
from backend.services.training import memorization
from backend.services.training.memorization import (
    CORPUS_STREAM_CHUNK,
    MemorizationMatch,
    StreamingMemorizationAccumulator,
    _embed_missing_samples,
    compute_memorization_sync,
    enqueue_memorization_check,
    match_memorization_corpus_streaming,
    resolve_memorization_corpus,
)
from backend.services.training.trajectories import _decode_blobs_float32, _is_valid_blob, _normalize_rows
from backend.tests.conftest import api_env, run, wait_for_job

DIM = content_grouping.VECTOR_BYTES // 2  # 768


def _basis_vec(axis: int, dim: int = DIM) -> np.ndarray:
    v = np.zeros(dim, dtype=np.float32)
    v[axis] = 1.0
    return v


def _cosine_vec(target_cos: float, axis_a: int = 0, axis_b: int = 1, dim: int = DIM) -> np.ndarray:
    """Return a unit vector whose exact cosine with `_basis_vec(axis_a)` is `target_cos`."""
    v = np.zeros(dim, dtype=np.float32)
    v[axis_a] = float(target_cos)
    v[axis_b] = float(math.sqrt(max(0.0, 1.0 - target_cos * target_cos)))
    return v


def _to_blob(vec: np.ndarray) -> bytes:
    arr = np.asarray(vec, dtype=np.float32)
    norm = float(np.linalg.norm(arr))
    if norm > 0.0:
        arr = arr / norm
    blob = arr.astype(np.float16).tobytes()
    assert len(blob) == content_grouping.VECTOR_BYTES
    return blob


async def _seed_image(
    db,
    dataset_id: str,
    filename: str,
    *,
    clip_embedding: bytes | None = None,
) -> Image:
    img = Image(
        dataset_id=dataset_id,
        filename=filename,
        original_filename=filename,
        file_path=f"/fake/{dataset_id}/{filename}",
        clip_embedding=clip_embedding,
    )
    db.add(img)
    await db.flush()
    return img


async def _seed_run_with_samples(
    db,
    dataset_id: str,
    *,
    name: str = "lora-v1",
    export_id: str | None = None,
    version_id: str | None = None,
    version_dirty: bool | None = None,
    sample_specs: list[dict],
) -> tuple[TrainingRun, list[TrainingSample]]:
    tr_run = TrainingRun(
        dataset_id=dataset_id,
        name=name,
        trainer="aitoolkit",
        status="completed",
        export_id=export_id,
        version_id=version_id,
        version_dirty=version_dirty,
    )
    db.add(tr_run)
    await db.flush()

    ckpt = TrainingCheckpoint(run_id=tr_run.id, step=200, filename="run_000000200.safetensors")
    db.add(ckpt)
    await db.flush()

    samples: list[TrainingSample] = []
    for idx, spec in enumerate(sample_specs):
        sample = TrainingSample(
            run_id=tr_run.id,
            checkpoint_id=ckpt.id,
            step=200,
            prompt_index=idx,
            prompt_text=spec.get("prompt_text", f"prompt {idx}"),
            rel_path=spec.get(
                "rel_path",
                f".training_runs/{tr_run.id}/samples/step_000000200_{idx:03d}.png",
            ),
            source_filename=spec.get("source_filename", f"sample_{idx}.png"),
            clip_embedding=spec.get("clip_embedding"),
        )
        db.add(sample)
        samples.append(sample)
    await db.flush()
    return tr_run, samples


# ── Pure-NumPy compute_memorization_sync tests ────────────────────────────────


def test_compute_memorization_exact_cosine_and_strict_threshold_boundary():
    corpus = np.stack([_basis_vec(0), _basis_vec(2), _basis_vec(4)])
    corpus_ids = ["img-0", "img-2", "img-4"]

    # Non-unit scaled vectors verify normalization safety; exact 0.92 tests strict `> 0.92`.
    v_exact_boundary = _cosine_vec(0.92, 0, 1) * 7.5
    v_just_above = _cosine_vec(0.925, 0, 1) * 3.0
    v_identical = _basis_vec(2) * 11.0
    v_opposite = -_basis_vec(4)
    samples = np.stack([v_exact_boundary, v_just_above, v_identical, v_opposite])
    sample_ids = ["s-boundary", "s-flagged", "s-identical", "s-opposite"]

    matches = compute_memorization_sync(
        sample_ids, samples, corpus_ids, corpus, threshold=0.92
    )
    assert [m.sample_id for m in matches] == sample_ids

    by_id = {m.sample_id: m for m in matches}
    assert by_id["s-boundary"].nn_image_id == "img-0"
    assert by_id["s-boundary"].nn_cosine == pytest.approx(0.92, abs=1e-5)
    assert by_id["s-boundary"].nn_flagged is False

    assert by_id["s-flagged"].nn_image_id == "img-0"
    assert by_id["s-flagged"].nn_cosine == pytest.approx(0.925, abs=1e-5)
    assert by_id["s-flagged"].nn_flagged is True

    assert by_id["s-identical"].nn_image_id == "img-2"
    assert by_id["s-identical"].nn_cosine == pytest.approx(1.0, abs=1e-6)
    assert by_id["s-identical"].nn_cosine <= 1.0
    assert by_id["s-identical"].nn_flagged is True

    # Orthogonal to img-0 and img-2 (cos=0.0) beats opposite img-4 (cos=-1.0).
    assert by_id["s-opposite"].nn_image_id in ("img-0", "img-2")
    assert by_id["s-opposite"].nn_cosine == pytest.approx(0.0, abs=1e-6)
    assert by_id["s-opposite"].nn_flagged is False


def test_compute_memorization_chunked_tiling_matches_single_block():
    rng = np.random.default_rng(42)
    sample_vecs = rng.normal(size=(7, DIM)).astype(np.float32)
    corpus_vecs = rng.normal(size=(9, DIM)).astype(np.float32)
    # Plant a strong match in the last corpus block so tiling must cross block boundaries.
    sample_vecs[5] = corpus_vecs[8] * 0.99 + rng.normal(scale=0.01, size=DIM).astype(np.float32)

    sample_ids = [f"s-{i}" for i in range(7)]
    corpus_ids = [f"c-{j}" for j in range(9)]

    full = compute_memorization_sync(
        sample_ids, sample_vecs, corpus_ids, corpus_vecs, threshold=0.92, block_size=1024
    )
    tiled = compute_memorization_sync(
        sample_ids, sample_vecs, corpus_ids, corpus_vecs, threshold=0.92, block_size=2
    )

    assert len(tiled) == len(full) == 7
    for a, b in zip(full, tiled):
        assert a.sample_id == b.sample_id
        assert a.nn_image_id == b.nn_image_id
        assert a.nn_flagged == b.nn_flagged
        assert a.nn_cosine == pytest.approx(b.nn_cosine, abs=1e-6)
    assert tiled[5].nn_image_id == "c-8"
    assert tiled[5].nn_flagged is True


def test_compute_memorization_empty_and_invalid_vectors():
    empty_vecs = np.empty((0, DIM), dtype=np.float32)
    one_vec = _basis_vec(0)[None, :]

    assert compute_memorization_sync([], empty_vecs, ["c-0"], one_vec) == []

    unmatched = compute_memorization_sync(["s-0", "s-1"], np.stack([_basis_vec(0), _basis_vec(1)]), [], empty_vecs)
    assert unmatched == [
        MemorizationMatch("s-0", None, None, False),
        MemorizationMatch("s-1", None, None, False),
    ]

    # Zero-norm sample gets unmatched; zero-norm corpus row is skipped cleanly.
    bad_sample = np.zeros(DIM, dtype=np.float32)
    nan_corpus = np.full(DIM, np.nan, dtype=np.float32)
    matches = compute_memorization_sync(
        ["s-zero", "s-good"],
        np.stack([bad_sample, _basis_vec(3)]),
        ["c-nan", "c-good"],
        np.stack([nan_corpus, _basis_vec(3)]),
        threshold=0.92,
    )
    assert matches[0] == MemorizationMatch("s-zero", None, None, False)
    assert matches[1].nn_image_id == "c-good"
    assert matches[1].nn_cosine == pytest.approx(1.0, abs=1e-6)
    assert matches[1].nn_flagged is True

    # All-invalid corpus returns all unmatched.
    all_bad = compute_memorization_sync(
        ["s-0"], one_vec, ["c-zero"], np.zeros((1, DIM), dtype=np.float32)
    )
    assert all_bad == [MemorizationMatch("s-0", None, None, False)]

    with pytest.raises(ValueError, match="block_size"):
        compute_memorization_sync(["s-0"], one_vec, ["c-0"], one_vec, block_size=0)


# ── M14-02 corpus precedence against real api_env DB ──────────────────────────


def test_resolve_corpus_m14_02_fallback_order_and_counts(tmp_path: Path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("m14-corpus")
            other_ds = await env.create_dataset("other-ds")

            async with env.Session() as db:
                img_exp_emb = await _seed_image(
                    db, ds["id"], "exp_emb.png", clip_embedding=_to_blob(_basis_vec(0))
                )
                img_exp_missing = await _seed_image(
                    db, ds["id"], "exp_missing.png", clip_embedding=None
                )
                img_ver_only = await _seed_image(
                    db, ds["id"], "ver_only.png", clip_embedding=_to_blob(_basis_vec(1))
                )
                img_live_only = await _seed_image(
                    db, ds["id"], "live_only.png", clip_embedding=_to_blob(_basis_vec(2))
                )
                img_corrupt_blob = await _seed_image(
                    db, ds["id"], "corrupt.png", clip_embedding=b"too-short"
                )
                img_other_ds = await _seed_image(
                    db, other_ds["id"], "other.png", clip_embedding=_to_blob(_basis_vec(3))
                )

                ver = DatasetVersion(
                    dataset_id=ds["id"], name="v1", image_count=3
                )
                db.add(ver)
                await db.flush()
                db.add_all([
                    VersionImageState(
                        version_id=ver.id, image_id=img_exp_emb.id,
                        filename="exp_emb.png", is_present=True,
                    ),
                    VersionImageState(
                        version_id=ver.id, image_id=img_ver_only.id,
                        filename="ver_only.png", is_present=True,
                    ),
                    VersionImageState(
                        version_id=ver.id, image_id=img_exp_missing.id,
                        filename="exp_missing.png", is_present=True,
                    ),
                    # Excluded: not present in snapshot.
                    VersionImageState(
                        version_id=ver.id, image_id=img_live_only.id,
                        filename="live_only.png", is_present=False,
                    ),
                    # Excluded: NULL image_id.
                    VersionImageState(
                        version_id=ver.id, image_id=None,
                        filename="orphan.png", is_present=True,
                    ),
                ])

                exp = DatasetExport(
                    dataset_id=ds["id"],
                    version_id=ver.id,
                    version_dirty=True,
                    export_kind="aitoolkit",
                    output_dir=str(tmp_path / "export"),
                    image_count=3,
                    # Include an image from another dataset to verify dataset scoping.
                    image_ids=[img_exp_emb.id, img_exp_missing.id, img_other_ds.id],
                )
                db.add(exp)
                await db.flush()

                # 1) Export wins over version and live even when version_dirty=True.
                run_export = TrainingRun(
                    dataset_id=ds["id"],
                    name="from-export",
                    trainer="aitoolkit",
                    export_id=exp.id,
                    version_id=ver.id,
                    version_dirty=True,
                )
                # 2) Version fallback when export_id is None.
                run_version = TrainingRun(
                    dataset_id=ds["id"],
                    name="from-version",
                    trainer="aitoolkit",
                    export_id=None,
                    version_id=ver.id,
                )
                # 3) Live fallback when neither export_id nor version_id is set.
                run_live = TrainingRun(
                    dataset_id=ds["id"],
                    name="from-live",
                    trainer="generic",
                    export_id=None,
                    version_id=None,
                )
                db.add_all([run_export, run_version, run_live])
                await db.commit()

                src, total, emb_ids, emb_blobs = await resolve_memorization_corpus(db, run_export)
                assert src == "export"
                assert total == 3
                assert emb_ids == [img_exp_emb.id]
                assert len(emb_blobs) == 1

                src, total, emb_ids, emb_blobs = await resolve_memorization_corpus(db, run_version)
                assert src == "version"
                assert total == 3
                assert set(emb_ids) == {img_exp_emb.id, img_ver_only.id}
                assert len(emb_blobs) == 2

                src, total, emb_ids, emb_blobs = await resolve_memorization_corpus(db, run_live)
                assert src == "live"
                assert total == 5  # excludes img_other_ds, counts img_corrupt_blob & img_exp_missing
                assert set(emb_ids) == {img_exp_emb.id, img_ver_only.id, img_live_only.id}
                assert img_corrupt_blob.id not in emb_ids
                assert len(emb_blobs) == 3

    run(scenario())


# ── End-to-end background job tests ───────────────────────────────────────────


def test_memorization_job_end_to_end_cached_and_force_reembed(tmp_path: Path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("m14-job")
            corpus_vec_a = _basis_vec(0)
            corpus_vec_b = _basis_vec(5)
            cached_vec = _cosine_vec(0.96, 0, 1)  # flagged (> 0.92) against img_a
            newly_embedded_vec = _cosine_vec(0.50, 5, 6)  # not flagged against img_b
            reembedded_vec = _cosine_vec(0.98, 5, 6)  # flagged after force_reembed

            async with env.Session() as db:
                img_a = await _seed_image(
                    db, ds["id"], "a.png", clip_embedding=_to_blob(corpus_vec_a)
                )
                img_b = await _seed_image(
                    db, ds["id"], "b.png", clip_embedding=_to_blob(corpus_vec_b)
                )
                img_no_emb = await _seed_image(db, ds["id"], "c.png", clip_embedding=None)

                exp = DatasetExport(
                    dataset_id=ds["id"],
                    export_kind="aitoolkit",
                    output_dir=str(tmp_path / "exp"),
                    image_count=3,
                    image_ids=[img_a.id, img_b.id, img_no_emb.id],
                )
                db.add(exp)
                await db.flush()

                tr_run, samples = await _seed_run_with_samples(
                    db,
                    ds["id"],
                    name="anime-lora",
                    export_id=exp.id,
                    sample_specs=[
                        {"clip_embedding": _to_blob(cached_vec)},  # s0: already cached
                        {"clip_embedding": None},                  # s1: will be newly embedded
                        {"clip_embedding": None},                  # s2: simulated embed failure
                    ],
                )
                await db.commit()
                run_id = tr_run.id
                s0_id, s1_id, s2_id = [s.id for s in samples]

            calls: list[dict] = []

            async def fake_embed(db, run_obj, dataset_folder, sample_rows, *, job_id=None, force_reembed=False):
                calls.append({
                    "run_id": run_obj.id,
                    "force_reembed": force_reembed,
                    "sample_count": len(sample_rows),
                    "missing_ids": [s.id for s in sample_rows if s.clip_embedding is None],
                })
                if not force_reembed:
                    for s in sample_rows:
                        if s.id == s1_id:
                            s.clip_embedding = _to_blob(newly_embedded_vec)
                    await db.commit()
                    return (1, 1)  # s1 embedded, s2 failed
                for s in sample_rows:
                    if s.id in (s0_id, s1_id):
                        s.clip_embedding = _to_blob(reembedded_vec)
                await db.commit()
                return (2, 1)

            monkeypatch.setattr(memorization, "_embed_missing_samples", fake_embed)

            # Pass 1: force_reembed=False reuses cached s0, embeds s1, fails s2.
            async with env.Session() as db:
                job = await enqueue_memorization_check(db, run_id, threshold=0.92, force_reembed=False)
                assert job.job_type == "training_memorization"
                assert job.dataset_id == ds["id"]
                assert job.config == {"training_run_id": run_id, "threshold": 0.92, "force_reembed": False}
                assert "run_id" not in job.config

            finished = await wait_for_job(env, job.id)
            assert finished["status"] == "completed", finished
            assert len(calls) == 1
            assert calls[0]["force_reembed"] is False
            assert calls[0]["missing_ids"] == [s1_id, s2_id]

            rd = finished["result_data"]
            assert rd["run_id"] == run_id
            assert rd["checked"] == 2
            assert rd["flagged"] == 1
            assert rd["threshold"] == pytest.approx(0.92)
            assert rd["corpus_source"] == "export"
            assert rd["corpus_total"] == 3
            assert rd["corpus_embedded"] == 2
            assert rd["corpus_missing_embeddings"] == 1
            assert rd["samples_newly_embedded"] == 1
            assert rd["samples_embed_failed"] == 1
            assert rd["max_cosine"] == pytest.approx(0.96, abs=2e-3)

            async with env.Session() as db:
                refreshed_run = await db.get(TrainingRun, run_id)
                assert refreshed_run is not None
                assert refreshed_run.memorization_checked_at is not None
                assert refreshed_run.memorization_corpus_source == "export"
                assert refreshed_run.memorization_corpus_count == 3
                assert refreshed_run.memorization_corpus_embedded == 2
                assert refreshed_run.memorization_threshold == pytest.approx(0.92)
                assert refreshed_run.memorization_flagged_count == 1

                rows = (
                    await db.execute(
                        select(TrainingSample)
                        .options(undefer(TrainingSample.clip_embedding))
                        .where(TrainingSample.run_id == run_id)
                    )
                ).scalars().all()
                by_id = {s.id: s for s in rows}

                assert by_id[s0_id].nn_image_id == img_a.id
                assert by_id[s0_id].nn_cosine == pytest.approx(0.96, abs=2e-3)
                assert by_id[s0_id].nn_flagged is True

                assert by_id[s1_id].nn_image_id == img_b.id
                assert by_id[s1_id].nn_cosine == pytest.approx(0.50, abs=2e-3)
                assert by_id[s1_id].nn_flagged is False
                assert by_id[s1_id].clip_embedding is not None

                assert by_id[s2_id].nn_image_id is None
                assert by_id[s2_id].nn_cosine is None
                assert by_id[s2_id].nn_flagged is False

            # Pass 2: force_reembed=True re-embeds s0 & s1 to match img_b at cos=0.98.
            async with env.Session() as db:
                job2 = await enqueue_memorization_check(
                    db, run_id, threshold=0.92, force_reembed=True, label="Custom re-check"
                )
                assert job2.label == "Custom re-check"

            finished2 = await wait_for_job(env, job2.id)
            assert finished2["status"] == "completed", finished2
            assert len(calls) == 2
            assert calls[1]["force_reembed"] is True
            assert finished2["result_data"]["flagged"] == 2
            assert finished2["result_data"]["samples_newly_embedded"] == 2
            assert finished2["result_data"]["max_cosine"] == pytest.approx(0.98, abs=2e-3)

            async with env.Session() as db:
                refreshed_run2 = await db.get(TrainingRun, run_id)
                assert refreshed_run2 is not None
                assert refreshed_run2.memorization_flagged_count == 2
                s0 = await db.get(TrainingSample, s0_id)
                s1 = await db.get(TrainingSample, s1_id)
                assert s0 is not None and s0.nn_image_id == img_b.id and s0.nn_flagged is True
                assert s1 is not None and s1.nn_image_id == img_b.id and s1.nn_flagged is True

    run(scenario())


def test_memorization_job_all_cached_skips_gpu_and_handles_empty_corpus(tmp_path: Path):
    """When every sample already has a valid cached `clip_embedding`, the real
    `_embed_missing_samples` returns `(0, 0)` without loading torch or GPU models,
    and an unembedded corpus completes cleanly with `nn_image_id=None`."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("m14-empty-corpus")
            async with env.Session() as db:
                # Corpus image exists, but has no CLIP embedding yet.
                await _seed_image(db, ds["id"], "unembedded.png", clip_embedding=None)
                tr_run, samples = await _seed_run_with_samples(
                    db,
                    ds["id"],
                    name="cached-run",
                    sample_specs=[{"clip_embedding": _to_blob(_basis_vec(10))}],
                )
                await db.commit()
                run_id = tr_run.id
                sample_id = samples[0].id

            async with env.Session() as db:
                job = await enqueue_memorization_check(db, run_id)

            finished = await wait_for_job(env, job.id)
            assert finished["status"] == "completed", finished
            rd = finished["result_data"]
            assert rd["checked"] == 1
            assert rd["flagged"] == 0
            assert rd["corpus_source"] == "live"
            assert rd["corpus_total"] == 1
            assert rd["corpus_embedded"] == 0
            assert rd["corpus_missing_embeddings"] == 1
            assert rd["samples_newly_embedded"] == 0
            assert rd["samples_embed_failed"] == 0
            assert rd["max_cosine"] is None

            async with env.Session() as db:
                sample = await db.get(TrainingSample, sample_id)
                assert sample is not None
                assert sample.nn_image_id is None
                assert sample.nn_cosine is None
                assert sample.nn_flagged is False

    run(scenario())


def test_embed_missing_samples_skips_missing_and_out_of_tree_without_gpu(tmp_path: Path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("m14-paths")
            async with env.Session() as db:
                ds_row = await db.get(Dataset, ds["id"])
                assert ds_row is not None
                tr_run, samples = await _seed_run_with_samples(
                    db,
                    ds["id"],
                    name="bad-paths",
                    sample_specs=[
                        {"rel_path": "../escape.png", "clip_embedding": None},
                        {"rel_path": ".training_runs/r1/samples/missing.png", "clip_embedding": None},
                    ],
                )
                await db.commit()

                embedded, failed = await _embed_missing_samples(
                    db, tr_run, Path(ds_row.folder_path), samples
                )
                assert embedded == 0
                assert failed == 2

    run(scenario())


def test_enqueue_memorization_validation_errors(tmp_path: Path):
    async def scenario():
        async with api_env(tmp_path) as env:
            async with env.Session() as db:
                with pytest.raises(LookupError):
                    await enqueue_memorization_check(db, "nonexistent-run-id")
                with pytest.raises(ValueError, match="threshold"):
                    await enqueue_memorization_check(db, "any-id", threshold=1.5)
                with pytest.raises(ValueError, match="threshold"):
                    await enqueue_memorization_check(db, "any-id", threshold=float("nan"))

    run(scenario())


def test_memorization_module_imports_cleanly_without_torch():
    """Verify `memorization.py` never imports torch at module import time."""
    repo_root = Path(__file__).resolve().parents[2]
    code = (
        "import sys; "
        "import backend.services.training.memorization as m; "
        "assert 'torch' not in sys.modules, 'torch imported at module import time'; "
        "assert hasattr(m, 'compute_memorization_sync')"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, f"Isolated torch-free import failed:\n{proc.stderr}"


def test_memorization_job_fails_when_no_sample_can_be_embedded(tmp_path: Path):
    """Finding 7 (PM-023): when samples exist and none can be embedded, the job must fail
    rather than completing with a misleading check date and 0 flagged."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("m14-all-fail")
            async with env.Session() as db:
                tr_run, _ = await _seed_run_with_samples(
                    db,
                    ds["id"],
                    name="broken-samples",
                    sample_specs=[
                        {"clip_embedding": None, "rel_path": ".training_runs/r1/samples/missing_0.png"},
                        {"clip_embedding": None, "rel_path": ".training_runs/r1/samples/missing_1.png"},
                    ],
                )
                await db.commit()
                run_id = tr_run.id

            async with env.Session() as db:
                job = await enqueue_memorization_check(db, run_id)

            finished = await wait_for_job(env, job.id)
            assert finished["status"] == "failed", finished
            assert "none of the 2 sample(s) could be embedded" in (finished.get("error_msg") or "")

            async with env.Session() as db:
                refreshed = await db.get(TrainingRun, run_id)
                assert refreshed is not None
                assert refreshed.memorization_checked_at is None
                assert refreshed.memorization_flagged_count == 0

    run(scenario())


def test_embed_missing_samples_skips_stale_embedding_if_sync_replaces_sample(tmp_path: Path, monkeypatch):
    """Finding 18: if Sync replaces a sample while CLIP embedding is running, the old
    picture's embedding must not be written onto the replaced row."""
    import sys
    import types
    from contextlib import nullcontext

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("m14-race")
            ds_folder = Path(ds["folder_path"])
            old_rel = ".training_runs/r-race/samples/step_000000100_000.png"
            new_rel = ".training_runs/r-race/samples/step_000000100_000_001.png"
            old_file = ds_folder / old_rel
            old_file.parent.mkdir(parents=True, exist_ok=True)
            old_file.write_bytes(b"old-pixels")
            (ds_folder / new_rel).write_bytes(b"new-pixels")

            async with env.Session() as db:
                tr_run, samples = await _seed_run_with_samples(
                    db,
                    ds["id"],
                    name="race-run",
                    sample_specs=[{
                        "clip_embedding": None,
                        "rel_path": old_rel,
                        "source_filename": "old.png",
                        "source_mtime_ns": 100,
                    }],
                )
                await db.commit()
                run_id = tr_run.id
                sample_id = samples[0].id

            async def _fake_extract(paths, _model, job_id=None, progress=None):
                # Simulate Sync replacing the sample row mid-GPU-inference.
                async with env.Session() as sync_db:
                    row = await sync_db.get(TrainingSample, sample_id)
                    assert row is not None
                    row.rel_path = new_rel
                    row.source_filename = "new.png"
                    row.source_mtime_ns = 200
                    row.clip_embedding = None
                    await sync_db.commit()
                return [_to_blob(_basis_vec(3)) for _ in paths]

            fake_scorer = types.ModuleType("backend.ml.aesthetic_scorer")
            fake_scorer.extract_clip_embeddings_batch = _fake_extract  # type: ignore[attr-defined]
            fake_mm = types.ModuleType("backend.ml.model_manager")

            class _ModelInUseError(Exception):
                pass

            class _FakeMM:
                async def load_aesthetic(self, **_kwargs):
                    return types.SimpleNamespace(model={})

                def lease(self, entry):
                    return nullcontext(entry)

                async def unload(self, *_args):
                    pass

            fake_mm.ModelInUseError = _ModelInUseError  # type: ignore[attr-defined]
            fake_mm.model_manager = _FakeMM()  # type: ignore[attr-defined]
            monkeypatch.setitem(sys.modules, "backend.ml.aesthetic_scorer", fake_scorer)
            monkeypatch.setitem(sys.modules, "backend.ml.model_manager", fake_mm)

            async with env.Session() as db:
                tr_run_row = await db.get(TrainingRun, run_id)
                sample_rows = list(
                    (
                        await db.execute(
                            select(TrainingSample)
                            .options(undefer(TrainingSample.clip_embedding))
                            .where(TrainingSample.run_id == run_id)
                        )
                    ).scalars().all()
                )
                embedded, failed = await _embed_missing_samples(db, tr_run_row, ds_folder, sample_rows)
                assert embedded == 0
                assert failed == 0

            async with env.Session() as db:
                final_row = (
                    await db.execute(
                        select(TrainingSample)
                        .options(undefer(TrainingSample.clip_embedding))
                        .where(TrainingSample.id == sample_id)
                    )
                ).scalar_one()
                assert final_row.source_filename == "new.png"
                assert final_row.clip_embedding is None

    run(scenario())


# ── Streaming accumulator & streaming corpus matching tests ───────────────────


@pytest.mark.parametrize("chunk_size", [2, 3])
def test_streaming_accumulator_parity_with_compute_memorization_sync_and_centroid(chunk_size: int):
    rng = np.random.default_rng(123)
    sample_vecs = rng.normal(size=(6, DIM)).astype(np.float32) * 3.0
    corpus_vecs_raw = rng.normal(size=(11, DIM)).astype(np.float32) * 5.0
    # Plant a strong match in the last chunk.
    sample_vecs[4] = corpus_vecs_raw[10] * 0.995 + rng.normal(scale=0.005, size=DIM).astype(np.float32)

    sample_ids = [f"s-{i}" for i in range(6)]
    corpus_ids = [f"c-{j:02d}" for j in range(11)]
    corpus_blobs = [_to_blob(corpus_vecs_raw[j]) for j in range(11)]
    corpus_decoded = _decode_blobs_float32(corpus_blobs)

    expected_matches = compute_memorization_sync(
        sample_ids, sample_vecs, corpus_ids, corpus_decoded, threshold=0.92, block_size=2
    )
    c_norm, c_valid = _normalize_rows(corpus_decoded)
    raw_mean = c_norm[c_valid].mean(axis=0, dtype=np.float64).astype(np.float32)
    expected_centroid = raw_mean / float(np.linalg.norm(raw_mean))

    # 1) Blob streaming path
    acc_blob = StreamingMemorizationAccumulator(
        sample_ids, sample_vecs, threshold=0.92, block_size=2
    )
    for start in range(0, len(corpus_ids), chunk_size):
        added = acc_blob.add_blob_chunk(
            corpus_ids[start : start + chunk_size],
            corpus_blobs[start : start + chunk_size],
        )
        assert added == min(chunk_size, len(corpus_ids) - start)
    blob_matches, blob_centroid, blob_embedded = acc_blob.finalize()
    assert blob_embedded == len(corpus_ids)
    assert len(blob_matches) == len(expected_matches)
    for got, exp in zip(blob_matches, expected_matches):
        assert (got.sample_id, got.nn_image_id, got.nn_flagged) == (
            exp.sample_id, exp.nn_image_id, exp.nn_flagged
        )
        assert got.nn_cosine == pytest.approx(exp.nn_cosine, abs=1.5e-6)
    assert blob_centroid is not None
    assert np.allclose(blob_centroid, expected_centroid, atol=1e-6)

    # 2) Vector streaming path (also verify input array is never mutated)
    corpus_copy = corpus_decoded.copy()
    acc_vec = StreamingMemorizationAccumulator(
        sample_ids, sample_vecs, threshold=0.92, block_size=2
    )
    for start in range(0, len(corpus_ids), chunk_size):
        acc_vec.add_vector_chunk(
            corpus_ids[start : start + chunk_size],
            corpus_decoded[start : start + chunk_size],
        )
    vec_matches, vec_centroid, vec_embedded = acc_vec.finalize()
    assert np.array_equal(corpus_decoded, corpus_copy)
    assert vec_embedded == len(corpus_ids)
    assert len(vec_matches) == len(expected_matches)
    for got, exp in zip(vec_matches, expected_matches):
        assert (got.sample_id, got.nn_image_id, got.nn_flagged) == (
            exp.sample_id, exp.nn_image_id, exp.nn_flagged
        )
        assert got.nn_cosine == pytest.approx(exp.nn_cosine, abs=1.5e-6)
    assert vec_centroid is not None
    assert np.allclose(vec_centroid, expected_centroid, atol=1e-6)


def test_streaming_accumulator_deterministic_min_id_tie_breaking():
    target = _basis_vec(0)
    samples = np.stack([target])
    blob = _to_blob(target)

    # Intra-chunk tie: reverse/mixed ID order inside a single chunk must pick "img-a".
    acc_intra = StreamingMemorizationAccumulator(["s-0"], samples, block_size=4)
    acc_intra.add_blob_chunk(["img-z", "img-m", "img-a", "img-b"], [blob, blob, blob, blob])
    matches_intra, _, embedded_intra = acc_intra.finalize()
    assert embedded_intra == 4
    assert matches_intra[0].nn_image_id == "img-a"
    assert matches_intra[0].nn_cosine == pytest.approx(1.0, abs=1e-6)

    # Cross-chunk tie: chunks arrive in strictly descending ID order; smallest ID wins.
    acc_cross = StreamingMemorizationAccumulator(["s-0"], samples, block_size=2)
    acc_cross.add_blob_chunk(["img-z", "img-y"], [blob, blob])
    acc_cross.add_blob_chunk(["img-m", "img-k"], [blob, blob])
    acc_cross.add_blob_chunk(["img-c", "img-a"], [blob, blob])
    matches_cross, _, embedded_cross = acc_cross.finalize()
    assert embedded_cross == 6
    assert matches_cross[0].nn_image_id == "img-a"

    # Unsorted compute_memorization_sync also breaks exact ties deterministically by smallest ID.
    sync_matches = compute_memorization_sync(
        ["s-0"],
        samples,
        ["img-z", "img-b", "img-a"],
        np.stack([target, target, target]),
        block_size=2,
    )
    assert sync_matches[0].nn_image_id == "img-a"


def test_streaming_accumulator_zero_norm_non_finite_and_wrong_length_blobs():
    v0 = _basis_vec(0)
    v1 = _basis_vec(1)
    zero_blob = np.zeros(DIM, dtype=np.float16).tobytes()
    nan_vec = np.zeros(DIM, dtype=np.float16)
    nan_vec[5] = np.float16(np.nan)
    nan_blob = nan_vec.tobytes()
    inf_vec = np.zeros(DIM, dtype=np.float16)
    inf_vec[7] = np.float16(np.inf)
    inf_blob = inf_vec.tobytes()

    raw_blobs = [
        _to_blob(v0),                      # valid bytes
        bytearray(_to_blob(v1)),           # valid bytearray
        memoryview(_to_blob(v0)),          # valid memoryview
        zero_blob,                         # finite 1536B zero-norm -> counted in corpus_embedded, excluded from NN/centroid
        nan_blob,                          # non-finite -> excluded everywhere
        inf_blob,                          # non-finite -> excluded everywhere
        b"too-short",                      # wrong length -> excluded everywhere
        None,                              # missing -> excluded everywhere
    ]
    raw_ids = [f"c-{i}" for i in range(len(raw_blobs))]
    expected_embedded = sum(1 for b in raw_blobs if _is_valid_blob(b))
    assert expected_embedded == 4  # 3 unit vectors + 1 zero-norm blob

    acc = StreamingMemorizationAccumulator(["s-0"], np.stack([v1]), block_size=2)
    added = acc.add_blob_chunk(raw_ids, raw_blobs)
    assert added == expected_embedded
    matches, centroid, corpus_embedded = acc.finalize()
    assert corpus_embedded == expected_embedded
    assert matches[0].nn_image_id == "c-1"
    assert matches[0].nn_cosine == pytest.approx(1.0, abs=1e-6)

    # Centroid must average ONLY the 3 non-zero vectors (2*v0 + 1*v1), ignoring zero_blob.
    expected_raw = (2.0 * v0 + 1.0 * v1) / 3.0
    expected_centroid = expected_raw / float(np.linalg.norm(expected_raw))
    assert centroid is not None
    assert np.allclose(centroid, expected_centroid, atol=1e-5)

    # Corpus with only zero-norm blobs counts corpus_embedded but yields no matches/centroid.
    acc_zero = StreamingMemorizationAccumulator(["s-0"], np.stack([v0]))
    assert acc_zero.add_blob_chunk(["z-0", "z-1"], [zero_blob, zero_blob]) == 2
    z_matches, z_centroid, z_embedded = acc_zero.finalize()
    assert z_embedded == 2
    assert z_centroid is None
    assert z_matches == [MemorizationMatch("s-0", None, None, False)]


def test_match_memorization_corpus_streaming_scopes_and_cancellation(tmp_path: Path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("m14-stream-scopes")
            other_ds = await env.create_dataset("m14-stream-other")
            empty_ds = await env.create_dataset("m14-stream-empty")

            v_exp = _basis_vec(0)
            v_ver = _basis_vec(1)
            v_live = _basis_vec(2)
            v_live2 = _basis_vec(3)
            v_other = _basis_vec(4)

            async with env.Session() as db:
                img_exp = await _seed_image(db, ds["id"], "exp.png", clip_embedding=_to_blob(v_exp))
                img_exp_none = await _seed_image(db, ds["id"], "exp_none.png", clip_embedding=None)
                img_ver = await _seed_image(db, ds["id"], "ver.png", clip_embedding=_to_blob(v_ver))
                img_live = await _seed_image(db, ds["id"], "live.png", clip_embedding=_to_blob(v_live))
                img_live2 = await _seed_image(db, ds["id"], "live2.png", clip_embedding=_to_blob(v_live2))
                await _seed_image(db, ds["id"], "corrupt.png", clip_embedding=b"bad")
                img_other = await _seed_image(db, other_ds["id"], "other.png", clip_embedding=_to_blob(v_other))

                ver = DatasetVersion(dataset_id=ds["id"], name="v-stream", image_count=3)
                ver_empty = DatasetVersion(dataset_id=ds["id"], name="v-empty", image_count=0)
                db.add_all([ver, ver_empty])
                await db.flush()
                db.add_all([
                    VersionImageState(version_id=ver.id, image_id=img_exp.id, filename="exp.png", is_present=True),
                    # Duplicate present row for same image_id to verify deduplication.
                    VersionImageState(version_id=ver.id, image_id=img_exp.id, filename="exp_dup.png", is_present=True),
                    VersionImageState(version_id=ver.id, image_id=img_ver.id, filename="ver.png", is_present=True),
                    VersionImageState(version_id=ver.id, image_id=img_exp_none.id, filename="exp_none.png", is_present=True),
                    VersionImageState(version_id=ver.id, image_id=img_other.id, filename="other.png", is_present=True),
                    VersionImageState(version_id=ver.id, image_id=img_live.id, filename="live.png", is_present=False),
                    VersionImageState(version_id=ver.id, image_id=None, filename="orphan.png", is_present=True),
                ])

                exp = DatasetExport(
                    dataset_id=ds["id"],
                    version_id=ver.id,
                    version_dirty=True,
                    export_kind="aitoolkit",
                    output_dir=str(tmp_path / "exp-stream"),
                    image_count=3,
                    # Includes duplicate ID and cross-dataset ID.
                    image_ids=[img_exp.id, img_exp.id, img_exp_none.id, img_other.id],
                )
                db.add(exp)
                await db.flush()

                run_export = TrainingRun(
                    dataset_id=ds["id"], name="r-exp", trainer="aitoolkit",
                    export_id=exp.id, version_id=ver.id, version_dirty=True,
                )
                run_version = TrainingRun(
                    dataset_id=ds["id"], name="r-ver", trainer="aitoolkit",
                    version_id=ver.id,
                )
                run_ver_empty = TrainingRun(
                    dataset_id=ds["id"], name="r-ver-empty", trainer="aitoolkit",
                    version_id=ver_empty.id,
                )
                run_live = TrainingRun(
                    dataset_id=ds["id"], name="r-live", trainer="generic",
                )
                run_empty = TrainingRun(
                    dataset_id=empty_ds["id"], name="r-empty", trainer="generic",
                )
                db.add_all([run_export, run_version, run_ver_empty, run_live, run_empty])
                await db.commit()

                sample_ids = ["s-exp", "s-ver", "s-live", "s-other"]
                sample_vecs = np.stack([v_exp, v_ver, v_live2, v_other])

                for label, run_obj, exp_src, exp_total, exp_emb in [
                    ("export", run_export, "export", 3, 1),
                    ("version", run_version, "version", 4, 2),
                    ("live", run_live, "live", 6, 4),
                ]:
                    progress_events: list[tuple[int, int | None]] = []

                    async def _on_chunk(done: int, total: int | None) -> None:
                        progress_events.append((done, total))

                    src, total, embedded, matches, centroid = await match_memorization_corpus_streaming(
                        db, run_obj, sample_ids, sample_vecs,
                        threshold=0.92, block_size=2, chunk_size=2, on_chunk=_on_chunk,
                    )
                    assert (src, total, embedded) == (exp_src, exp_total, exp_emb), label
                    assert progress_events, label
                    assert progress_events[-1][0] == exp_total
                    if exp_src == "live":
                        assert all(t is None for _, t in progress_events)
                    else:
                        assert all(t == exp_total for _, t in progress_events)

                    # Cross-dataset image must never be matched.
                    by_id = {m.sample_id: m for m in matches}
                    assert by_id["s-other"].nn_image_id != img_other.id
                    if exp_src == "live":
                        assert by_id["s-live"].nn_image_id == img_live2.id

                    # Exact parity with legacy resolve_memorization_corpus + compute_memorization_sync.
                    leg_src, leg_total, leg_ids, leg_blobs = await resolve_memorization_corpus(db, run_obj)
                    assert (leg_src, leg_total, len(leg_ids)) == (src, total, embedded)
                    leg_vecs = _decode_blobs_float32(leg_blobs)
                    leg_matches = compute_memorization_sync(
                        sample_ids, sample_vecs, leg_ids, leg_vecs, threshold=0.92
                    )
                    assert matches == leg_matches
                    c_norm, c_valid = _normalize_rows(leg_vecs)
                    raw_mean = c_norm[c_valid].mean(axis=0, dtype=np.float64).astype(np.float32)
                    exp_centroid = raw_mean / float(np.linalg.norm(raw_mean))
                    assert centroid is not None
                    assert np.allclose(centroid, exp_centroid, atol=1e-6)

                # Empty live corpus & empty version corpus return unmatched + None centroid.
                for empty_run, exp_src in [(run_empty, "live"), (run_ver_empty, "version")]:
                    src, total, embedded, matches, centroid = await match_memorization_corpus_streaming(
                        db, empty_run, sample_ids, sample_vecs, chunk_size=2
                    )
                    assert (src, total, embedded, centroid) == (exp_src, 0, 0, None)
                    assert all(m.nn_image_id is None and m.nn_cosine is None and not m.nn_flagged for m in matches)

                # Mid-stream cancellation cleanly closes the streaming cursor so db stays usable.
                seen_chunks = 0

                async def _cancel_first_chunk(done: int, total: int | None) -> None:
                    nonlocal seen_chunks
                    seen_chunks += 1
                    raise asyncio.CancelledError("stop after first chunk")

                with pytest.raises(asyncio.CancelledError):
                    await match_memorization_corpus_streaming(
                        db, run_live, sample_ids, sample_vecs, chunk_size=2, on_chunk=_cancel_first_chunk
                    )
                assert seen_chunks == 1
                assert CORPUS_STREAM_CHUNK == 4096
                # Session remains healthy after cancelled stream.
                still_ok = await db.get(TrainingRun, run_live.id)
                assert still_ok is not None

    run(scenario())
