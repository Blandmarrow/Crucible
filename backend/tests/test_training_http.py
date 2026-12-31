"""HTTP and lifecycle tests for M14 Phase 5a training runs."""

from __future__ import annotations

import csv
import json
import os
import sqlite3
import sys
import time
import types
from datetime import datetime, timezone
from pathlib import Path

import yaml
from PIL import Image as PILImage
from sqlalchemy import select
from sqlalchemy.orm import undefer

from backend.models import (
    BackgroundJob,
    DatasetExport,
    DatasetVersion,
    TrainingCheckpoint,
    TrainingRun,
    TrainingSample,
)
from backend.services.training import importers as training_importers
from backend.services.training import storage as training_storage
from backend.tests.conftest import API, api_env, run, upload_image, wait_for_job
from backend.utils import FileInUseError


def _write_image(path: Path, color: tuple[int, int, int] = (40, 110, 200), size: tuple[int, int] = (32, 24)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = PILImage.new("RGB", size, color)
    try:
        fmt = "JPEG" if path.suffix.lower() in (".jpg", ".jpeg") else "PNG"
        img.save(path, fmt)
    finally:
        img.close()
    return path


def _write_aitk_loss_db(
    db_path: Path,
    rows: list[tuple[int, float, float | None]],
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
        for step, loss, lr in rows:
            con.execute("INSERT OR REPLACE INTO steps (step, wall_time) VALUES (?, ?)", (step, float(step)))
            con.execute(
                "INSERT OR REPLACE INTO metrics (step, key, value_real, value_text) VALUES (?, ?, ?, NULL)",
                (step, "loss/loss", loss),
            )
            if lr is not None:
                con.execute(
                    "INSERT OR REPLACE INTO metrics (step, key, value_real, value_text) VALUES (?, ?, ?, NULL)",
                    (step, "learning_rate", lr),
                )
        steps_list = [r[0] for r in rows]
        if steps_list:
            con.execute(
                "INSERT OR REPLACE INTO metric_keys (key, first_seen_step, last_seen_step) VALUES (?, ?, ?)",
                ("loss/loss", min(steps_list), max(steps_list)),
            )
            con.execute(
                "INSERT OR REPLACE INTO metric_keys (key, first_seen_step, last_seen_step) VALUES (?, ?, ?)",
                ("learning_rate", min(steps_list), max(steps_list)),
            )
        con.commit()
    finally:
        con.close()


def _build_aitk_run_dir(
    run_dir: Path,
    *,
    dataset_folder: Path,
    name: str = "anime_lora_v1",
    target_steps: int = 400,
    include_step_400: bool = False,
) -> Path:
    run_dir.mkdir(parents=True, exist_ok=True)
    cfg = {
        "job": "extension",
        "config": {
            "name": name,
            "process": [
                {
                    "model": {
                        "name_or_path": "circlestone-labs/Anima-Base-v1.0-Diffusers",
                        "arch": "anima",
                    },
                    "network": {"type": "lora", "linear": 16, "linear_alpha": 16},
                    "train": {
                        "lr": 1e-4,
                        "optimizer": "adamw8bit",
                        "steps": target_steps,
                        "batch_size": 1,
                    },
                    "datasets": [{"folder_path": str(dataset_folder), "resolution": [1024]}],
                    "sample": {
                        "sample_every": 200,
                        "seed": 42,
                        "walk_seed": True,
                        "samples": [
                            {"prompt": "portrait of a fox"},
                            {"prompt": "landscape with mountains", "seed": 777},
                        ],
                    },
                }
            ],
        },
    }
    (run_dir / "config.yaml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
    (run_dir / f"{name}_000000200.safetensors").write_bytes(b"fake-ckpt-200")
    _write_image(run_dir / "samples" / "1700000100__000000200_0.jpg", color=(20, 80, 180))
    _write_image(run_dir / "samples" / "1700000100__000000200_1.jpg", color=(180, 80, 20))
    loss_rows = [(50, 0.45, 1e-4), (100, 0.35, 1e-4), (200, 0.25, 1e-4)]
    if include_step_400:
        (run_dir / f"{name}_000000400.safetensors").write_bytes(b"fake-ckpt-400")
        _write_image(run_dir / "samples" / "1700000200__000000400_0.jpg", color=(60, 180, 90))
        loss_rows.extend([(300, 0.20, 8e-5), (400, 0.15, 5e-5)])
    _write_aitk_loss_db(run_dir / "loss_log.db", loss_rows)
    return run_dir


def _assert_utc_iso(value: str | None) -> None:
    assert isinstance(value, str) and value.endswith("+00:00"), f"Expected UTC ISO string, got {value!r}"


# ── Preview (AI-Toolkit + GenericFolder + M14-01 sidecar + errors) ───────────


def test_preview_aitoolkit_with_sidecar_and_validation_errors(tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("preview_ds")
            ds_id = ds["id"]

            # Create DatasetVersion + DatasetExport + .crucible-export.json receipt (M14-01).
            export_dir = tmp_path / "exports" / "ds_export"
            concept_dir = export_dir / "10_anime"
            concept_dir.mkdir(parents=True, exist_ok=True)
            async with env.Session() as db:
                ver = DatasetVersion(dataset_id=ds_id, name="v1-clean", image_count=10)
                db.add(ver)
                await db.flush()
                exp = DatasetExport(
                    dataset_id=ds_id,
                    version_id=ver.id,
                    version_dirty=False,
                    export_kind="aitoolkit",
                    output_dir=str(export_dir),
                    image_count=10,
                    image_ids=[],
                )
                db.add(exp)
                await db.commit()
                ver_id, exp_id = ver.id, exp.id

            (export_dir / ".crucible-export.json").write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "export_id": exp_id,
                        "dataset_id": ds_id,
                        "version_id": ver_id,
                        "version_dirty": False,
                        "export_kind": "aitoolkit",
                        "image_count": 10,
                    }
                ),
                encoding="utf-8",
            )
            run_dir = _build_aitk_run_dir(tmp_path / "aitk_run", dataset_folder=concept_dir)

            r = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs/preview",
                json={"trainer": "aitoolkit", "source_dir": str(run_dir)},
            )
            assert r.status_code == 200, r.text
            data = r.json()
            assert data["trainer"] == "aitoolkit"
            assert data["name"] == "anime_lora_v1"
            assert data["status"] == "stopped"
            assert data["total_checkpoints"] == 1
            assert data["total_samples"] == 2
            assert data["has_raw_config"] is True
            assert data["loss_summary"]["total_steps"] == 3
            assert data["sidecar_link"]["matched_export"] is True
            assert data["sidecar_link"]["export_id"] == exp_id
            assert data["sidecar_link"]["version_id"] == ver_id
            assert data["sidecar_link"]["version_name"] == "v1-clean"

            # Preview must never copy files or write DB rows.
            ds_folder = Path(ds["folder_path"])
            assert not (ds_folder / ".training_runs").exists()
            r_list = await env.client.get(f"{API}/datasets/{ds_id}/training-runs")
            assert r_list.status_code == 200
            assert r_list.json() == []

            # GenericFolder preview with custom regex + CSV text.
            gen_dir = tmp_path / "generic_run"
            _write_image(gen_dir / "previews" / "epoch1_step_0050_a.png")
            _write_image(gen_dir / "previews" / "epoch2_step_0100_a.png")
            r_gen = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs/preview",
                json={
                    "trainer": "generic",
                    "source_dir": str(gen_dir),
                    "sample_subdir": "previews",
                    "step_regex": r"step_(\d+)",
                    "loss_csv_text": "step,loss,lr\n50,0.4,1e-4\n100,0.2,5e-5\n",
                    "manual_hyperparams": {"rank": 8},
                },
            )
            assert r_gen.status_code == 200, r_gen.text
            gdata = r_gen.json()
            assert [c["step"] for c in gdata["checkpoints"]] == [50, 100]
            assert gdata["parsed_hyperparams"]["rank"] == 8
            assert gdata["loss_summary"]["final_loss"] == 0.2

            # Malformed generic YAML config -> 400 (not 500).
            bad_yaml = gen_dir / "broken.yaml"
            bad_yaml.write_text("lr: [unclosed\n", encoding="utf-8")
            r_bad_yaml = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs/preview",
                json={
                    "trainer": "generic",
                    "source_dir": str(gen_dir),
                    "sample_subdir": "previews",
                    "config_path": str(bad_yaml),
                },
            )
            assert r_bad_yaml.status_code == 400, r_bad_yaml.text

            # Invalid relative path -> 400.
            r_rel = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs/preview",
                json={"trainer": "aitoolkit", "source_dir": "relative/path"},
            )
            assert r_rel.status_code == 400

            # Null byte in path -> 400.
            r_null = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs/preview",
                json={"trainer": "aitoolkit", "source_dir": str(run_dir) + "\x00bad"},
            )
            assert r_null.status_code == 400

            # Catastrophic regex -> 408 (shrink timeout for fast test).
            bad_dir = tmp_path / "catastrophic"
            _write_image(bad_dir / ("a" * 35 + "!.png"))
            monkeypatch.setattr(training_importers, "REGEX_TIMEOUT_SECONDS", 0.05)
            r_timeout = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs/preview",
                json={
                    "trainer": "generic",
                    "source_dir": str(bad_dir),
                    "step_regex": r"^(a|a)*$",
                },
            )
            assert r_timeout.status_code == 408, r_timeout.text

    run(scenario())


