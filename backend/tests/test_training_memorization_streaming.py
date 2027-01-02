"""Torch-free streaming, progress, cancellation, and cursor-cleanup tests for CLIP memorization.

Covers:
- `StreamingMemorizationAccumulator`: parity against an independent pair-by-pair
  brute-force oracle (blob and vector chunks, input immutability, unit centroid),
  deterministic lexicographically smallest-`Image.id` tie-breaking across intra-
  and cross-chunk ties, and zero-norm / non-finite / wrong-length blob safety.
- `match_memorization_corpus_streaming`: `export -> version -> live` precedence,
  cross-dataset isolation, duplicate-ID and corrupt-blob handling, empty scopes,
  independent brute-force parity, and direct `AsyncResult.close()` verification
  on both normal completion and mid-stream cancellation (`live` and `version`).
- End-to-end `enqueue_memorization_check` + `run_memorization_check_job`:
  PM-008 progress payload invariants (`done=0, total=0` throughout the compare
  phase with corpus counts in `message`) and mid-scan cancellation via
  `job_queue.cancel` interrupting the corpus loop early and persisting nothing.
"""
from __future__ import annotations

import asyncio
import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from sqlalchemy import select

from backend.models import (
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
    compute_memorization_sync,
    enqueue_memorization_check,
    match_memorization_corpus_streaming,
)
from backend.services.training.trajectories import _decode_blobs_float32, _is_valid_blob
from backend.tests.conftest import api_env, run, wait_for_job
from backend.workers.job_queue import job_queue
from backend.workers.progress import broadcaster

DIM = content_grouping.VECTOR_BYTES // 2  # 768


def _basis_vec(axis: int, dim: int = DIM) -> np.ndarray:
    v = np.zeros(dim, dtype=np.float32)
    v[axis] = 1.0
    return v


def _to_blob(vec: np.ndarray) -> bytes:
    arr = np.asarray(vec, dtype=np.float32)
    norm = float(np.linalg.norm(arr))
    if norm > 0.0:
        arr = arr / norm
    blob = arr.astype(np.float16).tobytes()
    assert len(blob) == content_grouping.VECTOR_BYTES
    return blob


def _brute_force_memorization(
    sample_ids: list[str],
    sample_vecs: np.ndarray,
    corpus_ids: list[str],
    corpus_vecs: np.ndarray,
    *,
    threshold: float = 0.92,
) -> tuple[list[MemorizationMatch], np.ndarray | None]:
    """Plain pair-by-pair reference oracle independent of production matching code."""
    unit_corpus: list[tuple[str, np.ndarray]] = []
    for cid, raw in zip(corpus_ids, corpus_vecs):
        v = np.asarray(raw, dtype=np.float64)
        if not np.isfinite(v).all():
            continue
        norm = float(np.linalg.norm(v))
        if math.isfinite(norm) and norm > 0.0:
            unit_corpus.append((str(cid), v / norm))

    matches: list[MemorizationMatch] = []
    for sid, raw_s in zip(sample_ids, sample_vecs):
        sv = np.asarray(raw_s, dtype=np.float64)
        s_norm = float(np.linalg.norm(sv)) if np.isfinite(sv).all() else 0.0
        if not unit_corpus or not math.isfinite(s_norm) or s_norm <= 0.0:
            matches.append(MemorizationMatch(str(sid), None, None, False))
            continue
        su = sv / s_norm
        best_cos = -math.inf
        best_id: str | None = None
        for cid, cu in unit_corpus:
            cos = float(np.dot(su, cu))
            if cos > best_cos or (cos == best_cos and (best_id is None or cid < best_id)):
                best_cos = cos
                best_id = cid
        rounded = round(max(-1.0, min(1.0, best_cos)), 6)
        matches.append(MemorizationMatch(str(sid), best_id, rounded, bool(rounded > threshold)))

    centroid: np.ndarray | None = None
    if unit_corpus:
        mean = sum(cu for _, cu in unit_corpus) / float(len(unit_corpus))
        c_norm = float(np.linalg.norm(mean))
        if math.isfinite(c_norm) and c_norm > 0.0:
            centroid = (mean / c_norm).astype(np.float32)

    return matches, centroid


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
    name: str = "stream-run",
    export_id: str | None = None,
    version_id: str | None = None,
    sample_vecs: list[np.ndarray],
) -> tuple[TrainingRun, list[TrainingSample]]:
    tr_run = TrainingRun(
        dataset_id=dataset_id,
        name=name,
        trainer="aitoolkit",
        status="completed",
        export_id=export_id,
        version_id=version_id,
    )
    db.add(tr_run)
    await db.flush()

    ckpt = TrainingCheckpoint(run_id=tr_run.id, step=200, filename="run_000000200.safetensors")
    db.add(ckpt)
    await db.flush()

    samples: list[TrainingSample] = []
    for idx, vec in enumerate(sample_vecs):
        sample = TrainingSample(
            run_id=tr_run.id,
            checkpoint_id=ckpt.id,
            step=200,
            prompt_index=idx,
            prompt_text=f"prompt {idx}",
            rel_path=f".training_runs/{tr_run.id}/samples/step_000000200_{idx:03d}.png",
            source_filename=f"sample_{idx}.png",
            clip_embedding=_to_blob(vec),
        )
        db.add(sample)
        samples.append(sample)
    await db.flush()
    return tr_run, samples


