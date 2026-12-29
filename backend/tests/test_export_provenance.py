"""Durable export provenance (`dataset_exports` + `.crucible-export.json`, M13 Phase 3b).

Pins:
- All three export formats (`plain`, `kohya`, `aitoolkit`) persist a `DatasetExport`
  row with ordered `image_ids`, `config_json` (no host paths), and write a lock-resilient
  `.crucible-export.json` sidecar containing IDs + counts + `version_dirty` only (zero
  host paths): inside the concept folder for `kohya`/`aitoolkit`, at root for `plain`.
- Shared-root exports into sibling concept folders preserve distinct sidecars and DB rows.
- Active-branch snapshot head (`version_id`, PM-002), `version_dirty` drift detection
  (clean whole/filtered export, add, caption edit, in-place pixel edit, delete), stale
  decorative `head_version_id` handling (PM-016), `ON DELETE SET NULL` on snapshot/set/job
  delete, and `ON DELETE CASCADE` on dataset delete.
- Zero-image and pre-write failures leave an existing sidecar untouched; cancelled/failed
  re-exports after writing files (`exported > 0`) mark the existing sidecar `stale: true`
  with `stale_at` while preserving `export_id`, cleared on the next clean export.
- Windows open-file locks on `captions.jsonl` / `.crucible-export.json` and cross-platform
  fallback paths in `_write_file_resilient` / `_write_atomic`.
- Post-finalization provenance failures (sidecar write error, dataset deleted mid-export)
  roll back the DB row and still complete the export with `provenance_warning` (PM-013).
- `_run_export_loop` does not return the dead `jsonl_entries` key.
- Migration `c8e4f1a2b9d3` upgrade/downgrade round-trip (CI-safe + Alembic CLI).
"""
from datetime import datetime
import errno
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import types
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from sqlalchemy import delete, select

from backend.models import (
    BackgroundJob,
    ChatImageSet,
    ChatImageSetMember,
    Dataset,
    DatasetBranch,
    DatasetExport,
    DatasetVersion,
    Detection,
    Image,
    ImageLabel,
    Label,
    VersionImageState,
)
from backend.services import export_service
from backend.services.export_service import EXPORT_SIDECAR_FILENAME, EXPORT_SIDECAR_SCHEMA_VERSION
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image, wait_for_job
from backend.utils import FileInUseError, record_in_place

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows file locking")


