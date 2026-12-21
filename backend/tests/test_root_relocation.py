"""Automatic dataset-path relocation (`services/root_relocation.py`).

`_take_backup` is always patched: the real one resolves the app's live database
file from `settings.database_url`, not the test's throwaway one.
"""
from __future__ import annotations

import os
import shutil
from datetime import datetime
from pathlib import Path

from backend.models import Dataset, Image, Video
from backend.models.versioning import DatasetVersion, VersionImageState
from backend.services import root_relocation
from backend.services.root_relocation import rebase_path, relocate_datasets_root
from backend.tests.conftest import api_env, run, upload_image

STAMP = datetime(2005, 6, 7, 8, 9, 10)


class _Backups:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> Path:
        self.calls += 1
        return Path("fake-relocate-backup.db")


# -- rebase_path -------------------------------------------------------------

OLD_ROOT = os.sep + os.path.join("old", "Crucible", "data", "datasets")
NEW_ROOT = os.sep + os.path.join("new", "Crucible", "data", "datasets")


def test_rebase_path_rewrites_prefix_and_respects_boundaries():
    src = os.path.join(OLD_ROOT, "ds1", "images", "pic.png")
    assert rebase_path(src, OLD_ROOT, NEW_ROOT) == os.path.join(NEW_ROOT, "ds1", "images", "pic.png")
    assert rebase_path(OLD_ROOT + "X" + os.sep + "ds1", OLD_ROOT, NEW_ROOT) is None
    assert rebase_path(OLD_ROOT, OLD_ROOT, NEW_ROOT) is None
    assert rebase_path("", OLD_ROOT, NEW_ROOT) is None
    assert rebase_path(None, OLD_ROOT, NEW_ROOT) is None


# -- helpers -----------------------------------------------------------------

async def _seed_dataset_with_media(env, name: str = "d") -> dict:
    ds = await env.create_dataset(name)
    img = await upload_image(env, ds["id"], "pic.png")
    ds_dir = Path(ds["folder_path"])
    (ds_dir / "videos" / "thumbnails").mkdir(parents=True, exist_ok=True)
    vid_file = ds_dir / "videos" / "clip.mp4"
    poster_file = ds_dir / "videos" / "thumbnails" / "clip.webp"
    vid_file.write_bytes(b"fake-mp4")
    poster_file.write_bytes(b"fake-webp")

    async with env.Session() as db:
        video = Video(
            dataset_id=ds["id"],
            filename="clip.mp4",
            original_filename="clip.mp4",
            file_path=str(vid_file),
            poster_path=str(poster_file),
        )
        version = DatasetVersion(dataset_id=ds["id"], name="snap1")
        db.add_all([video, version])
        await db.flush()
        state = VersionImageState(
            version_id=version.id,
            image_id=img["id"],
            filename="pic.png",
            file_path=str(ds_dir / "images" / "pic.png"),
        )
        db.add(state)
        await db.flush()

        ds_row = await db.get(Dataset, ds["id"])
        img_row = await db.get(Image, img["id"])
        ds_row.updated_at = STAMP
        img_row.updated_at = STAMP
        video.updated_at = STAMP
        await db.commit()
        return {
            "ds": ds["id"],
            "img": img["id"],
            "video": video.id,
            "state": state.id,
            "slug": ds_dir.name,
        }


async def _read_all_paths(env, ids: dict) -> dict:
    async with env.Session() as db:
        ds = await db.get(Dataset, ids["ds"])
        img = await db.get(Image, ids["img"])
        vid = await db.get(Video, ids["video"])
        st = await db.get(VersionImageState, ids["state"])
        return {
            "Dataset.folder_path": ds.folder_path,
            "Image.file_path": img.file_path,
            "Image.thumbnail_path": img.thumbnail_path,
            "Video.file_path": vid.file_path,
            "Video.poster_path": vid.poster_path,
            "VersionImageState.file_path": st.file_path,
        }


# -- relocate_datasets_root --------------------------------------------------

