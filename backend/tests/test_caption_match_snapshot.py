"""A caption-check verdict travels with the caption and pixels it judged (M12 5b-1).

- `create_snapshot` records the five `caption_match_*` columns as one dict on
  `VersionImageState.caption_match` (`{}` for unchecked);
- `restore_snapshot` writes them back, after the caption whose listener re-derives
  `caption_hash`; a NULL mirror ("not recorded", a snapshot older than the column)
  leaves the verdict alone;
- the five are `_PIXEL_QUALIFIERS`, so a restore whose file write failed puts the
  pre-restore verdict back with the pixels it describes (PM-032's class);
- the diff compares verdict, model and log-odds, only when both sides recorded them;
- `duplicate_dataset`'s two branches and `batch_copy_dataset` carry them. Derivatives
  (crop, upscale, LUT, detection crop, inpaint) do not, deliberately.
"""
import inspect
import shutil
from datetime import datetime
from pathlib import Path

from sqlalchemy import select, update

from backend.models.image import Image
from backend.models.versioning import VersionImageState
from backend.routers import images as images_router
from backend.services import dataset_service, version_service
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image, wait_for_job

COLS = ("caption_match_logodds", "caption_match_verdict", "caption_match_model",
        "caption_match_hash", "caption_match_at")
AT = datetime(2026, 12, 7, 12, 0)


async def _mode(env, mode="manual"):
    r = await env.client.patch(f"{API}/settings/thresholds", json={"versioning_mode": mode})
    assert r.status_code == 200, r.text


async def _caption(env, img_id, text):
    r = await env.client.put(f"{API}/captions/image/{img_id}", json={"caption_text": text})
    assert r.status_code == 200, r.text


async def _verdict(env, img_id, verdict="no", logodds=-2.0, model="fake-vision · off · 768"):
    async with env.Session() as db:
        img = await db.get(Image, img_id)
        img.caption_match_verdict = verdict
        img.caption_match_logodds = logodds
        img.caption_match_model = model
        img.caption_match_hash = img.caption_hash
        img.caption_match_at = AT
        await db.commit()


async def _row(env, img_id) -> Image:
    async with env.Session() as db:
        return await db.get(Image, img_id)


async def _snapshot(env, ds_id, name):
    async with env.Session() as db:
        return (await version_service.create_snapshot(db, ds_id, name, "")).id


async def _restore(env, ds_id, vid, **kw):
    kw.setdefault("pre_restore_snapshot", False)
    async with env.Session() as db:
        return await version_service.restore_snapshot(db, ds_id, vid, **kw)


async def _diff(env, ds_id, a, b):
    r = await env.client.get(f"{API}/datasets/{ds_id}/versions/diff", params={"v1": a, "v2": b})
    assert r.status_code == 200, r.text
    return r.json()


async def _checked_image(env, ds_id, name="a.png", **verdict):
    img = (await upload_image(env, ds_id, name, png_bytes((200, 10, 10), size=(100, 80))))["id"]
    await _caption(env, img, "a red square")
    await _verdict(env, img, **verdict)
    return img


# ── snapshot and restore ─────────────────────────────────────────────────────