def test_all_three_export_kinds_persist_row_and_host_path_free_sidecar(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("my-secret-dataset-name")
            img_a = await upload_image(env, ds["id"], "a.png", png_bytes((10, 20, 30)))
            img_b = await upload_image(env, ds["id"], "b.png", png_bytes((40, 50, 60)))
            for img in (img_a, img_b):
                await env.client.put(f"{API}/captions/image/{img['id']}", json={"caption_text": "cap"})

            cases = [
                ("plain", {"dataset_id": ds["id"]}, tmp_path / "exp_plain", tmp_path / "exp_plain", {}),
                (
                    "kohya",
                    {"dataset_id": ds["id"], "n_repeats": 5, "concept_token": "hero"},
                    tmp_path / "exp_kohya",
                    tmp_path / "exp_kohya" / "5_hero",
                    {"n_repeats": 5, "concept_token": "hero"},
                ),
                (
                    "aitoolkit",
                    {"dataset_id": ds["id"], "concept_name": "style_v1"},
                    tmp_path / "exp_ait",
                    tmp_path / "exp_ait" / "style_v1",
                    {"concept_name": "style_v1"},
                ),
            ]
            for kind, extra_body, out_dir, expected_sidecar_dir, expected_cfg in cases:
                body = {**extra_body, "output_dir": str(out_dir)}
                r = await env.client.post(f"{API}/export/{kind}", json=body)
                assert r.status_code == 200, r.text
                job = await wait_for_job(env, r.json()["job_id"])
                assert job["status"] == "completed", job
                export_id = job["result_data"].get("export_id")
                assert export_id, job["result_data"]

                async with env.Session() as db:
                    row = await db.get(DatasetExport, export_id)
                    assert row is not None
                    assert row.dataset_id == ds["id"]
                    assert row.version_id is None
                    assert row.version_dirty is None
                    assert row.image_set_id is None
                    assert row.image_set_part is None
                    assert row.job_id == job["id"]
                    assert row.export_kind == kind
                    assert row.output_dir == str(expected_sidecar_dir)
                    assert row.image_count == 2
                    assert row.image_ids == [img_a["id"], img_b["id"]]
                    for k, v in expected_cfg.items():
                        assert row.config_json[k] == v
                    assert "output_dir" not in row.config_json

                sidecar_path = expected_sidecar_dir / EXPORT_SIDECAR_FILENAME
                assert sidecar_path.exists()
                if expected_sidecar_dir != out_dir:
                    assert not (out_dir / EXPORT_SIDECAR_FILENAME).exists()
                raw = sidecar_path.read_text(encoding="utf-8")
                # Zero host paths and zero dataset names in the sidecar.
                assert str(tmp_path) not in raw
                assert str(out_dir) not in raw
                assert "my-secret-dataset-name" not in raw
                doc = json.loads(raw)
                assert doc["schema_version"] == EXPORT_SIDECAR_SCHEMA_VERSION
                assert doc["export_id"] == export_id
                assert doc["dataset_id"] == ds["id"]
                assert doc["version_id"] is None
                assert doc["version_dirty"] is None
                assert doc["image_set_id"] is None
                assert doc["image_set_part"] is None
                assert doc["export_kind"] == kind
                assert doc["image_count"] == 2
                assert doc["captions_only"] is False
                assert doc["export_masks"] is False
                assert doc["created_at"].endswith("+00:00")
                datetime.fromisoformat(doc["created_at"])

    run(scenario())


def test_active_branch_version_link_stale_head_guard_and_set_null(tmp_path):
    """Captures active branch head (PM-002), tolerates stale decorative head (PM-016),
    and survives snapshot deletion via ON DELETE SET NULL."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("ver-ds")
            ds_id = ds["id"]
            await upload_image(env, ds_id, "a.png")

            async with env.Session() as db:
                main_b = DatasetBranch(dataset_id=ds_id, name="main")
                exp_b = DatasetBranch(dataset_id=ds_id, name="exp")
                db.add_all([main_b, exp_b])
                await db.flush()

                v_main = DatasetVersion(dataset_id=ds_id, branch_id=main_b.id, name="v1", image_count=1)
                v_exp = DatasetVersion(dataset_id=ds_id, branch_id=exp_b.id, name="v2", image_count=1)
                db.add_all([v_main, v_exp])
                await db.flush()

                main_b.head_version_id = v_main.id
                exp_b.head_version_id = v_exp.id
                ds_row = await db.get(Dataset, ds_id)
                ds_row.current_branch_id = exp_b.id
                await db.commit()
                v_exp_id = v_exp.id
                exp_b_id = exp_b.id

            out1 = tmp_path / "out_exp_branch"
            r = await env.client.post(f"{API}/export/plain", json={
                "dataset_id": ds_id, "output_dir": str(out1),
            })
            assert r.status_code == 200, r.text
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "completed", job
            export_id = job["result_data"]["export_id"]

            doc = json.loads((out1 / EXPORT_SIDECAR_FILENAME).read_text(encoding="utf-8"))
            assert doc["version_id"] == v_exp_id

            # Deleting the snapshot nulls version_id while keeping the export row intact.
            async with env.Session() as db:
                await db.execute(delete(DatasetVersion).where(DatasetVersion.id == v_exp_id))
                await db.commit()

            async with env.Session() as db:
                row = await db.get(DatasetExport, export_id)
                assert row is not None
                assert row.version_id is None

            # Simulate a stale decorative head_version_id on the active branch (PM-016):
            # on a real Alembic DB `dataset_branches.head_version_id` has no DB-level FK,
            # whereas `api_env` uses `create_all`, so write it directly with FKs off.
            con = sqlite3.connect(tmp_path / "test.db")
            try:
                con.execute("PRAGMA foreign_keys = OFF")
                con.execute(
                    "UPDATE dataset_branches SET head_version_id = ? WHERE id = ?",
                    ("00000000-0000-0000-0000-deadbeef0000", exp_b_id),
                )
                con.commit()
            finally:
                con.close()

            out2 = tmp_path / "out_stale_head"
            r2 = await env.client.post(f"{API}/export/plain", json={
                "dataset_id": ds_id, "output_dir": str(out2),
            })
            assert r2.status_code == 200, r2.text
            job2 = await wait_for_job(env, r2.json()["job_id"])
            assert job2["status"] == "completed", job2
            doc2 = json.loads((out2 / EXPORT_SIDECAR_FILENAME).read_text(encoding="utf-8"))
            assert doc2["version_id"] is None

    run(scenario())


def test_image_set_job_pruning_survival_and_dataset_cascade(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("lineage-ds")
            ds_id = ds["id"]
            img_a = await upload_image(env, ds_id, "a.png", png_bytes((1, 2, 3)))
            img_b = await upload_image(env, ds_id, "b.png", png_bytes((4, 5, 6)))

            async with env.Session() as db:
                iset = ChatImageSet(
                    chat_id=None,
                    dataset_id=ds_id,
                    kind="quota_set",
                    recipe={"target": 1},
                    privacy_categories=["numbers"],
                    member_count=2,
                )
                db.add(iset)
                await db.flush()
                db.add_all([
                    ChatImageSetMember(set_id=iset.id, image_id=img_a["id"], group_id=0, part="keep", rank=0),
                    ChatImageSetMember(set_id=iset.id, image_id=img_b["id"], group_id=0, part="runner_up", rank=1),
                ])
                await db.commit()
                set_id = iset.id

            out = tmp_path / "out_set"
            r = await env.client.post(f"{API}/export/plain", json={
                "dataset_id": ds_id,
                "output_dir": str(out),
                "image_set": set_id,
                "image_set_part": "runner_up",
            })
            assert r.status_code == 200, r.text
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "completed", job
            export_id = job["result_data"]["export_id"]

            doc = json.loads((out / EXPORT_SIDECAR_FILENAME).read_text(encoding="utf-8"))
            assert doc["image_set_id"] == set_id
            assert doc["image_set_part"] == "runner_up"
            assert doc["image_count"] == 1

            # Pruning BackgroundJob (30-day sweep) & deleting ChatImageSet both SET NULL,
            # preserving the durable export row and its image_ids.
            async with env.Session() as db:
                await db.execute(delete(BackgroundJob).where(BackgroundJob.id == job["id"]))
                await db.execute(delete(ChatImageSet).where(ChatImageSet.id == set_id))
                await db.commit()

            async with env.Session() as db:
                row = await db.get(DatasetExport, export_id)
                assert row is not None
                assert row.job_id is None
                assert row.image_set_id is None
                assert row.image_ids == [img_b["id"]]

            # Deleting the Dataset cascades and cleans up DatasetExport rows.
            del_r = await env.client.delete(f"{API}/datasets/{ds_id}")
            assert del_r.status_code == 204, del_r.text
            async with env.Session() as db:
                remaining = (await db.execute(
                    select(DatasetExport).where(DatasetExport.id == export_id)
                )).scalar_one_or_none()
                assert remaining is None

    run(scenario())


def test_cancelled_failed_and_zero_image_exports_do_not_clobber_sidecar(tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            from backend.workers.job_queue import job_queue

            ds = await env.create_dataset("guards-ds")
            ds_id = ds["id"]
            for i in range(3):
                await upload_image(env, ds_id, f"{i}.png", png_bytes((i * 30, 10, 20)))

            out = tmp_path / "out_guard"
            out.mkdir()
            sentinel = '{"schema_version": 1, "export_id": "keep-me"}\n'
            sidecar = out / EXPORT_SIDECAR_FILENAME
            sidecar.write_text(sentinel, encoding="utf-8")

            # 1. Zero-image completed export (captioned_only with no captions) -> untouched
            r_zero = await env.client.post(f"{API}/export/plain", json={
                "dataset_id": ds_id, "output_dir": str(out), "captioned_only": True,
            })
            assert r_zero.status_code == 200, r_zero.text
            job_zero = await wait_for_job(env, r_zero.json()["job_id"])
            assert job_zero["status"] == "completed", job_zero
            assert job_zero["result_data"]["exported"] == 0
            assert "export_id" not in job_zero["result_data"]
            assert sidecar.read_text(encoding="utf-8") == sentinel

            # 2. Failure before first image write (exported == 0) -> untouched
            real_write_image = export_service._write_image

            def _fail_on_first(src, dest_img, *a, **kw):
                raise OSError(28, "No space left on device")

            monkeypatch.setattr(export_service, "_write_image", _fail_on_first)
            r_pre_fail = await env.client.post(f"{API}/export/plain", json={
                "dataset_id": ds_id, "output_dir": str(out),
            })
            job_pre_fail = await wait_for_job(env, r_pre_fail.json()["job_id"])
            assert job_pre_fail["status"] == "failed", job_pre_fail
            assert sidecar.read_text(encoding="utf-8") == sentinel

            # 3. Cancelled export mid-loop (exported > 0) -> keeps export_id, marks stale
            calls = []

            def _cancel_after_first(src, dest_img, *a, **kw):
                calls.append(dest_img.name)
                if len(calls) == 1 and job_queue._current_job_id:
                    job_queue.request_cancel(job_queue._current_job_id)
                return real_write_image(src, dest_img, *a, **kw)

            monkeypatch.setattr(export_service, "_write_image", _cancel_after_first)
            r_cancel = await env.client.post(f"{API}/export/plain", json={
                "dataset_id": ds_id, "output_dir": str(out),
            })
            job_cancel = await wait_for_job(env, r_cancel.json()["job_id"])
            assert job_cancel["status"] == "cancelled", job_cancel
            doc_cancel = json.loads(sidecar.read_text(encoding="utf-8"))
            assert doc_cancel["export_id"] == "keep-me"
            assert doc_cancel["stale"] is True
            assert doc_cancel["stale_at"].endswith("+00:00")
            datetime.fromisoformat(doc_cancel["stale_at"])

            # 4. Failed export mid-loop (exported > 0) -> keeps export_id, marks stale
            sidecar.write_text(sentinel, encoding="utf-8")
            calls.clear()

            def _fail_on_second(src, dest_img, *a, **kw):
                calls.append(dest_img.name)
                if len(calls) == 2:
                    raise OSError(28, "No space left on device")
                return real_write_image(src, dest_img, *a, **kw)

            monkeypatch.setattr(export_service, "_write_image", _fail_on_second)
            r_fail = await env.client.post(f"{API}/export/plain", json={
                "dataset_id": ds_id, "output_dir": str(out),
            })
            job_fail = await wait_for_job(env, r_fail.json()["job_id"])
            assert job_fail["status"] == "failed", job_fail
            doc_fail = json.loads(sidecar.read_text(encoding="utf-8"))
            assert doc_fail["export_id"] == "keep-me"
            assert doc_fail["stale"] is True
            assert doc_fail["stale_at"].endswith("+00:00")
            datetime.fromisoformat(doc_fail["stale_at"])

            async with env.Session() as db:
                rows = (await db.execute(select(DatasetExport))).scalars().all()
                assert rows == []

            # 5. Subsequent clean export replaces the stale sidecar with a fresh clean one
            monkeypatch.setattr(export_service, "_write_image", real_write_image)
            r_clean = await env.client.post(f"{API}/export/plain", json={
                "dataset_id": ds_id, "output_dir": str(out),
            })
            job_clean = await wait_for_job(env, r_clean.json()["job_id"])
            assert job_clean["status"] == "completed", job_clean
            doc_clean = json.loads(sidecar.read_text(encoding="utf-8"))
            assert doc_clean["export_id"] == job_clean["result_data"]["export_id"]
            assert "stale" not in doc_clean
            assert "stale_at" not in doc_clean

    run(scenario())


def test_sidecar_write_error_rolls_back_dataset_export_row(tmp_path, monkeypatch):
    """PM-013: failing to write `.crucible-export.json` rolls back the DB insert
    without failing the already-finished export, surfacing `provenance_warning`."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("rb-ds")
            await upload_image(env, ds["id"], "a.png")

            async def _fail_sidecar(path: Path, payload: bytes) -> None:
                raise OSError(28, "Disk full writing sidecar")

            monkeypatch.setattr(export_service, "_write_sidecar_atomic", _fail_sidecar)

            out = tmp_path / "out_rb"
            r = await env.client.post(f"{API}/export/plain", json={
                "dataset_id": ds["id"], "output_dir": str(out),
            })
            assert r.status_code == 200, r.text
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "completed", job
            assert "export_id" not in job["result_data"]
            assert "provenance_warning" in job["result_data"]
            assert "Disk full writing sidecar" in job["result_data"]["provenance_warning"]
            assert (out / "CREDITS.md").exists()
            assert not (out / EXPORT_SIDECAR_FILENAME).exists()

            async with env.Session() as db:
                rows = (await db.execute(select(DatasetExport))).scalars().all()
                assert rows == []

    run(scenario())


def test_captions_jsonl_write_error_skips_provenance_and_preserves_sidecar(tmp_path, monkeypatch):
    """PM-013: failing to write `captions.jsonl` ships partial manifests, never
    commits `DatasetExport`, and marks an existing `.crucible-export.json` stale
    while preserving its `export_id` (because image files were already written)."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("jsonl-fail-ds")
            img = await upload_image(env, ds["id"], "a.png")
            await env.client.put(f"{API}/captions/image/{img['id']}", json={"caption_text": "cap"})

            out = tmp_path / "out_jsonl_fail"
            out.mkdir()
            sentinel = '{"schema_version": 1, "export_id": "prior-good"}\n'
            sidecar = out / EXPORT_SIDECAR_FILENAME
            sidecar.write_text(sentinel, encoding="utf-8")

            real_write_resilient = export_service._write_file_resilient

            async def _fail_jsonl(path: Path, payload: bytes, **kw) -> None:
                if path.name == "captions.jsonl":
                    raise OSError(28, "Disk full writing captions.jsonl")
                await real_write_resilient(path, payload, **kw)

            monkeypatch.setattr(export_service, "_write_file_resilient", _fail_jsonl)

            r = await env.client.post(f"{API}/export/plain", json={
                "dataset_id": ds["id"], "output_dir": str(out),
            })
            assert r.status_code == 200, r.text
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "failed", job
            doc = json.loads(sidecar.read_text(encoding="utf-8"))
            assert doc["export_id"] == "prior-good"
            assert doc["stale"] is True
            assert doc["stale_at"].endswith("+00:00")
            datetime.fromisoformat(doc["stale_at"])
            assert (out / "CREDITS.partial.md").exists()
            assert not (out / "CREDITS.md").exists()

            async with env.Session() as db:
                rows = (await db.execute(select(DatasetExport))).scalars().all()
                assert rows == []

    run(scenario())


def test_sidecar_flags_reexport_overwrite_and_explicit_ids_config(tmp_path):
    """Covers `captions_only`, `export_masks`, zero leakage of concept/provenance/label
    strings, concept-folder sidecar isolation, same-concept overwrite, and
    `explicit_image_ids_count`."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset(
                "secret-ds-title",
                license="CC-BY-4.0",
                attribution="Secret Author Name",
                source_name="Secret Site",
            )
            img_a = await upload_image(env, ds["id"], "a.png", png_bytes((10, 20, 30)))
            img_b = await upload_image(env, ds["id"], "b.png", png_bytes((40, 50, 60)))
            await env.client.put(f"{API}/captions/image/{img_a['id']}", json={"caption_text": "cap a"})
            await env.client.put(f"{API}/captions/image/{img_b['id']}", json={"caption_text": "cap b"})

            out = tmp_path / "out_reexport"
            # First export: kohya with export_masks=True and explicit image_ids
            r1 = await env.client.post(f"{API}/export/kohya", json={
                "dataset_id": ds["id"],
                "output_dir": str(out),
                "concept_token": "secret_concept_tok",
                "export_masks": True,
                "image_ids": [img_b["id"]],
            })
            assert r1.status_code == 200, r1.text
            job1 = await wait_for_job(env, r1.json()["job_id"])
            assert job1["status"] == "completed", job1
            eid1 = job1["result_data"]["export_id"]

            kohya_sidecar = out / "10_secret_concept_tok" / EXPORT_SIDECAR_FILENAME
            assert kohya_sidecar.exists()
            assert not (out / EXPORT_SIDECAR_FILENAME).exists()
            raw1 = kohya_sidecar.read_text(encoding="utf-8")
            for forbidden in ("secret-ds-title", "Secret Author Name", "Secret Site", "secret_concept_tok", str(tmp_path)):
                assert forbidden not in raw1
            doc1 = json.loads(raw1)
            assert doc1["export_id"] == eid1
            assert doc1["export_masks"] is True
            assert doc1["captions_only"] is False
            assert doc1["image_count"] == 1

            async with env.Session() as db:
                row1 = await db.get(DatasetExport, eid1)
                assert row1 is not None
                assert row1.image_ids == [img_b["id"]]
                assert row1.config_json["explicit_image_ids_count"] == 1
                assert "image_ids" not in row1.config_json

            # Second export into same root with AI-Toolkit concept: lands in its own concept folder
            r2 = await env.client.post(f"{API}/export/aitoolkit", json={
                "dataset_id": ds["id"],
                "output_dir": str(out),
                "concept_name": "other_concept",
                "captions_only": True,
                "export_masks": True,  # ignored when captions_only=True
            })
            assert r2.status_code == 200, r2.text
            job2 = await wait_for_job(env, r2.json()["job_id"])
            assert job2["status"] == "completed", job2
            eid2 = job2["result_data"]["export_id"]
            assert eid2 != eid1

            ait_sidecar = out / "other_concept" / EXPORT_SIDECAR_FILENAME
            doc2 = json.loads(ait_sidecar.read_text(encoding="utf-8"))
            assert doc2["export_id"] == eid2
            assert doc2["export_kind"] == "aitoolkit"
            assert doc2["captions_only"] is True
            assert doc2["export_masks"] is False
            assert doc2["image_count"] == 2
            # Sibling Kohya sidecar is untouched
            assert json.loads(kohya_sidecar.read_text(encoding="utf-8"))["export_id"] == eid1

            # Re-export the same Kohya concept: overwrites its own sidecar, leaves AI-Toolkit intact
            r3 = await env.client.post(f"{API}/export/kohya", json={
                "dataset_id": ds["id"],
                "output_dir": str(out),
                "concept_token": "secret_concept_tok",
            })
            assert r3.status_code == 200, r3.text
            job3 = await wait_for_job(env, r3.json()["job_id"])
            assert job3["status"] == "completed", job3
            eid3 = job3["result_data"]["export_id"]
            assert eid3 not in (eid1, eid2)
            assert json.loads(kohya_sidecar.read_text(encoding="utf-8"))["export_id"] == eid3
            assert json.loads(ait_sidecar.read_text(encoding="utf-8"))["export_id"] == eid2

    run(scenario())


