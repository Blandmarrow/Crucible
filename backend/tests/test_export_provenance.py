"""Durable export provenance (`dataset_exports` + `.crucible-export.json`, M13 Phase 3b).

Pins:
- All three export formats (`plain`, `kohya`, `aitoolkit`) persist a `DatasetExport`
  row with ordered `image_ids`, `config_json` (no host paths), and write an atomic
  `.crucible-export.json` sidecar containing IDs + counts only (zero host paths).
- Active-branch snapshot head (`version_id`, PM-002) and stale decorative `head_version_id`
  handling (PM-016), plus `ON DELETE SET NULL` when a snapshot, image set, or pruned
  `BackgroundJob` is deleted, and `ON DELETE CASCADE` on dataset delete.
- Cancelled, failed, and zero-image exports never write a `DatasetExport` row or
  overwrite an existing `.crucible-export.json` sidecar.
- Sidecar write failure rolls back the DB row (PM-013).
- Migration `c8e4f1a2b9d3` upgrade/downgrade round-trip (CI-safe + Alembic CLI).
"""
from datetime import datetime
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
)
from backend.services import export_service
from backend.services.export_service import EXPORT_SIDECAR_FILENAME, EXPORT_SIDECAR_SCHEMA_VERSION
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image, wait_for_job


def test_all_three_export_kinds_persist_row_and_host_path_free_sidecar(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("my-secret-dataset-name")
            img_a = await upload_image(env, ds["id"], "a.png", png_bytes((10, 20, 30)))
            img_b = await upload_image(env, ds["id"], "b.png", png_bytes((40, 50, 60)))
            for img in (img_a, img_b):
                await env.client.put(f"{API}/captions/image/{img['id']}", json={"caption_text": "cap"})

            cases = [
                ("plain", {"dataset_id": ds["id"]}, tmp_path / "exp_plain", {}),
                (
                    "kohya",
                    {"dataset_id": ds["id"], "n_repeats": 5, "concept_token": "hero"},
                    tmp_path / "exp_kohya",
                    {"n_repeats": 5, "concept_token": "hero"},
                ),
                (
                    "aitoolkit",
                    {"dataset_id": ds["id"], "concept_name": "style_v1"},
                    tmp_path / "exp_ait",
                    {"concept_name": "style_v1"},
                ),
            ]
            for kind, extra_body, out_dir, expected_cfg in cases:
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
                    assert row.image_set_id is None
                    assert row.image_set_part is None
                    assert row.job_id == job["id"]
                    assert row.export_kind == kind
                    assert row.output_dir == str(out_dir)
                    assert row.image_count == 2
                    assert row.image_ids == [img_a["id"], img_b["id"]]
                    for k, v in expected_cfg.items():
                        assert row.config_json[k] == v
                    assert "output_dir" not in row.config_json

                sidecar_path = out_dir / EXPORT_SIDECAR_FILENAME
                assert sidecar_path.exists()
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

            # 1. Zero-image completed export (captioned_only with no captions)
            r_zero = await env.client.post(f"{API}/export/plain", json={
                "dataset_id": ds_id, "output_dir": str(out), "captioned_only": True,
            })
            assert r_zero.status_code == 200, r_zero.text
            job_zero = await wait_for_job(env, r_zero.json()["job_id"])
            assert job_zero["status"] == "completed", job_zero
            assert job_zero["result_data"]["exported"] == 0
            assert "export_id" not in job_zero["result_data"]
            assert sidecar.read_text(encoding="utf-8") == sentinel

            # 2. Cancelled export mid-loop
            real_write_image = export_service._write_image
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
            assert sidecar.read_text(encoding="utf-8") == sentinel

            # 3. Failed export mid-loop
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
            assert sidecar.read_text(encoding="utf-8") == sentinel

            async with env.Session() as db:
                rows = (await db.execute(select(DatasetExport))).scalars().all()
                assert rows == []

    run(scenario())


def test_sidecar_write_error_rolls_back_dataset_export_row(tmp_path, monkeypatch):
    """PM-013: failing to write `.crucible-export.json` rolls back the DB insert."""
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
            assert job["status"] == "failed", job
            assert not (out / EXPORT_SIDECAR_FILENAME).exists()

            async with env.Session() as db:
                rows = (await db.execute(select(DatasetExport))).scalars().all()
                assert rows == []

    run(scenario())


def test_captions_jsonl_write_error_skips_provenance_and_preserves_sidecar(tmp_path, monkeypatch):
    """PM-013: failing to write `captions.jsonl` ships partial manifests and never
    commits `DatasetExport` or clobbers an existing `.crucible-export.json`."""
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

            real_write_atomic = export_service._write_atomic

            def _fail_jsonl(path: Path, payload: bytes) -> None:
                if path.name == "captions.jsonl":
                    raise OSError(28, "Disk full writing captions.jsonl")
                real_write_atomic(path, payload)

            monkeypatch.setattr(export_service, "_write_atomic", _fail_jsonl)

            r = await env.client.post(f"{API}/export/plain", json={
                "dataset_id": ds["id"], "output_dir": str(out),
            })
            assert r.status_code == 200, r.text
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "failed", job
            assert sidecar.read_text(encoding="utf-8") == sentinel
            assert (out / "CREDITS.partial.md").exists()
            assert not (out / "CREDITS.md").exists()

            async with env.Session() as db:
                rows = (await db.execute(select(DatasetExport))).scalars().all()
                assert rows == []

    run(scenario())


def test_sidecar_flags_reexport_overwrite_and_explicit_ids_config(tmp_path):
    """Covers `captions_only`, `export_masks`, zero leakage of concept/provenance/label
    strings, re-export overwriting the sidecar, and `explicit_image_ids_count`."""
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

            raw1 = (out / EXPORT_SIDECAR_FILENAME).read_text(encoding="utf-8")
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

            # Second export into same output_dir: captions_only=True overwrites sidecar cleanly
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

            doc2 = json.loads((out / EXPORT_SIDECAR_FILENAME).read_text(encoding="utf-8"))
            assert doc2["export_id"] == eid2
            assert doc2["export_kind"] == "aitoolkit"
            assert doc2["captions_only"] is True
            assert doc2["export_masks"] is False
            assert doc2["image_count"] == 2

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
