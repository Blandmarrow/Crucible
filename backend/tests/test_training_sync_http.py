"""HTTP regression tests for M14 Phase 5a Sync, sidecar guards, error handling, and notes-only runs."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import undefer

from backend.config import settings
from backend.database import utcnow
from backend.models import Dataset, DatasetExport, DatasetVersion, TrainingRun, TrainingSample
from backend.services.training import storage as training_storage
from backend.services.training.service import import_run, sync_run
from backend.tests.conftest import API, api_env, enforce_foreign_keys, init_fast_sqlite_db, run
from backend.tests.test_training_http import _build_aitk_run_dir, _write_image
from backend.utils import FileInUseError


def test_sync_preserves_pasted_loss_and_stored_settings_on_missing_sources(tmp_path):
    """Finding 1: plain Sync must not erase pasted CSV loss or stored hyperparams when
    source files vanish or are empty; emits warnings instead."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds_id = (await env.create_dataset("f1_ds"))["id"]

            # Case 1: pasted loss_csv_text preserved across plain Sync.
            gen_dir = tmp_path / "f1_gen"
            _write_image(gen_dir / "a_step100.png")
            r_imp = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs",
                json={
                    "trainer": "generic",
                    "source_dir": str(gen_dir),
                    "loss_csv_text": "step,loss,lr\n50,0.5,1e-4\n100,0.4,5e-5\n",
                },
            )
            assert r_imp.status_code == 201, r_imp.text
            run_id = r_imp.json()["id"]
            assert len(r_imp.json()["loss_curve_json"]) == 2
            assert r_imp.json()["checkpoints"][0]["loss_mean"] == pytest.approx(0.45)

            r_sync = await env.client.post(f"{API}/training-runs/{run_id}/sync", json={})
            assert r_sync.status_code == 200, r_sync.text
            body = r_sync.json()
            assert len(body["run"]["loss_curve_json"]) == 2
            assert body["run"]["checkpoints"][0]["loss_mean"] == pytest.approx(0.45)
            assert body["diff"]["loss_steps_total"] == 2
            assert any("loss" in w.lower() for w in body["diff"]["warnings"])

            # Case 2: deleted loss_log.db and emptied config.yaml keep stored data + warn.
            aitk_dir = _build_aitk_run_dir(tmp_path / "f1_aitk", dataset_folder=tmp_path / "none")
            r_a = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs",
                json={"trainer": "aitoolkit", "source_dir": str(aitk_dir)},
            )
            assert r_a.status_code == 201, r_a.text
            aid = r_a.json()["id"]
            orig_hp = r_a.json()["parsed_hyperparams_json"]
            orig_curve = r_a.json()["loss_curve_json"]
            assert orig_hp and orig_curve

            (aitk_dir / "loss_log.db").unlink()
            (aitk_dir / "config.yaml").write_text("", encoding="utf-8")

            r_as = await env.client.post(f"{API}/training-runs/{aid}/sync", json={})
            assert r_as.status_code == 200, r_as.text
            abody = r_as.json()
            assert abody["run"]["loss_curve_json"] == orig_curve
            assert abody["run"]["parsed_hyperparams_json"] == orig_hp
            assert len(abody["diff"]["warnings"]) >= 2

            # Case 3: generic run with config_path + manual_hyperparams -> deleted config_path
            # must keep stored config hyperparams rather than overwriting with manual only.
            g_both = tmp_path / "f1_gen_both"
            _write_image(g_both / "a_step100.png")
            cfg_both = tmp_path / "both.yaml"
            cfg_both.write_text("lr: 0.0002\nsteps: 100\n", encoding="utf-8")
            r_gb = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs",
                json={
                    "trainer": "generic",
                    "source_dir": str(g_both),
                    "config_path": str(cfg_both),
                    "manual_hyperparams": {"note_tag": "v1"},
                },
            )
            assert r_gb.status_code == 201, r_gb.text
            gb_id = r_gb.json()["id"]
            assert r_gb.json()["parsed_hyperparams_json"]["lr"] == pytest.approx(0.0002)
            cfg_both.unlink()
            r_gbs = await env.client.post(f"{API}/training-runs/{gb_id}/sync", json={})
            assert r_gbs.status_code == 200, r_gbs.text
            assert r_gbs.json()["run"]["parsed_hyperparams_json"]["lr"] == pytest.approx(0.0002)
            assert r_gbs.json()["run"]["parsed_hyperparams_json"]["note_tag"] == "v1"

    run(scenario())