# ── Import (selective, auto-link, raw_config deferred, UtcDatetime) ──────────


def test_import_selective_autolink_deferred_config_and_utc(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("import_ds")
            ds_id = ds["id"]

            export_dir = tmp_path / "exports" / "ds_exp"
            export_dir.mkdir(parents=True, exist_ok=True)
            async with env.Session() as db:
                ver = DatasetVersion(dataset_id=ds_id, name="snap-alpha", image_count=5)
                db.add(ver)
                await db.flush()
                exp = DatasetExport(
                    dataset_id=ds_id,
                    version_id=ver.id,
                    version_dirty=True,
                    export_kind="aitoolkit",
                    output_dir=str(export_dir),
                    image_count=5,
                    image_ids=[],
                )
                db.add(exp)
                await db.commit()
                ver_id, exp_id = ver.id, exp.id

            (export_dir / ".crucible-export.json").write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "export_id": exp_id,
                        "dataset_id": ds_id,
                        "version_id": ver_id,
                        "version_dirty": True,
                    }
                ),
                encoding="utf-8",
            )
            run_dir = _build_aitk_run_dir(
                tmp_path / "aitk_full",
                dataset_folder=export_dir,
                include_step_400=True,
            )

            # Selective import: only step 200; auto-link fills export_id/version_id/version_dirty.
            r = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs",
                json={
                    "trainer": "aitoolkit",
                    "source_dir": str(run_dir),
                    "selected_steps": [200],
                    "notes": "initial baseline",
                },
            )
            assert r.status_code == 201, r.text
            detail = r.json()
            run_id = detail["id"]
            assert detail["export_id"] == exp_id
            assert detail["version_id"] == ver_id
            assert detail["version_name"] == "snap-alpha"
            assert detail["version_dirty"] is True
            assert detail["checkpoint_count"] == 1
            assert detail["sample_count"] == 2
            assert detail["raw_config_text"] is None
            _assert_utc_iso(detail["created_at"])
            _assert_utc_iso(detail["updated_at"])
            _assert_utc_iso(detail["last_synced_at"])
            _assert_utc_iso(detail["checkpoints"][0]["created_at"])
            _assert_utc_iso(detail["checkpoints"][0]["samples"][0]["created_at"])

            # Default GET omits raw_config_text; include_raw_config=true returns it.
            r_get = await env.client.get(f"{API}/training-runs/{run_id}")
            assert r_get.status_code == 200
            assert r_get.json()["raw_config_text"] is None

            r_raw = await env.client.get(f"{API}/training-runs/{run_id}?include_raw_config=true")
            assert r_raw.status_code == 200
            assert "Anima-Base-v1.0-Diffusers" in (r_raw.json()["raw_config_text"] or "")

            # Metadata-only import (`selected_steps: []`) succeeds with 0 checkpoints.
            r_meta = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs",
                json={
                    "trainer": "aitoolkit",
                    "source_dir": str(run_dir),
                    "name": "metadata-only-run",
                    "selected_steps": [],
                },
            )
            assert r_meta.status_code == 201, r_meta.text
            assert r_meta.json()["checkpoint_count"] == 0
            assert r_meta.json()["sample_count"] == 0

            # List returns both runs with summary counts.
            r_list = await env.client.get(f"{API}/datasets/{ds_id}/training-runs")
            assert r_list.status_code == 200
            listed = {item["id"]: item for item in r_list.json()}
            assert len(listed) == 2
            assert listed[run_id]["checkpoint_count"] == 1
            assert listed[run_id]["sample_count"] == 2
            assert "raw_config_text" not in listed[run_id]

    run(scenario())


