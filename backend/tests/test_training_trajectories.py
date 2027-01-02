"""Torch-free tests for M14.1 Batch 3: Sync metrics_json merge, summaries, and trajectory math.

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
"""
from __future__ import annotations

import math
import os
import sqlite3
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
    VersionImageState,
)
from backend.services import content_grouping
from backend.services.training.memorization_matching import StreamingMemorizationAccumulator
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
from backend.tests.conftest import API, api_env, run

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

            # 4) Inserting a brand-new weights-only checkpoint (step 300, no samples) leaves
            #    step 400's clip_step_delta intact (previous *sampled* step is still 200).
            #    Replacing step 200's sample while step 300 is weights-only DOES drop step 400's
            #    clip_step_delta, and adding a sample at step 300 also drops step 400's delta.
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
            assert by_step4[400]["clip_step_delta"] == pytest.approx(0.09)
            assert by_step4[400]["clip_nn_mean"] == pytest.approx(0.78)

            # Replacing step 200 across weights-only step 300 clears step 400's clip_step_delta.
            _write_image(sample_200, color=(90, 20, 210))
            future_ns2 = sample_200.stat().st_mtime_ns + 5_000_000_000
            os.utime(sample_200, ns=(future_ns2, future_ns2))
            sync5 = await env.client.post(f"{API}/training-runs/{run_id}/sync")
            assert sync5.status_code == 200, sync5.text
            by_step5 = {c["step"]: c["metrics_json"] for c in sync5.json()["run"]["checkpoints"]}
            assert "clip_step_delta" not in by_step5[400]
            assert by_step5[400]["clip_nn_mean"] == pytest.approx(0.78)

            # Restore delta on step 400, then add a sample at step 300 -> step 400 drops delta.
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
            _write_image(run_dir / "samples" / "1700000250__000000300_0.jpg", color=(200, 180, 40))
            sync6 = await env.client.post(f"{API}/training-runs/{run_id}/sync")
            assert sync6.status_code == 200, sync6.text
            by_step6 = {c["step"]: c["metrics_json"] for c in sync6.json()["run"]["checkpoints"]}
            assert "clip_step_delta" not in by_step6[400]
            assert by_step6[400]["clip_nn_mean"] == pytest.approx(0.78)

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
    centroid = _basis_vec(0)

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
        samples, sample_vecs, corpus_centroid=centroid, laion_scores=laion, v2_5_scores=v2_5, sampled_steps=[0, 200, 400]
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

    # Default sampled_steps (ignoring weights-only checkpoints) always computes step delta vs previous sampled step.
    res_weights_gap = compute_checkpoint_trajectories_sync(samples, sample_vecs, corpus_centroid=centroid)
    assert res_weights_gap[200]["clip_step_delta"] == 0.2
    assert res_weights_gap[400]["clip_step_delta"] == 0.4

    # An intermediate *sampled* step whose samples failed embedding blocks step 400 from bridging over it.
    res_unembedded_gap = compute_checkpoint_trajectories_sync(
        samples, sample_vecs, corpus_centroid=centroid, sampled_steps=[0, 200, 300, 400]
    )
    assert "clip_step_delta" not in res_unembedded_gap[400]
    assert res_unembedded_gap[400]["clip_step0_delta"] == 1.0

    # Absent corpus centroid omits clip_style_mean and clip_memorization_gap; missing step 0 omits clip_step0_delta.
    res_no_corpus = compute_checkpoint_trajectories_sync(
        samples[2:], sample_vecs[2:], corpus_centroid=None
    )
    assert "clip_style_mean" not in res_no_corpus[200]
    assert "clip_memorization_gap" not in res_no_corpus[200]
    assert "clip_step0_delta" not in res_no_corpus[200]
    assert "clip_step0_delta" not in res_no_corpus[400]
    assert res_no_corpus[400]["clip_step_delta"] == 0.4