def test_sync_partial_failure_leaves_existing_files_and_db_consistent(tmp_path, monkeypatch):
    """Finding 2 (PM-013): AI-Toolkit sample #1 changes extension at the same (step, prompt_index)
    and sample #2 fails in Phase 1 (staging) OR Phase 3 (swap after sample #1 already swapped) ->
    DB rolls back, original sample #1 serves 200 with original bytes, and zero stray files remain."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("f2_ds")
            ds_id = ds["id"]
            aitk_dir = _build_aitk_run_dir(tmp_path / "f2_aitk", dataset_folder=tmp_path / "none")

            r_imp = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs",
                json={"trainer": "aitoolkit", "source_dir": str(aitk_dir)},
            )
            assert r_imp.status_code == 201, r_imp.text
            run_data = r_imp.json()
            run_id = run_data["id"]
            s0_id = run_data["checkpoints"][0]["samples"][0]["id"]
            orig_bytes = (await env.client.get(f"{API}/training-runs/samples/{s0_id}/file")).content
            samples_dir = Path(ds["folder_path"]) / ".training_runs" / run_id / "samples"
            files_before = sorted(p.name for p in samples_dir.iterdir())

            # Replace (200, 0) with a newer .png (extension change!) and (200, 1) with a newer .jpg.
            _write_image(aitk_dir / "samples" / "1700000900__000000200_0.png", color=(200, 10, 10))
            _write_image(aitk_dir / "samples" / "1700000901__000000200_1.jpg", color=(10, 200, 10))

            # Part A: Phase 1 staging failure on the 2nd sample.
            real_copyfile = training_storage.shutil.copyfile

            def _fail_second_copy(src, dst, **kwargs):
                if "000000200_1" in str(src):
                    raise FileNotFoundError(src)
                return real_copyfile(src, dst, **kwargs)

            monkeypatch.setattr(training_storage.shutil, "copyfile", _fail_second_copy)
            r_sync1 = await env.client.post(f"{API}/training-runs/{run_id}/sync", json={})
            monkeypatch.setattr(training_storage.shutil, "copyfile", real_copyfile)
            assert r_sync1.status_code == 400, r_sync1.text
            r_file1 = await env.client.get(f"{API}/training-runs/samples/{s0_id}/file")
            assert r_file1.status_code == 200 and r_file1.content == orig_bytes
            assert sorted(p.name for p in samples_dir.iterdir()) == files_before

            # Part B: Phase 3 swap failure on the 2nd sample AFTER sample #1 has already swapped.
            real_replace = training_storage.replace_retrying
            swap_calls = 0

            async def _fail_second_swap(src, dst, **kwargs):
                nonlocal swap_calls
                swap_calls += 1
                if swap_calls == 2:
                    raise FileInUseError("locked on swap 2")
                return await real_replace(src, dst, **kwargs)

            monkeypatch.setattr(training_storage, "replace_retrying", _fail_second_swap)
            r_sync2 = await env.client.post(f"{API}/training-runs/{run_id}/sync", json={})
            monkeypatch.setattr(training_storage, "replace_retrying", real_replace)
            assert r_sync2.status_code == 409, r_sync2.text
            assert swap_calls == 2
            r_file2 = await env.client.get(f"{API}/training-runs/samples/{s0_id}/file")
            assert r_file2.status_code == 200 and r_file2.content == orig_bytes
            assert sorted(p.name for p in samples_dir.iterdir()) == files_before

    run(scenario())


def test_sync_preserves_user_choices_steps_base_model_and_status(tmp_path):
    """Findings 4a, 4b, 4c (Decisions B & C): excluded steps stay excluded on plain Sync,
    user-edited base_model/arch are preserved, and generic running/stopped status stays put."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds_id = (await env.create_dataset("f4_ds"))["id"]
            gen_dir = tmp_path / "f4_gen"
            _write_image(gen_dir / "a_step100.png")
            _write_image(gen_dir / "a_step200.png")
            _write_image(gen_dir / "a_step300.png")

            # 4a + 4c: import only step 300 with status="running" and no target steps.
            r_imp = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs",
                json={
                    "trainer": "generic",
                    "source_dir": str(gen_dir),
                    "selected_steps": [300],
                    "status": "running",
                },
            )
            assert r_imp.status_code == 201, r_imp.text
            run_id = r_imp.json()["id"]
            assert [c["step"] for c in r_imp.json()["checkpoints"]] == [300]
            assert r_imp.json()["status"] == "running"

            # Add brand-new step 400; plain Sync adds 400 without pulling excluded 100/200,
            # and leaves status="running" untouched.
            _write_image(gen_dir / "a_step400.png")
            r_sync = await env.client.post(f"{API}/training-runs/{run_id}/sync", json={})
            assert r_sync.status_code == 200, r_sync.text
            assert [c["step"] for c in r_sync.json()["run"]["checkpoints"]] == [300, 400]
            assert r_sync.json()["run"]["status"] == "running"

            # Explicit selected_steps=[100] pulls step 100 in.
            r_exp = await env.client.post(
                f"{API}/training-runs/{run_id}/sync",
                json={"selected_steps": [100]},
            )
            assert r_exp.status_code == 200, r_exp.text
            assert [c["step"] for c in r_exp.json()["run"]["checkpoints"]] == [100, 300, 400]

            # 4b: user-edited base_model and base_model_arch are preserved on Sync,
            # and refilled only when cleared to None.
            aitk_dir = _build_aitk_run_dir(tmp_path / "f4_aitk", dataset_folder=tmp_path / "none")
            r_a = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs",
                json={"trainer": "aitoolkit", "source_dir": str(aitk_dir)},
            )
            assert r_a.status_code == 201
            aid = r_a.json()["id"]
            await env.client.patch(
                f"{API}/training-runs/{aid}",
                json={"base_model": "my-custom-base", "base_model_arch": "custom-arch"},
            )
            r_as = await env.client.post(f"{API}/training-runs/{aid}/sync", json={})
            assert r_as.json()["run"]["base_model"] == "my-custom-base"
            assert r_as.json()["run"]["base_model_arch"] == "custom-arch"

            await env.client.patch(
                f"{API}/training-runs/{aid}",
                json={"base_model": None, "base_model_arch": None},
            )
            r_refill = await env.client.post(f"{API}/training-runs/{aid}/sync", json={})
            assert r_refill.json()["run"]["base_model"] == "circlestone-labs/Anima-Base-v1.0-Diffusers"
            assert r_refill.json()["run"]["base_model_arch"] == "anima"

    run(scenario())


