"""Torch-free tests for M14.1 Batch 3 sample scoring, V2.5 GPU leasing, and memorization jobs.

Covers:
- `aesthetic_scorer.score_clip_embeddings_laion_cpu`: CPU-only scoring, missing-weights `None`,
  `(path, mtime_ns)` cache hit/invalidation, clamping to `[1.0, 10.0]` rounded to 3 decimals
  (skipped cleanly if torch is absent).
- `sample_scoring.py`, `memorization.py`, and HTTP router: torch-free isolated imports, optional
  CPU LAION fallback, V2.5 GPU lease + `auto_unload_after_scoring` + path containment,
  `score_aesthetic_v2_5` end-to-end wiring, `persist_checkpoint_trajectories`, and mid-job race guard.
"""
from __future__ import annotations

import asyncio
import builtins
import math
import os
import subprocess
import sys
import types
from pathlib import Path

import numpy as np
import pytest
from PIL import Image as PILImage
from sqlalchemy import select

from backend.models import Image, TrainingCheckpoint, TrainingRun, TrainingSample
from backend.services import content_grouping
from backend.services.training import memorization, sample_scoring, storage
from backend.services.training.sync import sync_run
from backend.tests.conftest import API, api_env, run, wait_for_job
from backend.workers.job_queue import job_queue

DIM = content_grouping.VECTOR_BYTES // 2  # 768


def _basis_vec(axis: int, dim: int = DIM) -> np.ndarray:
    v = np.zeros(dim, dtype=np.float32)
    v[axis] = 1.0
    return v


def _cos_vec(target_cos: float, axis_a: int = 0, axis_b: int = 1, dim: int = DIM) -> np.ndarray:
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