def test_trajectories_corpus_centroid_normalization_and_multi_sample_per_prompt():
    # Two orthogonal corpus vectors: unnormalized mean is (0.5, 0.5, 0...) with norm 1/sqrt(2);
    # `_resolve_corpus_centroid` must unit-normalize it so dot with `diag` is 1.0, not 1/sqrt(2).
    unnormalized_centroid = 0.5 * (_basis_vec(0) + _basis_vec(1))
    diag = (_basis_vec(0) + _basis_vec(1)) / math.sqrt(2.0)

    # Step 0 has two samples for prompt 0: e0 and e1 -> normalized prompt vector is diag.
    # Step 500 has one sample for prompt 0: diag -> step delta must be 0.0 (would be ~0.293 if only e0 were used).
    samples = [
        TrajectorySampleInput("s0a", 0, 0, nn_cosine=0.7),
        TrajectorySampleInput("s0b", 0, 0, nn_cosine=0.7),
        TrajectorySampleInput("s500", 500, 0, nn_cosine=0.8),
    ]
    sample_vecs = np.stack([_basis_vec(0), _basis_vec(1), diag])
    res = compute_checkpoint_trajectories_sync(samples, sample_vecs, corpus_centroid=unnormalized_centroid)
    assert res[500]["clip_style_mean"] == pytest.approx(1.0, abs=1e-4)
    assert res[500]["clip_step_delta"] == pytest.approx(0.0, abs=1e-4)
    assert res[500]["clip_step0_delta"] == pytest.approx(0.0, abs=1e-4)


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

    # Raced step 300 inserted between 200 and 400 invalidates 400's clip_step_delta even if absent from trajectories.
    r300 = filter_raced_trajectories(raw, [0, 200, 300, 400], {300})
    assert r300[200]["clip_step_delta"] == 0.2
    assert "clip_step_delta" not in r300[400]


def test_trajectories_precomputed_corpus_centroid_parity_and_validation():
    rng = np.random.default_rng(77)
    corpus = rng.normal(size=(15, DIM)).astype(np.float32) * 4.0
    corpus[3] = 0.0  # zero-norm row must be ignored
    corpus_ids = [f"c-{i}" for i in range(15)]

    samples = [
        TrajectorySampleInput("s0-0", 0, 0, 0.42),
        TrajectorySampleInput("s0-1", 0, 1, 0.51),
        TrajectorySampleInput("s200-0", 200, 0, 0.83),
        TrajectorySampleInput("s200-1", 200, 1, 0.91),
    ]
    sample_vecs = rng.normal(size=(4, DIM)).astype(np.float32)

    acc = StreamingMemorizationAccumulator([s.sample_id for s in samples], sample_vecs, block_size=4)
    acc.add_vector_chunk(corpus_ids, corpus)
    _, centroid, _ = acc.finalize()
    assert centroid is not None

    # Independent reference unit centroid over valid non-zero corpus rows.
    unit_rows = [row / float(np.linalg.norm(row)) for row in corpus if float(np.linalg.norm(row)) > 0.0]
    raw_mean = np.mean(np.stack(unit_rows, axis=0), axis=0, dtype=np.float64).astype(np.float32)
    ref_centroid = raw_mean / float(np.linalg.norm(raw_mean))
    assert np.allclose(centroid, ref_centroid, atol=1e-6)

    res_ref = compute_checkpoint_trajectories_sync(samples, sample_vecs, corpus_centroid=ref_centroid)
    res_from_centroid = compute_checkpoint_trajectories_sync(samples, sample_vecs, corpus_centroid=centroid)
    # Unnormalized scaled centroid produces bit-identical output too.
    res_from_scaled = compute_checkpoint_trajectories_sync(
        samples, sample_vecs, corpus_centroid=centroid * 9.5
    )
    assert res_from_centroid == res_ref
    assert res_from_scaled == res_ref
    assert "clip_style_mean" in res_from_centroid[200]
    assert "clip_memorization_gap" in res_from_centroid[200]

    # None / zero / NaN centroid omits style & gap cleanly.
    for bad_centroid in (None, np.zeros(DIM, dtype=np.float32), np.full(DIM, np.nan, dtype=np.float32)):
        res_omit = compute_checkpoint_trajectories_sync(
            samples, sample_vecs, corpus_centroid=bad_centroid
        )
        assert "clip_style_mean" not in res_omit[200]
        assert "clip_memorization_gap" not in res_omit[200]

    # Invalid shape / dim raises ValueError.
    with pytest.raises(ValueError, match="1D corpus_centroid"):
        compute_checkpoint_trajectories_sync(
            samples, sample_vecs, corpus_centroid=np.ones((1, DIM), dtype=np.float32)
        )
    with pytest.raises(ValueError, match="dim mismatch"):
        compute_checkpoint_trajectories_sync(
            samples, sample_vecs, corpus_centroid=np.ones(DIM - 1, dtype=np.float32)
        )