def test_relocate_rewrites_all_six_columns_and_preserves_updated_at(tmp_path, monkeypatch):
    backups = _Backups()
    monkeypatch.setattr(root_relocation, "_take_backup", backups)

    async def scenario():
        async with api_env(tmp_path) as env:
            ids = await _seed_dataset_with_media(env, "portraits")
            old_root = env.datasets_dir
            new_root = tmp_path / "moved_install" / "data" / "datasets"
            new_root.parent.mkdir(parents=True)
            shutil.move(str(old_root), str(new_root))

            async with env.Session() as db:
                changed = await relocate_datasets_root(db, new_root)
            assert changed == 6
            assert backups.calls == 1

            after = await _read_all_paths(env, ids)
            for key, value in after.items():
                assert value.startswith(str(new_root) + os.sep), f"{key} -> {value}"

            async with env.Session() as db:
                assert (await db.get(Dataset, ids["ds"])).updated_at == STAMP
                assert (await db.get(Image, ids["img"])).updated_at == STAMP
                assert (await db.get(Video, ids["video"])).updated_at == STAMP

            # Idempotent on second start: 0 updates, no second backup
            async with env.Session() as db:
                assert await relocate_datasets_root(db, new_root) == 0
            assert backups.calls == 1

    run(scenario())


def test_relocate_refuses_mixed_parent_roots(tmp_path, monkeypatch):
    backups = _Backups()
    monkeypatch.setattr(root_relocation, "_take_backup", backups)

    async def scenario():
        async with api_env(tmp_path) as env:
            await env.create_dataset("a")
            ds2 = await env.create_dataset("b")
            new_root = tmp_path / "moved" / "datasets"
            shutil.copytree(env.datasets_dir, new_root)
            async with env.Session() as db:
                (await db.get(Dataset, ds2["id"])).folder_path = str(tmp_path / "other_parent" / Path(ds2["folder_path"]).name)
                await db.commit()
            async with env.Session() as db:
                assert await relocate_datasets_root(db, new_root) == 0
            assert backups.calls == 0

    run(scenario())


def test_relocate_refuses_foreign_os_paths(tmp_path, monkeypatch):
    backups = _Backups()
    monkeypatch.setattr(root_relocation, "_take_backup", backups)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("a")
            new_root = tmp_path / "moved" / "datasets"
            shutil.copytree(env.datasets_dir, new_root)
            foreign = "/mnt/nas/datasets/a" if os.name == "nt" else r"D:\Crucible\data\datasets\a"
            async with env.Session() as db:
                (await db.get(Dataset, ds["id"])).folder_path = foreign
                await db.commit()
            async with env.Session() as db:
                assert await relocate_datasets_root(db, new_root) == 0
            assert backups.calls == 0

    run(scenario())


def test_relocate_skips_case_only_same_folder(tmp_path, monkeypatch):
    backups = _Backups()
    monkeypatch.setattr(root_relocation, "_take_backup", backups)
    monkeypatch.setattr(root_relocation, "_same_folder", lambda a, b: True)

    async def scenario():
        async with api_env(tmp_path) as env:
            await env.create_dataset("a")
            async with env.Session() as db:
                assert await relocate_datasets_root(db, Path(str(env.datasets_dir).swapcase())) == 0
            assert backups.calls == 0

    run(scenario())


def test_relocate_refuses_when_dataset_folder_or_images_dir_missing(tmp_path, monkeypatch):
    backups = _Backups()
    monkeypatch.setattr(root_relocation, "_take_backup", backups)

    async def scenario():
        async with api_env(tmp_path) as env:
            ids = await _seed_dataset_with_media(env, "ds")
            new_root = tmp_path / "moved" / "datasets"
            (new_root / ids["slug"]).mkdir(parents=True)  # missing images/ subdir
            async with env.Session() as db:
                assert await relocate_datasets_root(db, new_root) == 0
            assert backups.calls == 0

    run(scenario())