def test_shared_root_folder_preserves_per_concept_sidecars(tmp_path):
    """Finding 1: multiple Kohya or AI-Toolkit exports sharing one output root keep
    distinct `.crucible-export.json` sidecars and DB rows."""
    async def scenario():
        async with api_env(tmp_path) as env:
            out = tmp_path / "train"
            kohya_ids = {}
            for n, token in enumerate(("aaa", "bbb")):
                ds = await env.create_dataset(f"k-{token}")
                await upload_image(env, ds["id"], "a.png", png_bytes((n * 50, 2, 3)))
                r = await env.client.post(f"{API}/export/kohya", json={
                    "dataset_id": ds["id"], "output_dir": str(out), "concept_token": token,
                })
                assert r.status_code == 200, r.text
                job = await wait_for_job(env, r.json()["job_id"])
                assert job["status"] == "completed", job
                kohya_ids[token] = (ds["id"], job["result_data"]["export_id"])

            assert json.loads((out / "10_aaa" / EXPORT_SIDECAR_FILENAME).read_text())["export_id"] == kohya_ids["aaa"][1]
            assert json.loads((out / "10_bbb" / EXPORT_SIDECAR_FILENAME).read_text())["export_id"] == kohya_ids["bbb"][1]

            # Re-export 10_aaa -> updates only 10_aaa, leaves 10_bbb untouched
            r_re = await env.client.post(f"{API}/export/kohya", json={
                "dataset_id": kohya_ids["aaa"][0], "output_dir": str(out), "concept_token": "aaa",
            })
            job_re = await wait_for_job(env, r_re.json()["job_id"])
            assert job_re["status"] == "completed", job_re
            new_aaa_id = job_re["result_data"]["export_id"]
            assert new_aaa_id != kohya_ids["aaa"][1]
            assert json.loads((out / "10_aaa" / EXPORT_SIDECAR_FILENAME).read_text())["export_id"] == new_aaa_id
            assert json.loads((out / "10_bbb" / EXPORT_SIDECAR_FILENAME).read_text())["export_id"] == kohya_ids["bbb"][1]

            # Same guarantee for AI-Toolkit concepts sharing one root
            ait_out = tmp_path / "ait_root"
            ait_ids = {}
            for n, cname in enumerate(("style_a", "style_b")):
                ds = await env.create_dataset(f"a-{cname}")
                await upload_image(env, ds["id"], "a.png", png_bytes((n * 40, 20, 30)))
                r = await env.client.post(f"{API}/export/aitoolkit", json={
                    "dataset_id": ds["id"], "output_dir": str(ait_out), "concept_name": cname,
                })
                job = await wait_for_job(env, r.json()["job_id"])
                assert job["status"] == "completed", job
                ait_ids[cname] = job["result_data"]["export_id"]

            assert json.loads((ait_out / "style_a" / EXPORT_SIDECAR_FILENAME).read_text())["export_id"] == ait_ids["style_a"]
            assert json.loads((ait_out / "style_b" / EXPORT_SIDECAR_FILENAME).read_text())["export_id"] == ait_ids["style_b"]

    run(scenario())