def test_a_restore_brings_the_verdict_back(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            await _mode(env)
            ds = (await env.create_dataset("d"))["id"]
            img = await _checked_image(env, ds, verdict="no", logodds=-2.5)
            vid = await _snapshot(env, ds, "v1")
            async with env.Session() as db:
                state = (await db.execute(
                    select(VersionImageState).where(VersionImageState.version_id == vid)
                )).scalar_one()
            assert state.caption_match["verdict"] == "no"
            assert state.caption_match["at"] == AT.isoformat()

            await _verdict(env, img, "yes", 4.0, model="other")
            await _restore(env, ds, vid)
            row = await _row(env, img)
            assert (row.caption_match_verdict, row.caption_match_logodds) == ("no", -2.5)
            assert row.caption_match_model == "fake-vision · off · 768"
            assert row.caption_match_at == AT
            assert row.caption_match_hash == row.caption_hash  # current, not stale
    run(scenario())


def test_an_unchecked_snapshot_restores_as_unchecked(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            await _mode(env)
            ds = (await env.create_dataset("d"))["id"]
            img = (await upload_image(env, ds, "a.png"))["id"]
            await _caption(env, img, "a cat")
            vid = await _snapshot(env, ds, "v1")
            await _verdict(env, img, "no")
            await _restore(env, ds, vid)
            row = await _row(env, img)
            assert all(getattr(row, c) is None for c in COLS)
    run(scenario())


def test_a_snapshot_that_never_recorded_it_leaves_the_verdict_alone(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            await _mode(env)
            ds = (await env.create_dataset("d"))["id"]
            img = (await upload_image(env, ds, "a.png"))["id"]
            await _caption(env, img, "a cat")
            vid = await _snapshot(env, ds, "v1")
            async with env.Session() as db:
                await db.execute(
                    update(VersionImageState).where(VersionImageState.version_id == vid)
                    .values(caption_match=None)
                )
                await db.commit()
            await _verdict(env, img, "yes", 1.5)
            await _restore(env, ds, vid)
            row = await _row(env, img)
            assert (row.caption_match_verdict, row.caption_match_logodds) == ("yes", 1.5)
            assert row.caption_match_hash == row.caption_hash
    run(scenario())


def test_restored_pixels_under_an_unrecorded_verdict_make_it_stale(tmp_path):
    """Same caption, other pixels: a NULL mirror leaves the live verdict, which was
    given on the pixels the restore just replaced (the Opus review of 5b-1)."""
    async def scenario():
        async with api_env(tmp_path) as env:
            await _mode(env)
            ds = (await env.create_dataset("d"))["id"]
            img = (await upload_image(env, ds, "a.png", png_bytes((200, 10, 10), size=(100, 80))))["id"]
            await _caption(env, img, "a red square")
            vid = await _snapshot(env, ds, "orig")
            async with env.Session() as db:
                await db.execute(
                    update(VersionImageState).where(VersionImageState.version_id == vid)
                    .values(caption_match=None)
                )
                await db.commit()
            r = await env.client.post(
                f"{API}/images/{img}/crop",
                json={"x": 10, "y": 8, "width": 50, "height": 40, "replace": True},
            )
            assert r.status_code == 200, r.text
            await _verdict(env, img, "no", -1.0, model="on-the-crop")

            res = await _restore(env, ds, vid)
            assert res["files_restored"] == 1
            row = await _row(env, img)
            assert (row.width, row.height) == (100, 80)
            assert row.caption_match_verdict == "no"
            assert row.caption_match_hash is None  # stale: judged other pixels
    run(scenario())


def _fail_object_copies(monkeypatch):
    """Break the object → temp copy, as test_detections_snapshot does."""
    real = shutil.copy2
    hits = {"n": 0}

    def selective(src, dst, *a, **k):
        if "/.versions/objects/" in Path(src).as_posix() and Path(dst).name.startswith(".tmp-"):
            hits["n"] += 1
            Path(dst).write_bytes(b"partial")
            raise OSError("injected object copy failure")
        return real(src, dst, *a, **k)

    monkeypatch.setattr(version_service.shutil, "copy2", selective)
    return hits


def test_a_failed_content_write_keeps_the_verdict_with_its_pixels(tmp_path, monkeypatch):
    """The cropped pixels survive the failed write, so the verdict given on them (none:
    the crop made it stale) stays; the snapshot's verdict, given on the uncropped
    pixels, must not come back over them."""
    async def scenario():
        async with api_env(tmp_path) as env:
            await _mode(env)
            ds = (await env.create_dataset("d"))["id"]
            img = await _checked_image(env, ds, verdict="no", logodds=-2.5)
            vid = await _snapshot(env, ds, "orig")
            r = await env.client.post(
                f"{API}/images/{img}/crop",
                json={"x": 10, "y": 8, "width": 50, "height": 40, "replace": True},
            )
            assert r.status_code == 200, r.text
            await _verdict(env, img, "yes", 3.0, model="after-crop")

            hits = _fail_object_copies(monkeypatch)
            res = await _restore(env, ds, vid)
            assert hits["n"] == 1 and res["files_failed"] == 1
            row = await _row(env, img)
            assert (row.caption_match_verdict, row.caption_match_model) == ("yes", "after-crop")
            assert row.caption_match_logodds == 3.0
    run(scenario())


# ── the diff ─────────────────────────────────────────────────────────────────


def test_the_diff_shows_a_changed_verdict_as_a_summary(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = (await env.create_dataset("d"))["id"]
            img = (await upload_image(env, ds, "a.png"))["id"]
            await _caption(env, img, "a cat")
            a = await _snapshot(env, ds, "v1")
            await _verdict(env, img, "no", -2.25, model="m")
            b = await _snapshot(env, ds, "v2")
            change = (await _diff(env, ds, a, b))["modified"][0]["changes"]["caption_match"]
            assert change == {"from": "unchecked", "to": "no -2.25 · m"}
    run(scenario())


def test_a_re_check_with_the_same_answer_is_no_diff_row(tmp_path):
    """The hash and the time are mirrored, not diffed."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = (await env.create_dataset("d"))["id"]
            img = (await upload_image(env, ds, "a.png"))["id"]
            await _caption(env, img, "a cat")
            await _verdict(env, img, "no", -2.0)
            a = await _snapshot(env, ds, "v1")
            async with env.Session() as db:
                row = await db.get(Image, img)
                row.caption_match_at = datetime(2026, 12, 8)
                row.caption_match_hash = None
                await db.commit()
            b = await _snapshot(env, ds, "v2")
            assert (await _diff(env, ds, a, b))["summary"]["modified"] == 0
    run(scenario())


def test_null_against_a_dict_is_no_diff_row(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = (await env.create_dataset("d"))["id"]
            img = (await upload_image(env, ds, "a.png"))["id"]
            await _caption(env, img, "a cat")
            a = await _snapshot(env, ds, "v1")
            async with env.Session() as db:
                await db.execute(
                    update(VersionImageState).where(VersionImageState.version_id == a)
                    .values(caption_match=None)
                )
                await db.commit()
            await _verdict(env, img, "no")
            b = await _snapshot(env, ds, "v2")
            assert (await _diff(env, ds, a, b))["summary"]["modified"] == 0
    run(scenario())


# ── the rebuild paths ────────────────────────────────────────────────────────


def test_every_rebuild_site_carries_the_columns():
    """Read from the source, so the *next* rebuild that drops one fails CI."""
    dup = inspect.getsource(dataset_service.duplicate_dataset)
    copy = inspect.getsource(images_router.batch_copy_dataset)
    for src, where in ((dup, "duplicate_dataset (on-disk branch)"), (copy, "batch_copy_dataset")):
        for c in COLS:
            assert f"Image.{c}" in src, f"{where} does not select {c}"
            assert f"{c}=row.{c}" in src, f"{where} does not carry {c}"
    assert "**caption_match_columns(state.caption_match)" in dup, "snapshot branch"
    assert "caption_match=caption_match_mirror(img)" in inspect.getsource(version_service.create_snapshot)
    assert "caption_match_columns(state.caption_match)" in inspect.getsource(version_service.restore_snapshot)


def test_a_cross_dataset_copy_carries_the_verdict(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            src = (await env.create_dataset("src"))["id"]
            dest = (await env.create_dataset("dest"))["id"]
            img = await _checked_image(env, src, verdict="no", logodds=-1.0)
            r = await env.client.post(
                f"{API}/images/batch/copy-dataset",
                json={"image_ids": [img], "target_dataset_id": dest, "subfolder": ""},
            )
            assert r.status_code == 200, r.text
            async with env.Session() as db:
                copy = (await db.execute(select(Image).where(Image.dataset_id == dest))).scalar_one()
            assert (copy.caption_match_verdict, copy.caption_match_logodds) == ("no", -1.0)
            assert copy.caption_match_hash == copy.caption_hash  # still current
    run(scenario())


def test_both_duplicate_branches_carry_the_verdict(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            await _mode(env)
            src = (await env.create_dataset("src"))["id"]
            await _checked_image(env, src, verdict="no", logodds=-1.0)

            r = await env.client.post(f"{API}/datasets/{src}/duplicate", json={"new_name": "copy"})
            assert r.status_code in (200, 202), r.text
            assert (await wait_for_job(env, r.json()["job_id"], timeout=60))["status"] == "completed"
            async with env.Session() as db:
                copy = (await db.execute(select(Image).where(Image.dataset_id != src))).scalars().one()
            assert (copy.caption_match_verdict, copy.caption_match_at) == ("no", AT)
            assert copy.caption_match_hash == copy.caption_hash

            vid = await _snapshot(env, src, "v1")
            r = await env.client.post(
                f"{API}/datasets/{src}/duplicate",
                json={"new_name": "from-snapshot", "version_id": vid},
            )
            assert r.status_code in (200, 202), r.text
            assert (await wait_for_job(env, r.json()["job_id"], timeout=60))["status"] == "completed"
            async with env.Session() as db:
                snap = (await db.execute(select(Image).where(
                    Image.dataset_id.notin_([src, copy.dataset_id])
                ))).scalars().one()
            assert (snap.caption_match_verdict, snap.caption_match_logodds) == ("no", -1.0)
            assert snap.caption_match_at == AT
            assert snap.caption_match_hash == snap.caption_hash
    run(scenario())