class _SpyStreamResult:
    """Wrap a SQLAlchemy AsyncResult to observe `.close()` and optionally inject mid-stream cancel."""

    def __init__(self, inner: Any, counter: dict[str, int], *, cancel_on_partition: bool = False) -> None:
        self._inner = inner
        self._counter = counter
        self._cancel_on_partition = cancel_on_partition

    def partitions(self, size: int | None = None):
        async def _gen():
            async for part in self._inner.partitions(size):
                if self._cancel_on_partition:
                    raise asyncio.CancelledError("injected partition cancel")
                yield part

        return _gen()

    async def close(self) -> None:
        self._counter["closed"] += 1
        await self._inner.close()


# ── Streaming accumulator unit tests ──────────────────────────────────────────


@pytest.mark.parametrize("chunk_size", [2, 3])
def test_streaming_accumulator_parity_with_brute_force_and_centroid(chunk_size: int):
    rng = np.random.default_rng(123)
    sample_vecs = rng.normal(size=(6, DIM)).astype(np.float32) * 3.0
    corpus_vecs_raw = rng.normal(size=(11, DIM)).astype(np.float32) * 5.0
    # Plant a strong match in the last chunk.
    sample_vecs[4] = corpus_vecs_raw[10] * 0.995 + rng.normal(scale=0.005, size=DIM).astype(np.float32)

    sample_ids = [f"s-{i}" for i in range(6)]
    corpus_ids = [f"c-{j:02d}" for j in range(11)]
    corpus_blobs = [_to_blob(corpus_vecs_raw[j]) for j in range(11)]
    corpus_decoded = _decode_blobs_float32(corpus_blobs)

    expected_matches, expected_centroid = _brute_force_memorization(
        sample_ids, sample_vecs, corpus_ids, corpus_decoded, threshold=0.92
    )
    assert expected_centroid is not None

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


# ── DB streaming scopes, independent oracle parity & cursor closure ───────────