def test_version_dirty_tracks_clean_filtered_and_all_mutation_types(tmp_path):
    """Finding 2: `version_dirty` is False when the live dataset matches the head
    snapshot (even for filtered subsets), and True after add, caption edit,
    in-place pixel edit, or delete."""
    async def scenario():
        async with api_env(tmp_path) as env:
            await env.client.patch(f"{API}/settings/thresholds", json={"versioning_mode": "manual"})
            ds = await env.create_dataset("dirty-ds")
            ds_id = ds["id"]
            img_a = await upload_image(env, ds_id, "a.png", png_bytes((1, 2, 3)))
            img_b = await upload_image(env, ds_id, "b.png", png_bytes((40, 50, 60)))

            async def _snapshot(name: str) -> str:
                r = await env.client.post(f"{API}/datasets/{ds_id}/versions", json={"name": name})
                assert r.status_code == 200, r.text
                body = r.json()
                if "job_id" in body:
                    job = await wait_for_job(env, body["job_id"])
                    assert job["status"] == "completed", job
                    return job["result_data"]["version_id"]
                return body["id"]

            async def _export_check(folder: str, **extra) -> tuple[DatasetExport, dict]:
                out = tmp_path / folder
                r = await env.client.post(f"{API}/export/plain", json={
                    "dataset_id": ds_id, "output_dir": str(out), **extra,
                })
                assert r.status_code == 200, r.text
                job = await wait_for_job(env, r.json()["job_id"])
                assert job["status"] == "completed", job
                eid = job["result_data"]["export_id"]
                async with env.Session() as db:
                    row = await db.get(DatasetExport, eid)
                doc = json.loads((out / EXPORT_SIDECAR_FILENAME).read_text(encoding="utf-8"))
                return row, doc

            v1 = await _snapshot("v1")
            # 1. Clean full export -> version_dirty is False
            row, doc = await _export_check("e1_clean")
            assert row.version_id == v1 and row.version_dirty is False
            assert doc["version_id"] == v1 and doc["version_dirty"] is False

            # 2. Clean filtered subset export -> still False (dataset itself matches v1)
            row, doc = await _export_check("e2_subset", image_ids=[img_a["id"]])
            assert row.version_id == v1 and row.version_dirty is False
            assert doc["version_dirty"] is False and doc["image_count"] == 1

            # 3. Upload a new image -> version_dirty is True
            img_c = await upload_image(env, ds_id, "c.png", png_bytes((90, 5, 6)))
            row, doc = await _export_check("e3_added")
            assert row.version_id == v1 and row.version_dirty is True
            assert doc["version_dirty"] is True

            # 4. Fresh snapshot v2, then caption edit -> clean then dirty
            v2 = await _snapshot("v2")
            row, doc = await _export_check("e4_v2_clean")
            assert row.version_id == v2 and row.version_dirty is False

            cap_r = await env.client.put(f"{API}/captions/image/{img_a['id']}", json={"caption_text": "edited caption"})
            assert cap_r.status_code == 200, cap_r.text
            row, doc = await _export_check("e5_caption_edited")
            assert row.version_id == v2 and row.version_dirty is True
            assert doc["version_dirty"] is True

            # 5. Fresh snapshot v3, then in-place pixel edit (rotates pixel_tag & processing_history)
            v3 = await _snapshot("v3")
            async with env.Session() as db:
                img_row = await db.get(Image, img_b["id"])
                record_in_place(img_row, "resize", width=32, height=32)
                await db.commit()
            row, doc = await _export_check("e6_pixel_edited")
            assert row.version_id == v3 and row.version_dirty is True
            assert doc["version_dirty"] is True

            # 6. Fresh snapshot v4, then delete an image -> dirty
            v4 = await _snapshot("v4")
            del_r = await env.client.delete(f"{API}/images/{img_c['id']}")
            assert del_r.status_code == 204, del_r.text
            row, doc = await _export_check("e7_deleted")
            assert row.version_id == v4 and row.version_dirty is True
            assert doc["version_dirty"] is True

            # 7. Fresh snapshot v5, then rename (filename) -> dirty
            v5 = await _snapshot("v5")
            async with env.Session() as db:
                img_row = await db.get(Image, img_a["id"])
                img_row.filename = "a_renamed.png"
                await db.commit()
            row, doc = await _export_check("e8_renamed")
            assert row.version_id == v5 and row.version_dirty is True
            assert doc["version_dirty"] is True

            # 8. Fresh snapshot v6, then subfolder move -> dirty
            v6 = await _snapshot("v6")
            async with env.Session() as db:
                img_row = await db.get(Image, img_a["id"])
                img_row.subfolder = "portraits/outdoor"
                await db.commit()
            row, doc = await _export_check("e9_moved")
            assert row.version_id == v6 and row.version_dirty is True
            assert doc["version_dirty"] is True

            # 9. Legacy NULL pixel_tag snapshot: clean when both NULL, dirty if rotated
            v7 = await _snapshot("v7")
            async with env.Session() as db:
                for row_img in (await db.execute(select(Image).where(Image.dataset_id == ds_id))).scalars():
                    row_img.pixel_tag = None
                for st in (await db.execute(select(VersionImageState).where(VersionImageState.version_id == v7))).scalars():
                    st.pixel_tag = None
                await db.commit()
            row, doc = await _export_check("e10_legacy_null_clean")
            assert row.version_id == v7 and row.version_dirty is False
            assert doc["version_dirty"] is False

            # 10. versioning_mode="auto" (lazy-COW snapshot): clean after snapshot, dirty after edit
            await env.client.patch(f"{API}/settings/thresholds", json={"versioning_mode": "auto"})
            v8 = await _snapshot("v8_auto")
            row, doc = await _export_check("e11_auto_clean")
            assert row.version_id == v8 and row.version_dirty is False
            assert doc["version_dirty"] is False
            cap_auto = await env.client.put(f"{API}/captions/image/{img_a['id']}", json={"caption_text": "auto mutated"})
            assert cap_auto.status_code == 200, cap_auto.text
            row, doc = await _export_check("e12_auto_dirty")
            assert row.version_id == v8 and row.version_dirty is True
            assert doc["version_dirty"] is True

    run(scenario())