def test_import_skips_stale_and_snapshot_conflicting_sidecar_exports(tmp_path):
    """Finding 8 (Decision D): stale sidecars and sidecars belonging to another snapshot
    are not auto-linked and emit warnings."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds_id = (await env.create_dataset("f8_ds"))["id"]
            async with env.Session() as db:
                ver_a = DatasetVersion(dataset_id=ds_id, name="snap-A")
                ver_b = DatasetVersion(dataset_id=ds_id, name="snap-B")
                db.add_all([ver_a, ver_b])
                await db.flush()
                exp_a = DatasetExport(
                    dataset_id=ds_id,
                    output_dir=str(tmp_path / "exp_a"),
                    export_kind="plain",
                    image_ids=["img-1"],
                    image_count=1,
                    version_id=ver_a.id,
                    version_dirty=True,
                )
                db.add(exp_a)
                await db.commit()
                ver_b_id, exp_a_id = ver_b.id, exp_a.id

            # Case 1: stale sidecar -> preview warns, import skips export_id + warns.
            stale_exp_dir = tmp_path / "exp_stale"
            stale_exp_dir.mkdir()
            (stale_exp_dir / ".crucible-export.json").write_text(
                json.dumps({"schema_version": 1, "export_id": exp_a_id, "dataset_id": ds_id, "stale": True}),
                encoding="utf-8",
            )
            run_stale = _build_aitk_run_dir(tmp_path / "run_stale", dataset_folder=stale_exp_dir)
            r_prev = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs/preview",
                json={"trainer": "aitoolkit", "source_dir": str(run_stale)},
            )
            assert r_prev.status_code == 200
            assert r_prev.json()["sidecar_link"]["stale"] is True
            assert any("stale" in w.lower() for w in r_prev.json()["warnings"])

            r_imp_stale = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs",
                json={"trainer": "aitoolkit", "source_dir": str(run_stale)},
            )
            assert r_imp_stale.status_code == 201, r_imp_stale.text
            assert r_imp_stale.json()["export_id"] is None
            assert any("stale" in w.lower() for w in r_imp_stale.json()["warnings"])

            # Case 2: fresh sidecar for snap-A, user explicitly chose snap-B -> skip linking exp_a.
            fresh_exp_dir = tmp_path / "exp_fresh"
            fresh_exp_dir.mkdir()
            (fresh_exp_dir / ".crucible-export.json").write_text(
                json.dumps({"schema_version": 1, "export_id": exp_a_id, "dataset_id": ds_id}),
                encoding="utf-8",
            )
            run_conflict = _build_aitk_run_dir(tmp_path / "run_conflict", dataset_folder=fresh_exp_dir)
            r_imp_b = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs",
                json={"trainer": "aitoolkit", "source_dir": str(run_conflict), "version_id": ver_b_id},
            )
            assert r_imp_b.status_code == 201, r_imp_b.text
            body_b = r_imp_b.json()
            assert body_b["version_id"] == ver_b_id
            assert body_b["export_id"] is None
            assert body_b["version_dirty"] is None
            assert any("different snapshot" in w.lower() for w in body_b["warnings"])

    run(scenario())


def test_import_error_handling_locked_source_yaml_date_and_notes_only(tmp_path, monkeypatch):
    """Findings 10, 11, 12 + Decision E: YAML date 201, locked source 400 with zero orphan dir,
    and notes-only creation without source_dir."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("f10_ds")
            ds_id = ds["id"]
            ds_folder = Path(ds["folder_path"])

            # Finding 10: YAML date imports 201 and lists cleanly.
            d_date = tmp_path / "d_date"
            _write_image(d_date / "a_step100.png")
            cfg = tmp_path / "date.yaml"
            cfg.write_text("created: 2026-12-01\nsteps: 100\n", encoding="utf-8")
            r_date = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs",
                json={"trainer": "generic", "source_dir": str(d_date), "config_path": str(cfg)},
            )
            assert r_date.status_code == 201, r_date.text
            assert r_date.json()["parsed_hyperparams_json"]["created"] == "2026-12-01"

            # Finding 11: PermissionError copying source sample -> 400 + zero orphan folder.
            d_lock = tmp_path / "d_lock"
            _write_image(d_lock / "a_step100.png")
            _write_image(d_lock / "b_step200.png")
            runs_root = ds_folder / ".training_runs"
            before_dirs = set(runs_root.iterdir()) if runs_root.is_dir() else set()
            real_copyfile = training_storage.shutil.copyfile

            def _locked(src, dst, **kwargs):
                if "b_step200" in str(src):
                    raise PermissionError(13, "locked", str(src))
                return real_copyfile(src, dst, **kwargs)

            monkeypatch.setattr(training_storage.shutil, "copyfile", _locked)
            r_lock = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs",
                json={"trainer": "generic", "source_dir": str(d_lock)},
            )
            monkeypatch.setattr(training_storage.shutil, "copyfile", real_copyfile)
            assert r_lock.status_code == 400, r_lock.text
            after_dirs = set(runs_root.iterdir()) if runs_root.is_dir() else set()
            assert after_dirs == before_dirs

            # Decision E: notes-only run without source_dir succeeds 201; Sync returns 400;
            # non-notes-only without source_dir returns 400.
            r_notes = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs",
                json={
                    "status": "notes_only",
                    "name": "External cloud run v1",
                    "base_model": "org/cloud-base",
                    "notes": "Trained on cloud GPU, overfit after step 1200",
                    "manual_hyperparams": {"lr": 1e-4, "hf_token": "secret"},
                },
            )
            assert r_notes.status_code == 201, r_notes.text
            nbody = r_notes.json()
            assert nbody["status"] == "notes_only"
            assert nbody["source_dir"] is None
            assert nbody["last_synced_at"] is None
            assert nbody["base_model"] == "org/cloud-base"
            assert nbody["parsed_hyperparams_json"] == {"lr": 1e-4}

            r_sync_notes = await env.client.post(f"{API}/training-runs/{nbody['id']}/sync", json={})
            assert r_sync_notes.status_code == 400

            r_bad_no_dir = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs",
                json={"status": "completed", "name": "Missing folder"},
            )
            assert r_bad_no_dir.status_code == 400

            r_notes_no_name = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs",
                json={"status": "notes_only", "name": "   "},
            )
            assert r_notes_no_name.status_code == 400

            # PATCH base_model strips local host paths too.
            r_patch_bm = await env.client.patch(
                f"{API}/training-runs/{nbody['id']}",
                json={"base_model": r"C:\Users\Alice\models\patched_base.safetensors"},
            )
            assert r_patch_bm.status_code == 200
            assert r_patch_bm.json()["base_model"] == "patched_base.safetensors"

    run(scenario())


