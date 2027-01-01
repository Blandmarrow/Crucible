"""Torch-free tests for M14.1 Batch 3: Sync metrics_json merge, CLIP & aesthetic trajectories.

Covers:
- `types.py`: `CLIP_METRIC_KEYS`, `CLIP_METRIC_PREFIXES`, case-insensitive `is_clip_metric_key`,
  and immutable `merge_loss_metrics` / `merge_clip_metrics`.
- `service.py` & `sync.py`: import-time hostile key stripping, two-pass Sync preservation of
  CLIP/aesthetic keys, dirty-step invalidation, selective-step Sync downstream delta invalidation,
  newly-added checkpoint predecessor invalidation, and accurate `checkpoints_updated` counts.
- `summary.py`: `aesthetic_model` (`"laion"` | `"v2_5"` | `"mixed"` | `None`) and
  `aesthetic_model_counts` across `live`, `version`, and `export` scopes.
- `trajectories.py`: pure-NumPy math for all 11 CLIP + mode-collapse + aesthetic metrics and
  `filter_raced_trajectories`.
- `aesthetic_scorer.score_clip_embeddings_laion_cpu`: CPU-only scoring, missing-weights `None`,
  `(path, mtime_ns)` cache hit/invalidation, clamping to `[1.0, 10.0]` rounded to 3 decimals
  (skipped cleanly if torch is absent).
- `sample_scoring.py`, `memorization.py`, and HTTP router: torch-free isolated imports, optional
  CPU LAION fallback, V2.5 GPU lease + `auto_unload_after_scoring` + path containment,
  `score_aesthetic_v2_5` end-to-end wiring, `persist_checkpoint_trajectories`, and mid-job race guard.
"""
from __future__ import annotations

import builtins
import math
import os
import sqlite3
import subprocess
import sys
import types
from pathlib import Path

import numpy as np
import pytest
import yaml
from PIL import Image as PILImage
from sqlalchemy import select

from backend.database import utcnow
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
from backend.services.training import memorization, sample_scoring
from backend.services.training.service import _make_checkpoint_row
from backend.services.training.summary import build_dataset_summary
from backend.services.training.trajectories import (
    TrajectorySampleInput,
    compute_checkpoint_trajectories_sync,
    filter_raced_trajectories,
)
from backend.services.training.types import (
    CLIP_METRIC_KEYS,
    CLIP_METRIC_PREFIXES,
    ParsedCheckpoint,
    is_clip_metric_key,
    merge_clip_metrics,
    merge_loss_metrics,
)
from backend.tests.conftest import API, api_env, run, wait_for_job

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


def _write_aitk_loss_db(
    db_path: Path,
    rows: list[tuple[int, float, float, dict[str, float] | None]],
) -> None:
    con = sqlite3.connect(str(db_path))
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("CREATE TABLE IF NOT EXISTS steps (step INTEGER PRIMARY KEY, wall_time REAL NOT NULL)")
        con.execute(
            "CREATE TABLE IF NOT EXISTS metric_keys ("
            "key TEXT PRIMARY KEY, first_seen_step INTEGER, last_seen_step INTEGER)"
        )
        con.execute(
            "CREATE TABLE IF NOT EXISTS metrics ("
            "step INTEGER NOT NULL, key TEXT NOT NULL, value_real REAL, value_text TEXT, "
            "PRIMARY KEY (step, key))"
        )
        seen_keys: dict[str, list[int]] = {}
        for step, loss, lr, extras in rows:
            con.execute("INSERT OR REPLACE INTO steps (step, wall_time) VALUES (?, ?)", (step, float(step)))
            for k, val in [("loss/loss", loss), ("learning_rate", lr), *((extras or {}).items())]:
                con.execute(
                    "INSERT OR REPLACE INTO metrics (step, key, value_real, value_text) VALUES (?, ?, ?, NULL)",
                    (step, k, val),
                )
                seen_keys.setdefault(k, []).append(step)
        for k, steps_list in seen_keys.items():
            con.execute(
                "INSERT OR REPLACE INTO metric_keys (key, first_seen_step, last_seen_step) VALUES (?, ?, ?)",
                (k, min(steps_list), max(steps_list)),
            )
        con.commit()
    finally:
        con.close()