@windows_only
def test_reexport_succeeds_while_captions_jsonl_or_sidecar_open_on_windows(tmp_path):
    """Findings 3 & 4a: holding `captions.jsonl` or `.crucible-export.json` open for
    reading on Windows does not fail a re-export and updates file contents."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("win-lock-ds")
            img = await upload_image(env, ds["id"], "a.png", png_bytes((1, 2, 3)))
            await env.client.put(f"{API}/captions/image/{img['id']}", json={"caption_text": "first"})
            out = tmp_path / "locked_out"

            r1 = await env.client.post(f"{API}/export/plain", json={"dataset_id": ds["id"], "output_dir": str(out)})
            job1 = await wait_for_job(env, r1.json()["job_id"])
            assert job1["status"] == "completed", job1
            first_eid = job1["result_data"]["export_id"]

            await env.client.put(f"{API}/captions/image/{img['id']}", json={"caption_text": "second"})
            with (out / "captions.jsonl").open(encoding="utf-8") as fh:
                fh.read(1)
                r2 = await env.client.post(f"{API}/export/plain", json={"dataset_id": ds["id"], "output_dir": str(out)})
                job2 = await wait_for_job(env, r2.json()["job_id"])
            assert job2["status"] == "completed", job2
            assert "second" in (out / "captions.jsonl").read_text(encoding="utf-8")

            with (out / EXPORT_SIDECAR_FILENAME).open(encoding="utf-8") as fh:
                fh.read(1)
                r3 = await env.client.post(f"{API}/export/plain", json={"dataset_id": ds["id"], "output_dir": str(out)})
                job3 = await wait_for_job(env, r3.json()["job_id"])
            assert job3["status"] == "completed", job3
            third_eid = job3["result_data"]["export_id"]
            assert third_eid != first_eid
            assert json.loads((out / EXPORT_SIDECAR_FILENAME).read_text(encoding="utf-8"))["export_id"] == third_eid

    run(scenario())


def test_resilient_write_and_atomic_fallback_cross_platform(tmp_path, monkeypatch):
    """Cross-platform unit coverage for `_write_file_resilient` and `_write_atomic`
    locked-file in-place fallback and error propagation."""
    async def scenario():
        target = tmp_path / "captions.jsonl"
        target.write_bytes(b"old\n")

        async def _always_in_use(src: Path, dst: Path, *, attempts: int = 5) -> None:
            raise FileInUseError(f"'{dst.name}' is open in another program")

        monkeypatch.setattr(export_service, "replace_retrying", _always_in_use)

        # Existing file + fallback_inplace=True -> falls back to in-place write & cleans up tmp
        await export_service._write_file_resilient(target, b"updated\n", fallback_inplace=True)
        assert target.read_bytes() == b"updated\n"
        assert list(tmp_path.glob("*.tmp")) == []

        # fallback_inplace=False -> propagates FileInUseError
        with pytest.raises(FileInUseError):
            await export_service._write_file_resilient(target, b"nope\n", fallback_inplace=False)

        # Missing target -> never falls back (must propagate FileInUseError)
        missing = tmp_path / "missing.jsonl"
        with pytest.raises(FileInUseError):
            await export_service._write_file_resilient(missing, b"new\n", fallback_inplace=True)
        assert not missing.exists()
        assert list(tmp_path.glob("*.tmp")) == []

    run(scenario())

    # Sync _write_atomic: falls back on locked-file OSError when target exists, propagates ENOSPC
    sync_target = tmp_path / "CREDITS.md"
    sync_target.write_bytes(b"v1")

    def _replace_locked(src, dst):
        err = PermissionError(errno.EACCES, "Access denied")
        err.winerror = 32
        raise err

    monkeypatch.setattr(export_service.os, "replace", _replace_locked)
    export_service._write_atomic(sync_target, b"v2")
    assert sync_target.read_bytes() == b"v2"
    assert list(tmp_path.glob("*.tmp")) == []

    def _replace_enospc(src, dst):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(export_service.os, "replace", _replace_enospc)
    with pytest.raises(OSError):
        export_service._write_atomic(sync_target, b"v3")
    assert sync_target.read_bytes() == b"v2"
    assert list(tmp_path.glob("*.tmp")) == []


def test_dataset_deleted_mid_export_completes_with_provenance_warning(tmp_path, monkeypatch):
    """Finding 4b (PM-013): deleting the dataset mid-export still completes the
    already-written files and final manifests, surfacing `provenance_warning`."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("del-mid-ds")
            await upload_image(env, ds["id"], "a.png", png_bytes((1, 2, 3)))
            real = export_service._dataset_defaults

            async def delete_after_rows_are_read(db, dataset_id):
                res = await real(db, dataset_id)
                assert (await env.client.delete(f"{API}/datasets/{dataset_id}")).status_code == 204
                return res

            monkeypatch.setattr(export_service, "_dataset_defaults", delete_after_rows_are_read)
            out = tmp_path / "out_del_mid"
            r = await env.client.post(f"{API}/export/plain", json={
                "dataset_id": ds["id"], "output_dir": str(out), "captions_only": True,
            })
            assert r.status_code == 200, r.text
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "completed", job
            assert "export_id" not in job["result_data"]
            assert job["result_data"].get("provenance_warning")
            assert (out / "captions.jsonl").exists()
            assert (out / "CREDITS.md").exists()
            assert not (out / EXPORT_SIDECAR_FILENAME).exists()

            async with env.Session() as db:
                rows = (await db.execute(select(DatasetExport))).scalars().all()
                assert rows == []

    run(scenario())