# ── Sync / Refresh (preserve notes & unchanged embeddings, clear replaced) ───


def test_sync_refresh_preserves_notes_and_unchanged_embeddings(tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("sync_ds")
            ds_id = ds["id"]
            run_dir = _build_aitk_run_dir(
                tmp_path / "sync_run_dir",
                dataset_folder=tmp_path / "no_export",
                target_steps=400,
                include_step_400=False,
            )

            r_imp = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs",
                json={"trainer": "aitoolkit", "source_dir": str(run_dir)},
            )
            assert r_imp.status_code == 201, r_imp.text
            imp = r_imp.json()
            run_id = imp["id"]
            assert imp["status"] == "stopped"
            ckpt_200 = imp["checkpoints"][0]
            s0 = ckpt_200["samples"][0]
            s1 = ckpt_200["samples"][1]
            first_sync_at = imp["last_synced_at"]

            # Add checkpoint notes via PATCH.
            r_note = await env.client.patch(
                f"{API}/training-runs/{run_id}/checkpoints/{ckpt_200['id']}",
                json={"notes": "keep this checkpoint note"},
            )
            assert r_note.status_code == 200
            assert r_note.json()["notes"] == "keep this checkpoint note"

            # Seed cached CLIP embeddings & memorization verdicts on both step-200 samples.
            emb_keep = b"\x01" * 1536
            emb_drop = b"\x02" * 1536
            async with env.Session() as db:
                row0 = await db.get(TrainingSample, s0["id"])
                row1 = await db.get(TrainingSample, s1["id"])
                run_row = await db.get(TrainingRun, run_id)
                assert row0 and row1 and run_row
                row0.clip_embedding = emb_keep
                row0.nn_image_id = "img-keep"
                row0.nn_cosine = 0.95
                row0.nn_flagged = True
                row1.clip_embedding = emb_drop
                row1.nn_image_id = "img-drop"
                row1.nn_cosine = 0.96
                row1.nn_flagged = True
                run_row.memorization_flagged_count = 2
                await db.commit()

            # Mutate source_dir on disk:
            # 1) Regenerate (200, 1) with newer timestamp filename.
            old_s1 = run_dir / "samples" / "1700000100__000000200_1.jpg"
            old_s1.unlink()
            _write_image(run_dir / "samples" / "1700000999__000000200_1.jpg", color=(10, 220, 10))
            # 2) Add checkpoint 400 + sample + updated loss_log.db reaching target_steps=400.
            (run_dir / "anime_lora_v1_000000400.safetensors").write_bytes(b"fake-ckpt-400")
            _write_image(run_dir / "samples" / "1700000999__000000400_0.jpg", color=(220, 20, 220))
            _write_aitk_loss_db(
                run_dir / "loss_log.db",
                [(50, 0.45, 1e-4), (100, 0.35, 1e-4), (200, 0.25, 1e-4), (300, 0.18, 7e-5), (400, 0.12, 4e-5)],
            )

            r_sync = await env.client.post(f"{API}/training-runs/{run_id}/sync", json={})
            assert r_sync.status_code == 200, r_sync.text
            synced = r_sync.json()
            diff = synced["diff"]
            run_out = synced["run"]

            assert diff["checkpoints_added"] == 1
            assert diff["samples_added"] == 1
            assert diff["samples_updated"] == 1
            assert diff["loss_steps_total"] == 5
            assert diff["new_samples_need_clip_check"] is True
            assert run_out["status"] == "completed"
            assert run_out["memorization_flagged_count"] == 1
            _assert_utc_iso(run_out["last_synced_at"])
            assert run_out["last_synced_at"] >= first_sync_at

            # Checkpoint 200 note preserved!
            ckpts_by_step = {c["step"]: c for c in run_out["checkpoints"]}
            assert ckpts_by_step[200]["notes"] == "keep this checkpoint note"
            assert 400 in ckpts_by_step

            # Verify DB embeddings: s0 preserved, s1 cleared.
            async with env.Session() as db:
                db_s0 = (
                    await db.execute(
                        select(TrainingSample)
                        .where(TrainingSample.id == s0["id"])
                        .options(undefer(TrainingSample.clip_embedding))
                    )
                ).scalar_one()
                db_s1 = (
                    await db.execute(
                        select(TrainingSample)
                        .where(TrainingSample.id == s1["id"])
                        .options(undefer(TrainingSample.clip_embedding))
                    )
                ).scalar_one()
                assert db_s0.clip_embedding == emb_keep
                assert db_s0.nn_image_id == "img-keep"
                assert db_s0.nn_cosine == 0.95
                assert db_s0.nn_flagged is True

                assert db_s1.clip_embedding is None
                assert db_s1.nn_image_id is None
                assert db_s1.nn_cosine is None
                assert db_s1.nn_flagged is False
                assert db_s1.source_filename == "1700000999__000000200_1.jpg"

            # Sample vanishing mid-sync returns 400 (matching import_run), not 500.
            _write_image(run_dir / "samples" / "1700001500__000000600_0.jpg", color=(90, 90, 90))

            def _vanished(*_args, **_kwargs):
                raise FileNotFoundError("sample vanished mid-sync")

            monkeypatch.setattr(training_storage, "stage_sync_samples", _vanished)
            r_mid_err = await env.client.post(f"{API}/training-runs/{run_id}/sync", json={})
            assert r_mid_err.status_code == 400, r_mid_err.text

    run(scenario())


