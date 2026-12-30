"""Tests for M14 Phase 5a training schema, migration, storage safety, and dataset summaries."""
from __future__ import annotations

import importlib.util
import os
import shutil
import sqlite3
import sys
import types
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from fastapi import HTTPException
from PIL import Image as PILImage
from sqlalchemy import inspect as sa_inspect
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import undefer

from backend.models import (
    AttributeAxis,
    Dataset,
    DatasetExport,
    DatasetVersion,
    Image,
    ImageAttribute,
    TrainingCheckpoint,
    TrainingRun,
    TrainingSample,
    VersionImageState,
)
from backend.routers.filesystem import _DATASET_LAYOUT_DIRS
from backend.services.training import storage as training_storage
from backend.services.training.storage import (
    TRAINING_RUNS_DIR,
    CopiedSample,
    build_dataset_summary,
    copy_run_samples,
    copy_single_sample,
    delete_run_files,
    resolve_sample_path,
    validate_rel_path,
)
from backend.tests.conftest import API, api_env, needs_symlinks, run
from backend.utils import FileInUseError, InsufficientDiskSpaceError


@dataclass
class _SampleSpec:
    source_path: Path
    step: int
    prompt_index: int
    source_filename: str
    source_mtime_ns: int | None = None


def _write_rgb_image(path: Path, size: tuple[int, int] = (64, 48), fmt: str = "PNG") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = PILImage.new("RGB", size, (40, 120, 200))
    try:
        img.save(path, fmt)
    finally:
        img.close()
    return path