def test_sync_concurrency_generic_delete_missing_copy_and_nonblocking_io(tmp_path, monkeypatch):
    """Findings 13, 15, 16, 17: concurrent Syncs serialize without UNIQUE 500, deleting a
    generic sample preserves siblings cleanly, missing stored copy is restored, and slow
    copies do not block the event loop."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("f13_ds")
            ds_id = ds["id"]
            ds_folder = Path(ds["folder_path"])

            # Finding 15: delete `a` from `a, b, c` -> Sync produces zero duplicates.
            g_del = tmp_path / "g_del"
            for ch in ("a", "b", "c"):
                _write_image(g_del / f"{ch}_step100.png")
            r_g = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs",
                json={"trainer": "generic", "source_dir": str(g_del)},
            )
            assert r_g.status_code == 201
            gid = r_g.json()["id"]
            (g_del / "a_step100.png").unlink()
            r_gs = await env.client.post(f"{API}/training-runs/{gid}/sync", json={})
            assert r_gs.status_code == 200
            names = [s["source_filename"] for s in r_gs.json()["run"]["checkpoints"][0]["samples"]]
            assert names == ["a_step100.png", "b_step100.png", "c_step100.png"]
            assert r_gs.json()["diff"]["samples_updated"] == 0

            # Finding 16: delete stored sample copy under `.training_runs` -> Sync restores it.
            s_b = r_gs.json()["run"]["checkpoints"][0]["samples"][1]
            stored_b = ds_folder / s_b["rel_path"]
            stored_b.unlink()
            r_restore = await env.client.post(f"{API}/training-runs/{gid}/sync", json={})
            assert r_restore.status_code == 200
            assert r_restore.json()["diff"]["samples_updated"] == 1
            r_serve = await env.client.get(f"{API}/training-runs/samples/{s_b['id']}/file")
            assert r_serve.status_code == 200

            # Finding 13: two overlapping Syncs on the same run both return 200 cleanly.
            g_conc = tmp_path / "g_conc"
            for i in range(1, 12):
                _write_image(g_conc / f"s_step{i:04d}.png")
            r_c = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs",
                json={"trainer": "generic", "source_dir": str(g_conc), "selected_steps": [1]},
            )
            assert r_c.status_code == 201
            cid = r_c.json()["id"]
            all_steps = list(range(1, 12))
            res1, res2 = await asyncio.gather(
                env.client.post(f"{API}/training-runs/{cid}/sync", json={"selected_steps": all_steps}),
                env.client.post(f"{API}/training-runs/{cid}/sync", json={"selected_steps": all_steps}),
            )
            assert res1.status_code == 200, res1.text
            assert res2.status_code == 200, res2.text
            assert res1.json()["diff"]["samples_added"] + res2.json()["diff"]["samples_added"] == 10

            # Finding 17: slow copy runs off the event loop so tick coroutine keeps running.
            g_slow = tmp_path / "g_slow"
            for i in range(1, 8):
                _write_image(g_slow / f"p_step{i:04d}.png")
            r_s = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs",
                json={"trainer": "generic", "source_dir": str(g_slow), "selected_steps": [1]},
            )
            sid = r_s.json()["id"]
            real_copyfile = training_storage.shutil.copyfile

            def _slow_copy(src, dst, **kwargs):
                time.sleep(0.025)
                return real_copyfile(src, dst, **kwargs)

            monkeypatch.setattr(training_storage.shutil, "copyfile", _slow_copy)
            ticks = 0
            stop = False

            async def _ticker():
                nonlocal ticks
                while not stop:
                    await asyncio.sleep(0.005)
                    ticks += 1

            ticker_task = asyncio.create_task(_ticker())
            try:
                r_slow = await env.client.post(
                    f"{API}/training-runs/{sid}/sync",
                    json={"selected_steps": list(range(1, 8))},
                )
                assert r_slow.status_code == 200
            finally:
                stop = True
                await ticker_task
                monkeypatch.setattr(training_storage.shutil, "copyfile", real_copyfile)
            assert ticks >= 5

    run(scenario())


def test_review_findings_unchecked_counts_explicit_links_excluded_steps_and_dirty_reset(tmp_path):
    """Phase 5c review Findings 1, 2, 3, 4, 7:
    - #1: `unchecked_sample_count` tracks `nn_cosine IS NULL` across checks, empty corpus, and Sync.
    - #2: `excluded_steps` only excludes steps explicitly unticked, never new steps written during import.
    - #3: explicit `export_id: null`/`version_id: null` skips sidecar auto-link; mismatched explicit
          export+version emits a warning and clears `version_dirty`.
    - #4: loss-only growth sets `diff.loss_updated = True` and missing loss/config emits warnings.
    - #7: PATCHing `version_id`/`export_id` resets or recomputes `version_dirty`.
    """
    async def scenario():
        async with api_env(tmp_path) as env:
            ds_id = (await env.create_dataset("rev5c_ds"))["id"]
            async with env.Session() as db:
                v1 = DatasetVersion(dataset_id=ds_id, name="snap-v1")
                v2 = DatasetVersion(dataset_id=ds_id, name="snap-v2")
                db.add_all([v1, v2])
                await db.flush()
                exp1 = DatasetExport(
                    dataset_id=ds_id,
                    version_id=v1.id,
                    version_dirty=True,
                    export_kind="plain",
                    output_dir=str(tmp_path / "exp1"),
                    image_count=3,
                    image_ids=[],
                )
                exp2 = DatasetExport(
                    dataset_id=ds_id,
                    version_id=v2.id,
                    version_dirty=False,
                    export_kind="plain",
                    output_dir=str(tmp_path / "exp2"),
                    image_count=3,
                    image_ids=[],
                )
                db.add_all([exp1, exp2])
                await db.commit()
                v1_id, v2_id, exp1_id, exp2_id = v1.id, v2.id, exp1.id, exp2.id

            exp1_dir = tmp_path / "exp1"
            exp1_dir.mkdir()
            (exp1_dir / ".crucible-export.json").write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "export_id": exp1_id,
                        "dataset_id": ds_id,
                        "version_id": v1_id,
                        "version_dirty": True,
                        "export_kind": "plain",
                        "image_count": 3,
                    }
                ),
                encoding="utf-8",
            )
            aitk_dir = _build_aitk_run_dir(tmp_path / "aitk_rev", dataset_folder=exp1_dir)

            # Finding 3a: explicit null/null suppresses sidecar auto-link.
            r_none = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs",
                json={
                    "trainer": "aitoolkit",
                    "source_dir": str(aitk_dir),
                    "name": "explicit-none",
                    "export_id": None,
                    "version_id": None,
                },
            )
            assert r_none.status_code == 201, r_none.text
            d_none = r_none.json()
            assert d_none["export_id"] is None
            assert d_none["version_id"] is None
            assert d_none["version_dirty"] is None
            assert d_none["warnings"] == []

            # Finding 3b: omitted export_id/version_id still auto-links from sidecar.
            r_auto = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs",
                json={"trainer": "aitoolkit", "source_dir": str(aitk_dir), "name": "auto-link"},
            )
            assert r_auto.status_code == 201, r_auto.text
            d_auto = r_auto.json()
            assert d_auto["export_id"] == exp1_id
            assert d_auto["version_id"] == v1_id
            assert d_auto["version_dirty"] is True

            # Finding 3c: explicit mismatched export + snapshot warns and clears version_dirty.
            r_mis = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs",
                json={
                    "trainer": "aitoolkit",
                    "source_dir": str(aitk_dir),
                    "name": "mismatched",
                    "export_id": exp1_id,
                    "version_id": v2_id,
                },
            )
            assert r_mis.status_code == 201, r_mis.text
            d_mis = r_mis.json()
            assert d_mis["export_id"] == exp1_id
            assert d_mis["version_id"] == v2_id
            assert d_mis["version_dirty"] is None
            assert any("different snapshot" in w.lower() for w in d_mis["warnings"])

            # Finding 7: PATCHing snapshot/export links resets or recomputes version_dirty.
            r_relink_v2 = await env.client.patch(
                f"{API}/training-runs/{d_auto['id']}",
                json={"export_id": None, "version_id": v2_id},
            )
            assert r_relink_v2.status_code == 200
            assert r_relink_v2.json()["version_id"] == v2_id
            assert r_relink_v2.json()["version_dirty"] is None

            r_relink_exp2 = await env.client.patch(
                f"{API}/training-runs/{d_auto['id']}",
                json={"export_id": exp2_id, "version_id": v2_id},
            )
            assert r_relink_exp2.status_code == 200
            assert r_relink_exp2.json()["version_dirty"] is False

            r_unlink_all = await env.client.patch(
                f"{API}/training-runs/{d_auto['id']}",
                json={"export_id": None, "version_id": None},
            )
            assert r_unlink_all.status_code == 200
            assert r_unlink_all.json()["version_dirty"] is None

            # Finding 2: partial import with explicit excluded_steps never hides a new step
            # that landed on disk between preview and import.
            g_dir = tmp_path / "gen_race"
            _write_image(g_dir / "s_step500.png")
            _write_image(g_dir / "s_step1000.png")
            # Step 1500 arrives on disk after user previewed [500, 1000] and unticked 500.
            _write_image(g_dir / "s_step1500.png")
            csv_path = tmp_path / "race_loss.csv"
            csv_path.write_text("step,loss,lr\n500,0.40,1e-4\n1000,0.32,1e-4\n", encoding="utf-8")

            r_part = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs",
                json={
                    "trainer": "generic",
                    "source_dir": str(g_dir),
                    "name": "race-run",
                    "step_regex": r"step(\d+)",
                    "selected_steps": [1000],
                    "excluded_steps": [500],
                    "loss_csv_path": str(csv_path),
                },
            )
            assert r_part.status_code == 201, r_part.text
            part_id = r_part.json()["id"]
            assert [c["step"] for c in r_part.json()["checkpoints"]] == [1000]
            assert r_part.json()["unchecked_sample_count"] == 1

            # Sync pulls in 1500 while keeping unticked 500 excluded.
            r_sync1 = await env.client.post(f"{API}/training-runs/{part_id}/sync", json={})
            assert r_sync1.status_code == 200, r_sync1.text
            assert [c["step"] for c in r_sync1.json()["run"]["checkpoints"]] == [1000, 1500]
            assert r_sync1.json()["diff"]["checkpoints_added"] == 1
            assert r_sync1.json()["diff"]["loss_updated"] is False

            # Finding 4: loss-only growth sets diff.loss_updated = True.
            csv_path.write_text(
                "step,loss,lr\n500,0.40,1e-4\n1000,0.32,1e-4\n1500,0.25,1e-4\n",
                encoding="utf-8",
            )
            r_sync_loss = await env.client.post(f"{API}/training-runs/{part_id}/sync", json={})
            assert r_sync_loss.status_code == 200, r_sync_loss.text
            assert r_sync_loss.json()["diff"]["checkpoints_added"] == 0
            assert r_sync_loss.json()["diff"]["samples_added"] == 0
            assert r_sync_loss.json()["diff"]["loss_updated"] is True
            assert r_sync_loss.json()["diff"]["loss_steps_total"] == 3

            # Finding 1: mark all samples checked, verify unchecked_sample_count == 0,
            # then replace one sample on disk and Sync -> unchecked_sample_count == 1.
            async with env.Session() as db:
                samples = list(
                    (await db.execute(select(TrainingSample).where(TrainingSample.run_id == part_id))).scalars()
                )
                for s in samples:
                    s.nn_image_id = "img-1"
                    s.nn_cosine = 0.97 if s.step == 1000 else 0.72
                    s.nn_flagged = s.step == 1000
                run_row = await db.get(TrainingRun, part_id)
                assert run_row is not None
                run_row.memorization_checked_at = utcnow()
                run_row.memorization_corpus_source = "live"
                run_row.memorization_corpus_count = 5
                run_row.memorization_corpus_embedded = 5
                run_row.memorization_threshold = 0.92
                run_row.memorization_flagged_count = 1
                await db.commit()

            r_list_checked = await env.client.get(f"{API}/datasets/{ds_id}/training-runs")
            assert r_list_checked.status_code == 200
            checked_summary = next(r for r in r_list_checked.json() if r["id"] == part_id)
            assert checked_summary["unchecked_sample_count"] == 0
            assert checked_summary["memorization_flagged_count"] == 1

            # Overwrite step 1000 sample with new mtime so Sync clears its score.
            time.sleep(0.05)
            _write_image(g_dir / "s_step1000.png", color=(25, 210, 90))
            r_sync_rep = await env.client.post(f"{API}/training-runs/{part_id}/sync", json={})
            assert r_sync_rep.status_code == 200, r_sync_rep.text
            assert r_sync_rep.json()["diff"]["samples_updated"] == 1
            assert r_sync_rep.json()["run"]["memorization_flagged_count"] == 0
            assert r_sync_rep.json()["run"]["unchecked_sample_count"] == 1

            r_list_after = await env.client.get(f"{API}/datasets/{ds_id}/training-runs")
            after_summary = next(r for r in r_list_after.json() if r["id"] == part_id)
            assert after_summary["unchecked_sample_count"] == 1

    run(scenario())


def test_sync_wal_concurrent_write_succeeds_during_slow_copy(tmp_path, monkeypatch):
    """Finding 3: Sync must not hold SQLite's write lock while copying sample files."""
    async def scenario():
        datasets_dir = tmp_path / "datasets"
        ds_sync_dir = datasets_dir / "wal_sync_ds"
        ds_other_dir = datasets_dir / "wal_other_ds"
        ds_sync_dir.mkdir(parents=True)
        ds_other_dir.mkdir(parents=True)
        monkeypatch.setattr(settings, "datasets_dir", datasets_dir)

        db_path = init_fast_sqlite_db(tmp_path / "wal_sync.db")
        engine = create_async_engine(
            f"sqlite+aiosqlite:///{db_path}",
            connect_args={"check_same_thread": False},
        )
        enforce_foreign_keys(engine)
        Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

        try:
            async with engine.begin() as conn:
                await conn.execute(text("PRAGMA journal_mode=WAL"))

            async with Session() as db:
                ds_sync = Dataset(name="wal_sync_ds", folder_path=str(ds_sync_dir))
                ds_other = Dataset(name="wal_other_ds", folder_path=str(ds_other_dir))
                db.add_all([ds_sync, ds_other])
                await db.commit()
                ds_sync_id, ds_other_id = ds_sync.id, ds_other.id

            aitk_dir = _build_aitk_run_dir(tmp_path / "wal_aitk", dataset_folder=tmp_path / "none")
            async with Session() as db:
                imp = await import_run(db, ds_sync_id, trainer="aitoolkit", source_dir=aitk_dir)
                run_id = imp["id"]

            # Add a new sample so Sync performs a copy in Phase 1.
            _write_image(aitk_dir / "samples" / "1700000500__000000400_0.jpg", color=(90, 180, 30))

            entered_copy = threading.Event()
            release_copy = threading.Event()
            real_copyfile = training_storage.shutil.copyfile

            def _gated_copy(src, dst, **kwargs):
                entered_copy.set()
                release_copy.wait(timeout=5.0)
                return real_copyfile(src, dst, **kwargs)

            async def _do_sync():
                async with Session() as sync_db:
                    return await sync_run(sync_db, run_id)

            monkeypatch.setattr(training_storage.shutil, "copyfile", _gated_copy)
            sync_task = asyncio.create_task(_do_sync())
            try:
                for _ in range(200):
                    if entered_copy.is_set():
                        break
                    await asyncio.sleep(0.01)
                assert entered_copy.is_set(), "Sync never entered copyfile"

                # A concurrent DB write on another dataset with a tiny busy_timeout must succeed.
                async with Session() as writer_db:
                    await writer_db.execute(text("PRAGMA busy_timeout=100"))
                    await writer_db.execute(
                        text("UPDATE datasets SET goal = :g WHERE id = :id"),
                        {"g": "written during sync", "id": ds_other_id},
                    )
                    await writer_db.commit()
            finally:
                release_copy.set()
                _, diff = await sync_task
                monkeypatch.setattr(training_storage.shutil, "copyfile", real_copyfile)

            assert diff.samples_added == 1
        finally:
            await engine.dispose()

    run(scenario())