def _write_image(path: Path, color: tuple[int, int, int] = (50, 100, 190)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = PILImage.new("RGB", (32, 32), color)
    try:
        fmt = "JPEG" if path.suffix.lower() in (".jpg", ".jpeg") else "PNG"
        img.save(path, fmt)
    finally:
        img.close()
    return path


# ── Group E: CPU LAION scorer (unit test; skipped cleanly if torch absent) ────


def test_score_clip_embeddings_laion_cpu_missing_cache_and_clamping(tmp_path: Path, monkeypatch):
    torch = pytest.importorskip("torch")
    from backend.config import settings
    from backend.ml import aesthetic_scorer

    monkeypatch.setattr(settings, "models_cache_dir", tmp_path)
    monkeypatch.setattr(aesthetic_scorer, "_CPU_LAION_MLP_CACHE", None)

    vecs = np.stack([_basis_vec(0), np.zeros(DIM, dtype=np.float32), _basis_vec(1)])
    # Missing weights with download_if_missing=False -> None.
    assert aesthetic_scorer.score_clip_embeddings_laion_cpu(vecs, download_if_missing=False) is None

    # Create deterministic CPU AestheticMLP weights producing extreme values to test clamping.
    weights_path = tmp_path / "laion_aesthetic_sac_logos_ava1_l14.pth"
    mlp = aesthetic_scorer.AestheticMLP(768)
    with torch.no_grad():
        for p in mlp.parameters():
            p.zero_()
        mlp.layers[-1].bias.fill_(14.5)  # above 10.0 -> clamps to 10.0
    torch.save(mlp.state_dict(), weights_path)

    load_calls = 0
    real_load = torch.load

    def _counting_load(*args, **kwargs):
        nonlocal load_calls
        load_calls += 1
        assert kwargs.get("map_location") == "cpu"
        return real_load(*args, **kwargs)

    monkeypatch.setattr(torch, "load", _counting_load)

    scores1 = aesthetic_scorer.score_clip_embeddings_laion_cpu(vecs)
    assert scores1 == [10.0, None, 10.0]
    assert load_calls == 1

    # Second call with same (path, mtime_ns) hits the cache.
    scores2 = aesthetic_scorer.score_clip_embeddings_laion_cpu(vecs)
    assert scores2 == [10.0, None, 10.0]
    assert load_calls == 1

    # Rewrite with below-min bias & bump mtime_ns -> cache reloads and clamps to 1.0.
    with torch.no_grad():
        mlp.layers[-1].bias.fill_(-3.0)
    torch.save(mlp.state_dict(), weights_path)
    bumped_ns = weights_path.stat().st_mtime_ns + 5_000_000_000
    os.utime(weights_path, ns=(bumped_ns, bumped_ns))

    scores3 = aesthetic_scorer.score_clip_embeddings_laion_cpu(vecs)
    assert scores3 == [1.0, None, 1.0]
    assert load_calls == 2


# ── Group F: sample_scoring, memorization job & HTTP end-to-end ───────────────


def test_sample_scoring_and_trajectories_import_without_torch():
    repo_root = Path(__file__).resolve().parents[2]
    code = (
        "import sys; sys.modules['torch'] = None; "
        "import backend.services.training.trajectories, "
        "backend.services.training.sample_scoring, "
        "backend.services.training.memorization, "
        "backend.services.training.memorization_matching; "
        "assert 'backend.ml.aesthetic_scorer' not in sys.modules"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"stderr:\n{proc.stderr}"


def test_score_samples_laion_cpu_optional_handles_import_error(monkeypatch):
    real_import = builtins.__import__

    def _blocking_import(name, *args, **kwargs):
        if name == "backend.ml.aesthetic_scorer":
            raise ImportError("no torch in CI")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _blocking_import)
    out = run(sample_scoring.score_samples_laion_cpu_optional(np.stack([_basis_vec(0)])))
    assert out is None


def test_score_samples_v2_5_gpu_containment_lease_and_unload(tmp_path: Path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("v25-unit")
            ds_folder = Path(ds["folder_path"])
            good_rel = ".training_runs/r1/samples/step_000000100_000.png"
            good_rel2 = ".training_runs/r1/samples/step_000000100_003.png"
            _write_image(ds_folder / good_rel)
            _write_image(ds_folder / good_rel2)
            # Create the out-of-tree file on disk so containment (not missing-file skip) is genuinely tested.
            _write_image(ds_folder.parent / "escape.png")

            async with env.Session() as db:
                tr_run = TrainingRun(dataset_id=ds["id"], name="v25", trainer="aitoolkit")
                db.add(tr_run)
                await db.flush()
                ckpt = TrainingCheckpoint(run_id=tr_run.id, step=100)
                db.add(ckpt)
                await db.flush()
                s_good = TrainingSample(
                    run_id=tr_run.id, checkpoint_id=ckpt.id, step=100, prompt_index=0,
                    rel_path=good_rel, source_filename="good.png",
                )
                s_escape = TrainingSample(
                    run_id=tr_run.id, checkpoint_id=ckpt.id, step=100, prompt_index=1,
                    rel_path="../escape.png", source_filename="escape.png",
                )
                s_missing = TrainingSample(
                    run_id=tr_run.id, checkpoint_id=ckpt.id, step=100, prompt_index=2,
                    rel_path=".training_runs/r1/samples/missing.png", source_filename="missing.png",
                )
                s_good2 = TrainingSample(
                    run_id=tr_run.id, checkpoint_id=ckpt.id, step=100, prompt_index=3,
                    rel_path=good_rel2, source_filename="good2.png",
                )
                db.add_all([s_good, s_escape, s_missing, s_good2])
                await db.commit()

                events: list[str] = []

                class _ModelInUseError(Exception):
                    pass

                class _FakeMM:
                    def __init__(self, raise_in_use: bool = False):
                        self.raise_in_use = raise_in_use

                    async def load_aesthetic_v2_5(self, **_kwargs):
                        events.append("load_v2_5")
                        return types.SimpleNamespace(model="v25-m", processor="v25-p")

                    def lease(self, entry):
                        events.append("lease_enter")

                        class _Ctx:
                            def __enter__(self):
                                return entry

                            def __exit__(self, *_a):
                                events.append("lease_exit")

                        return _Ctx()

                    async def unload(self, model_id: str):
                        events.append(f"unload:{model_id}")
                        if self.raise_in_use:
                            raise _ModelInUseError(model_id)

                async def _fake_score_batch(paths, handle, *, job_id=None, model="laion", progress=None):
                    events.append(f"score:{model}:{len(paths)}")
                    assert handle.model == "v25-m"
                    assert handle.processor == "v25-p"
                    assert Path(paths[0]) == (ds_folder / good_rel).resolve()
                    if len(paths) == 2:
                        assert Path(paths[1]) == (ds_folder / good_rel2).resolve()
                        return [7.42, 8.15]
                    assert len(paths) == 1
                    return [7.42]

                fake_scorer = types.ModuleType("backend.ml.aesthetic_scorer")
                fake_scorer.score_images_batch = _fake_score_batch  # type: ignore[attr-defined]
                fake_mm = types.ModuleType("backend.ml.model_manager")
                fake_mm.ModelInUseError = _ModelInUseError  # type: ignore[attr-defined]
                fake_mm.model_manager = _FakeMM(raise_in_use=True)  # type: ignore[attr-defined]

                monkeypatch.setitem(sys.modules, "backend.ml.aesthetic_scorer", fake_scorer)
                monkeypatch.setitem(sys.modules, "backend.ml.model_manager", fake_mm)

                out = await sample_scoring.score_samples_v2_5_gpu(
                    db, tr_run, ds_folder, [s_good, s_escape, s_missing, s_good2], job_id="job-1"
                )
                # Skipping s_escape & s_missing preserves exact sample_id alignment for s_good2.
                assert out == {s_good.id: 7.42, s_good2.id: 8.15}
                assert events == [
                    "load_v2_5",
                    "lease_enter",
                    "score:v2_5:2",
                    "lease_exit",
                    "unload:aesthetic_v2_5",
                ]

                # When auto_unload_after_scoring is False, unload must NOT be called.
                from backend.services import threshold_service

                events.clear()
                monkeypatch.setattr(
                    threshold_service,
                    "get_thresholds",
                    lambda _db: asyncio.sleep(0, result=types.SimpleNamespace(auto_unload_after_scoring=False)),
                )
                out2 = await sample_scoring.score_samples_v2_5_gpu(
                    db, tr_run, ds_folder, [s_good], job_id="job-2"
                )
                assert out2 == {s_good.id: 7.42}
                assert "unload:aesthetic_v2_5" not in events

    run(scenario())


def test_persist_checkpoint_trajectories_preserves_v2_5_when_clear_false_and_handles_race(tmp_path: Path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("persist-traj")
            async with env.Session() as db:
                tr_run = TrainingRun(dataset_id=ds["id"], name="traj", trainer="aitoolkit")
                db.add(tr_run)
                await db.flush()
                c0 = TrainingCheckpoint(
                    run_id=tr_run.id, step=0,
                    metrics_json={"val_loss": 0.4, "clip_nn_mean": 0.3, "v2_5_aesthetic_mean": 6.1},
                )
                c200 = TrainingCheckpoint(
                    run_id=tr_run.id, step=200,
                    metrics_json={
                        "val_loss": 0.25,
                        "clip_step0_delta": 0.11,
                        "clip_step_delta": 0.11,
                        "v2_5_aesthetic_mean": 6.9,
                    },
                )
                c400 = TrainingCheckpoint(
                    run_id=tr_run.id, step=400,
                    metrics_json={
                        "val_loss": 0.20,
                        "clip_step0_delta": 0.22,
                        "clip_step_delta": 0.09,
                        "v2_5_aesthetic_mean": 7.3,
                    },
                )
                db.add_all([c0, c200, c400])
                await db.commit()

                # Step 0 raced; step 200 has new LAION/CLIP metrics (clear_v2_5=False); step 400 untouched.
                updated = await sample_scoring.persist_checkpoint_trajectories(
                    db,
                    tr_run.id,
                    trajectories={
                        0: {"clip_nn_mean": 0.99, "clip_step0_delta": 0.0},
                        200: {
                            "clip_nn_mean": 0.72,
                            "clip_step0_delta": 0.18,
                            "clip_step_delta": 0.18,
                            "laion_aesthetic_mean": 6.4,
                        },
                    },
                    raced_steps={0},
                    clear_v2_5=False,
                )
                await db.commit()
                assert updated == 2  # c200 updated + c400 dropped clip_step0_delta; c0 skipped

                await db.refresh(c0)
                await db.refresh(c200)
                await db.refresh(c400)
                # c0 skipped untouched
                assert c0.metrics_json == {"val_loss": 0.4, "clip_nn_mean": 0.3, "v2_5_aesthetic_mean": 6.1}
                # c200 wrote new CLIP/LAION, dropped step0/step deltas, kept val_loss & v2_5_aesthetic_mean
                assert c200.metrics_json == {
                    "val_loss": 0.25,
                    "v2_5_aesthetic_mean": 6.9,
                    "clip_nn_mean": 0.72,
                    "laion_aesthetic_mean": 6.4,
                }
                # c400 untouched step dropped clip_step0_delta (because 0 raced) but kept clip_step_delta & v2_5
                assert c400.metrics_json == {
                    "val_loss": 0.20,
                    "clip_step_delta": 0.09,
                    "v2_5_aesthetic_mean": 7.3,
                }

                # Now clear_v2_5=True replaces old v2_5 on step 200.
                updated2 = await sample_scoring.persist_checkpoint_trajectories(
                    db,
                    tr_run.id,
                    trajectories={200: {"clip_nn_mean": 0.72, "v2_5_aesthetic_mean": 7.5}},
                    raced_steps=set(),
                    clear_v2_5=True,
                )
                await db.commit()
                assert updated2 == 1
                await db.refresh(c200)
                assert c200.metrics_json == {
                    "val_loss": 0.25,
                    "clip_nn_mean": 0.72,
                    "v2_5_aesthetic_mean": 7.5,
                }

    run(scenario())


async def _seed_traj_run(
    env,
    ds: dict,
    name: str,
    specs: list[tuple[int, int, np.ndarray]],
    ckpt_metrics: dict[int, dict[str, float]] | None = None,
    *,
    status: str = "completed",
) -> tuple[str, dict[int, str], list[str]]:
    ds_folder = Path(ds["folder_path"])
    async with env.Session() as db:
        db.add(Image(
            dataset_id=ds["id"], filename=f"{name}_ref.png", original_filename=f"{name}_ref.png",
            file_path=f"/fake/{name}_ref.png", clip_embedding=_to_blob(_basis_vec(0)),
        ))
        tr_run = TrainingRun(dataset_id=ds["id"], name=name, trainer="aitoolkit", status=status)
        db.add(tr_run)
        await db.flush()
        steps = sorted({st for st, _, _ in specs} | set((ckpt_metrics or {}).keys()))
        ckpts: dict[int, TrainingCheckpoint] = {}
        for st in steps:
            ck = TrainingCheckpoint(
                run_id=tr_run.id, step=st, metrics_json=dict((ckpt_metrics or {}).get(st, {})),
            )
            db.add(ck)
            ckpts[st] = ck
        await db.flush()
        sample_ids: list[str] = []
        for st, p_idx, vec in specs:
            rel = f".training_runs/{tr_run.id}/samples/step_{st:09d}_{p_idx:03d}.png"
            _write_image(ds_folder / rel)
            s = TrainingSample(
                run_id=tr_run.id, checkpoint_id=ckpts[st].id, step=st, prompt_index=p_idx,
                prompt_text=f"prompt {p_idx}", rel_path=rel,
                source_filename=f"s_{st}_{p_idx}.png", source_mtime_ns=100,
                clip_embedding=_to_blob(vec),
            )
            db.add(s)
            await db.flush()
            sample_ids.append(s.id)
        await db.commit()
        return tr_run.id, {st: ck.id for st, ck in ckpts.items()}, sample_ids


def test_memorization_check_http_v2_5_and_trajectories_end_to_end(tmp_path: Path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("m14-1-e2e")
            run_id, _, sample_ids = await _seed_traj_run(
                env, ds, "traj-e2e",
                [(0, 0, _basis_vec(1)), (0, 1, _basis_vec(2)), (200, 0, _cos_vec(0.6, 0, 1)), (200, 1, _cos_vec(0.6, 0, 2))],
                {0: {"val_loss": 0.5}, 200: {"val_loss": 0.25}},
            )

            async def _fake_laion(vecs: np.ndarray):
                assert vecs.shape == (4, DIM)
                return [5.2, 5.8, 6.6, 7.0]

            async def _fake_v25(db, run_obj, folder, valid_samples, *, job_id=None, progress=None):
                return {s.id: 6.0 + idx * 0.5 for idx, s in enumerate(valid_samples)}

            monkeypatch.setattr(memorization, "score_samples_laion_cpu_optional", _fake_laion)
            monkeypatch.setattr(memorization, "score_samples_v2_5_gpu", _fake_v25)

            resp = await env.client.post(
                f"{API}/training-runs/{run_id}/memorization-check",
                json={"threshold": 0.92, "score_aesthetic_v2_5": True},
            )
            assert resp.status_code == 200, resp.text
            finished = await wait_for_job(env, resp.json()["job_id"])
            assert finished["status"] == "completed", finished
            assert finished["config"]["score_aesthetic_v2_5"] is True
            rd = finished["result_data"]
            assert (rd["laion_aesthetic_scored"], rd["v2_5_aesthetic_scored"], rd["trajectories_updated"]) == (4, 4, 2)

            detail = (await env.client.get(f"{API}/training-runs/{run_id}")).json()
            by_step = {c["step"]: c["metrics_json"] for c in detail["checkpoints"]}
            assert by_step[0]["val_loss"] == pytest.approx(0.5)
            assert by_step[0]["clip_step0_delta"] == pytest.approx(0.0)
            assert by_step[0]["clip_inter_prompt_sim"] == pytest.approx(0.0, abs=1e-3)
            assert by_step[0]["laion_aesthetic_mean"] == pytest.approx(5.5, abs=1e-3)
            assert by_step[0]["laion_aesthetic_min"] == pytest.approx(5.2, abs=1e-3)
            assert by_step[0]["v2_5_aesthetic_mean"] == pytest.approx(6.25, abs=1e-3)
            assert by_step[0]["v2_5_aesthetic_min"] == pytest.approx(6.0, abs=1e-3)
            assert by_step[200]["val_loss"] == pytest.approx(0.25)
            assert by_step[200]["clip_style_mean"] == pytest.approx(0.6, abs=2e-3)
            assert by_step[200]["clip_inter_prompt_sim"] == pytest.approx(0.36, abs=2e-3)
            assert by_step[200]["clip_step0_delta"] == pytest.approx(0.2, abs=2e-3)
            assert by_step[200]["clip_step_delta"] == pytest.approx(0.2, abs=2e-3)
            assert by_step[200]["laion_aesthetic_mean"] == pytest.approx(6.8, abs=1e-3)
            assert by_step[200]["v2_5_aesthetic_mean"] == pytest.approx(7.25, abs=1e-3)
            assert len(sample_ids) == 4

    run(scenario())


def test_memorization_job_tracks_raced_steps_and_clears_downstream_deltas(tmp_path: Path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("m14-1-race-traj")
            run_id, _, sample_ids = await _seed_traj_run(
                env, ds, "race-traj",
                [(0, 0, _basis_vec(1)), (200, 0, _cos_vec(0.6, 0, 1))],
                {0: {"val_loss": 0.4}, 200: {"val_loss": 0.2, "clip_step0_delta": 0.99, "clip_step_delta": 0.99}},
            )
            s0_id = sample_ids[0]

            async def _racy_laion(vecs: np.ndarray):
                async with env.Session() as sync_db:
                    row = await sync_db.get(TrainingSample, s0_id)
                    assert row is not None
                    row.source_filename = "replaced0.png"
                    row.source_mtime_ns = 999
                    await sync_db.commit()
                return [5.5, 6.8]

            monkeypatch.setattr(memorization, "score_samples_laion_cpu_optional", _racy_laion)
            async with env.Session() as db:
                job = await memorization.enqueue_memorization_check(db, run_id)
            finished = await wait_for_job(env, job.id)
            assert finished["status"] == "completed", finished
            assert (finished["result_data"]["laion_aesthetic_scored"], finished["result_data"]["trajectories_updated"]) == (1, 1)

            by_step = {c["step"]: c["metrics_json"] for c in (await env.client.get(f"{API}/training-runs/{run_id}")).json()["checkpoints"]}
            assert by_step[0] == {"val_loss": 0.4}
            assert "clip_step0_delta" not in by_step[200] and "clip_step_delta" not in by_step[200]
            assert by_step[200]["clip_style_mean"] == pytest.approx(0.6, abs=2e-3)
            assert by_step[200]["laion_aesthetic_mean"] == pytest.approx(6.8, abs=1e-3)

    run(scenario())


def test_memorization_job_detects_concurrent_sync_additions(tmp_path: Path, monkeypatch):
    """Concurrent Sync inserting a new sample on an existing step OR a new intermediate
    checkpoint step during scoring marks those steps raced and drops invalid downstream deltas."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("m14-1-race-additions")
            base_specs = [(0, 0, _basis_vec(1)), (200, 0, _cos_vec(0.6, 0, 1)), (400, 0, _basis_vec(0))]
            base_metrics = {
                0: {"val_loss": 0.5},
                200: {"val_loss": 0.3, "clip_nn_mean": 0.42},
                400: {"val_loss": 0.2, "clip_step_delta": 0.77},
            }

            # Case 1: concurrent Sync adds a new sample to existing step 200.
            run_id_a, ckpts_a, _ = await _seed_traj_run(env, ds, "race-add-sample", base_specs, base_metrics)

            async def _sync_adds_sample(vecs: np.ndarray):
                async with env.Session() as sync_db:
                    sync_db.add(TrainingSample(
                        run_id=run_id_a, checkpoint_id=ckpts_a[200], step=200, prompt_index=1,
                        rel_path=f".training_runs/{run_id_a}/samples/step_000000200_001.png",
                        source_filename="s_200_1.png", source_mtime_ns=200,
                    ))
                    await sync_db.commit()
                return [5.5, 6.2, 7.1]

            monkeypatch.setattr(memorization, "score_samples_laion_cpu_optional", _sync_adds_sample)
            async with env.Session() as db:
                job_a = await memorization.enqueue_memorization_check(db, run_id_a)
            fin_a = await wait_for_job(env, job_a.id)
            assert fin_a["status"] == "completed" and fin_a["result_data"]["laion_aesthetic_scored"] == 2
            by_a = {c["step"]: c["metrics_json"] for c in (await env.client.get(f"{API}/training-runs/{run_id_a}")).json()["checkpoints"]}
            assert by_a[200] == {"val_loss": 0.3, "clip_nn_mean": 0.42}
            assert "clip_step_delta" not in by_a[400]
            assert by_a[400]["clip_style_mean"] == pytest.approx(1.0, abs=2e-3)
            assert by_a[400]["clip_step0_delta"] == pytest.approx(1.0, abs=2e-3)

            # Case 2: concurrent Sync inserts a weights-only checkpoint at step 300 (no samples):
            # step 400 keeps its clip_step_delta vs step 200; adding a *sampled* step 300 drops it.
            run_id_b, _, _ = await _seed_traj_run(env, ds, "race-add-ckpt", base_specs, base_metrics)

            async def _sync_adds_weights_only_ckpt(vecs: np.ndarray):
                async with env.Session() as sync_db:
                    sync_db.add(TrainingCheckpoint(run_id=run_id_b, step=300, metrics_json={"val_loss": 0.25}))
                    await sync_db.commit()
                return [5.5, 6.2, 7.1]

            monkeypatch.setattr(memorization, "score_samples_laion_cpu_optional", _sync_adds_weights_only_ckpt)
            async with env.Session() as db:
                job_b = await memorization.enqueue_memorization_check(db, run_id_b)
            assert (await wait_for_job(env, job_b.id))["status"] == "completed"
            by_b = {c["step"]: c["metrics_json"] for c in (await env.client.get(f"{API}/training-runs/{run_id_b}")).json()["checkpoints"]}
            assert by_b[200]["clip_step_delta"] == pytest.approx(0.2, abs=2e-3)
            assert by_b[300] == {"val_loss": 0.25}
            assert by_b[400]["clip_step_delta"] == pytest.approx(0.4, abs=2e-3)

            # Case 3: concurrent Sync adds a *sampled* checkpoint at step 300 -> step 400 drops clip_step_delta.
            run_id_c, _, _ = await _seed_traj_run(env, ds, "race-add-sampled-ckpt", base_specs, base_metrics)

            async def _sync_adds_sampled_ckpt(vecs: np.ndarray):
                async with env.Session() as sync_db:
                    ck300 = TrainingCheckpoint(run_id=run_id_c, step=300, metrics_json={"val_loss": 0.25})
                    sync_db.add(ck300)
                    await sync_db.flush()
                    sync_db.add(TrainingSample(
                        run_id=run_id_c, checkpoint_id=ck300.id, step=300, prompt_index=0,
                        rel_path=f".training_runs/{run_id_c}/samples/step_000000300_000.png",
                        source_filename="s_300_0.png", source_mtime_ns=300,
                    ))
                    await sync_db.commit()
                return [5.5, 6.2, 7.1]

            monkeypatch.setattr(memorization, "score_samples_laion_cpu_optional", _sync_adds_sampled_ckpt)
            async with env.Session() as db:
                job_c = await memorization.enqueue_memorization_check(db, run_id_c)
            assert (await wait_for_job(env, job_c.id))["status"] == "completed"
            by_c = {c["step"]: c["metrics_json"] for c in (await env.client.get(f"{API}/training-runs/{run_id_c}")).json()["checkpoints"]}
            assert "clip_step_delta" not in by_c[400]
            assert by_c[400]["clip_step0_delta"] == pytest.approx(1.0, abs=2e-3)

    run(scenario())


def test_memorization_job_v2_5_all_fail_partial_fail_and_load_error_preserve_clip_and_prior_v25(
    tmp_path: Path, monkeypatch
):
    """Decision E (Findings 4 & 12, PM-023): CLIP results commit BEFORE V2.5; V2.5 all-fail,
    partial-fail, and load error keep CLIP + earlier V2.5 values on failed steps and write
    `failed_count` + `failure_summary`."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("m14-1-v25-fail")
            run_id, _, s_ids = await _seed_traj_run(
                env, ds, "v25-fail",
                [
                    (0, 0, _basis_vec(1)),
                    (0, 1, _basis_vec(2)),
                    (250, 0, _cos_vec(0.6, 0, 1)),
                    (250, 1, _cos_vec(0.6, 0, 2)),
                    (500, 0, _basis_vec(0)),
                    (500, 1, _basis_vec(0)),
                ],
                {
                    0: {"val_loss": 0.4, "v2_5_aesthetic_mean": 6.0, "v2_5_aesthetic_min": 5.8},
                    250: {"val_loss": 0.3, "v2_5_aesthetic_mean": 6.0, "v2_5_aesthetic_min": 5.9},
                    500: {"val_loss": 0.2, "v2_5_aesthetic_mean": 6.0, "v2_5_aesthetic_min": 6.0},
                },
            )

            async def _fake_laion(vecs: np.ndarray):
                return [5.5] * vecs.shape[0]

            monkeypatch.setattr(memorization, "score_samples_laion_cpu_optional", _fake_laion)

            # 1) Partial V2.5 failure (4 of 6 fail: only step 0 succeeds): CLIP saved,
            #    step 0 gets new V2.5, steps 250 & 500 preserve earlier 6.0, PM-023 fields set.
            async def _partial_v25(db, run_obj, folder, valid_samples, *, job_id=None, progress=None):
                return {s_ids[0]: 7.0, s_ids[1]: 7.5}

            monkeypatch.setattr(memorization, "score_samples_v2_5_gpu", _partial_v25)
            async with env.Session() as db:
                job_part = await memorization.enqueue_memorization_check(db, run_id, threshold=0.88, score_aesthetic_v2_5=True)
            fin_part = await wait_for_job(env, job_part.id)
            assert fin_part["status"] == "completed", fin_part
            rd_p = fin_part["result_data"]
            assert rd_p["v2_5_aesthetic_scored"] == 2
            assert rd_p["v2_5_aesthetic_failed"] == 4
            assert rd_p["failed_count"] == 4
            assert "4/6" in (rd_p["failure_summary"] or "")
            by_step_p = {
                c["step"]: c["metrics_json"]
                for c in (await env.client.get(f"{API}/training-runs/{run_id}")).json()["checkpoints"]
            }
            assert by_step_p[0]["v2_5_aesthetic_mean"] == pytest.approx(7.25)
            assert by_step_p[250]["v2_5_aesthetic_mean"] == pytest.approx(6.0)
            assert by_step_p[500]["v2_5_aesthetic_mean"] == pytest.approx(6.0)
            assert by_step_p[500]["clip_style_mean"] == pytest.approx(1.0, abs=2e-3)

            # 2) All-fail V2.5 (returns {}) still commits new CLIP threshold and keeps prior V2.5.
            async def _all_fail_v25(db, run_obj, folder, valid_samples, *, job_id=None, progress=None):
                return {}

            monkeypatch.setattr(memorization, "score_samples_v2_5_gpu", _all_fail_v25)
            async with env.Session() as db:
                job_all = await memorization.enqueue_memorization_check(db, run_id, threshold=0.77, score_aesthetic_v2_5=True)
            fin_all = await wait_for_job(env, job_all.id)
            assert fin_all["status"] == "completed", fin_all
            assert fin_all["result_data"]["failed_count"] == 6
            assert fin_all["result_data"]["v2_5_aesthetic_failed"] == 6
            detail_all = (await env.client.get(f"{API}/training-runs/{run_id}")).json()
            assert detail_all["memorization_threshold"] == pytest.approx(0.77)
            by_step_all = {c["step"]: c["metrics_json"] for c in detail_all["checkpoints"]}
            assert by_step_all[0]["v2_5_aesthetic_mean"] == pytest.approx(7.25)
            assert by_step_all[250]["v2_5_aesthetic_mean"] == pytest.approx(6.0)

            # 3) V2.5 load/runtime error still commits new CLIP threshold and records failure_summary.
            async def _boom_v25(db, run_obj, folder, valid_samples, *, job_id=None, progress=None):
                raise RuntimeError("CUDA out of memory")

            monkeypatch.setattr(memorization, "score_samples_v2_5_gpu", _boom_v25)
            async with env.Session() as db:
                job_err = await memorization.enqueue_memorization_check(db, run_id, threshold=0.81, score_aesthetic_v2_5=True)
            fin_err = await wait_for_job(env, job_err.id)
            assert fin_err["status"] == "completed", fin_err
            assert fin_err["result_data"]["failed_count"] == 6
            assert "CUDA out of memory" in (fin_err["result_data"]["failure_summary"] or "")
            detail_err = (await env.client.get(f"{API}/training-runs/{run_id}")).json()
            assert detail_err["memorization_threshold"] == pytest.approx(0.81)

    run(scenario())


def test_memorization_job_preserves_laion_when_weights_missing_and_handles_deleted_run(
    tmp_path: Path, monkeypatch
):
    """Findings 14 & 17: missing LAION weights keep stored `laion_aesthetic_*`; deleting a run
    mid-check fails with a clear deleted-run message rather than raw StaleDataError."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("m14-1-laion-del")
            run_id, _, _ = await _seed_traj_run(
                env, ds, "laion-keep",
                [(0, 0, _basis_vec(1)), (250, 0, _basis_vec(0))],
                {
                    0: {"val_loss": 0.4, "laion_aesthetic_mean": 5.9, "laion_aesthetic_min": 5.9},
                    250: {"val_loss": 0.2, "laion_aesthetic_mean": 6.4, "laion_aesthetic_min": 6.4},
                },
            )
            # Missing LAION weights -> returns None -> stored LAION values survive.
            monkeypatch.setattr(
                memorization,
                "score_samples_laion_cpu_optional",
                lambda vecs: asyncio.sleep(0, result=None),
            )
            async with env.Session() as db:
                job = await memorization.enqueue_memorization_check(db, run_id)
            fin = await wait_for_job(env, job.id)
            assert fin["status"] == "completed", fin
            by_step = {
                c["step"]: c["metrics_json"]
                for c in (await env.client.get(f"{API}/training-runs/{run_id}")).json()["checkpoints"]
            }
            assert by_step[0]["laion_aesthetic_mean"] == pytest.approx(5.9)
            assert by_step[250]["laion_aesthetic_mean"] == pytest.approx(6.4)

            # Deleting the run mid-check yields a clean message (Finding 17).
            async def _delete_during_laion(vecs: np.ndarray):
                resp = await env.client.delete(f"{API}/training-runs/{run_id}")
                assert resp.status_code == 204
                return None

            monkeypatch.setattr(memorization, "score_samples_laion_cpu_optional", _delete_during_laion)
            async with env.Session() as db:
                job_del = await memorization.enqueue_memorization_check(db, run_id)
            fin_del = await wait_for_job(env, job_del.id)
            assert fin_del["status"] == "failed"
            assert "deleted" in (fin_del["error_msg"] or "").lower()
            assert "UPDATE statement" not in (fin_del["error_msg"] or "")

    run(scenario())


def test_memorization_embed_releases_write_lock_when_all_updates_match_zero_rows(
    tmp_path: Path, monkeypatch
):
    """Finding 13: when every embedding UPDATE matches 0 rows (replaced by Sync), commit still
    runs so SQLite's write lock is released before V2.5 scoring."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("m14-1-lock")
            run_id, _, s_ids = await _seed_traj_run(
                env, ds, "lock-run",
                [(0, 0, _basis_vec(1))],
                {0: {"val_loss": 0.4}},
            )
            # Clear embedding so _embed_missing_samples runs.
            async with env.Session() as db:
                row = await db.get(TrainingSample, s_ids[0])
                assert row is not None
                row.clip_embedding = None
                await db.commit()

            async def _fake_extract(paths, _model, *, job_id=None, progress=None):
                # Replace mtime in another session so conditional UPDATE matches 0 rows.
                async with env.Session() as other_db:
                    r = await other_db.get(TrainingSample, s_ids[0])
                    assert r is not None
                    r.source_mtime_ns = 999999
                    r.clip_embedding = _to_blob(_basis_vec(1))
                    await other_db.commit()
                return [_to_blob(_basis_vec(1))]

            class _FakeMM:
                async def load_aesthetic(self, **_kw):
                    return types.SimpleNamespace(model="m")

                def lease(self, entry):
                    class _C:
                        def __enter__(self):
                            return entry

                        def __exit__(self, *_a):
                            return False

                    return _C()

                async def unload(self, _mid):
                    return None

            fake_scorer = types.ModuleType("backend.ml.aesthetic_scorer")
            fake_scorer.extract_clip_embeddings_batch = _fake_extract  # type: ignore[attr-defined]
            fake_mm = types.ModuleType("backend.ml.model_manager")
            fake_mm.ModelInUseError = Exception  # type: ignore[attr-defined]
            fake_mm.model_manager = _FakeMM()  # type: ignore[attr-defined]
            monkeypatch.setitem(sys.modules, "backend.ml.aesthetic_scorer", fake_scorer)
            monkeypatch.setitem(sys.modules, "backend.ml.model_manager", fake_mm)
            monkeypatch.setattr(memorization, "score_samples_laion_cpu_optional", lambda vecs: asyncio.sleep(0, result=[6.0]))

            concurrent_write_ok = False

            async def _v25_checks_no_lock(db, run_obj, folder, valid_samples, *, job_id=None, progress=None):
                nonlocal concurrent_write_ok
                async with env.Session() as writer_db:
                    r = await writer_db.get(TrainingRun, run_id)
                    assert r is not None
                    r.notes = "concurrent write succeeded"
                    await writer_db.commit()
                    concurrent_write_ok = True
                return {s_ids[0]: 7.0}

            monkeypatch.setattr(memorization, "score_samples_v2_5_gpu", _v25_checks_no_lock)
            async with env.Session() as db:
                job = await memorization.enqueue_memorization_check(db, run_id, score_aesthetic_v2_5=True)
            fin = await wait_for_job(env, job.id)
            assert fin["status"] == "completed", fin
            assert concurrent_write_ok is True

    run(scenario())


def test_sync_copy_window_race_with_clip_check_does_not_keep_stale_or_wipe_metrics(
    tmp_path: Path, monkeypatch
):
    """Finding 5: a CLIP check finishing while Sync is inside `stage_sync_samples` neither
    leaves stale CLIP/nn scores on a replaced step nor loses CLIP metrics on a loss-only Sync."""
    from backend.tests.test_training_trajectories import _build_aitk_run

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("m14-1-sync-race")
            ds_folder = Path(ds["folder_path"])
            async with env.Session() as db:
                db.add(Image(
                    dataset_id=ds["id"], filename="ref.png", original_filename="ref.png",
                    file_path="/fake/ref.png", clip_embedding=_to_blob(_basis_vec(0)),
                ))
                await db.commit()

            run_dir = _build_aitk_run(tmp_path / "race_run", dataset_folder=ds_folder, name="race", steps=[0, 250, 500])
            created = (await env.client.post(
                f"{API}/datasets/{ds['id']}/training-runs",
                json={"trainer": "aitoolkit", "source_dir": str(run_dir)},
            )).json()
            run_id = created["id"]

            # Pre-populate sample CLIP blobs so check runs without GPU.
            async with env.Session() as db:
                samples = (await db.execute(select(TrainingSample).where(TrainingSample.run_id == run_id))).scalars().all()
                for s in samples:
                    s.clip_embedding = _to_blob(_basis_vec(0))
                await db.commit()

            # Mutate step 500's sample on disk so Sync will replace it, and add a new loss value.
            sample_500 = run_dir / "samples" / "1700000300__000000500_0.jpg"
            _write_image(sample_500, color=(210, 30, 30))
            future_ns = sample_500.stat().st_mtime_ns + 5_000_000_000
            os.utime(sample_500, ns=(future_ns, future_ns))

            monkeypatch.setattr(
                memorization,
                "score_samples_laion_cpu_optional",
                lambda vecs: asyncio.sleep(0, result=[6.1] * vecs.shape[0]),
            )

            # Hold `stage_sync_samples` open while a full CLIP check runs and commits.
            entered_stage = asyncio.Event()
            release_stage = asyncio.Event()
            real_stage = storage.stage_sync_samples
            loop = asyncio.get_running_loop()

            def _holding_stage(*args, **kwargs):
                loop.call_soon_threadsafe(entered_stage.set)
                fut = asyncio.run_coroutine_threadsafe(release_stage.wait(), loop)
                fut.result(timeout=15)
                return real_stage(*args, **kwargs)

            monkeypatch.setattr(storage, "stage_sync_samples", _holding_stage)

            async def _do_sync():
                async with env.Session() as sync_db:
                    return await sync_run(
                        sync_db,
                        run_id,
                        loss_csv_text="step,loss,val_loss\n0,0.5,0.45\n250,0.3,0.28\n500,0.2,0.18\n",
                    )

            sync_task = asyncio.create_task(_do_sync())
            await asyncio.wait_for(entered_stage.wait(), timeout=10)

            async with env.Session() as db:
                job = await memorization.enqueue_memorization_check(db, run_id)
            fin = await wait_for_job(env, job.id)
            assert fin["status"] == "completed", fin

            release_stage.set()
            detail, diff = await sync_task
            assert diff.samples_updated == 1
            by_step = {c["step"]: c["metrics_json"] for c in detail["checkpoints"]}
            # Step 500 was replaced -> its CLIP keys were cleared AND its sample is unchecked again.
            assert "clip_nn_mean" not in (by_step[500] or {})
            assert detail["unchecked_sample_count"] == 1
            # Steps 0 & 250 were untouched -> their newly committed CLIP keys survived the loss refresh!
            assert "clip_nn_mean" in (by_step[0] or {})
            assert "clip_nn_mean" in (by_step[250] or {})

    run(scenario())


def test_laion_cpu_optional_passes_download_if_missing_false_and_v25_cancel(tmp_path: Path, monkeypatch):
    """Mutation gaps: CPU LAION never triggers download; cancel during V2.5 cancels cleanly."""
    seen_kwargs: dict = {}

    def _fake_laion_fn(arr, **kwargs):
        seen_kwargs.update(kwargs)
        return [6.0] * arr.shape[0]

    fake_mod = types.ModuleType("backend.ml.aesthetic_scorer")
    fake_mod.score_clip_embeddings_laion_cpu = _fake_laion_fn  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "backend.ml.aesthetic_scorer", fake_mod)
    out = run(sample_scoring.score_samples_laion_cpu_optional(np.stack([_basis_vec(0)])))
    assert out == [6.0]
    assert seen_kwargs.get("download_if_missing") is False

    async def cancel_scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("m14-1-v25-cancel")
            run_id, _, s_ids = await _seed_traj_run(
                env, ds, "v25-cancel",
                [(0, 0, _basis_vec(1))],
                {0: {"val_loss": 0.4}},
            )
            monkeypatch.setattr(memorization, "score_samples_laion_cpu_optional", lambda vecs: asyncio.sleep(0, result=[6.0]))

            async def _cancelling_v25(db, run_obj, folder, valid_samples, *, job_id=None, progress=None):
                assert job_id is not None
                job_queue.request_cancel(job_id)
                return {s_ids[0]: 7.8}

            monkeypatch.setattr(memorization, "score_samples_v2_5_gpu", _cancelling_v25)
            async with env.Session() as db:
                job = await memorization.enqueue_memorization_check(db, run_id, score_aesthetic_v2_5=True)
            fin = await wait_for_job(env, job.id)
            assert fin["status"] == "cancelled", fin
            by_step = {
                c["step"]: c["metrics_json"]
                for c in (await env.client.get(f"{API}/training-runs/{run_id}")).json()["checkpoints"]
            }
            assert "v2_5_aesthetic_mean" not in (by_step[0] or {})

    run(cancel_scenario())