def test_match_memorization_corpus_streaming_scopes_and_cursor_closure(tmp_path: Path, monkeypatch):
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

                # Spy on `db.stream` to directly verify every streaming cursor calls `await result.close()`.
                stream_counts = {"opened": 0, "closed": 0}
                cancel_next_partition = False
                real_stream = db.stream

                async def _spy_stream(stmt, *args, **kwargs):
                    nonlocal cancel_next_partition
                    stream_counts["opened"] += 1
                    inner = await real_stream(stmt, *args, **kwargs)
                    should_cancel = cancel_next_partition
                    cancel_next_partition = False
                    return _SpyStreamResult(inner, stream_counts, cancel_on_partition=should_cancel)

                monkeypatch.setattr(db, "stream", _spy_stream)

                sample_ids = ["s-exp", "s-ver", "s-live", "s-other"]
                sample_vecs = np.stack([v_exp, v_ver, v_live2, v_other])

                expected_scope_corpus = {
                    "export": ([img_exp.id], [_to_blob(v_exp)]),
                    "version": ([img_exp.id, img_ver.id], [_to_blob(v_exp), _to_blob(v_ver)]),
                    "live": (
                        [img_exp.id, img_ver.id, img_live.id, img_live2.id],
                        [_to_blob(v_exp), _to_blob(v_ver), _to_blob(v_live), _to_blob(v_live2)],
                    ),
                }

                for label, run_obj, exp_src, exp_total, exp_emb, exp_streams in [
                    ("export", run_export, "export", 3, 1, 0),
                    ("version", run_version, "version", 4, 2, 1),
                    ("live", run_live, "live", 6, 4, 1),
                ]:
                    before_opened = stream_counts["opened"]
                    before_closed = stream_counts["closed"]
                    progress_events: list[tuple[int, int | None]] = []

                    async def _on_chunk(done: int, total: int | None) -> None:
                        progress_events.append((done, total))

                    src, total, embedded, matches, centroid = await match_memorization_corpus_streaming(
                        db, run_obj, sample_ids, sample_vecs,
                        threshold=0.92, block_size=2, chunk_size=2, on_chunk=_on_chunk,
                    )
                    assert (src, total, embedded) == (exp_src, exp_total, exp_emb), label
                    assert stream_counts["opened"] - before_opened == exp_streams, label
                    assert stream_counts["closed"] - before_closed == exp_streams, label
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

                    # Independent brute-force oracle parity (matches + corpus centroid).
                    oracle_ids, oracle_blobs = expected_scope_corpus[label]
                    oracle_matches, oracle_centroid = _brute_force_memorization(
                        sample_ids, sample_vecs, oracle_ids, _decode_blobs_float32(oracle_blobs), threshold=0.92
                    )
                    assert matches == oracle_matches, label
                    assert centroid is not None and oracle_centroid is not None
                    assert np.allclose(centroid, oracle_centroid, atol=1e-6), label

                # Empty live corpus & empty version corpus return unmatched + None centroid and close cursors.
                for empty_run, exp_src in [(run_empty, "live"), (run_ver_empty, "version")]:
                    src, total, embedded, matches, centroid = await match_memorization_corpus_streaming(
                        db, empty_run, sample_ids, sample_vecs, chunk_size=2
                    )
                    assert (src, total, embedded, centroid) == (exp_src, 0, 0, None)
                    assert all(m.nn_image_id is None and m.nn_cosine is None and not m.nn_flagged for m in matches)
                assert stream_counts["closed"] == stream_counts["opened"]

                # Mid-stream cancellation on `live` explicitly closes the live cursor.
                seen_chunks = 0
                before_closed = stream_counts["closed"]

                async def _cancel_first_chunk(done: int, total: int | None) -> None:
                    nonlocal seen_chunks
                    seen_chunks += 1
                    raise asyncio.CancelledError("stop after first chunk")

                with pytest.raises(asyncio.CancelledError):
                    await match_memorization_corpus_streaming(
                        db, run_live, sample_ids, sample_vecs, chunk_size=2, on_chunk=_cancel_first_chunk
                    )
                assert seen_chunks == 1
                assert stream_counts["closed"] == before_closed + 1
                assert stream_counts["closed"] == stream_counts["opened"]

                # Mid-stream cancellation during `version` ID scan explicitly closes the version cursor.
                before_closed = stream_counts["closed"]
                cancel_next_partition = True
                with pytest.raises(asyncio.CancelledError):
                    await match_memorization_corpus_streaming(
                        db, run_version, sample_ids, sample_vecs, chunk_size=2
                    )
                assert stream_counts["closed"] == before_closed + 1
                assert stream_counts["closed"] == stream_counts["opened"]
                assert CORPUS_STREAM_CHUNK == 4096

                # Session remains healthy after cancelled streams.
                still_ok = await db.get(TrainingRun, run_live.id)
                assert still_ok is not None

    run(scenario())


# ── End-to-end job progress (PM-008) & mid-scan cancellation tests ────────────