def test_post_finalization_provenance_failure_marks_preexisting_sidecar_stale(tmp_path, monkeypatch):
    """If a re-export overwrites a folder and post-finalization provenance saving fails,
    any pre-existing `.crucible-export.json` is marked stale best-effort while keeping its
    prior `export_id` so it never falsely describes the overwritten folder as fresh."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("reexp-prov-fail")
            await upload_image(env, ds["id"], "a.png", png_bytes((1, 2, 3)))
            out = tmp_path / "out_reexp_fail"

            r1 = await env.client.post(f"{API}/export/plain", json={
                "dataset_id": ds["id"], "output_dir": str(out), "captions_only": True,
            })
            assert r1.status_code == 200, r1.text
            job1 = await wait_for_job(env, r1.json()["job_id"])
            assert job1["status"] == "completed", job1
            prior_eid = job1["result_data"]["export_id"]

            real = export_service._dataset_defaults

            async def delete_mid_reexport(db, dataset_id):
                res = await real(db, dataset_id)
                assert (await env.client.delete(f"{API}/datasets/{dataset_id}")).status_code == 204
                return res

            monkeypatch.setattr(export_service, "_dataset_defaults", delete_mid_reexport)
            r2 = await env.client.post(f"{API}/export/plain", json={
                "dataset_id": ds["id"], "output_dir": str(out), "captions_only": True,
            })
            assert r2.status_code == 200, r2.text
            job2 = await wait_for_job(env, r2.json()["job_id"])
            assert job2["status"] == "completed", job2
            assert "export_id" not in job2["result_data"]
            assert job2["result_data"].get("provenance_warning")

            doc = json.loads((out / EXPORT_SIDECAR_FILENAME).read_text(encoding="utf-8"))
            assert doc["export_id"] == prior_eid
            assert doc["stale"] is True
            assert doc["stale_at"].endswith("+00:00")
            datetime.fromisoformat(doc["stale_at"])

    run(scenario())


def test_mark_sidecar_stale_sync_and_temp_unlink_guards(tmp_path, monkeypatch):
    """Covers `_mark_sidecar_stale_sync` on missing, non-dict, and corrupt JSON, plus
    best-effort temp-file cleanup when `Path.unlink` raises `OSError`."""
    # Missing file -> no-op
    missing = tmp_path / "absent.json"
    export_service._mark_sidecar_stale_sync(missing)
    assert not missing.exists()

    # Non-dict JSON -> untouched, no error
    non_dict = tmp_path / "array.json"
    non_dict.write_text("[1, 2, 3]\n", encoding="utf-8")
    export_service._mark_sidecar_stale_sync(non_dict)
    assert non_dict.read_text(encoding="utf-8") == "[1, 2, 3]\n"

    # Corrupt JSON -> raises JSONDecodeError (swallowed by callers' best-effort guard)
    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        export_service._mark_sidecar_stale_sync(corrupt)
    assert corrupt.read_text(encoding="utf-8") == "{not valid json"

    # Unguarded temp unlink on AV lock must not fail a succeeded in-place fallback
    target = tmp_path / "locked_tmp_target.txt"
    target.write_bytes(b"before")
    real_unlink = Path.unlink

    def _replace_locked(src, dst):
        err = PermissionError(errno.EACCES, "Access denied")
        err.winerror = 32
        raise err

    def _unlink_fails_on_tmp(self, *a, **kw):
        if self.suffix == ".tmp":
            raise PermissionError(errno.EACCES, "AV holds temp file")
        return real_unlink(self, *a, **kw)

    monkeypatch.setattr(export_service.os, "replace", _replace_locked)
    monkeypatch.setattr(Path, "unlink", _unlink_fails_on_tmp)
    export_service._write_atomic(target, b"after")
    assert target.read_bytes() == b"after"


def test_run_export_loop_omits_dead_jsonl_entries_key(tmp_path):
    """Finding 6: `_run_export_loop` no longer returns the unused `jsonl_entries` key."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("no-jsonl-key")
            await upload_image(env, ds["id"], "a.png", png_bytes((10, 20, 30)))
            out = tmp_path / "loop_out"
            out.mkdir()
            async with env.Session() as db:
                res = await export_service._run_export_loop(
                    db, ds["id"], None, out, "original", 95,
                    None, None, False, [], None, None, "export", None,
                    accumulate_plain=True, manifest_dir=out, sidecar_dir=out, export_kind="plain",
                )
            assert "jsonl_entries" not in res
            assert res["exported"] == 1
            assert res.get("export_id")

    run(scenario())