# ── Patch run (lineage validation, self-parent/cycle 400) & checkpoint ───────


def test_patch_run_and_checkpoint_validation(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("patch_ds")
            other_ds = await env.create_dataset("other_ds")
            run_dir = _build_aitk_run_dir(tmp_path / "patch_run_dir", dataset_folder=tmp_path / "none")

            r1 = await env.client.post(
                f"{API}/datasets/{ds['id']}/training-runs",
                json={"trainer": "aitoolkit", "source_dir": str(run_dir), "name": "run-v1"},
            )
            r2 = await env.client.post(
                f"{API}/datasets/{ds['id']}/training-runs",
                json={"trainer": "aitoolkit", "source_dir": str(run_dir), "name": "run-v2"},
            )
            r_other = await env.client.post(
                f"{API}/datasets/{other_ds['id']}/training-runs",
                json={"trainer": "aitoolkit", "source_dir": str(run_dir), "name": "other-run"},
            )
            id1, id2, id_other = r1.json()["id"], r2.json()["id"], r_other.json()["id"]

            # Self-parent -> 400.
            r_self = await env.client.patch(f"{API}/training-runs/{id1}", json={"parent_run_id": id1})
            assert r_self.status_code == 400

            # Cross-dataset parent -> 400.
            r_cross = await env.client.patch(f"{API}/training-runs/{id1}", json={"parent_run_id": id_other})
            assert r_cross.status_code == 400

            # Valid parent link v2 -> v1, plus notes & status update.
            r_ok = await env.client.patch(
                f"{API}/training-runs/{id2}",
                json={"parent_run_id": id1, "notes": "better lr", "status": "completed"},
            )
            assert r_ok.status_code == 200, r_ok.text
            assert r_ok.json()["parent_run_id"] == id1
            assert r_ok.json()["parent_run_name"] == "run-v1"
            assert r_ok.json()["notes"] == "better lr"
            assert r_ok.json()["status"] == "completed"

            # Cycle v1 -> v2 -> v1 -> 400.
            r_cycle = await env.client.patch(f"{API}/training-runs/{id1}", json={"parent_run_id": id2})
            assert r_cycle.status_code == 400

            # Patch checkpoint with wrong run_id -> 404.
            ckpt_id = r1.json()["checkpoints"][0]["id"]
            r_wrong = await env.client.patch(
                f"{API}/training-runs/{id2}/checkpoints/{ckpt_id}",
                json={"notes": "wrong parent"},
            )
            assert r_wrong.status_code == 404

    run(scenario())


# ── Sample file serving (200, traversal 403, missing 404) ────────────────────


def test_sample_file_serving_and_traversal_guard(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("serve_ds")
            run_dir = _build_aitk_run_dir(tmp_path / "serve_run", dataset_folder=tmp_path / "none")
            r_imp = await env.client.post(
                f"{API}/datasets/{ds['id']}/training-runs",
                json={"trainer": "aitoolkit", "source_dir": str(run_dir)},
            )
            assert r_imp.status_code == 201
            sample = r_imp.json()["checkpoints"][0]["samples"][0]
            sample_id = sample["id"]

            # 200 serves exact copied bytes.
            r_file = await env.client.get(f"{API}/training-runs/samples/{sample_id}/file")
            assert r_file.status_code == 200
            disk_path = Path(ds["folder_path"]) / sample["rel_path"]
            assert r_file.content == disk_path.read_bytes()

            # Missing sample ID -> 404.
            r_404 = await env.client.get(f"{API}/training-runs/samples/nonexistent-id/file")
            assert r_404.status_code == 404

            # Tampered traversal rel_path -> 403.
            async with env.Session() as db:
                row = await db.get(TrainingSample, sample_id)
                assert row is not None
                orig_rel = row.rel_path
                row.rel_path = "../images/escape.png"
                await db.commit()
            r_403 = await env.client.get(f"{API}/training-runs/samples/{sample_id}/file")
            assert r_403.status_code == 403

            # Restore valid rel_path and delete file on disk -> 404.
            async with env.Session() as db:
                row = await db.get(TrainingSample, sample_id)
                assert row is not None
                row.rel_path = orig_rel
                await db.commit()
            os.unlink(disk_path)
            r_gone = await env.client.get(f"{API}/training-runs/samples/{sample_id}/file")
            assert r_gone.status_code == 404

    run(scenario())


# ── Delete run (locked-file 409 preserves DB row; normal delete cleans up) ───


def test_delete_run_locked_409_and_clean_delete(tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("del_ds")
            run_dir = _build_aitk_run_dir(tmp_path / "del_run", dataset_folder=tmp_path / "none")
            r_imp = await env.client.post(
                f"{API}/datasets/{ds['id']}/training-runs",
                json={"trainer": "aitoolkit", "source_dir": str(run_dir)},
            )
            assert r_imp.status_code == 201
            run_id = r_imp.json()["id"]
            stored_run_dir = Path(ds["folder_path"]) / ".training_runs" / run_id
            assert stored_run_dir.is_dir()

            # Mock locked file -> HTTP 409 and DB row stays intact!
            async def _locked(*_args, **_kwargs):
                raise FileInUseError("Sample file is open by another process")

            monkeypatch.setattr(training_storage, "stage_delete_run_files", _locked)
            r_409 = await env.client.delete(f"{API}/training-runs/{run_id}")
            assert r_409.status_code == 409, r_409.text

            r_still = await env.client.get(f"{API}/training-runs/{run_id}")
            assert r_still.status_code == 200
            assert r_still.json()["id"] == run_id

            # Restore real stage_delete_run_files -> 204, files & DB rows removed.
            monkeypatch.undo()
            r_del = await env.client.delete(f"{API}/training-runs/{run_id}")
            assert r_del.status_code == 204
            assert not stored_run_dir.exists()

            r_after = await env.client.get(f"{API}/training-runs/{run_id}")
            assert r_after.status_code == 404

    run(scenario())


# ── Dataset cascade delete & duplicate_dataset skips .training_runs/ ─────────


def test_dataset_cascade_delete_and_duplicate_skips_training_runs(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("cascade_ds")
            ds_id = ds["id"]
            # Upload one image so duplicate_dataset has real content to copy.
            await upload_image(env, ds_id, name="sample.png")

            run_dir = _build_aitk_run_dir(tmp_path / "cascade_run", dataset_folder=tmp_path / "none")
            r_imp = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs",
                json={"trainer": "aitoolkit", "source_dir": str(run_dir)},
            )
            assert r_imp.status_code == 201
            run_id = r_imp.json()["id"]
            ds_folder = Path(ds["folder_path"])
            assert (ds_folder / ".training_runs" / run_id).is_dir()

            # Duplicate dataset -> skips .training_runs/ cleanly.
            r_dup = await env.client.post(
                f"{API}/datasets/{ds_id}/duplicate",
                json={"new_name": "cascade_ds_copy"},
            )
            assert r_dup.status_code == 200, r_dup.text
            job = await wait_for_job(env, r_dup.json()["job_id"])
            assert job["status"] == "completed", job
            dup_id = job["result_data"].get("new_dataset_id") or job["result_data"]["dataset_id"]

            r_dup_ds = await env.client.get(f"{API}/datasets/{dup_id}")
            assert r_dup_ds.status_code == 200
            dup_folder = Path(r_dup_ds.json()["folder_path"])
            assert not (dup_folder / ".training_runs").exists()
            r_dup_runs = await env.client.get(f"{API}/datasets/{dup_id}/training-runs")
            assert r_dup_runs.status_code == 200
            assert r_dup_runs.json() == []

            # Delete original dataset -> cascades training_runs/checkpoints/samples + removes folder.
            r_del = await env.client.delete(f"{API}/datasets/{ds_id}")
            assert r_del.status_code == 204
            assert not ds_folder.exists()
            async with env.Session() as db:
                assert await db.get(TrainingRun, run_id) is None
                ckpts = (
                    await db.execute(select(TrainingCheckpoint).where(TrainingCheckpoint.run_id == run_id))
                ).scalars().all()
                samples = (
                    await db.execute(select(TrainingSample).where(TrainingSample.run_id == run_id))
                ).scalars().all()
                assert ckpts == []
                assert samples == []

    run(scenario())


# ── Memorization check route (lazy import + 404 on unknown run) ──────────────


def test_memorization_check_route(tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("mem_ds")
            run_dir = _build_aitk_run_dir(tmp_path / "mem_run", dataset_folder=tmp_path / "none")
            r_imp = await env.client.post(
                f"{API}/datasets/{ds['id']}/training-runs",
                json={"trainer": "aitoolkit", "source_dir": str(run_dir)},
            )
            assert r_imp.status_code == 201
            run_id = r_imp.json()["id"]

            calls: list[dict] = []

            async def _fake_enqueue(db, target_run_id: str, *, threshold: float = 0.92, force_reembed: bool = False, label: str | None = None):
                if target_run_id != run_id:
                    raise LookupError("Training run not found")
                calls.append(
                    {
                        "run_id": target_run_id,
                        "threshold": threshold,
                        "force_reembed": force_reembed,
                        "label": label,
                    }
                )
                return BackgroundJob(id="mem-job-123", job_type="training_memorization", dataset_id=ds["id"])

            fake_mod = types.ModuleType("backend.services.training.memorization")
            fake_mod.enqueue_memorization_check = _fake_enqueue  # type: ignore[attr-defined]
            monkeypatch.setitem(sys.modules, "backend.services.training.memorization", fake_mod)

            r_ok = await env.client.post(
                f"{API}/training-runs/{run_id}/memorization-check",
                json={"threshold": 0.90, "force_reembed": True, "label": "Custom mem check"},
            )
            assert r_ok.status_code == 200, r_ok.text
            assert r_ok.json() == {"job_id": "mem-job-123"}
            assert calls == [
                {
                    "run_id": run_id,
                    "threshold": 0.90,
                    "force_reembed": True,
                    "label": "Custom mem check",
                }
            ]

            r_404 = await env.client.post(
                f"{API}/training-runs/missing-run-id/memorization-check",
                json={},
            )
            assert r_404.status_code == 404

    run(scenario())


def test_http_config_csv_validation_unmatched_preview_and_sidecar_timestamp(tmp_path):
    """Findings 2, 19, 20, 27 over HTTP: config/CSV validation hardening, 400 on bad CSV/depth,
    unmatched_sample_filenames in preview, and skipping auto-link when sidecar post-dates run."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds_id = (await env.create_dataset("hardening_http_ds"))["id"]

            gen_dir = tmp_path / "gen_hard"
            _write_image(gen_dir / "step_100.png")
            _write_image(gen_dir / "unmatched_a.png")
            _write_image(gen_dir / "unmatched_b.png")

            # Finding 27: preview returns unmatched_sample_filenames.
            r_prev = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs/preview",
                json={"trainer": "generic", "source_dir": str(gen_dir)},
            )
            assert r_prev.status_code == 200, r_prev.text
            assert r_prev.json()["unmatched_sample_filenames"] == [
                "unmatched_a.png",
                "unmatched_b.png",
            ]

            # Finding 2: unsupported config extension -> 400; non-mapping YAML -> raw_config_text None.
            txt_cfg = tmp_path / "plain.txt"
            txt_cfg.write_text("alpha=1\n", encoding="utf-8")
            r_ext = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs",
                json={"trainer": "generic", "source_dir": str(gen_dir), "config_path": str(txt_cfg)},
            )
            assert r_ext.status_code == 400

            scalar_yaml = tmp_path / "scalar.yaml"
            scalar_yaml.write_text("just_a_scalar_value\n", encoding="utf-8")
            r_sc = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs",
                json={"trainer": "generic", "source_dir": str(gen_dir), "config_path": str(scalar_yaml)},
            )
            assert r_sc.status_code == 201, r_sc.text
            r_raw = await env.client.get(f"{API}/training-runs/{r_sc.json()['id']}?include_raw_config=true")
            assert r_raw.status_code == 200
            assert r_raw.json()["raw_config_text"] is None

            # Finding 2 + 19: missing CSV columns omit header values; NUL CSV and deep hyperparams -> 400.
            r_csv_hdr = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs/preview",
                json={
                    "trainer": "generic",
                    "source_dir": str(gen_dir),
                    "loss_csv_text": "header_one,header_two\n1,2\n",
                },
            )
            assert r_csv_hdr.status_code == 400
            assert "header_one" not in r_csv_hdr.text

            oversized_quoted_csv = 'step,loss\n1,"' + ("0" * (csv.field_size_limit() + 16))
            r_csv_err = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs/preview",
                json={
                    "trainer": "generic",
                    "source_dir": str(gen_dir),
                    "loss_csv_text": oversized_quoted_csv,
                },
            )
            assert r_csv_err.status_code == 400

            deep_hp: dict = {}
            cur = deep_hp
            for _ in range(70):
                nxt: dict = {}
                cur["k"] = nxt
                cur = nxt
            r_deep = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs",
                json={"status": "notes_only", "name": "deep-run", "manual_hyperparams": deep_hp},
            )
            assert r_deep.status_code == 400

            # Finding 20: sidecar created_at newer than run's earliest file skips auto-link
            # (with warning) while still allowing explicit export_id.
            export_dir = tmp_path / "exp_newer"
            export_dir.mkdir()
            async with env.Session() as db:
                ver = DatasetVersion(dataset_id=ds_id, name="snap-v2", image_count=2)
                db.add(ver)
                await db.flush()
                exp = DatasetExport(
                    dataset_id=ds_id,
                    version_id=ver.id,
                    version_dirty=False,
                    export_kind="aitoolkit",
                    output_dir=str(export_dir),
                    image_count=2,
                    image_ids=[],
                )
                db.add(exp)
                await db.commit()
                exp_id, ver_id = exp.id, ver.id

            old_run_dir = _build_aitk_run_dir(tmp_path / "old_run", dataset_folder=export_dir)
            past_ts = time.time() - 3600
            for p in old_run_dir.rglob("*"):
                if p.is_file():
                    os.utime(p, (past_ts, past_ts))

            newer_created = datetime.now(timezone.utc).isoformat()
            (export_dir / ".crucible-export.json").write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "export_id": exp_id,
                        "dataset_id": ds_id,
                        "version_id": ver_id,
                        "created_at": newer_created,
                    }
                ),
                encoding="utf-8",
            )

            r_prev_new = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs/preview",
                json={"trainer": "aitoolkit", "source_dir": str(old_run_dir)},
            )
            assert r_prev_new.status_code == 200
            assert any("created after" in w.lower() for w in r_prev_new.json()["warnings"])

            r_auto = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs",
                json={"trainer": "aitoolkit", "source_dir": str(old_run_dir), "name": "auto-skip"},
            )
            assert r_auto.status_code == 201, r_auto.text
            assert r_auto.json()["export_id"] is None
            assert r_auto.json()["version_id"] is None
            assert any("created after" in w.lower() for w in r_auto.json()["warnings"])

            r_manual = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs",
                json={
                    "trainer": "aitoolkit",
                    "source_dir": str(old_run_dir),
                    "name": "manual-link",
                    "export_id": exp_id,
                },
            )
            assert r_manual.status_code == 201, r_manual.text
            assert r_manual.json()["export_id"] == exp_id
            assert r_manual.json()["version_id"] == ver_id

    run(scenario())


def test_delete_run_restores_staged_files_on_db_error(tmp_path):
    """Finding 21: if DB delete/commit fails after staging the run folder, files are restored."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("del_rb_ds")
            run_dir = _build_aitk_run_dir(tmp_path / "del_rb_run", dataset_folder=tmp_path / "none")
            r_imp = await env.client.post(
                f"{API}/datasets/{ds['id']}/training-runs",
                json={"trainer": "aitoolkit", "source_dir": str(run_dir)},
            )
            assert r_imp.status_code == 201
            run_id = r_imp.json()["id"]
            sample_id = r_imp.json()["checkpoints"][0]["samples"][0]["id"]
            stored_run_dir = Path(ds["folder_path"]) / ".training_runs" / run_id

            from backend.services.training.service import delete_run

            async with env.Session() as db:
                orig_commit = db.commit

                async def _boom_commit():
                    raise RuntimeError("simulated DB commit failure")

                db.commit = _boom_commit  # type: ignore[method-assign]
                try:
                    try:
                        await delete_run(db, run_id)
                        assert False, "Expected RuntimeError"
                    except RuntimeError:
                        pass
                finally:
                    db.commit = orig_commit  # type: ignore[method-assign]

            assert stored_run_dir.is_dir()
            r_file = await env.client.get(f"{API}/training-runs/samples/{sample_id}/file")
            assert r_file.status_code == 200

    run(scenario())