def test_memorization_job_compare_phase_emits_pm008_zero_counters(tmp_path: Path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("m14-pm008-progress")
            vecs = [_basis_vec(i) for i in range(6)]

            async with env.Session() as db:
                imgs = [
                    await _seed_image(db, ds["id"], f"img_{i}.png", clip_embedding=_to_blob(vecs[i]))
                    for i in range(6)
                ]
                exp = DatasetExport(
                    dataset_id=ds["id"],
                    export_kind="aitoolkit",
                    output_dir=str(tmp_path / "exp-prog"),
                    image_count=6,
                    image_ids=[img.id for img in imgs],
                )
                db.add(exp)
                await db.flush()

                run_live, _ = await _seed_run_with_samples(
                    db, ds["id"], name="live-prog", sample_vecs=[vecs[0], vecs[5]]
                )
                run_export, _ = await _seed_run_with_samples(
                    db, ds["id"], name="export-prog", export_id=exp.id, sample_vecs=[vecs[0], vecs[5]]
                )
                await db.commit()
                live_id, export_id = run_live.id, run_export.id

            # Use 2-image chunks (3 chunks) and disable emit throttling so every chunk emits.
            monkeypatch.setattr(memorization, "CORPUS_STREAM_CHUNK", 2)
            monkeypatch.setattr(memorization, "_PROGRESS_THROTTLE_S", 0.0)

            seen: list[dict[str, Any]] = []
            real_emit = broadcaster.emit

            async def _capturing_emit(job_id: str, payload: dict[str, Any]) -> None:
                seen.append(dict(payload))
                await real_emit(job_id, payload)

            monkeypatch.setattr(broadcaster, "emit", _capturing_emit)

            for scope_label, target_run_id in [("live", live_id), ("export", export_id)]:
                seen.clear()
                async with env.Session() as db:
                    job = await enqueue_memorization_check(db, target_run_id, threshold=0.92)
                finished = await wait_for_job(env, job.id)
                assert finished["status"] == "completed", (scope_label, finished)

                # Worker progress events from `_emit_progress` carry `percent` (excluding
                # generic `job_queue` lifecycle pending/running/completed frames).
                progress = [
                    p for p in seen
                    if p.get("type") == "progress"
                    and p.get("job_id") == job.id
                    and p.get("status") == "running"
                    and "percent" in p
                ]
                assert progress, scope_label

                # Every job progress payload includes valid non-negative counters (never omitted).
                for p in progress:
                    assert "done" in p and "total" in p, (scope_label, p)
                    assert isinstance(p["done"], int) and p["done"] >= 0, (scope_label, p)
                    assert isinstance(p["total"], int) and p["total"] >= 0, (scope_label, p)
                    if p["total"] > 0:
                        assert p["done"] <= p["total"], (scope_label, p)

                # PM-008: every compare-phase event pins done=0, total=0 and reports counts in message.
                compare_events = [p for p in progress if "Comparing" in str(p.get("message", ""))]
                chunk_events = [p for p in progress if "Comparing against corpus" in str(p.get("message", ""))]
                assert len(chunk_events) == 3, (scope_label, compare_events)
                for p in compare_events:
                    assert p["done"] == 0 and p["total"] == 0, (scope_label, p)
                    assert 75.0 <= float(p["percent"]) <= 82.0, (scope_label, p)
                if scope_label == "live":
                    assert "(2 images scanned)" in chunk_events[0]["message"]
                    assert "(6 images scanned)" in chunk_events[-1]["message"]
                else:
                    assert "2/6" in chunk_events[0]["message"]
                    assert "6/6" in chunk_events[-1]["message"]

    run(scenario())


def test_memorization_job_cancels_mid_corpus_scan(tmp_path: Path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("m14-cancel-scan")
            vecs = [_basis_vec(i) for i in range(6)]

            async with env.Session() as db:
                for i in range(6):
                    await _seed_image(db, ds["id"], f"img_{i}.png", clip_embedding=_to_blob(vecs[i]))
                tr_run, samples = await _seed_run_with_samples(
                    db, ds["id"], name="cancel-mid-scan", sample_vecs=[vecs[0], vecs[5]]
                )
                await db.commit()
                run_id = tr_run.id
                sample_ids = [s.id for s in samples]

            monkeypatch.setattr(memorization, "CORPUS_STREAM_CHUNK", 2)

            chunks_processed = 0
            active_job_id: dict[str, str | None] = {"id": None}
            real_add_blob_chunk = StreamingMemorizationAccumulator.add_blob_chunk

            def _cancel_after_first_chunk(self, chunk_ids, chunk_blobs):
                nonlocal chunks_processed
                chunks_processed += 1
                res = real_add_blob_chunk(self, chunk_ids, chunk_blobs)
                if chunks_processed == 1 and active_job_id["id"] is not None:
                    # Request cooperative cancellation before `_on_corpus_chunk` runs for chunk 1.
                    job_queue.request_cancel(active_job_id["id"])
                return res

            monkeypatch.setattr(
                StreamingMemorizationAccumulator, "add_blob_chunk", _cancel_after_first_chunk
            )

            async with env.Session() as db:
                job = await enqueue_memorization_check(db, run_id, threshold=0.92)
                active_job_id["id"] = job.id

            finished = await wait_for_job(env, job.id)
            assert finished["status"] == "cancelled", finished
            # Proves cancellation halted the corpus scan right after chunk 1 (of 3).
            assert chunks_processed == 1

            async with env.Session() as db:
                refreshed_run = await db.get(TrainingRun, run_id)
                assert refreshed_run is not None
                assert refreshed_run.memorization_checked_at is None
                assert refreshed_run.memorization_flagged_count == 0
                rows = (
                    await db.execute(select(TrainingSample).where(TrainingSample.id.in_(sample_ids)))
                ).scalars().all()
                assert all(r.nn_image_id is None and r.nn_cosine is None and not r.nn_flagged for r in rows)

    run(scenario())