def test_preview_and_sync_path_checks_do_not_block_event_loop(tmp_path, monkeypatch):
    """Finding 13: source_dir.is_dir() checks run in executor so the event loop stays responsive."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds_id = (await env.create_dataset("f13_probe_ds"))["id"]
            gen_dir = tmp_path / "f13_slow_probe"
            _write_image(gen_dir / "a_step100.png")

            r_imp = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs",
                json={"trainer": "generic", "source_dir": str(gen_dir)},
            )
            assert r_imp.status_code == 201
            run_id = r_imp.json()["id"]

            real_is_dir = Path.is_dir
            target_str = str(gen_dir)

            def _slow_is_dir(self: Path) -> bool:
                if str(self) == target_str:
                    time.sleep(0.06)
                return real_is_dir(self)

            monkeypatch.setattr(Path, "is_dir", _slow_is_dir)

            for call in (
                lambda: env.client.post(
                    f"{API}/datasets/{ds_id}/training-runs/preview",
                    json={"trainer": "generic", "source_dir": target_str},
                ),
                lambda: env.client.post(f"{API}/training-runs/{run_id}/sync", json={}),
            ):
                ticks = 0
                stop = False

                async def _ticker():
                    nonlocal ticks
                    while not stop:
                        await asyncio.sleep(0.005)
                        ticks += 1

                t = asyncio.create_task(_ticker())
                try:
                    resp = await call()
                    assert resp.status_code == 200, resp.text
                finally:
                    stop = True
                    await t
                assert ticks >= 3

    run(scenario())


def test_generic_sync_nested_subfolders_and_legacy_basename_upgrade(tmp_path):
    """Finding 23: Generic Sync matches relative POSIX paths so removing one subfolder never
    overwrites siblings, and legacy basename-only rows upgrade in place preserving CLIP."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds_id = (await env.create_dataset("f23_ds"))["id"]
            gen_dir = tmp_path / "f23_nested"
            p1 = _write_image(gen_dir / "p1" / "step_100.png", color=(220, 20, 20))
            time.sleep(0.02)
            p2 = _write_image(gen_dir / "p2" / "step_100.png", color=(20, 20, 220))
            time.sleep(0.02)
            _write_image(gen_dir / "p3" / "step_100.png", color=(20, 220, 20))

            r_imp = await env.client.post(
                f"{API}/datasets/{ds_id}/training-runs",
                json={"trainer": "generic", "source_dir": str(gen_dir)},
            )
            assert r_imp.status_code == 201, r_imp.text
            run_id = r_imp.json()["id"]
            orig_samples = r_imp.json()["checkpoints"][0]["samples"]
            assert [s["source_filename"] for s in orig_samples] == [
                "p1/step_100.png",
                "p2/step_100.png",
                "p3/step_100.png",
            ]
            orig_bytes = [
                (await env.client.get(f"{API}/training-runs/samples/{s['id']}/file")).content
                for s in orig_samples
            ]

            # Remove p1/ and Sync -> red, blue, green bytes must all remain intact!
            p1.unlink()
            (gen_dir / "p1").rmdir()
            r_sync1 = await env.client.post(f"{API}/training-runs/{run_id}/sync", json={})
            assert r_sync1.status_code == 200, r_sync1.text
            assert r_sync1.json()["diff"]["samples_updated"] == 0
            after_bytes = [
                (await env.client.get(f"{API}/training-runs/samples/{s['id']}/file")).content
                for s in orig_samples
            ]
            assert after_bytes == orig_bytes

            # Legacy basename-only upgrade: simulate pre-fix DB rows with basename source_filename
            # and cached CLIP embeddings, then Sync -> upgraded in place without re-copy or CLIP wipe.
            emb_p2 = b"\x05" * 1536
            emb_p3 = b"\x06" * 1536
            s_p2_id, s_p3_id = orig_samples[1]["id"], orig_samples[2]["id"]
            async with env.Session() as db:
                row_p2 = await db.get(TrainingSample, s_p2_id)
                row_p3 = await db.get(TrainingSample, s_p3_id)
                assert row_p2 is not None and row_p3 is not None
                row_p2.source_filename = "step_100.png"
                row_p2.clip_embedding = emb_p2
                row_p2.nn_cosine = 0.88
                row_p3.source_filename = "step_100.png"
                row_p3.clip_embedding = emb_p3
                row_p3.nn_cosine = 0.91
                await db.commit()
            assert p2.is_file()

            r_upgrade = await env.client.post(f"{API}/training-runs/{run_id}/sync", json={})
            assert r_upgrade.status_code == 200, r_upgrade.text
            assert r_upgrade.json()["diff"]["samples_updated"] == 0
            assert r_upgrade.json()["diff"]["samples_added"] == 0
            async with env.Session() as db:
                db_p2 = (
                    await db.execute(
                        select(TrainingSample)
                        .where(TrainingSample.id == s_p2_id)
                        .options(undefer(TrainingSample.clip_embedding))
                    )
                ).scalar_one()
                db_p3 = (
                    await db.execute(
                        select(TrainingSample)
                        .where(TrainingSample.id == s_p3_id)
                        .options(undefer(TrainingSample.clip_embedding))
                    )
                ).scalar_one()
                assert db_p2.source_filename == "p2/step_100.png"
                assert db_p2.clip_embedding == emb_p2
                assert db_p2.nn_cosine == pytest.approx(0.88)
                assert db_p3.source_filename == "p3/step_100.png"
                assert db_p3.clip_embedding == emb_p3
                assert db_p3.nn_cosine == pytest.approx(0.91)

    run(scenario())