def _build_aitk_run(
    run_dir: Path,
    *,
    dataset_folder: Path,
    name: str,
    steps: list[int],
    loss_rows: list[tuple[int, float, float, dict[str, float] | None]] | None = None,
) -> Path:
    run_dir.mkdir(parents=True, exist_ok=True)
    cfg = {
        "job": "extension",
        "config": {
            "name": name,
            "process": [
                {
                    "model": {"name_or_path": "org/base-model", "arch": "flux"},
                    "network": {"type": "lora", "linear": 16, "linear_alpha": 16},
                    "train": {"lr": 1e-4, "optimizer": "adamw8bit", "steps": max(steps or [200]), "batch_size": 1},
                    "datasets": [{"folder_path": str(dataset_folder), "resolution": [1024]}],
                    "sample": {"sample_every": 200, "seed": 42, "samples": [{"prompt": "studio portrait"}]},
                }
            ],
        },
    }
    (run_dir / "config.yaml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
    auto_loss: list[tuple[int, float, float, dict[str, float] | None]] = []
    for idx, step in enumerate(steps):
        if step > 0:
            (run_dir / f"{name}_{step:09d}.safetensors").write_bytes(f"ckpt-{step}".encode())
        _write_image(
            run_dir / "samples" / f"1700000{idx + 1}00__{step:09d}_0.jpg",
            color=(25 + idx * 35, 90, 175),
        )
        auto_loss.append((step, max(0.05, 0.5 - idx * 0.1), 1e-4, {"val_loss": 0.4 - idx * 0.05}))
    _write_aitk_loss_db(run_dir / "loss_log.db", loss_rows if loss_rows is not None else auto_loss)
    return run_dir


# ── Group A: types.py CLIP metric helpers ─────────────────────────────────────


def test_clip_metric_keys_and_immutable_merge_helpers():
    expected_keys = (
        "clip_nn_mean",
        "clip_nn_max",
        "clip_style_mean",
        "clip_memorization_gap",
        "clip_step0_delta",
        "clip_step_delta",
        "clip_inter_prompt_sim",
        "laion_aesthetic_mean",
        "laion_aesthetic_min",
        "v2_5_aesthetic_mean",
        "v2_5_aesthetic_min",
    )
    assert CLIP_METRIC_KEYS == expected_keys
    assert CLIP_METRIC_PREFIXES == ("clip_", "laion_aesthetic_", "v2_5_aesthetic_")

    for key in CLIP_METRIC_KEYS:
        assert is_clip_metric_key(key) is True
        assert is_clip_metric_key(key.upper()) is True
    assert is_clip_metric_key("CLIP_Custom_Future") is True
    assert is_clip_metric_key("LAION_AESTHETIC_P90") is True
    assert is_clip_metric_key("V2_5_Aesthetic_Std") is True
    # Slash-delimited and whitespace-padded hostile variants are normalized and caught (Finding 1).
    assert is_clip_metric_key("clip/nn_max") is True
    assert is_clip_metric_key("  CLIP/custom  ") is True
    assert is_clip_metric_key("LAION_AESTHETIC/mean") is True
    assert is_clip_metric_key("v2_5_aesthetic/min") is True
    assert is_clip_metric_key("val_loss") is False
    assert is_clip_metric_key("grad_norm") is False
    assert is_clip_metric_key("loss/loss") is False
    assert is_clip_metric_key("grad/unet") is False

    # merge_loss_metrics preserves CLIP keys, replaces old loss keys, strips hostile CSV/slash keys, never mutates.
    existing = {"val_loss": 0.4, "old_loss": 0.9, "clip_nn_max": 0.85, "v2_5_aesthetic_mean": 6.4}
    parsed = {
        "val_loss": 0.3,
        "grad/unet": 1.2,
        "CLIP_NN_MAX": 0.11,
        "clip/nn_mean": 0.22,
        "LAION_AESTHETIC/mean": 9.9,
        "v2_5_aesthetic/min": 8.8,
        "laion_aesthetic_mean": 9.9,
    }
    existing_snap = dict(existing)
    parsed_snap = dict(parsed)
    merged = merge_loss_metrics(existing, parsed)
    assert merged == {
        "clip_nn_max": 0.85,
        "v2_5_aesthetic_mean": 6.4,
        "val_loss": 0.3,
        "grad/unet": 1.2,
    }
    assert merged is not existing
    assert existing == existing_snap
    assert parsed == parsed_snap
    assert merge_loss_metrics(None, {"clip/nn_max": 0.99, "V2_5_AESTHETIC/MIN": 5.0}) is None

    # merge_clip_metrics clears prefixes/keys case- and slash-insensitively and preserves non-CLIP + unselected prefixes.
    base = {
        "val_loss": 0.3,
        "clip_nn_max": 0.8,
        "clip/step0_delta": 0.2,
        "LAION_AESTHETIC/mean": 5.5,
        "v2_5_aesthetic_mean": 6.8,
    }
    base_snap = dict(base)
    kept_v25 = merge_clip_metrics(
        base,
        {"clip_nn_max": 0.82},
        clear_prefixes=("clip_", "laion_aesthetic_"),
    )
    assert kept_v25 == {"val_loss": 0.3, "v2_5_aesthetic_mean": 6.8, "clip_nn_max": 0.82}
    assert base == base_snap

    dropped_deltas = merge_clip_metrics(
        base,
        None,
        clear_prefixes=(),
        clear_keys=("clip_step0_delta",),
    )
    assert dropped_deltas == {
        "val_loss": 0.3,
        "clip_nn_max": 0.8,
        "LAION_AESTHETIC/mean": 5.5,
        "v2_5_aesthetic_mean": 6.8,
    }
    assert merge_clip_metrics({"clip/nn_max": 0.7}, None) is None


# ── Group B: Import sanitization & Sync two-pass merge / invalidation ─────────


def test_make_checkpoint_row_sanitizes_hostile_clip_keys():
    ckpt = ParsedCheckpoint(
        step=200,
        loss_mean=0.25,
        metrics_json={
            "val_loss": 0.21,
            "loss/ema": 0.19,
            "clip_nn_max": 0.99,
            "clip/nn_mean": 0.91,
            "LAION_AESTHETIC/mean": 8.8,
            "v2_5_aesthetic/min": 7.7,
        },
    )
    row = _make_checkpoint_row("run-1", ckpt, utcnow())
    assert row.metrics_json == {"val_loss": 0.21, "loss/ema": 0.19}
    assert row.metrics_json is not ckpt.metrics_json


def test_sync_preserves_clip_metrics_on_loss_update_and_invalidates_dirty_and_downstream(tmp_path: Path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("sync-clip-merge")
            run_dir = _build_aitk_run(
                tmp_path / "run_sync",
                dataset_folder=Path(ds["folder_path"]),
                name="sync_traj",
                steps=[0, 200, 400],
            )
            created = (
                await env.client.post(
                    f"{API}/datasets/{ds['id']}/training-runs",
                    json={"trainer": "aitoolkit", "source_dir": str(run_dir)},
                )
            ).json()
            run_id = created["id"]

            # Seed CLIP & aesthetic metrics onto all 3 checkpoints.
            async with env.Session() as db:
                ckpts = {
                    c.step: c
                    for c in (await db.execute(select(TrainingCheckpoint).where(TrainingCheckpoint.run_id == run_id))).scalars()
                }
                ckpts[0].metrics_json = {"val_loss": 0.4, "clip_nn_mean": 0.50, "clip_step0_delta": 0.0, "laion_aesthetic_mean": 5.5, "v2_5_aesthetic_mean": 6.2}
                ckpts[200].metrics_json = {"val_loss": 0.35, "clip_nn_mean": 0.70, "clip_step0_delta": 0.15, "clip_step_delta": 0.15, "laion_aesthetic_mean": 6.0, "v2_5_aesthetic_mean": 6.7}
                ckpts[400].metrics_json = {"val_loss": 0.30, "clip_nn_mean": 0.78, "clip_step0_delta": 0.25, "clip_step_delta": 0.10, "laion_aesthetic_mean": 6.3, "v2_5_aesthetic_mean": 7.1}
                await db.commit()

            # 1) Loss-only Sync (unchanged samples): preserves ALL CLIP/aesthetic keys, updates val_loss,
            # and strips hostile CSV CLIP headers if supplied.
            sync1 = await env.client.post(
                f"{API}/training-runs/{run_id}/sync",
                json={
                    "loss_csv_text": (
                        "step,loss,val_loss,clip_nn_mean\n"
                        "0,0.48,0.39,0.01\n"
                        "200,0.32,0.28,0.01\n"
                        "400,0.20,0.19,0.01\n"
                    )
                },
            )
            assert sync1.status_code == 200, sync1.text
            by_step1 = {c["step"]: c["metrics_json"] for c in sync1.json()["run"]["checkpoints"]}
            # Windowed average over logged steps <= 200: (0.39 + 0.28) / 2 = 0.335
            assert by_step1[200]["val_loss"] == pytest.approx(0.335)
            assert by_step1[200]["clip_nn_mean"] == pytest.approx(0.70)
            assert by_step1[200]["v2_5_aesthetic_mean"] == pytest.approx(6.7)
            assert by_step1[400]["clip_step_delta"] == pytest.approx(0.10)

            # 2) Selective-step Sync (`selected_steps=[200]`) with a replaced sample at step 200:
            #    - step 200 drops all CLIP/aesthetic keys (keeping val_loss from loss_log.db),
            #    - step 400 (omitted from selective Sync!) drops clip_step_delta only (keeps clip_step0_delta & others),
            #    - step 0 stays untouched,
            #    - checkpoints_updated counts 200 and 400 once each (2, no double count).
            sample_200 = run_dir / "samples" / "1700000200__000000200_0.jpg"
            _write_image(sample_200, color=(220, 40, 40))
            future_ns = sample_200.stat().st_mtime_ns + 5_000_000_000
            os.utime(sample_200, ns=(future_ns, future_ns))

            sync2 = await env.client.post(
                f"{API}/training-runs/{run_id}/sync",
                json={"selected_steps": [200]},
            )
            assert sync2.status_code == 200, sync2.text
            diff2 = sync2.json()["diff"]
            assert diff2["samples_updated"] == 1
            assert diff2["checkpoints_updated"] == 2
            by_step2 = {c["step"]: c["metrics_json"] for c in sync2.json()["run"]["checkpoints"]}
            assert by_step2[0]["clip_nn_mean"] == pytest.approx(0.50)
            # Windowed average from loss_log.db at step 200: (0.40 + 0.35) / 2 = 0.375
            assert by_step2[200] == {"val_loss": pytest.approx(0.375)}
            assert "clip_step_delta" not in by_step2[400]
            assert by_step2[400]["clip_step0_delta"] == pytest.approx(0.25)
            assert by_step2[400]["clip_nn_mean"] == pytest.approx(0.78)
            assert by_step2[400]["v2_5_aesthetic_mean"] == pytest.approx(7.1)

            # 3) Selective-step Sync (`selected_steps=[0]`) with replaced step 0 sample:
            #    - step 0 drops all CLIP keys,
            #    - step 400 (omitted from selective Sync!) drops clip_step0_delta because step 0 changed.
            sample_0 = run_dir / "samples" / "1700000100__000000000_0.jpg"
            _write_image(sample_0, color=(15, 220, 90))
            future_ns0 = sample_0.stat().st_mtime_ns + 5_000_000_000
            os.utime(sample_0, ns=(future_ns0, future_ns0))

            sync3 = await env.client.post(
                f"{API}/training-runs/{run_id}/sync",
                json={"selected_steps": [0]},
            )
            assert sync3.status_code == 200, sync3.text
            by_step3 = {c["step"]: c["metrics_json"] for c in sync3.json()["run"]["checkpoints"]}
            assert by_step3[0] == {"val_loss": pytest.approx(0.4)}
            assert "clip_step0_delta" not in by_step3[400]
            assert by_step3[400]["clip_nn_mean"] == pytest.approx(0.78)

            # 4) Inserting a brand-new intermediate checkpoint (step 300, no samples) invalidates
            #    step 400's clip_step_delta because its immediate predecessor changed.
            async with env.Session() as db:
                ckpt_400 = (
                    await db.execute(
                        select(TrainingCheckpoint).where(
                            TrainingCheckpoint.run_id == run_id, TrainingCheckpoint.step == 400
                        )
                    )
                ).scalar_one()
                ckpt_400.metrics_json = {"val_loss": 0.30, "clip_nn_mean": 0.78, "clip_step_delta": 0.09}
                await db.commit()

            (run_dir / "sync_traj_000000300.safetensors").write_bytes(b"ckpt-300")
            sync4 = await env.client.post(f"{API}/training-runs/{run_id}/sync")
            assert sync4.status_code == 200, sync4.text
            assert sync4.json()["diff"]["checkpoints_added"] == 1
            by_step4 = {c["step"]: c["metrics_json"] for c in sync4.json()["run"]["checkpoints"]}
            assert "clip_step_delta" not in by_step4[400]
            assert by_step4[400]["clip_nn_mean"] == pytest.approx(0.78)

    run(scenario())


# ── Group C: summary.py aesthetic_model & counts ──────────────────────────────


def test_dataset_summary_aesthetic_model_detection_across_scopes(tmp_path: Path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("summary-aes")
            ds_id = ds["id"]

            async with env.Session() as db:
                def _img(fname: str, score: float | None, model: str | None) -> Image:
                    return Image(
                        dataset_id=ds_id, filename=fname, original_filename=fname,
                        file_path=f"/fake/{fname}", width=512, height=512,
                        aesthetic_score=score, aesthetic_model=model,
                    )

                img_v25_1 = _img("a.png", 7.2, "v2_5")
                img_v25_2 = _img("b.png", 6.8, "v2_5")
                img_laion = _img("c.png", 6.1, "laion")
                img_unknown = _img("d.png", 5.9, None)
                img_unscored = _img("e.png", None, "laion")
                db.add_all([img_v25_1, img_v25_2, img_laion, img_unknown, img_unscored])
                await db.flush()

                # Export 1: purely v2_5 + unscored -> "v2_5"
                exp_v25 = DatasetExport(
                    dataset_id=ds_id, export_kind="aitoolkit", output_dir=str(tmp_path / "e1"),
                    image_count=3, image_ids=[img_v25_1.id, img_v25_2.id, img_unscored.id],
                )
                # Export 2: known + unknown mix -> "mixed"
                exp_unknown_mix = DatasetExport(
                    dataset_id=ds_id, export_kind="aitoolkit", output_dir=str(tmp_path / "e2"),
                    image_count=2, image_ids=[img_laion.id, img_unknown.id],
                )
                # Export 3: only unknown scored -> None, counts omitted
                exp_none_known = DatasetExport(
                    dataset_id=ds_id, export_kind="aitoolkit", output_dir=str(tmp_path / "e3"),
                    image_count=1, image_ids=[img_unknown.id],
                )
                ver_laion = DatasetVersion(dataset_id=ds_id, name="v-laion", image_count=1)
                db.add_all([exp_v25, exp_unknown_mix, exp_none_known, ver_laion])
                await db.flush()
                db.add(
                    VersionImageState(
                        version_id=ver_laion.id, image_id=img_laion.id, filename="c.png",
                        is_present=True, width=512, height=512,
                        aesthetic_score=6.1, aesthetic_model="laion",
                    )
                )
                await db.commit()

                s_v25 = await build_dataset_summary(db, ds_id, export_id=exp_v25.id)
                assert s_v25["numbers"]["aesthetic_model"] == "v2_5"
                assert s_v25["numbers"]["aesthetic_model_counts"] == {"v2_5": 2}

                s_ver = await build_dataset_summary(db, ds_id, version_id=ver_laion.id)
                assert s_ver["numbers"]["aesthetic_model"] == "laion"
                assert s_ver["numbers"]["aesthetic_model_counts"] == {"laion": 1}

                s_mix = await build_dataset_summary(db, ds_id, export_id=exp_unknown_mix.id)
                assert s_mix["numbers"]["aesthetic_model"] == "mixed"
                assert s_mix["numbers"]["aesthetic_model_counts"] == {"laion": 1}

                s_none = await build_dataset_summary(db, ds_id, export_id=exp_none_known.id)
                assert s_none["numbers"]["aesthetic_model"] is None
                assert "aesthetic_model_counts" not in s_none["numbers"]

                s_live = await build_dataset_summary(db, ds_id)
                assert s_live["numbers"]["aesthetic_model"] == "mixed"
                assert s_live["numbers"]["aesthetic_model_counts"] == {"laion": 1, "v2_5": 2}

    run(scenario())


# ── Group D: Pure-NumPy trajectories & filter_raced_trajectories ──────────────


def test_compute_checkpoint_trajectories_exact_math_and_edge_cases():
    # Corpus centroid is unit vector along axis 0.
    corpus = np.stack([_basis_vec(0), _basis_vec(0)])

    # Step 0: 2 prompts (axis 1 and axis 2 -> orthogonal, inter-prompt sim = 0.0, style = 0.0).
    # Step 200: 2 prompts (both at cos=0.6 with axis 0; prompt 0 on axis 0/1, prompt 1 on axis 0/2).
    # Step 400: 1 prompt (prompt 0 identical to corpus axis 0 -> inter-prompt sim omitted).
    v0_p0 = _basis_vec(1)
    v0_p1 = _basis_vec(2)
    v200_p0 = _cos_vec(0.6, 0, 1)  # dot with v0_p0 = 0.8 -> delta = 0.2
    v200_p1 = _cos_vec(0.6, 0, 2)  # dot with v0_p1 = 0.8 -> delta = 0.2; dot(v200_p0, v200_p1) = 0.36
    v400_p0 = _basis_vec(0)        # dot with v0_p0 = 0.0 -> delta = 1.0; dot with v200_p0 = 0.6 -> delta = 0.4

    samples = [
        TrajectorySampleInput("s0-0", 0, 0, 0.40),
        TrajectorySampleInput("s0-1", 0, 1, 0.50),
        TrajectorySampleInput("s200-0", 200, 0, 0.80),
        TrajectorySampleInput("s200-1", 200, 1, 0.90),
        TrajectorySampleInput("s400-0", 400, 0, 0.98),
    ]
    sample_vecs = np.stack([v0_p0, v0_p1, v200_p0, v200_p1, v400_p0])
    laion = {"s0-0": 5.0, "s0-1": 6.0, "s200-0": 6.5, "s200-1": 7.5, "s400-0": 7.0}
    v2_5 = {"s200-0": 6.8, "s200-1": 7.2, "s400-0": 7.9}

    res = compute_checkpoint_trajectories_sync(
        samples, sample_vecs, corpus, laion_scores=laion, v2_5_scores=v2_5, all_steps=[0, 200, 400]
    )

    assert res[0] == {
        "clip_nn_mean": 0.45,
        "clip_nn_max": 0.5,
        "clip_style_mean": 0.0,
        "clip_memorization_gap": 0.5,
        "clip_inter_prompt_sim": 0.0,
        "clip_step0_delta": 0.0,
        "laion_aesthetic_mean": 5.5,
        "laion_aesthetic_min": 5.0,
    }
    assert "clip_step_delta" not in res[0]
    assert "v2_5_aesthetic_mean" not in res[0]

    assert res[200] == {
        "clip_nn_mean": 0.85,
        "clip_nn_max": 0.9,
        "clip_style_mean": 0.6,
        "clip_memorization_gap": 0.3,
        "clip_inter_prompt_sim": 0.36,
        "clip_step0_delta": 0.2,
        "clip_step_delta": 0.2,
        "laion_aesthetic_mean": 7.0,
        "laion_aesthetic_min": 6.5,
        "v2_5_aesthetic_mean": 7.0,
        "v2_5_aesthetic_min": 6.8,
    }

    assert res[400] == {
        "clip_nn_mean": 0.98,
        "clip_nn_max": 0.98,
        "clip_style_mean": 1.0,
        "clip_memorization_gap": -0.02,
        "clip_step0_delta": 1.0,
        "clip_step_delta": 0.4,
        "laion_aesthetic_mean": 7.0,
        "laion_aesthetic_min": 7.0,
        "v2_5_aesthetic_mean": 7.9,
        "v2_5_aesthetic_min": 7.9,
    }
    assert "clip_inter_prompt_sim" not in res[400]

    # Sample-less intermediate step 300 in all_steps prevents step 400 from computing clip_step_delta vs 200.
    res_gap = compute_checkpoint_trajectories_sync(
        samples, sample_vecs, corpus, all_steps=[0, 200, 300, 400]
    )
    assert "clip_step_delta" not in res_gap[400]
    assert res_gap[400]["clip_step0_delta"] == 1.0

    # Empty corpus omits clip_style_mean and clip_memorization_gap; missing step 0 omits clip_step0_delta.
    res_no_corpus = compute_checkpoint_trajectories_sync(
        samples[2:], sample_vecs[2:], np.empty((0, DIM), dtype=np.float32)
    )
    assert "clip_style_mean" not in res_no_corpus[200]
    assert "clip_memorization_gap" not in res_no_corpus[200]
    assert "clip_step0_delta" not in res_no_corpus[200]
    assert "clip_step0_delta" not in res_no_corpus[400]
    assert res_no_corpus[400]["clip_step_delta"] == 0.4


def test_filter_raced_trajectories_skips_raced_and_drops_dependent_deltas():
    raw = {
        0: {"clip_nn_mean": 0.4, "clip_step0_delta": 0.0},
        200: {"clip_nn_mean": 0.7, "clip_step0_delta": 0.2, "clip_step_delta": 0.2},
        400: {"clip_nn_mean": 0.8, "clip_step0_delta": 0.3, "clip_step_delta": 0.1},
    }
    snap = {k: dict(v) for k, v in raw.items()}

    r0 = filter_raced_trajectories(raw, [0, 200, 400], {0})
    assert 0 not in r0
    assert r0[200] == {"clip_nn_mean": 0.7}
    assert r0[400] == {"clip_nn_mean": 0.8, "clip_step_delta": 0.1}
    assert raw == snap  # never mutates input

    r200 = filter_raced_trajectories(raw, [0, 200, 400], {200})
    assert r200[0] == raw[0]
    assert 200 not in r200
    assert r200[400] == {"clip_nn_mean": 0.8, "clip_step0_delta": 0.3}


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
        "import sys; "
        "import backend.services.training.trajectories as t; "
        "import backend.services.training.sample_scoring as s; "
        "assert 'torch' not in sys.modules, 'torch imported at module load'; "
        "assert hasattr(t, 'compute_checkpoint_trajectories_sync'); "
        "assert hasattr(s, 'persist_checkpoint_trajectories')"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr


def test_score_samples_laion_cpu_optional_handles_import_error(monkeypatch):
    real_import = builtins.__import__

    def _blocked_import(name, *args, **kwargs):
        if name == "backend.ml.aesthetic_scorer":
            raise ImportError("torch not installed")
        return real_import(name, *args, **kwargs)

    monkeypatch.delitem(sys.modules, "backend.ml.aesthetic_scorer", raising=False)
    monkeypatch.setattr(builtins, "__import__", _blocked_import)
    res = run(sample_scoring.score_samples_laion_cpu_optional(np.stack([_basis_vec(0)])))
    assert res is None


def test_score_samples_v2_5_gpu_containment_lease_and_unload(tmp_path: Path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("v25-unit")
            ds_folder = Path(ds["folder_path"])
            good_rel = ".training_runs/r1/samples/step_000000100_000.png"
            _write_image(ds_folder / good_rel)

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
                db.add_all([s_good, s_escape, s_missing])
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
                    assert len(paths) == 1
                    assert Path(paths[0]) == (ds_folder / good_rel).resolve()
                    return [7.42]

                fake_scorer = types.ModuleType("backend.ml.aesthetic_scorer")
                fake_scorer.score_images_batch = _fake_score_batch  # type: ignore[attr-defined]
                fake_mm = types.ModuleType("backend.ml.model_manager")
                fake_mm.ModelInUseError = _ModelInUseError  # type: ignore[attr-defined]
                fake_mm.model_manager = _FakeMM(raise_in_use=True)  # type: ignore[attr-defined]

                monkeypatch.setitem(sys.modules, "backend.ml.aesthetic_scorer", fake_scorer)
                monkeypatch.setitem(sys.modules, "backend.ml.model_manager", fake_mm)

                out = await sample_scoring.score_samples_v2_5_gpu(
                    db, tr_run, ds_folder, [s_good, s_escape, s_missing], job_id="job-1"
                )
                assert out == {s_good.id: 7.42}
                assert events == [
                    "load_v2_5",
                    "lease_enter",
                    "score:v2_5:1",
                    "lease_exit",
                    "unload:aesthetic_v2_5",
                ]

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

            # Case 2: concurrent Sync inserts an intermediate checkpoint at step 300 between 200 and 400.
            run_id_b, _, _ = await _seed_traj_run(env, ds, "race-add-ckpt", base_specs, base_metrics)

            async def _sync_adds_ckpt(vecs: np.ndarray):
                async with env.Session() as sync_db:
                    sync_db.add(TrainingCheckpoint(run_id=run_id_b, step=300, metrics_json={"val_loss": 0.25}))
                    await sync_db.commit()
                return [5.5, 6.2, 7.1]

            monkeypatch.setattr(memorization, "score_samples_laion_cpu_optional", _sync_adds_ckpt)
            async with env.Session() as db:
                job_b = await memorization.enqueue_memorization_check(db, run_id_b)
            assert (await wait_for_job(env, job_b.id))["status"] == "completed"
            by_b = {c["step"]: c["metrics_json"] for c in (await env.client.get(f"{API}/training-runs/{run_id_b}")).json()["checkpoints"]}
            assert by_b[200]["clip_step_delta"] == pytest.approx(0.2, abs=2e-3)
            assert by_b[300] == {"val_loss": 0.25}
            assert "clip_step_delta" not in by_b[400]
            assert by_b[400]["clip_style_mean"] == pytest.approx(1.0, abs=2e-3)
            assert by_b[400]["clip_step0_delta"] == pytest.approx(1.0, abs=2e-3)

    run(scenario())


def test_memorization_job_v2_5_all_fail_and_partial_fail(tmp_path: Path, monkeypatch):
    """PM-023: V2.5 all-fail records `v2_5_aesthetic_failed` in `job.result_data` and fails
    the job with RuntimeError; partial-fail completes and records the failed count."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("m14-1-v25-fail")
            run_id, _, s_ids = await _seed_traj_run(
                env, ds, "v25-fail",
                [(200, 0, _basis_vec(1)), (200, 1, _basis_vec(2))],
                {200: {"val_loss": 0.3}},
            )

            async def _fake_laion(vecs: np.ndarray):
                return [5.5, 6.0]

            async def _all_fail_v25(db, run_obj, folder, valid_samples, *, job_id=None, progress=None):
                return {}

            monkeypatch.setattr(memorization, "score_samples_laion_cpu_optional", _fake_laion)
            monkeypatch.setattr(memorization, "score_samples_v2_5_gpu", _all_fail_v25)
            async with env.Session() as db:
                job_fail = await memorization.enqueue_memorization_check(db, run_id, score_aesthetic_v2_5=True)
            fin_fail = await wait_for_job(env, job_fail.id)
            assert fin_fail["status"] == "failed" and "Aesthetic V2.5" in (fin_fail["error_msg"] or "")
            assert fin_fail["result_data"]["v2_5_aesthetic_scored"] == 0
            assert fin_fail["result_data"]["v2_5_aesthetic_failed"] == 2
            detail_fail = (await env.client.get(f"{API}/training-runs/{run_id}")).json()
            assert detail_fail["memorization_checked_at"] is None
            assert detail_fail["checkpoints"][0]["metrics_json"] == {"val_loss": 0.3}

            async def _partial_v25(db, run_obj, folder, valid_samples, *, job_id=None, progress=None):
                return {s_ids[0]: 7.25}

            monkeypatch.setattr(memorization, "score_samples_v2_5_gpu", _partial_v25)
            async with env.Session() as db:
                job_part = await memorization.enqueue_memorization_check(db, run_id, score_aesthetic_v2_5=True)
            fin_part = await wait_for_job(env, job_part.id)
            assert fin_part["status"] == "completed", fin_part
            assert (fin_part["result_data"]["v2_5_aesthetic_scored"], fin_part["result_data"]["v2_5_aesthetic_failed"]) == (1, 1)

    run(scenario())