def test_migration_c8e4f1a2b9d3_upgrade_and_downgrade_without_alembic(tmp_path, monkeypatch):
    """CI-safe upgrade/downgrade test (runs even when alembic CLI is not installed)."""
    mig_path = (
        Path(export_service.__file__).resolve().parents[1]
        / "alembic" / "versions" / "c8e4f1a2b9d3_add_dataset_exports.py"
    )
    spec = importlib.util.spec_from_file_location("_mig_c8e4f1a2b9d3", mig_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    db = tmp_path / "mig_3b.db"
    engine = sa.create_engine(f"sqlite:///{db}")
    meta = sa.MetaData()
    try:
        with engine.begin() as conn:
            # Minimal parent tables referenced by dataset_exports FKs
            for tbl in ("datasets", "dataset_versions", "chat_image_sets", "background_jobs"):
                sa.Table(tbl, meta, sa.Column("id", sa.String(36), primary_key=True)).create(conn)

            def _create_table(name: str, *items):
                t = sa.Table(name, meta, *items)
                t.create(conn)

            def _create_index(name: str, table_name: str, columns: list[str], unique: bool = False):
                cols = ", ".join(columns)
                uniq = "UNIQUE " if unique else ""
                conn.execute(sa.text(f"CREATE {uniq}INDEX {name} ON {table_name} ({cols})"))

            def _drop_index(name: str, table_name: str | None = None):
                conn.execute(sa.text(f"DROP INDEX {name}"))

            def _drop_table(name: str):
                conn.execute(sa.text(f"DROP TABLE {name}"))

            fake_alembic = types.ModuleType("alembic")
            fake_alembic.op = SimpleNamespace(
                create_table=_create_table,
                create_index=_create_index,
                drop_index=_drop_index,
                drop_table=_drop_table,
            )
            monkeypatch.setitem(sys.modules, "alembic", fake_alembic)

            mod.upgrade()
            insp = sa.inspect(conn)
            assert "dataset_exports" in insp.get_table_names()
            col_names = {c["name"] for c in insp.get_columns("dataset_exports")}
            assert "version_dirty" in col_names
            idx_names = {i["name"] for i in insp.get_indexes("dataset_exports")}
            assert idx_names == {
                "ix_dataset_exports_dataset_created",
                "ix_dataset_exports_image_set_id",
                "ix_dataset_exports_job_id",
                "ix_dataset_exports_version_id",
            }

            mod.downgrade()
            insp_after = sa.inspect(conn)
            assert "dataset_exports" not in insp_after.get_table_names()
    finally:
        engine.dispose()


def test_migration_c8e4f1a2b9d3_alembic_cli_roundtrip(tmp_path):
    """Full Alembic CLI upgrade/downgrade roundtrip when Alembic is installed."""
    pytest.importorskip("alembic.command")
    root = Path(export_service.__file__).resolve().parents[2]
    db = tmp_path / "mig_3b_cli.db"
    env = {**os.environ, "DATABASE_URL": f"sqlite+aiosqlite:///{db.as_posix()}"}

    def _alembic(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "alembic", *args],
            cwd=root / "backend",
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )

    up = _alembic("upgrade", "c8e4f1a2b9d3")
    assert up.returncode == 0, up.stderr[-300:]

    con = sqlite3.connect(db)
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    con.close()
    assert "dataset_exports" in tables

    down = _alembic("downgrade", "a7c9e2b4d6f8")
    assert down.returncode == 0, down.stderr[-300:]

    con = sqlite3.connect(db)
    tables_after = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    con.close()
    assert "dataset_exports" not in tables_after


