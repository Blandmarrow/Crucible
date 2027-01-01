"""Torch-free tests for M14.1 T4-2 checkpoint verdicts, partial PATCH, and Sync preservation."""

from __future__ import annotations

import asyncio
import os
import sqlite3
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml
from PIL import Image as PILImage
from sqlalchemy import event

from backend.models import TrainingRun
from backend.models.training import TRAINING_CHECKPOINT_VERDICTS
from backend.services.training import storage as training_storage
from backend.services.training.service import TrainingValidationError, update_checkpoint
from backend.tests.conftest import API, api_env, run


def _write_image(path: Path, color: tuple[int, int, int] = (40, 110, 200)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = PILImage.new("RGB", (32, 24), color)
    try:
        fmt = "JPEG" if path.suffix.lower() in (".jpg", ".jpeg") else "PNG"
        img.save(path, fmt)
    finally:
        img.close()
    return path


def _write_aitk_loss_db(db_path: Path, rows: list[tuple[int, float, float]]) -> None:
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


def _build_aitk_run(
    run_dir: Path,
    *,
    dataset_folder: Path,
    name: str,
    steps: list[int],
    target_steps: int = 800,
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
                    "train": {"lr": 1e-4, "optimizer": "adamw8bit", "steps": target_steps, "batch_size": 1},
                    "datasets": [{"folder_path": str(dataset_folder), "resolution": [1024]}],
                    "sample": {
                        "sample_every": 200,
                        "seed": 42,
                        "samples": [{"prompt": "studio portrait"}],
                    },
                }
            ],
        },
    }
    (run_dir / "config.yaml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
    loss_rows: list[tuple[int, float, float]] = []
    for idx, step in enumerate(steps):
        (run_dir / f"{name}_{step:09d}.safetensors").write_bytes(f"ckpt-{step}".encode())
        _write_image(
            run_dir / "samples" / f"1700000{idx + 1}00__{step:09d}_0.jpg",
            color=(30 + idx * 30, 80, 180),
        )
        loss_rows.append((step, max(0.05, 0.5 - idx * 0.08), 1e-4))
    _write_aitk_loss_db(run_dir / "loss_log.db", loss_rows)
    return run_dir


def test_checkpoint_partial_patch_isolation_and_validation(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("verdict_ds")
            ds_id = ds["id"]
            run_a_dir = _build_aitk_run(
                tmp_path / "run_a",
                dataset_folder=Path(ds["folder_path"]),
                name="verdict_run_a",
                steps=[200, 400],
            )
            run_b_dir = _build_aitk_run(
                tmp_path / "run_b",
                dataset_folder=Path(ds["folder_path"]),
                name="verdict_run_b",
                steps=[200],
            )

            resp_a = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs",
                json={"trainer": "aitoolkit", "source_dir": str(run_a_dir)},
            )
            assert resp_a.status_code == 201, resp_a.text
            run_a = resp_a.json()
            run_a_id = run_a["id"]
            ckpt_200 = next(c for c in run_a["checkpoints"] if c["step"] == 200)
            assert ckpt_200["verdict"] is None
            assert ckpt_200["notes"] == ""

            resp_b = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs",
                json={"trainer": "aitoolkit", "source_dir": str(run_b_dir)},
            )
            assert resp_b.status_code == 201, resp_b.text
            run_b_id = resp_b.json()["id"]

            # 1. Patch notes only -> verdict remains None.
            r1 = await env.client.patch(
                f"{API}/training-runs/{run_a_id}/checkpoints/{ckpt_200['id']}",
                json={"notes": "clean shading"},
            )
            assert r1.status_code == 200, r1.text
            assert r1.json()["notes"] == "clean shading"
            assert r1.json()["verdict"] is None

            # 2. Patch verdict only -> notes preserved.
            r2 = await env.client.patch(
                f"{API}/training-runs/{run_a_id}/checkpoints/{ckpt_200['id']}",
                json={"verdict": "sweet_spot"},
            )
            assert r2.status_code == 200, r2.text
            assert r2.json()["notes"] == "clean shading"
            assert r2.json()["verdict"] == "sweet_spot"

            # 3. Patch notes only again -> verdict preserved.
            r3 = await env.client.patch(
                f"{API}/training-runs/{run_a_id}/checkpoints/{ckpt_200['id']}",
                json={"notes": "crisp lineart and good hands"},
            )
            assert r3.status_code == 200, r3.text
            assert r3.json()["notes"] == "crisp lineart and good hands"
            assert r3.json()["verdict"] == "sweet_spot"

            # 4. Empty patch -> neither field clobbered.
            r_empty = await env.client.patch(
                f"{API}/training-runs/{run_a_id}/checkpoints/{ckpt_200['id']}",
                json={},
            )
            assert r_empty.status_code == 200, r_empty.text
            assert r_empty.json()["notes"] == "crisp lineart and good hands"
            assert r_empty.json()["verdict"] == "sweet_spot"

            # 5. All valid verdicts are accepted.
            for verdict in TRAINING_CHECKPOINT_VERDICTS:
                rv = await env.client.patch(
                    f"{API}/training-runs/{run_a_id}/checkpoints/{ckpt_200['id']}",
                    json={"verdict": verdict},
                )
                assert rv.status_code == 200, rv.text
                assert rv.json()["verdict"] == verdict
                assert rv.json()["notes"] == "crisp lineart and good hands"

            # 6. Clearing verdict via explicit null keeps notes intact.
            r_clear = await env.client.patch(
                f"{API}/training-runs/{run_a_id}/checkpoints/{ckpt_200['id']}",
                json={"verdict": None},
            )
            assert r_clear.status_code == 200, r_clear.text
            assert r_clear.json()["verdict"] is None
            assert r_clear.json()["notes"] == "crisp lineart and good hands"

            # 7. Explicit {"notes": null} is rejected with 422 (as on main); empty string clears notes.
            await env.client.patch(
                f"{API}/training-runs/{run_a_id}/checkpoints/{ckpt_200['id']}",
                json={"verdict": "underfit"},
            )
            r_null_notes = await env.client.patch(
                f"{API}/training-runs/{run_a_id}/checkpoints/{ckpt_200['id']}",
                json={"notes": None},
            )
            assert r_null_notes.status_code == 422, r_null_notes.text

            r_clear_notes = await env.client.patch(
                f"{API}/training-runs/{run_a_id}/checkpoints/{ckpt_200['id']}",
                json={"notes": ""},
            )
            assert r_clear_notes.status_code == 200, r_clear_notes.text
            assert r_clear_notes.json()["notes"] == ""
            assert r_clear_notes.json()["verdict"] == "underfit"

            # 8. Invalid verdict string -> HTTP 422 via Pydantic.
            for bad in ("great", "", "SWEET_SPOT"):
                r_bad = await env.client.patch(
                    f"{API}/training-runs/{run_a_id}/checkpoints/{ckpt_200['id']}",
                    json={"verdict": bad},
                )
                assert r_bad.status_code == 422, f"Expected 422 for {bad!r}, got {r_bad.status_code}"

            # 9. Wrong run_id or missing checkpoint_id -> HTTP 404.
            r_wrong_run = await env.client.patch(
                f"{API}/training-runs/{run_b_id}/checkpoints/{ckpt_200['id']}",
                json={"verdict": "sweet_spot"},
            )
            assert r_wrong_run.status_code == 404

            r_missing_ckpt = await env.client.patch(
                f"{API}/training-runs/{run_a_id}/checkpoints/nonexistent-ckpt-id",
                json={"verdict": "sweet_spot"},
            )
            assert r_missing_ckpt.status_code == 404

            # 10. Service-level guard rejects invalid verdict strings and null notes directly.
            async with env.Session() as db:
                with pytest.raises(TrainingValidationError):
                    await update_checkpoint(db, run_a_id, ckpt_200["id"], {"verdict": "not_valid"})
                with pytest.raises(TrainingValidationError):
                    await update_checkpoint(db, run_a_id, ckpt_200["id"], {"notes": None})

    run(scenario())