def test_relocate_refuses_unrelated_folder_with_same_slug(tmp_path, monkeypatch):
    backups = _Backups()
    monkeypatch.setattr(root_relocation, "_take_backup", backups)

    async def scenario():
        async with api_env(tmp_path) as env:
            ids = await _seed_dataset_with_media(env, "portraits")
            before = await _read_all_paths(env, ids)

            # Unrelated directory with the same dataset slug, but different image filenames
            unrelated = tmp_path / "other_install" / "datasets"
            (unrelated / ids["slug"] / "images").mkdir(parents=True)
            (unrelated / ids["slug"] / "images" / "completely_different.png").write_bytes(b"x")

            async with env.Session() as db:
                assert await relocate_datasets_root(db, unrelated) == 0
            assert backups.calls == 0
            assert await _read_all_paths(env, ids) == before

    run(scenario())


def test_relocate_tolerates_minor_missing_file_when_majority_match(tmp_path, monkeypatch):
    backups = _Backups()
    monkeypatch.setattr(root_relocation, "_take_backup", backups)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("mix")
            await upload_image(env, ds["id"], "one.png")
            await upload_image(env, ds["id"], "two.png")
            await upload_image(env, ds["id"], "three.png")
            slug = Path(ds["folder_path"]).name

            new_root = tmp_path / "moved" / "datasets"
            shutil.move(str(env.datasets_dir), str(new_root))
            # Delete 1 of 3 files outside the app (2/3 >= 50% still present)
            (new_root / slug / "images" / "three.png").unlink()

            async with env.Session() as db:
                changed = await relocate_datasets_root(db, new_root)
            assert changed and changed >= 4
            assert backups.calls == 1

    run(scenario())


def test_relocate_works_for_empty_dataset(tmp_path, monkeypatch):
    backups = _Backups()
    monkeypatch.setattr(root_relocation, "_take_backup", backups)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("empty_ds")
            new_root = tmp_path / "moved" / "datasets"
            shutil.move(str(env.datasets_dir), str(new_root))

            async with env.Session() as db:
                assert await relocate_datasets_root(db, new_root) == 1
            assert backups.calls == 1
            async with env.Session() as db:
                assert (await db.get(Dataset, ds["id"])).folder_path.startswith(str(new_root) + os.sep)

    run(scenario())


def test_relocate_declines_when_backup_fails(tmp_path, monkeypatch):
    def boom():
        raise OSError("disk full")

    monkeypatch.setattr(root_relocation, "_take_backup", boom)

    async def scenario():
        async with api_env(tmp_path) as env:
            ids = await _seed_dataset_with_media(env, "portraits")
            before = await _read_all_paths(env, ids)
            new_root = tmp_path / "moved" / "datasets"
            shutil.move(str(env.datasets_dir), str(new_root))

            async with env.Session() as db:
                assert await relocate_datasets_root(db, new_root) is None
            assert await _read_all_paths(env, ids) == before

    run(scenario())


def test_relocate_refuses_relative_target_root(tmp_path, monkeypatch):
    backups = _Backups()
    monkeypatch.setattr(root_relocation, "_take_backup", backups)

    async def scenario():
        async with api_env(tmp_path) as env:
            ids = await _seed_dataset_with_media(env, "portraits")
            before = await _read_all_paths(env, ids)
            async with env.Session() as db:
                assert await relocate_datasets_root(db, Path("data/datasets")) == 0
            assert backups.calls == 0
            assert await _read_all_paths(env, ids) == before

    run(scenario())


def test_relocate_refuses_empty_dataset_pointing_at_populated_folder(tmp_path, monkeypatch):
    backups = _Backups()
    monkeypatch.setattr(root_relocation, "_take_backup", backups)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("empty_ds")
            slug = Path(ds["folder_path"]).name
            other_root = tmp_path / "other_install" / "datasets"
            (other_root / slug / "images").mkdir(parents=True)
            (other_root / slug / "images" / "unrelated.png").write_bytes(b"img")

            async with env.Session() as db:
                assert await relocate_datasets_root(db, other_root) == 0
            assert backups.calls == 0

    run(scenario())