def _write_exif_rotated_jpeg(path: Path, stored_size: tuple[int, int] = (64, 32)) -> Path:
    """Create a landscape JPEG with EXIF Orientation=6 (rotates 90° CW -> portrait)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    img = PILImage.new("RGB", stored_size, (180, 90, 30))
    try:
        exif = img.getexif()
        exif[274] = 6
        img.save(path, "JPEG", exif=exif)
    finally:
        img.close()
    return path


# ── ORM schema, deferred columns, constraints, CASCADE & SET NULL ────────────


def test_training_models_creation_deferred_and_unique_constraint(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("train_models")

            # Deferred columns are declared on the ORM mappings.
            assert sa_inspect(TrainingRun).attrs["raw_config_text"].deferred is True
            assert sa_inspect(TrainingSample).attrs["clip_embedding"].deferred is True

            async with env.Session() as db:
                run_row = TrainingRun(
                    dataset_id=ds["id"],
                    name="anime-v1",
                    trainer="aitoolkit",
                    raw_config_text="job: extension\n",
                )
                db.add(run_row)
                await db.flush()

                ckpt = TrainingCheckpoint(run_id=run_row.id, step=200, filename="lora_000200.safetensors")
                db.add(ckpt)
                await db.flush()

                sample = TrainingSample(
                    run_id=run_row.id,
                    checkpoint_id=ckpt.id,
                    step=200,
                    prompt_index=0,
                    prompt_text="anime portrait",
                    rel_path=f".training_runs/{run_row.id}/samples/step_000000200_000.jpg",
                    source_filename="1700000__000000200_0.jpg",
                    clip_embedding=b"\x00" * 1536,
                    nn_image_id="nonexistent-image-id-allowed",
                )
                db.add(sample)
                await db.commit()
                run_id = run_row.id
                sample_id = sample.id

            # Default ORM load skips deferred columns; undefer loads them.
            async with env.Session() as db:
                loaded_run = (await db.execute(select(TrainingRun).where(TrainingRun.id == run_id))).scalar_one()
                assert "raw_config_text" in sa_inspect(loaded_run).unloaded
                assert loaded_run.status == "completed"
                assert loaded_run.memorization_flagged_count == 0

                loaded_sample = (
                    await db.execute(select(TrainingSample).where(TrainingSample.id == sample_id))
                ).scalar_one()
                assert "clip_embedding" in sa_inspect(loaded_sample).unloaded
                assert loaded_sample.nn_image_id == "nonexistent-image-id-allowed"
                assert loaded_sample.nn_flagged is False

            async with env.Session() as db:
                loaded_run = (
                    await db.execute(
                        select(TrainingRun)
                        .options(undefer(TrainingRun.raw_config_text))
                        .where(TrainingRun.id == run_id)
                    )
                ).scalar_one()
                assert loaded_run.raw_config_text == "job: extension\n"

                loaded_sample = (
                    await db.execute(
                        select(TrainingSample)
                        .options(undefer(TrainingSample.clip_embedding))
                        .where(TrainingSample.id == sample_id)
                    )
                ).scalar_one()
                assert loaded_sample.clip_embedding == b"\x00" * 1536

            # UniqueConstraint (run_id, step) prevents duplicate checkpoints per run.
            async with env.Session() as db:
                db.add(TrainingCheckpoint(run_id=run_id, step=200))
                with pytest.raises(IntegrityError):
                    await db.commit()
                await db.rollback()

    run(scenario())


def test_training_fk_set_null_and_cascade_rules(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("train_fk")
            ds_id = ds["id"]

            async with env.Session() as db:
                ver = DatasetVersion(dataset_id=ds_id, name="v1", image_count=2)
                db.add(ver)
                await db.flush()

                exp = DatasetExport(
                    dataset_id=ds_id,
                    version_id=ver.id,
                    export_kind="aitoolkit",
                    output_dir=str(tmp_path / "exp"),
                    image_count=2,
                    image_ids=["img-1", "img-2"],
                )
                db.add(exp)
                await db.flush()

                parent = TrainingRun(
                    dataset_id=ds_id,
                    name="run-v1",
                    trainer="aitoolkit",
                    version_id=ver.id,
                    export_id=exp.id,
                )
                db.add(parent)
                await db.flush()

                child = TrainingRun(
                    dataset_id=ds_id,
                    parent_run_id=parent.id,
                    version_id=ver.id,
                    export_id=exp.id,
                    name="run-v2",
                    trainer="aitoolkit",
                )
                db.add(child)
                await db.flush()

                p_ckpt = TrainingCheckpoint(run_id=parent.id, step=100)
                c_ckpt = TrainingCheckpoint(run_id=child.id, step=200)
                db.add_all([p_ckpt, c_ckpt])
                await db.flush()

                db.add_all([
                    TrainingSample(
                        run_id=parent.id,
                        checkpoint_id=p_ckpt.id,
                        step=100,
                        rel_path=f".training_runs/{parent.id}/samples/step_000000100_000.jpg",
                        source_filename="s1.jpg",
                    ),
                    TrainingSample(
                        run_id=child.id,
                        checkpoint_id=c_ckpt.id,
                        step=200,
                        rel_path=f".training_runs/{child.id}/samples/step_000000200_000.jpg",
                        source_filename="s2.jpg",
                    ),
                ])
                await db.commit()
                ver_id, exp_id, parent_id, child_id = ver.id, exp.id, parent.id, child.id

            # 1. Deleting parent run cascades its checkpoints/samples and SET NULLs child.parent_run_id.
            async with env.Session() as db:
                p_row = await db.get(TrainingRun, parent_id)
                await db.delete(p_row)
                await db.commit()

            async with env.Session() as db:
                c_row = await db.get(TrainingRun, child_id)
                assert c_row is not None
                assert c_row.parent_run_id is None
                p_ckpts = (await db.execute(select(TrainingCheckpoint).where(TrainingCheckpoint.run_id == parent_id))).all()
                p_samples = (await db.execute(select(TrainingSample).where(TrainingSample.run_id == parent_id))).all()
                assert p_ckpts == []
                assert p_samples == []

            # 2. Deleting DatasetVersion and DatasetExport SET NULLs child links without deleting run.
            async with env.Session() as db:
                await db.delete(await db.get(DatasetVersion, ver_id))
                await db.delete(await db.get(DatasetExport, exp_id))
                await db.commit()

            async with env.Session() as db:
                c_row = await db.get(TrainingRun, child_id)
                assert c_row is not None
                assert c_row.version_id is None
                assert c_row.export_id is None

            # 3. Deleting Dataset cascades remaining TrainingRun -> TrainingCheckpoint -> TrainingSample.
            async with env.Session() as db:
                await db.delete(await db.get(Dataset, ds_id))
                await db.commit()

            async with env.Session() as db:
                assert (await db.execute(select(TrainingRun))).all() == []
                assert (await db.execute(select(TrainingCheckpoint))).all() == []
                assert (await db.execute(select(TrainingSample))).all() == []

    run(scenario())


def test_migration_f9a3c1d7e2b4_upgrade_and_downgrade_without_alembic(tmp_path, monkeypatch):
    """CI-safe upgrade/downgrade test (runs even when alembic is not installed)."""
    repo_root = Path(__file__).resolve().parents[2]
    mig_path = repo_root / "backend" / "alembic" / "versions" / "f9a3c1d7e2b4_add_training_runs.py"
    spec = importlib.util.spec_from_file_location("_mig_f9a3c1d7e2b4", mig_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    db_path = tmp_path / "mig_training_ci.db"
    engine = sa.create_engine(f"sqlite:///{db_path}")
    meta = sa.MetaData()
    try:
        with engine.begin() as conn:
            for tbl in ("datasets", "dataset_versions", "dataset_exports"):
                sa.Table(tbl, meta, sa.Column("id", sa.String(36), primary_key=True)).create(conn)

            def _create_table(name: str, *items):
                sa.Table(name, meta, *items).create(conn)

            def _create_index(name: str, table_name: str, columns: list[str], unique: bool = False):
                cols = ", ".join(columns)
                uniq = "UNIQUE " if unique else ""
                conn.execute(sa.text(f"CREATE {uniq}INDEX {name} ON {table_name} ({cols})"))

            def _drop_index(name: str, table_name: str | None = None):
                conn.execute(sa.text(f"DROP INDEX {name}"))

            def _drop_table(name: str):
                conn.execute(sa.text(f"DROP TABLE {name}"))
                if name in meta.tables:
                    meta.remove(meta.tables[name])

            fake_alembic = types.ModuleType("alembic")
            fake_alembic.op = SimpleNamespace(
                create_table=_create_table,
                create_index=_create_index,
                drop_index=_drop_index,
                drop_table=_drop_table,
            )
            monkeypatch.setitem(sys.modules, "alembic", fake_alembic)

            mod.upgrade()
            insp = sa_inspect(conn)
            assert {"training_runs", "training_checkpoints", "training_samples"} <= set(
                insp.get_table_names()
            )
            run_indexes = {i["name"] for i in insp.get_indexes("training_runs")}
            assert "ix_training_runs_dataset_created" in run_indexes
            sample_indexes = {i["name"] for i in insp.get_indexes("training_samples")}
            assert {"ix_training_samples_run_step_idx", "ix_training_samples_run_flagged"} <= sample_indexes

            mod.downgrade()
            insp_after = sa_inspect(conn)
            assert not (
                {"training_runs", "training_checkpoints", "training_samples"}
                & set(insp_after.get_table_names())
            )

            mod.upgrade()
            insp_reup = sa_inspect(conn)
            assert {"training_runs", "training_checkpoints", "training_samples"} <= set(
                insp_reup.get_table_names()
            )
    finally:
        engine.dispose()


def test_alembic_training_migration_upgrade_and_downgrade(tmp_path, monkeypatch):
    """Verify f9a3c1d7e2b4 upgrades cleanly, matches metadata, and downgrades cleanly."""
    pytest.importorskip("alembic.command")
    from alembic import command
    from alembic.config import Config
    from backend.config import settings

    repo_root = Path(__file__).resolve().parents[2]
    db_path = tmp_path / "mig_test.db"
    monkeypatch.setattr(settings, "database_url", f"sqlite+aiosqlite:///{db_path}")
    monkeypatch.chdir(repo_root / "backend")

    cfg = Config(str(repo_root / "backend" / "alembic.ini"))
    command.upgrade(cfg, "head")

    con = sqlite3.connect(db_path)
    try:
        tables = {
            row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert {"training_runs", "training_checkpoints", "training_samples"} <= tables
        indexes = {
            row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='index'")
        }
        assert {
            "ix_training_runs_dataset_created",
            "ix_training_samples_run_step_idx",
            "ix_training_samples_run_flagged",
        } <= indexes
    finally:
        con.close()

    command.downgrade(cfg, "e5a2c7b4d8f1")
    con = sqlite3.connect(db_path)
    try:
        tables = {
            row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert not ({"training_runs", "training_checkpoints", "training_samples"} & tables)
    finally:
        con.close()

    command.upgrade(cfg, "head")


# ── Path validation and traversal refusal ────────────────────────────────────


@pytest.mark.parametrize(
    "bad_rel",
    [
        "",
        ".training_runs",
        ".training_runs/",
        "images/foo.png",
        "../.training_runs/r1/samples/a.png",
        ".training_runs/../images/foo.png",
        ".training_runs/r1/samples/../../secret.txt",
        ".training_runs/./r1/samples/a.png",
        ".training_runs//r1/samples/a.png",
        ".training_runs/r1/samples/a\x00.png",
        ".training_runs\\r1\\samples\\a.png",
        "/etc/passwd",
        "C:/Windows/win.ini",
        "C:\\Windows\\win.ini",
        "C:foo/bar.png",
    ],
)
def test_validate_and_resolve_reject_traversal_and_malformed_paths(tmp_path, bad_rel):
    datasets_root = tmp_path / "datasets"
    ds_dir = datasets_root / "my_ds"
    (ds_dir / TRAINING_RUNS_DIR / "r1" / "samples").mkdir(parents=True)

    with pytest.raises(ValueError):
        validate_rel_path(bad_rel)

    with pytest.raises(HTTPException) as exc_info:
        resolve_sample_path(ds_dir, bad_rel, base_dir=datasets_root)
    assert exc_info.value.status_code == 403


def test_validate_destination_rejects_out_of_tree_samples_dir(tmp_path):
    """`_validate_destination` must refuse any `samples_dir` that resolves outside `datasets_dir`."""
    datasets_root = tmp_path / "datasets"
    datasets_root.mkdir()
    outside_samples = tmp_path / "outside" / "samples"
    outside_samples.mkdir(parents=True)

    with pytest.raises(ValueError, match="outside run samples dir"):
        training_storage._validate_destination(
            outside_samples / "step_000000100_000.png",
            outside_samples,
            datasets_root,
            context="test",
            run_id="r1",
        )


def test_validate_and_resolve_accept_valid_sample_path(tmp_path):
    datasets_root = tmp_path / "datasets"
    ds_dir = datasets_root / "my_ds"
    rel = ".training_runs/run-1/samples/step_000000200_000.jpg"
    sample_file = _write_rgb_image(ds_dir / rel, (32, 32), "JPEG")

    assert validate_rel_path(rel) == Path(".training_runs", "run-1", "samples", "step_000000200_000.jpg")
    resolved = resolve_sample_path(ds_dir, rel, base_dir=datasets_root)
    assert resolved == sample_file.resolve()


@needs_symlinks
def test_resolve_sample_path_refuses_symlink_escape(tmp_path):
    datasets_root = tmp_path / "datasets"
    ds_dir = datasets_root / "my_ds"
    samples_dir = ds_dir / TRAINING_RUNS_DIR / "run-1" / "samples"
    samples_dir.mkdir(parents=True)

    outside = _write_rgb_image(tmp_path / "outside.png")
    escape_link = samples_dir / "escape.png"
    os.symlink(outside, escape_link)

    # Also test a symlink pointing into sibling dataset/images (still inside datasets_dir,
    # but outside `.training_runs`).
    sibling_img = _write_rgb_image(ds_dir / "images" / "private.png")
    sibling_link = samples_dir / "sibling.png"
    os.symlink(sibling_img, sibling_link)

    with pytest.raises(HTTPException) as exc1:
        resolve_sample_path(ds_dir, ".training_runs/run-1/samples/escape.png", base_dir=datasets_root)
    assert exc1.value.status_code == 403

    with pytest.raises(HTTPException) as exc2:
        resolve_sample_path(ds_dir, ".training_runs/run-1/samples/sibling.png", base_dir=datasets_root)
    assert exc2.value.status_code == 403


# ── copy_run_samples, copy_single_sample & delete_run_files ──────────────────


def test_copy_run_samples_normalizes_suffix_handles_exif_and_collisions(tmp_path):
    datasets_root = tmp_path / "datasets"
    ds_dir = datasets_root / "ds1"
    ds_dir.mkdir(parents=True)

    src_dir = tmp_path / "trainer_out"
    img_exif = _write_exif_rotated_jpeg(src_dir / "100__000000200_0.JPG", stored_size=(64, 32))
    img_dup = _write_rgb_image(src_dir / "101__000000200_0.JPG", size=(80, 40), fmt="JPEG")
    img_png = _write_rgb_image(src_dir / "102__000000200_1.PNG", size=(50, 75), fmt="PNG")

    specs = [
        _SampleSpec(img_exif, step=200, prompt_index=0, source_filename=img_exif.name, source_mtime_ns=111),
        _SampleSpec(img_dup, step=200, prompt_index=0, source_filename=img_dup.name, source_mtime_ns=222),
        _SampleSpec(img_png, step=200, prompt_index=1, source_filename=img_png.name, source_mtime_ns=None),
    ]

    copied = copy_run_samples(ds_dir, "run-abc", specs, base_dir=datasets_root)
    assert len(copied) == 3

    # EXIF orientation=6 transposed (64, 32) -> (32, 64), lowercase .jpg, POSIX separators.
    assert copied[0] == CopiedSample(
        rel_path=".training_runs/run-abc/samples/step_000000200_000.jpg",
        width=32,
        height=64,
        source_filename="100__000000200_0.JPG",
        source_mtime_ns=111,
    )
    # Second item for same (step, prompt_index) gets collision-safe _001 suffix.
    assert copied[1].rel_path == ".training_runs/run-abc/samples/step_000000200_000_001.jpg"
    assert (copied[1].width, copied[1].height) == (80, 40)
    assert copied[2].rel_path == ".training_runs/run-abc/samples/step_000000200_001.png"
    assert (copied[2].width, copied[2].height) == (50, 75)
    assert copied[2].source_mtime_ns is None

    for item in copied:
        assert "\\" not in item.rel_path
        resolved = resolve_sample_path(ds_dir, item.rel_path, base_dir=datasets_root)
        assert resolved.is_file()


def test_copy_run_samples_enforces_free_space_and_cleans_up_on_error(tmp_path, monkeypatch):
    datasets_root = tmp_path / "datasets"
    ds_dir = datasets_root / "ds1"
    ds_dir.mkdir(parents=True)
    src1 = _write_rgb_image(tmp_path / "src" / "a.png")
    src2 = _write_rgb_image(tmp_path / "src" / "b.png")

    def _no_space(*_args, **_kwargs):
        raise InsufficientDiskSpaceError("disk full")

    monkeypatch.setattr(training_storage, "require_free_space", _no_space)
    with pytest.raises(InsufficientDiskSpaceError):
        copy_run_samples(
            ds_dir,
            "run-space",
            [_SampleSpec(src1, 100, 0, "a.png")],
            base_dir=datasets_root,
        )
    assert not (ds_dir / TRAINING_RUNS_DIR / "run-space").exists()

    # Restore require_free_space and fail on second copy -> first copied file cleaned up.
    monkeypatch.setattr(training_storage, "require_free_space", lambda *a, **k: None)
    real_copy2 = shutil.copy2
    calls = 0

    def _fail_second(src, dst):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("boom mid-batch")
        return real_copy2(src, dst)

    monkeypatch.setattr(training_storage.shutil, "copy2", _fail_second)
    with pytest.raises(OSError, match="boom mid-batch"):
        copy_run_samples(
            ds_dir,
            "run-partial",
            [_SampleSpec(src1, 100, 0, "a.png"), _SampleSpec(src2, 100, 1, "b.png")],
            base_dir=datasets_root,
        )
    # Failed copy removes both copied files and empty run directory (Finding 11).
    assert not (ds_dir / TRAINING_RUNS_DIR / "run-partial").exists()


def test_copy_single_sample_replaces_atomically_and_handles_ext_change(tmp_path, monkeypatch):
    async def scenario():
        datasets_root = tmp_path / "datasets"
        ds_dir = datasets_root / "ds1"
        ds_dir.mkdir(parents=True)

        v1 = _write_rgb_image(tmp_path / "v1.png", size=(32, 32), fmt="PNG")
        v2 = _write_rgb_image(tmp_path / "v2.png", size=(96, 48), fmt="PNG")
        v3 = _write_rgb_image(tmp_path / "v3.jpg", size=(64, 64), fmt="JPEG")

        first = await copy_single_sample(
            ds_dir,
            "run-sync",
            source_path=v1,
            step=100,
            prompt_index=0,
            source_filename="v1.png",
            source_mtime_ns=10,
            base_dir=datasets_root,
        )
        assert first.rel_path == ".training_runs/run-sync/samples/step_000000100_000.png"
        assert (first.width, first.height) == (32, 32)

        # Spy on replace_retrying to prove overwrite uses it.
        replace_calls: list[tuple[Path, Path]] = []
        real_replace = training_storage.replace_retrying

        async def _spy_replace(src: Path, dst: Path, **kwargs):
            replace_calls.append((src, dst))
            return await real_replace(src, dst, **kwargs)

        monkeypatch.setattr(training_storage, "replace_retrying", _spy_replace)

        replaced = await copy_single_sample(
            ds_dir,
            "run-sync",
            source_path=v2,
            step=100,
            prompt_index=0,
            source_filename="v2.png",
            source_mtime_ns=20,
            existing_rel_path=first.rel_path,
            base_dir=datasets_root,
        )
        assert replaced.rel_path == first.rel_path
        assert (replaced.width, replaced.height) == (96, 48)
        assert len(replace_calls) == 1

        # Extension change (.png -> .jpg) writes new file and unlinks old file.
        changed_ext = await copy_single_sample(
            ds_dir,
            "run-sync",
            source_path=v3,
            step=100,
            prompt_index=0,
            source_filename="v3.jpg",
            source_mtime_ns=30,
            existing_rel_path=replaced.rel_path,
            base_dir=datasets_root,
        )
        assert changed_ext.rel_path == ".training_runs/run-sync/samples/step_000000100_000.jpg"
        assert not (ds_dir / first.rel_path).exists()
        assert (ds_dir / changed_ext.rel_path).is_file()

        # Propagate FileInUseError and leave no leftover .tmp_* files.
        async def _locked_replace(*_args, **_kwargs):
            raise FileInUseError("file locked")

        monkeypatch.setattr(training_storage, "replace_retrying", _locked_replace)
        with pytest.raises(FileInUseError):
            await copy_single_sample(
                ds_dir,
                "run-sync",
                source_path=v3,
                step=100,
                prompt_index=0,
                source_filename="v3.jpg",
                existing_rel_path=changed_ext.rel_path,
                base_dir=datasets_root,
            )
        samples_dir = ds_dir / TRAINING_RUNS_DIR / "run-sync" / "samples"
        assert [p.name for p in samples_dir.iterdir()] == ["step_000000100_000.jpg"]

    run(scenario())


def test_delete_run_files_removes_only_target_and_propagates_file_in_use(tmp_path, monkeypatch):
    async def scenario():
        datasets_root = tmp_path / "datasets"
        ds_dir = datasets_root / "ds1"
        ds_dir.mkdir(parents=True)

        src = _write_rgb_image(tmp_path / "s.png")
        copy_run_samples(ds_dir, "run-a", [_SampleSpec(src, 100, 0, "s.png")], base_dir=datasets_root)
        copy_run_samples(ds_dir, "run-b", [_SampleSpec(src, 100, 0, "s.png")], base_dir=datasets_root)

        # Idempotent on nonexistent run.
        await delete_run_files(ds_dir, "run-missing", base_dir=datasets_root)

        # Mocked FileInUseError propagates before any DB delete can proceed.
        async def _locked_unlink(*_args, **_kwargs):
            raise FileInUseError("sample is open in another program")

        monkeypatch.setattr(training_storage, "unlink_retrying", _locked_unlink)
        with pytest.raises(FileInUseError, match="open in another program"):
            await delete_run_files(ds_dir, "run-a", base_dir=datasets_root)
        assert (ds_dir / TRAINING_RUNS_DIR / "run-a" / "samples" / "step_000000100_000.png").is_file()

        # Restore unlink_retrying and verify full cleanup of run-a without touching run-b.
        from backend.utils import unlink_retrying as real_unlink

        monkeypatch.setattr(training_storage, "unlink_retrying", real_unlink)
        await delete_run_files(ds_dir, "run-a", base_dir=datasets_root)
        assert not (ds_dir / TRAINING_RUNS_DIR / "run-a").exists()
        assert (ds_dir / TRAINING_RUNS_DIR / "run-b" / "samples" / "step_000000100_000.png").is_file()

    run(scenario())


# ── build_dataset_summary (live, export, version) ────────────────────────────


def test_build_dataset_summary_live_export_and_version_scopes(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("summary_ds")
            ds_id = ds["id"]
            other = await env.create_dataset("other_ds")

            async with env.Session() as db:
                ds_row = await db.get(Dataset, ds_id)
                ds_row.goal = "portrait style LoRA"
                ds_row.target_resolution = 1024
                ds_row.caption_token_limit = 77

                img1 = Image(
                    dataset_id=ds_id,
                    filename="a.png",
                    file_path=str(Path(ds["folder_path"]) / "images" / "a.png"),
                    width=1024,
                    height=1024,
                    caption_text="portrait, soft light",
                    aesthetic_score=6.5,
                    blur_score=120.0,
                )
                img2 = Image(
                    dataset_id=ds_id,
                    filename="b.png",
                    file_path=str(Path(ds["folder_path"]) / "images" / "b.png"),
                    width=768,
                    height=1152,
                    caption_text="",
                    aesthetic_score=5.5,
                )
                img3 = Image(
                    dataset_id=ds_id,
                    filename="c.png",
                    file_path=str(Path(ds["folder_path"]) / "images" / "c.png"),
                    width=1280,
                    height=720,
                    caption_text="wide shot",
                    aesthetic_score=7.0,
                )
                db.add_all([img1, img2, img3])
                await db.flush()

                axis = AttributeAxis(
                    dataset_id=ds_id,
                    key="shot_type",
                    display_name="Shot Type",
                    kind="single",
                    allowed_values=[
                        {"key": "closeup", "label": "Closeup", "desc": ""},
                        {"key": "wide", "label": "Wide", "desc": ""},
                    ],
                )
                db.add(axis)
                await db.flush()

                db.add_all([
                    ImageAttribute(image_id=img1.id, axis_id=axis.id, value_key="closeup"),
                    ImageAttribute(image_id=img2.id, axis_id=axis.id, value_key="closeup"),
                    ImageAttribute(image_id=img3.id, axis_id=axis.id, value_key="wide"),
                ])

                ver = DatasetVersion(dataset_id=ds_id, name="snap-v1", image_count=2)
                db.add(ver)
                await db.flush()

                db.add_all([
                    VersionImageState(
                        version_id=ver.id,
                        image_id=img1.id,
                        filename="a.png",
                        width=1024,
                        height=1024,
                        caption_text="snap caption",
                        aesthetic_score=8.0,
                        attributes={"shot_type": [{"value_key": "closeup", "source": "manual"}]},
                        is_present=True,
                    ),
                    VersionImageState(
                        version_id=ver.id,
                        image_id="deleted-in-snap",
                        filename="gone.png",
                        width=512,
                        height=512,
                        caption_text="ignored",
                        aesthetic_score=1.0,
                        is_present=False,
                    ),
                ])

                exp = DatasetExport(
                    dataset_id=ds_id,
                    version_id=ver.id,
                    version_dirty=False,
                    export_kind="aitoolkit",
                    output_dir=str(tmp_path / "secret_host_export_dir"),
                    image_count=3,
                    # Includes one deleted image ID to verify missing_live_count tracking.
                    image_ids=[img1.id, img3.id, "deleted-later-id"],
                )
                other_exp = DatasetExport(
                    dataset_id=other["id"],
                    export_kind="plain",
                    output_dir=str(tmp_path / "other_exp"),
                    image_count=1,
                    image_ids=["x"],
                )
                db.add_all([exp, other_exp])
                await db.commit()
                ver_id, exp_id, other_exp_id = ver.id, exp.id, other_exp.id

            # 1. Live summary
            async with env.Session() as db:
                live = await build_dataset_summary(db, ds_id)
            assert set(live) == {"numbers", "tags", "identity"}
            assert live["numbers"]["source"] == "live"
            assert live["numbers"]["image_count"] == 3
            assert live["numbers"]["captioned_count"] == 2
            assert live["numbers"]["resolution"]["aspect_buckets"] == {
                "portrait": 1,
                "square": 1,
                "landscape": 1,
            }
            assert live["numbers"]["score_means"]["aesthetic"] == pytest.approx((6.5 + 5.5 + 7.0) / 3, abs=1e-4)
            assert live["tags"]["attributes"] == {"shot_type": {"closeup": 2, "wide": 1}}
            assert live["identity"]["dataset_name"] == "summary_ds"
            assert live["identity"]["goal"] == "portrait style LoRA"
            # Zero host paths anywhere in summary.
            assert ds["folder_path"] not in str(live)

            # 2. Export summary (scoped to img1 + img3 + 1 missing)
            async with env.Session() as db:
                exp_sum = await build_dataset_summary(db, ds_id, export_id=exp_id)
            assert exp_sum["numbers"]["source"] == "export"
            assert exp_sum["numbers"]["image_count"] == 2
            assert exp_sum["numbers"]["export_image_count"] == 3
            assert exp_sum["numbers"]["missing_live_count"] == 1
            assert exp_sum["numbers"]["captioned_count"] == 2
            assert exp_sum["numbers"]["export_kind"] == "aitoolkit"
            assert exp_sum["numbers"]["version_dirty"] is False
            assert exp_sum["tags"]["attributes"] == {"shot_type": {"closeup": 1, "wide": 1}}
            assert exp_sum["identity"]["export_id"] == exp_id
            assert exp_sum["identity"]["version_id"] == ver_id
            assert "secret_host_export_dir" not in str(exp_sum)

            # 3. Version summary (reads VersionImageState where is_present=True)
            async with env.Session() as db:
                ver_sum = await build_dataset_summary(db, ds_id, version_id=ver_id)
            assert ver_sum["numbers"]["source"] == "version"
            assert ver_sum["numbers"]["image_count"] == 1
            assert ver_sum["numbers"]["score_means"]["aesthetic"] == 8.0
            assert ver_sum["tags"]["attributes"] == {"shot_type": {"closeup": 1}}
            assert ver_sum["identity"]["version_name"] == "snap-v1"

            # 4. Cross-dataset export_id is ignored safely (falls back to live).
            async with env.Session() as db:
                fallback = await build_dataset_summary(db, ds_id, export_id=other_exp_id)
            assert fallback["numbers"]["source"] == "live"
            assert fallback["identity"]["export_id"] is None

    run(scenario())


# ── _DATASET_LAYOUT_DIRS guard for `.training_runs` ─────────────────────────


def test_filesystem_layout_guard_protects_training_runs_dir(tmp_path):
    assert TRAINING_RUNS_DIR in _DATASET_LAYOUT_DIRS

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("guard_training_dir")
            ds_other = await env.create_dataset("guard_training_other")
            runs_dir = Path(ds["folder_path"]) / TRAINING_RUNS_DIR
            runs_dir.mkdir(parents=True, exist_ok=True)
            (runs_dir / "keep.txt").write_text("ok", encoding="utf-8")

            resp = await env.client.post(
                f"{API}/filesystem/rename",
                json={"path": str(runs_dir), "new_name": "renamed_runs"},
            )
            assert resp.status_code == 409, resp.text
            assert ".training_runs/" in resp.json()["detail"]
            assert runs_dir.exists()

            # Finding 16: `/filesystem/move` must also refuse moving `.training_runs`.
            resp_move = await env.client.post(
                f"{API}/filesystem/move",
                json={"src": str(runs_dir), "dst_dir": str(Path(ds_other["folder_path"]))},
            )
            assert resp_move.status_code == 409, resp_move.text
            assert ".training_runs/" in resp_move.json()["detail"]
            assert (runs_dir / "keep.txt").is_file()

    run(scenario())


def test_stage_sync_samples_cleans_up_tmps_on_partial_failure(tmp_path, monkeypatch):
    """Finding 2: `stage_sync_samples` never touches existing files and cleans all `.tmp_*` on error."""
    datasets_root = tmp_path / "datasets"
    ds_dir = datasets_root / "ds1"
    samples_dir = ds_dir / TRAINING_RUNS_DIR / "run-stage" / "samples"
    samples_dir.mkdir(parents=True)
    existing = samples_dir / "step_000000100_000.png"
    existing.write_bytes(b"original-bytes")

    src1 = _write_rgb_image(tmp_path / "src" / "a.jpg")
    src2 = _write_rgb_image(tmp_path / "src" / "b.png")
    real_copy2 = shutil.copy2
    calls = 0

    def _fail_second(src, dst):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("disk read error on second sample")
        return real_copy2(src, dst)

    monkeypatch.setattr(training_storage.shutil, "copy2", _fail_second)
    with pytest.raises(OSError, match="disk read error"):
        training_storage.stage_sync_samples(
            ds_dir,
            "run-stage",
            [
                _SampleSpec(src1, 100, 0, "a.jpg"),
                _SampleSpec(src2, 200, 0, "b.png"),
            ],
            base_dir=datasets_root,
        )
    assert [p.name for p in samples_dir.iterdir()] == ["step_000000100_000.png"]
    assert existing.read_bytes() == b"original-bytes"