def test_multiple_sweet_spots_ordering_and_batched_list_query(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("sweet_spot_ds")
            ds_id = ds["id"]

            run1_dir = _build_aitk_run(
                tmp_path / "run_multi",
                dataset_folder=Path(ds["folder_path"]),
                name="multi_sweet",
                steps=[200, 400, 600, 800],
            )
            run2_dir = _build_aitk_run(
                tmp_path / "run_none",
                dataset_folder=Path(ds["folder_path"]),
                name="no_sweet",
                steps=[200, 400],
            )
            run3_dir = _build_aitk_run(
                tmp_path / "run_single",
                dataset_folder=Path(ds["folder_path"]),
                name="single_sweet",
                steps=[300, 600],
            )

            r1 = (
                await env.client.post(
                    f"{API}/datasets/{ds_id}/training-runs",
                    json={"trainer": "aitoolkit", "source_dir": str(run1_dir)},
                )
            ).json()
            r2 = (
                await env.client.post(
                    f"{API}/datasets/{ds_id}/training-runs",
                    json={"trainer": "aitoolkit", "source_dir": str(run2_dir)},
                )
            ).json()
            r3 = (
                await env.client.post(
                    f"{API}/datasets/{ds_id}/training-runs",
                    json={"trainer": "aitoolkit", "source_dir": str(run3_dir)},
                )
            ).json()

            ckpts_r1 = {c["step"]: c["id"] for c in r1["checkpoints"]}
            ckpts_r2 = {c["step"]: c["id"] for c in r2["checkpoints"]}
            ckpts_r3 = {c["step"]: c["id"] for c in r3["checkpoints"]}

            # Tag out of step order (800, then 200, then 600) + non-sweet-spot on 400.
            assert (
                await env.client.patch(
                    f"{API}/training-runs/{r1['id']}/checkpoints/{ckpts_r1[800]}",
                    json={"verdict": "sweet_spot"},
                )
            ).status_code == 200
            assert (
                await env.client.patch(
                    f"{API}/training-runs/{r1['id']}/checkpoints/{ckpts_r1[200]}",
                    json={"verdict": "sweet_spot"},
                )
            ).status_code == 200
            assert (
                await env.client.patch(
                    f"{API}/training-runs/{r1['id']}/checkpoints/{ckpts_r1[600]}",
                    json={"verdict": "sweet_spot"},
                )
            ).status_code == 200
            assert (
                await env.client.patch(
                    f"{API}/training-runs/{r1['id']}/checkpoints/{ckpts_r1[400]}",
                    json={"verdict": "overcooked"},
                )
            ).status_code == 200

            # Run 2 has only non-sweet-spot verdicts.
            assert (
                await env.client.patch(
                    f"{API}/training-runs/{r2['id']}/checkpoints/{ckpts_r2[200]}",
                    json={"verdict": "underfit"},
                )
            ).status_code == 200
            assert (
                await env.client.patch(
                    f"{API}/training-runs/{r2['id']}/checkpoints/{ckpts_r2[400]}",
                    json={"verdict": "artifacted"},
                )
            ).status_code == 200

            # Run 3 has one sweet spot at 600.
            assert (
                await env.client.patch(
                    f"{API}/training-runs/{r3['id']}/checkpoints/{ckpts_r3[600]}",
                    json={"verdict": "sweet_spot"},
                )
            ).status_code == 200

            # Count SQL queries emitted by GET /datasets/{ds_id}/training-runs (must batch sweet spots, zero N+1).
            executed_sql: list[str] = []

            def _capture_sql(_conn, _cursor, statement, _params, _ctx, _executemany):
                executed_sql.append(statement)

            sync_engine = env.Session.kw["bind"].sync_engine
            event.listen(sync_engine, "before_cursor_execute", _capture_sql)
            try:
                list_resp = await env.client.get(f"{API}/datasets/{ds_id}/training-runs")
            finally:
                event.remove(sync_engine, "before_cursor_execute", _capture_sql)

            assert list_resp.status_code == 200, list_resp.text
            by_id = {item["id"]: item for item in list_resp.json()}
            assert by_id[r1["id"]]["sweet_spot_steps"] == [200, 600, 800]
            assert by_id[r1["id"]]["best_checkpoint_step"] == 200
            assert by_id[r2["id"]]["sweet_spot_steps"] == []
            assert by_id[r2["id"]]["best_checkpoint_step"] is None
            assert by_id[r3["id"]]["sweet_spot_steps"] == [600]
            assert by_id[r3["id"]]["best_checkpoint_step"] == 600

            # Exactly one sweet-spot query across all 3 runs (batched IN query).
            verdict_queries = [q for q in executed_sql if "verdict" in q.lower()]
            assert len(verdict_queries) == 1, f"Expected 1 batched verdict query, got {len(verdict_queries)}: {verdict_queries}"

            # Detail endpoint derives the exact same values in-memory without extra verdict query.
            detail_sql: list[str] = []

            def _capture_detail_sql(_conn, _cursor, statement, _params, _ctx, _executemany):
                detail_sql.append(statement)

            event.listen(sync_engine, "before_cursor_execute", _capture_detail_sql)
            try:
                detail_resp = await env.client.get(f"{API}/training-runs/{r1['id']}")
            finally:
                event.remove(sync_engine, "before_cursor_execute", _capture_detail_sql)

            assert detail_resp.status_code == 200, detail_resp.text
            detail = detail_resp.json()
            assert detail["sweet_spot_steps"] == [200, 600, 800]
            assert detail["best_checkpoint_step"] == 200
            assert {c["step"]: c["verdict"] for c in detail["checkpoints"]} == {
                200: "sweet_spot",
                400: "overcooked",
                600: "sweet_spot",
                800: "sweet_spot",
            }
            # Only the single checkpoint fetch touches training_checkpoints.
            ckpt_queries = [q for q in detail_sql if "training_checkpoints" in q.lower()]
            assert len(ckpt_queries) == 1

            # Clearing earliest sweet spot (200) shifts best_checkpoint_step to 600.
            assert (
                await env.client.patch(
                    f"{API}/training-runs/{r1['id']}/checkpoints/{ckpts_r1[200]}",
                    json={"verdict": None},
                )
            ).status_code == 200
            detail_after = (await env.client.get(f"{API}/training-runs/{r1['id']}")).json()
            assert detail_after["sweet_spot_steps"] == [600, 800]
            assert detail_after["best_checkpoint_step"] == 600
            list_after = {
                item["id"]: item
                for item in (await env.client.get(f"{API}/datasets/{ds_id}/training-runs")).json()
            }
            assert list_after[r1["id"]]["sweet_spot_steps"] == [600, 800]
            assert list_after[r1["id"]]["best_checkpoint_step"] == 600

    run(scenario())


def test_sync_run_preserves_checkpoint_verdicts_and_notes(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("sync_verdict_ds")
            ds_id = ds["id"]
            run_dir = _build_aitk_run(
                tmp_path / "sync_run",
                dataset_folder=Path(ds["folder_path"]),
                name="sync_lora",
                steps=[200, 400],
                target_steps=600,
            )

            created = (
                await env.client.post(
                    f"{API}/datasets/{ds_id}/training-runs",
                    json={"trainer": "aitoolkit", "source_dir": str(run_dir)},
                )
            ).json()
            run_id = created["id"]
            ckpts = {c["step"]: c["id"] for c in created["checkpoints"]}

            # Set verdicts and notes on existing checkpoints.
            assert (
                await env.client.patch(
                    f"{API}/training-runs/{run_id}/checkpoints/{ckpts[200]}",
                    json={"verdict": "sweet_spot", "notes": "best style balance"},
                )
            ).status_code == 200
            assert (
                await env.client.patch(
                    f"{API}/training-runs/{run_id}/checkpoints/{ckpts[400]}",
                    json={"verdict": "overcooked", "notes": "saturated"},
                )
            ).status_code == 200

            # Mutate source_dir: update loss_log.db (including loss at existing steps),
            # overwrite sample at step 200 with newer mtime, and add a new step 600.
            sample_200 = run_dir / "samples" / "1700000100__000000200_0.jpg"
            _write_image(sample_200, color=(99, 120, 45))
            future_ns = sample_200.stat().st_mtime_ns + 5_000_000_000
            os.utime(sample_200, ns=(future_ns, future_ns))

            (run_dir / "sync_lora_000000600.safetensors").write_bytes(b"ckpt-600")
            _write_image(run_dir / "samples" / "1700000300__000000600_0.jpg", color=(200, 50, 50))
            _write_aitk_loss_db(
                run_dir / "loss_log.db",
                [(200, 0.31, 9e-5), (400, 0.21, 7e-5), (600, 0.14, 5e-5)],
            )

            sync_resp = await env.client.post(f"{API}/training-runs/{run_id}/sync")
            assert sync_resp.status_code == 200, sync_resp.text
            body = sync_resp.json()
            assert body["diff"]["checkpoints_added"] == 1
            assert body["diff"]["checkpoints_updated"] >= 2
            assert body["diff"]["samples_updated"] == 1
            assert body["diff"]["samples_added"] == 1

            synced_run = body["run"]
            assert synced_run["best_checkpoint_step"] == 200
            assert synced_run["sweet_spot_steps"] == [200]
            by_step = {c["step"]: c for c in synced_run["checkpoints"]}
            assert by_step[200]["verdict"] == "sweet_spot"
            assert by_step[200]["notes"] == "best style balance"
            assert by_step[200]["loss_mean"] == pytest.approx(0.31)
            assert by_step[400]["verdict"] == "overcooked"
            assert by_step[400]["notes"] == "saturated"
            assert by_step[600]["verdict"] is None
            assert by_step[600]["notes"] == ""

            # Confirm list summary reflects preserved sweet spot after sync.
            list_runs = (await env.client.get(f"{API}/datasets/{ds_id}/training-runs")).json()
            assert len(list_runs) == 1
            assert list_runs[0]["best_checkpoint_step"] == 200
            assert list_runs[0]["sweet_spot_steps"] == [200]

    run(scenario())


def test_current_step_uses_max_of_loss_log_and_checkpoints_on_list_and_detail(tmp_path):
    """Finding 2: `current_step` is max(loss log last_step / curve max, highest checkpoint step)
    consistently on both list and detail endpoints."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("cur_step_ds")
            ds_id = ds["id"]

            # 1. Finished AI-Toolkit run: loss_log ends at 1999, checkpoint exists at 2000.
            aitk_dir = _build_aitk_run(
                tmp_path / "aitk_done",
                dataset_folder=Path(ds["folder_path"]),
                name="aitk_done",
                steps=[1000, 2000],
                target_steps=2000,
            )
            _write_aitk_loss_db(aitk_dir / "loss_log.db", [(1000, 0.4, 1e-4), (1999, 0.2, 1e-4)])
            r_aitk = (
                await env.client.post(
                    f"{API}/datasets/{ds_id}/training-runs",
                    json={"trainer": "aitoolkit", "source_dir": str(aitk_dir)},
                )
            ).json()
            assert r_aitk["current_step"] == 2000

            # 2. Pasted CSV ending at 1000, then Sync adds sample at 1500.
            gen_dir = tmp_path / "gen_pasted"
            _write_image(gen_dir / "step_1000.png")
            r_pasted = (
                await env.client.post(
                    f"{API}/datasets/{ds_id}/training-runs",
                    json={
                        "trainer": "generic",
                        "source_dir": str(gen_dir),
                        "loss_csv_text": "step,loss\n500,0.5\n1000,0.3\n",
                        "name": "pasted_run",
                    },
                )
            ).json()
            assert r_pasted["current_step"] == 1000
            _write_image(gen_dir / "step_1500.png")
            sync_res = (await env.client.post(f"{API}/training-runs/{r_pasted['id']}/sync")).json()
            assert sync_res["run"]["current_step"] == 1500

            # 3. Legacy run without `last_step` in `loss_summary_json` (curve ends 1400, ckpt 1000).
            async with env.Session() as db:
                row = await db.get(TrainingRun, r_aitk["id"])
                assert row is not None
                row.loss_summary_json = {"source": "aitoolkit_db", "total_steps": 2, "min_loss": 0.2, "min_loss_step": 1400, "final_loss": 0.2, "metric_keys": ["loss/loss"]}
                row.loss_curve_json = [{"step": 500, "loss": 0.4}, {"step": 2500, "loss": 0.2}]
                await db.commit()

            # 4. Run with no loss log at all, only checkpoint at 500.
            noloss_dir = tmp_path / "gen_noloss"
            _write_image(noloss_dir / "step_0500.png")
            r_noloss = (
                await env.client.post(
                    f"{API}/datasets/{ds_id}/training-runs",
                    json={"trainer": "generic", "source_dir": str(noloss_dir), "name": "noloss_run"},
                )
            ).json()
            assert r_noloss["current_step"] == 500

            # Verify list endpoint returns identical `current_step` for every run.
            listed = {
                item["id"]: item["current_step"]
                for item in (await env.client.get(f"{API}/datasets/{ds_id}/training-runs")).json()
            }
            assert listed[r_aitk["id"]] == 2500
            assert listed[r_pasted["id"]] == 1500
            assert listed[r_noloss["id"]] == 500

    run(scenario())


def test_sync_response_reflects_concurrent_checkpoint_verdict_and_notes(tmp_path):
    """Finding 13: a verdict/note saved while Sync copies files appears in the Sync response."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("sync_fresh_ds")
            ds_id = ds["id"]
            run_dir = _build_aitk_run(
                tmp_path / "sync_fresh",
                dataset_folder=Path(ds["folder_path"]),
                name="fresh_lora",
                steps=[200],
                target_steps=400,
            )
            created = (
                await env.client.post(
                    f"{API}/datasets/{ds_id}/training-runs",
                    json={"trainer": "aitoolkit", "source_dir": str(run_dir)},
                )
            ).json()
            run_id = created["id"]
            ckpt_200_id = created["checkpoints"][0]["id"]

            # Add step 400 on disk so Sync enters stage_sync_samples.
            (run_dir / "fresh_lora_000000400.safetensors").write_bytes(b"ckpt-400")
            _write_image(run_dir / "samples" / "1700000200__000000400_0.jpg", color=(180, 90, 60))

            loop = asyncio.get_running_loop()
            entered = asyncio.Event()
            release = asyncio.Event()
            real_stage = training_storage.stage_sync_samples

            def _slow_stage(*args, **kwargs):
                loop.call_soon_threadsafe(entered.set)
                fut = asyncio.run_coroutine_threadsafe(release.wait(), loop)
                fut.result(timeout=10)
                return real_stage(*args, **kwargs)

            with patch.object(training_storage, "stage_sync_samples", side_effect=_slow_stage):
                sync_task = asyncio.create_task(env.client.post(f"{API}/training-runs/{run_id}/sync"))
                await asyncio.wait_for(entered.wait(), timeout=5)

                patch_resp = await env.client.patch(
                    f"{API}/training-runs/{run_id}/checkpoints/{ckpt_200_id}",
                    json={"verdict": "sweet_spot", "notes": "set during sync"},
                )
                assert patch_resp.status_code == 200, patch_resp.text
                release.set()
                sync_resp = await sync_task

            assert sync_resp.status_code == 200, sync_resp.text
            synced_ckpts = {c["step"]: c for c in sync_resp.json()["run"]["checkpoints"]}
            assert synced_ckpts[200]["verdict"] == "sweet_spot"
            assert synced_ckpts[200]["notes"] == "set during sync"

    run(scenario())