def test_rebase_path_handles_mixed_separators_on_windows():
    if os.altsep:
        mixed = OLD_ROOT.replace(os.sep, os.altsep) + "/ds1/images/pic.png"
        assert rebase_path(mixed, OLD_ROOT, NEW_ROOT) == os.path.join(NEW_ROOT, "ds1/images/pic.png")


def test_relocate_records_startup_warnings_on_declined_gates(tmp_path, monkeypatch):
    backups = _Backups()
    monkeypatch.setattr(root_relocation, "_take_backup", backups)

    async def scenario():
        async with api_env(tmp_path) as env:
            ids1 = await _seed_dataset_with_media(env, "Portraits")
            ds2 = await env.create_dataset("Empty One")
            ds3 = await env.create_dataset("Empty Two")
            slug2 = Path(ds2["folder_path"]).name
            slug3 = Path(ds3["folder_path"]).name

            # 1. Missing dataset folders (two missing) -> warning names both and expected path
            moved = tmp_path / "moved" / "datasets"
            shutil.copytree(env.datasets_dir, moved)
            shutil.rmtree(moved / slug2)
            shutil.rmtree(moved / slug3)

            warnings_missing: list[dict[str, str]] = []
            async with env.Session() as db:
                assert await relocate_datasets_root(db, moved, warnings_out=warnings_missing) == 0
            assert len(warnings_missing) == 1
            assert warnings_missing[0]["code"] == "relocation_skipped"
            assert "Empty One" in warnings_missing[0]["message"]
            assert "Empty Two" in warnings_missing[0]["message"]
            assert str(moved / slug2 / "images") in warnings_missing[0]["message"]

            # 2. Empty dataset pointing at populated folder -> warning names dataset & folder
            (moved / slug2 / "images").mkdir(parents=True)
            (moved / slug3 / "images").mkdir(parents=True)
            (moved / slug2 / "images" / "stray.png").write_bytes(b"x")
            warnings_pop: list[dict[str, str]] = []
            async with env.Session() as db:
                assert await relocate_datasets_root(db, moved, warnings_out=warnings_pop) == 0
            assert len(warnings_pop) == 1
            assert "Empty One" in warnings_pop[0]["message"]
            assert str(moved / slug2 / "images") in warnings_pop[0]["message"]

            # 3. Sampled files mismatch -> warning names dataset & match count
            (moved / slug2 / "images" / "stray.png").unlink()
            (moved / ids1["slug"] / "images" / "pic.png").unlink()
            (moved / ids1["slug"] / "videos" / "clip.mp4").unlink()
            warnings_mismatch: list[dict[str, str]] = []
            async with env.Session() as db:
                assert await relocate_datasets_root(db, moved, warnings_out=warnings_mismatch) == 0
            assert len(warnings_mismatch) == 1
            assert "Portraits" in warnings_mismatch[0]["message"]
            assert "0/2" in warnings_mismatch[0]["message"]

            # 4. Backup failure -> warning names backup failure
            shutil.rmtree(moved)
            shutil.copytree(env.datasets_dir, moved)
            monkeypatch.setattr(root_relocation, "_take_backup", lambda: (_ for _ in ()).throw(OSError("disk full")))
            warnings_bak: list[dict[str, str]] = []
            async with env.Session() as db:
                assert await relocate_datasets_root(db, moved, warnings_out=warnings_bak) is None
            assert len(warnings_bak) == 1
            assert "disk full" in warnings_bak[0]["message"]

            # 5. Healthy relocation produces no warnings
            monkeypatch.setattr(root_relocation, "_take_backup", backups)
            warnings_ok: list[dict[str, str]] = []
            async with env.Session() as db:
                changed = await relocate_datasets_root(db, moved, warnings_out=warnings_ok)
            assert changed and changed >= 6
            assert warnings_ok == []

    run(scenario())