def test_version_dirty_detects_provenance_quality_labels_attributes_and_detections(
    tmp_path, monkeypatch
):
    """F-04: `_is_version_dirty` detects post-snapshot edits across all 4 stages:
    image provenance, quality flags, scores/scores_stale, labels, attributes, and
    detections (including multi-chunk detection streaming)."""
    async def scenario():
        async with api_env(tmp_path) as env:
            await env.client.patch(f"{API}/settings/thresholds", json={"versioning_mode": "manual"})
            ds = await env.create_dataset("dirty-4stage-ds")
            ds_id = ds["id"]
            img_a = await upload_image(env, ds_id, "a.png", png_bytes((10, 20, 30)))
            img_b = await upload_image(env, ds_id, "b.png", png_bytes((40, 50, 60)))

            # Create a global label and an attribute axis up front.
            async with env.Session() as db:
                lbl = Label(name="hero")
                db.add(lbl)
                await db.commit()
                lbl_id = lbl.id

            r_ax = await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/axes",
                json={
                    "key": "subject",
                    "display_name": "Subject",
                    "kind": "single",
                    "allowed_values": [
                        {"key": "char", "label": "Char"},
                        {"key": "bg", "label": "BG"},
                    ],
                },
            )
            assert r_ax.status_code == 201, r_ax.text
            ax_id = r_ax.json()["id"]

            async def _snapshot(name: str) -> str:
                r = await env.client.post(f"{API}/datasets/{ds_id}/versions", json={"name": name})
                assert r.status_code == 200, r.text
                body = r.json()
                if "job_id" in body:
                    job = await wait_for_job(env, body["job_id"])
                    assert job["status"] == "completed", job
                    return job["result_data"]["version_id"]
                return body["id"]

            async def _is_dirty(version_id: str) -> bool:
                async with env.Session() as db:
                    return await export_service._is_version_dirty(db, ds_id, version_id)

            async def _export_dirty(folder: str) -> bool:
                out = tmp_path / folder
                r = await env.client.post(f"{API}/export/plain", json={
                    "dataset_id": ds_id, "output_dir": str(out), "captions_only": True,
                })
                assert r.status_code == 200, r.text
                job = await wait_for_job(env, r.json()["job_id"])
                assert job["status"] == "completed", job
                doc = json.loads((out / EXPORT_SIDECAR_FILENAME).read_text(encoding="utf-8"))
                async with env.Session() as db:
                    row = await db.get(DatasetExport, job["result_data"]["export_id"])
                assert row.version_dirty is doc["version_dirty"]
                return bool(doc["version_dirty"])

            # Stage 1: provenance fields (license, attribution, source_name, source_url)
            for field, val in (
                ("license", "CC-BY-4.0"),
                ("attribution", "Photo by Alice"),
                ("source_name", "Example Gallery"),
                ("source_url", "https://example.com/item/1"),
            ):
                vid = await _snapshot(f"v_pre_{field}")
                assert await _is_dirty(vid) is False
                async with env.Session() as db:
                    row_a = await db.get(Image, img_a["id"])
                    setattr(row_a, field, val)
                    await db.commit()
                assert await _is_dirty(vid) is True

            # Stage 1: quality_flags, aesthetic_score, scores_stale, style_similarity_score
            v_qf = await _snapshot("v_pre_qf")
            assert await _is_dirty(v_qf) is False
            async with env.Session() as db:
                row_a = await db.get(Image, img_a["id"])
                row_a.quality_flags = {"blurry": True}
                await db.commit()
            assert await _is_dirty(v_qf) is True

            v_aes = await _snapshot("v_pre_aes")
            assert await _is_dirty(v_aes) is False
            async with env.Session() as db:
                row_a = await db.get(Image, img_a["id"])
                row_a.aesthetic_score = 7.45
                await db.commit()
            assert await _is_dirty(v_aes) is True

            v_stale = await _snapshot("v_pre_stale")
            assert await _is_dirty(v_stale) is False
            async with env.Session() as db:
                row_a = await db.get(Image, img_a["id"])
                row_a.scores_stale = True
                await db.commit()
            assert await _is_dirty(v_stale) is True

            v_sim = await _snapshot("v_pre_sim")
            assert await _is_dirty(v_sim) is False
            async with env.Session() as db:
                row_a = await db.get(Image, img_a["id"])
                row_a.style_similarity_score = 0.88
                await db.commit()
            assert await _is_dirty(v_sim) is True

            # Stage 2: ImageLabel add & remove
            await _snapshot("v_pre_lbl_add")
            assert await _export_dirty("exp_lbl_clean") is False
            async with env.Session() as db:
                db.add(ImageLabel(image_id=img_a["id"], label_id=lbl_id))
                await db.commit()
            assert await _export_dirty("exp_lbl_added") is True

            v_lbl_rm = await _snapshot("v_pre_lbl_rm")
            assert await _is_dirty(v_lbl_rm) is False
            async with env.Session() as db:
                await db.execute(
                    delete(ImageLabel).where(
                        ImageLabel.image_id == img_a["id"],
                        ImageLabel.label_id == lbl_id,
                    )
                )
                await db.commit()
            assert await _is_dirty(v_lbl_rm) is True

            # Stage 3: ImageAttribute assign & change
            v_attr_add = await _snapshot("v_pre_attr_add")
            assert await _is_dirty(v_attr_add) is False
            r_as1 = await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/assign",
                json={"image_ids": [img_a["id"]], "axis_id": ax_id, "set_values": ["char"]},
            )
            assert r_as1.status_code == 200, r_as1.text
            assert await _export_dirty("exp_attr_assigned") is True

            v_attr_chg = await _snapshot("v_pre_attr_chg")
            assert await _is_dirty(v_attr_chg) is False
            r_as2 = await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/assign",
                json={"image_ids": [img_a["id"]], "axis_id": ax_id, "set_values": ["bg"]},
            )
            assert r_as2.status_code == 200, r_as2.text
            assert await _is_dirty(v_attr_chg) is True

            # Stage 4: Detection add, edit, & delete (also force chunk size = 1 to exercise
            # multi-partition streaming across img_a and img_b).
            monkeypatch.setattr(export_service, "_DIRTY_STREAM_PAGE", 1)
            v_det_add = await _snapshot("v_pre_det_add")
            assert await _is_dirty(v_det_add) is False
            async with env.Session() as db:
                det = Detection(
                    image_id=img_b["id"],
                    label="face",
                    bbox=[0.1, 0.1, 0.5, 0.5],
                    score=0.92,
                    model="gdino",
                    task="detect",
                )
                db.add(det)
                await db.commit()
                det_id = det.id
            assert await _export_dirty("exp_det_added") is True

            v_det_edit = await _snapshot("v_pre_det_edit")
            assert await _is_dirty(v_det_edit) is False
            async with env.Session() as db:
                det_row = await db.get(Detection, det_id)
                det_row.bbox = [0.2, 0.2, 0.6, 0.6]
                await db.commit()
            assert await _is_dirty(v_det_edit) is True

            v_det_del = await _snapshot("v_pre_det_del")
            assert await _is_dirty(v_det_del) is False
            async with env.Session() as db:
                await db.execute(delete(Detection).where(Detection.id == det_id))
                await db.commit()
            assert await _is_dirty(v_det_del) is True

    run(scenario())


def test_version_dirty_preserves_legacy_null_attributes_and_detections_sentinel(tmp_path):
    """F-04 regression: pre-migration snapshots where `VersionImageState.detections`
    and `VersionImageState.attributes` are NULL (SQL NULL or JSON 'null') stay
    `version_dirty=False` even when live images carry attributes and detections."""
    async def scenario():
        async with api_env(tmp_path) as env:
            await env.client.patch(f"{API}/settings/thresholds", json={"versioning_mode": "manual"})
            ds = await env.create_dataset("legacy-null-dirty-ds")
            ds_id = ds["id"]
            img_a = await upload_image(env, ds_id, "a.png", png_bytes((15, 25, 35)))
            img_b = await upload_image(env, ds_id, "b.png", png_bytes((45, 55, 65)))

            r_ax = await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/axes",
                json={
                    "key": "mood",
                    "display_name": "Mood",
                    "kind": "single",
                    "allowed_values": [{"key": "calm", "label": "Calm"}],
                },
            )
            assert r_ax.status_code == 201, r_ax.text
            ax_id = r_ax.json()["id"]

            r_snap = await env.client.post(f"{API}/datasets/{ds_id}/versions", json={"name": "v1"})
            assert r_snap.status_code == 200, r_snap.text
            body = r_snap.json()
            if "job_id" in body:
                job = await wait_for_job(env, body["job_id"])
                assert job["status"] == "completed", job
                v1 = job["result_data"]["version_id"]
            else:
                v1 = body["id"]

            # Populate live attributes and detections after the snapshot.
            r_as = await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/assign",
                json={"image_ids": [img_a["id"]], "axis_id": ax_id, "set_values": ["calm"]},
            )
            assert r_as.status_code == 200, r_as.text
            async with env.Session() as db:
                db.add(Detection(
                    image_id=img_b["id"],
                    label="person",
                    bbox=[0.1, 0.2, 0.7, 0.8],
                    score=0.9,
                    model="gdino",
                    task="detect",
                ))
                # Case 1: SQL NULL (as produced by ALTER TABLE ADD COLUMN).
                await db.execute(
                    sa.text(
                        "UPDATE version_image_states "
                        "SET detections = NULL, attributes = NULL "
                        "WHERE version_id = :vid"
                    ),
                    {"vid": v1},
                )
                await db.commit()

            out_sql_null = tmp_path / "exp_sql_null"
            r1 = await env.client.post(f"{API}/export/plain", json={
                "dataset_id": ds_id, "output_dir": str(out_sql_null), "captions_only": True,
            })
            assert r1.status_code == 200, r1.text
            job1 = await wait_for_job(env, r1.json()["job_id"])
            assert job1["status"] == "completed", job1
            doc1 = json.loads((out_sql_null / EXPORT_SIDECAR_FILENAME).read_text(encoding="utf-8"))
            assert doc1["version_id"] == v1
            assert doc1["version_dirty"] is False

            # Case 2: ORM None assignment (stores JSON literal 'null' in SQLite).
            async with env.Session() as db:
                states = (await db.execute(
                    select(VersionImageState).where(VersionImageState.version_id == v1)
                )).scalars().all()
                for st in states:
                    st.detections = None
                    st.attributes = None
                await db.commit()
                assert await export_service._is_version_dirty(db, ds_id, v1) is False

    run(scenario())
