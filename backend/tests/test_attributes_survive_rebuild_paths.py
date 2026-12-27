"""First-class dataset attributes survive every rebuild, snapshot/restore, cross-dataset,
and same-dataset derivative path (M13 Phase 3).

Mirrors `test_labels_survive_rebuild_paths.py` and `test_detections_snapshot.py`:
- Structural AST guards pin every rebuild site and derivative site so attribute handling
  cannot be quietly deleted from one branch.
- Behavioural tests exercise `Image.pixel_tag` rotation inside `record_in_place`,
  nullable `VersionImageState.attributes` (NULL = pre-Phase-3 snapshot), Pass 3b
  failed-content reconcile (PM-032), PM-029 multi-source axis merge + kind conflict
  handling on `batch_move_dataset`/`batch_copy_dataset`, `duplicate_dataset` (both
  Step 2A on-disk and Step 2B from snapshot), and stale-on-copy same-dataset derivatives.
"""
import ast
import inspect
import logging
import textwrap
from pathlib import Path

from sqlalchemy import select, update

from backend.models import AttributeAxis, Dataset, Image, ImageAttribute
from backend.models.versioning import VersionImageState
from backend.routers import detection as detection_router
from backend.routers import images as images_router
from backend.routers import inpaint as inpaint_router
from backend.services import dataset_service, image_edit_job, version_service
from backend.tests.conftest import API, api_env, run, upload_image
from backend.utils import record_in_place

ATTR_HELPERS = (
    "attributes_by_image",
    "set_attributes_from_snapshot",
    "merge_and_remap_attributes_for_move",
    "copy_attributes_cross_dataset",
    "clone_dataset_axes_and_attributes",
    "clone_axes_and_restore_snapshot_attributes",
    "copy_attributes_to_derivatives",
)


def _attr_constructs(func) -> list[str]:
    tree = ast.parse(textwrap.dedent(inspect.getsource(func)))
    found: list[str] = []
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call):
            continue
        name = getattr(n.func, "id", None) or getattr(n.func, "attr", None)
        if name in ATTR_HELPERS:
            found.append(name)
        for kw in n.keywords:
            if kw.arg == "attributes":
                found.append("attributes=")
    return found


REBUILD_SITES = {
    "duplicate_dataset (Step 2A, on-disk)": (
        dataset_service.duplicate_dataset, "clone_dataset_axes_and_attributes"
    ),
    "duplicate_dataset (Step 2B, snapshot)": (
        dataset_service.duplicate_dataset, "clone_axes_and_restore_snapshot_attributes"
    ),
    "batch_move_dataset": (
        images_router.batch_move_dataset, "merge_and_remap_attributes_for_move"
    ),
    "batch_copy_dataset": (
        images_router.batch_copy_dataset, "copy_attributes_cross_dataset"
    ),
    "create_snapshot": (version_service.create_snapshot, "attributes="),
    "restore_snapshot": (version_service.restore_snapshot, "set_attributes_from_snapshot"),
}


def test_every_rebuild_path_carries_attributes():
    for site, (func, construct) in REBUILD_SITES.items():
        assert construct in _attr_constructs(func), (
            f"{site} no longer carries attributes: {func.__name__} has no {construct}"
        )


def test_every_same_dataset_derivative_carries_attributes():
    sites = [
        ("images.crop", images_router.crop, 2),
        ("image_edit_job._edit_loop (upscale, LUT)", image_edit_job._edit_loop, 1),
        ("detection.crop_to_detection", detection_router.crop_to_detection, 1),
        ("inpaint.run_inpaint", inpaint_router.run_inpaint, 1),
    ]
    for name, func, expected in sites:
        calls = [c for c in _attr_constructs(func) if c == "copy_attributes_to_derivatives"]
        assert len(calls) == expected, (
            f"{name} makes {expected} derivative(s) but calls copy_attributes_to_derivatives {len(calls)} time(s)"
        )


def test_mirror_columns_and_diff_contract():
    cols = {c.key for c in VersionImageState.__table__.columns}
    assert "pixel_tag" in cols
    assert "attributes" in cols
    # Nullable with no server default so pre-Phase-3 snapshots read as "not recorded".
    assert VersionImageState.__table__.c.attributes.nullable is True
    assert VersionImageState.__table__.c.attributes.server_default is None
    assert "pixel_tag" in version_service._PIXEL_QUALIFIERS
    # `attributes` is diffed; `pixel_tag` is mirrored but deliberately not diffed.
    diff_cols = {c.key for c in version_service._DIFF_COLS}
    assert "attributes" in diff_cols
    assert "attributes" in version_service._DIFF_COMPARE_FIELDS
    assert "attributes" not in version_service._HEAVY_DIFF_FIELDS
    assert "pixel_tag" not in version_service._DIFF_COMPARE_FIELDS
    # `image_attributes` carries no `dataset_id` column (ImageLabel pattern).
    assert "dataset_id" not in {c.key for c in ImageAttribute.__table__.columns}


# ── Helpers ───────────────────────────────────────────────────────────────────


async def _create_axis(env, ds_id: str, key: str, kind: str = "single", values=None) -> dict:
    values = values or [
        {"key": "character", "label": "Character", "desc": ""},
        {"key": "scenery", "label": "Scenery", "desc": ""},
    ]
    r = await env.client.post(
        f"{API}/datasets/{ds_id}/attributes/axes",
        json={"key": key, "display_name": key.replace("_", " ").title(), "kind": kind, "allowed_values": values},
    )
    assert r.status_code == 201, r.text
    return r.json()


async def _assign(env, ds_id: str, axis_id: str, image_ids: list[str], set_values: list[str]):
    r = await env.client.post(
        f"{API}/datasets/{ds_id}/attributes/assign",
        json={"image_ids": image_ids, "axis_id": axis_id, "set_values": set_values},
    )
    assert r.status_code == 200, r.text


async def _img_attrs(env, image_id: str) -> dict:
    r = await env.client.get(f"{API}/images/{image_id}")
    assert r.status_code == 200, r.text
    return r.json()["attributes"]


# ── Behavioural round-trips ───────────────────────────────────────────────────


def test_record_in_place_rotates_pixel_tag_and_marks_attributes_stale(tmp_path):
    async def scenario():
        async with api_env(tmp_path, foreign_keys=True) as env:
            ds = await env.create_dataset("d-stale")
            img_id = (await upload_image(env, ds["id"], "a.png"))["id"]
            ax = await _create_axis(env, ds["id"], "subject_type")
            await _assign(env, ds["id"], ax["id"], [img_id], ["character"])

            attrs = await _img_attrs(env, img_id)
            assert attrs["subject_type"][0]["stale"] is False

            async with env.Session() as db:
                row = await db.get(Image, img_id)
                old_tag = row.pixel_tag
                record_in_place(row, "crop", w=10, h=10)
                assert row.pixel_tag != old_tag
                await db.commit()

            attrs_after = await _img_attrs(env, img_id)
            assert attrs_after["subject_type"][0]["value_key"] == "character"
            assert attrs_after["subject_type"][0]["stale"] is True

            stale_ids = (await env.client.get(
                f"{API}/images/ids", params={"dataset_id": ds["id"], "attr_stale": "true"}
            )).json()["ids"]
            assert stale_ids == [img_id]

    run(scenario())


def test_snapshot_diff_and_restore_roundtrip_plus_null_preservation(tmp_path):
    async def scenario():
        async with api_env(tmp_path, foreign_keys=True) as env:
            ds = await env.create_dataset("d-snap")
            img_id = (await upload_image(env, ds["id"], "a.png"))["id"]
            ax = await _create_axis(env, ds["id"], "subject_type")
            await _assign(env, ds["id"], ax["id"], [img_id], ["character"])

            async with env.Session() as db:
                v1 = await version_service.create_snapshot(db, ds["id"], "v1", "")

            await _assign(env, ds["id"], ax["id"], [img_id], ["scenery"])

            # Live diff detects the attribute change cleanly.
            async with env.Session() as db:
                live_diff = await version_service.diff_version_to_live(db, ds["id"], v1.id)
            assert live_diff["summary"]["modified"] == 1
            assert live_diff["modified"][0]["changes"]["attributes"] == {
                "from": "subject_type: character",
                "to": "subject_type: scenery",
            }

            async with env.Session() as db:
                v2 = await version_service.create_snapshot(db, ds["id"], "v2", "")

            snap_diff = (await env.client.get(
                f"{API}/datasets/{ds['id']}/versions/diff", params={"v1": v1.id, "v2": v2.id}
            )).json()
            assert snap_diff["modified"][0]["changes"]["attributes"] == {
                "from": "subject_type: character",
                "to": "subject_type: scenery",
            }

            # Restore v1 brings back `character`.
            async with env.Session() as db:
                await version_service.restore_snapshot(db, ds["id"], v1.id, pre_restore_snapshot=False)
            assert (await _img_attrs(env, img_id))["subject_type"][0]["value_key"] == "character"

            # Pre-Phase-3 snapshot (`VersionImageState.attributes IS NULL`) leaves live attributes alone
            # AND preserves `pixel_tag` when on-disk bytes did not change (no false staleness).
            await _assign(env, ds["id"], ax["id"], [img_id], ["scenery"])
            async with env.Session() as db:
                await db.execute(
                    update(VersionImageState)
                    .where(VersionImageState.version_id == v1.id)
                    .values(attributes=None, pixel_tag=None)
                )
                await db.commit()
                await version_service.restore_snapshot(db, ds["id"], v1.id, pre_restore_snapshot=False)
            pre_p3_attrs = await _img_attrs(env, img_id)
            assert pre_p3_attrs["subject_type"][0]["value_key"] == "scenery"
            assert pre_p3_attrs["subject_type"][0]["stale"] is False
            assert pre_p3_attrs["subject_type"][0]["updated_at"].endswith("+00:00")

            # Restoring a snapshot naming a deleted axis drops it cleanly without FK failure.
            assert (await env.client.delete(f"{API}/datasets/{ds['id']}/attributes/axes/{ax['id']}")).status_code == 204
            async with env.Session() as db:
                await version_service.restore_snapshot(db, ds["id"], v2.id, pre_restore_snapshot=False)
            assert await _img_attrs(env, img_id) == {}

    run(scenario())


def test_restore_pass3b_reconciles_attributes_on_failed_content_write(tmp_path):
    """PM-032: when a restore's content write fails, Pass 3b puts back `pre_attributes` and
    `pre_pixel["pixel_tag"]` so attributes match the surviving pixels on disk."""
    async def scenario():
        async with api_env(tmp_path, foreign_keys=True) as env:
            ds = await env.create_dataset("d-p3b")
            img_id = (await upload_image(env, ds["id"], "a.png"))["id"]
            ax = await _create_axis(env, ds["id"], "subject_type")
            await _assign(env, ds["id"], ax["id"], [img_id], ["character"])

            # Take a manual snapshot so `file_hash` is recorded in the object store.
            r_mode = await env.client.patch(
                f"{API}/settings/thresholds", json={"versioning_mode": "manual"}
            )
            assert r_mode.status_code == 200, r_mode.text
            async with env.Session() as db:
                v1 = await version_service.create_snapshot(db, ds["id"], "v1", "")

            # Mutate pixels on disk + rotate pixel_tag + re-tag as `scenery`.
            async with env.Session() as db:
                row = await db.get(Image, img_id)
                Path(row.file_path).write_bytes(Path(row.file_path).read_bytes() + b"modified")
                record_in_place(row, "crop", w=8, h=8)
                new_tag = row.pixel_tag
                await db.commit()
            await _assign(env, ds["id"], ax["id"], [img_id], ["scenery"])

            # Delete the backed-up object so Pass 3's content write fails (`files_unavailable`).
            async with env.Session() as db:
                st = (await db.execute(
                    select(VersionImageState).where(VersionImageState.version_id == v1.id)
                )).scalar_one()
                obj_path = version_service._object_store_path(ds["folder_path"], st.file_hash)
                obj_path.unlink()
                res = await version_service.restore_snapshot(
                    db, ds["id"], v1.id, pre_restore_snapshot=False
                )
            assert res["files_unavailable"] == 1
            attrs = await _img_attrs(env, img_id)
            # Reconciled back to pre-restore attributes & pixel_tag (still fresh!).
            assert attrs["subject_type"][0]["value_key"] == "scenery"
            assert attrs["subject_type"][0]["stale"] is False
            async with env.Session() as db:
                row = await db.get(Image, img_id)
                assert row.pixel_tag == new_tag

    run(scenario())


def test_cross_dataset_move_and_copy_merge_axes_and_surface_kind_conflicts(tmp_path):
    """PM-029 multi-source move/copy merges matching axes, unions new values, remaps
    `axis_id` cleanly, and skips conflicting `single` vs `multi` axes with warnings."""
    async def scenario():
        async with api_env(tmp_path, foreign_keys=True) as env:
            src1 = await env.create_dataset("src1")
            src2 = await env.create_dataset("src2")
            dst = await env.create_dataset("dst")

            img1 = (await upload_image(env, src1["id"], "a.png"))["id"]
            img2 = (await upload_image(env, src2["id"], "b.png"))["id"]

            # src1 has `subject_type` (single: character/prop) + `mood` (single: calm)
            ax_s1_subj = await _create_axis(env, src1["id"], "subject_type", "single", [
                {"key": "character", "label": "Character", "desc": ""},
                {"key": "prop", "label": "Prop", "desc": ""},
            ])
            ax_s1_mood = await _create_axis(env, src1["id"], "mood", "single", [
                {"key": "calm", "label": "Calm", "desc": ""},
            ])
            await _assign(env, src1["id"], ax_s1_subj["id"], [img1], ["prop"])
            await _assign(env, src1["id"], ax_s1_mood["id"], [img1], ["calm"])

            # src2 has `subject_type` (single: scenery)
            ax_s2_subj = await _create_axis(env, src2["id"], "subject_type", "single", [
                {"key": "scenery", "label": "Scenery", "desc": ""},
            ])
            await _assign(env, src2["id"], ax_s2_subj["id"], [img2], ["scenery"])

            # dst already has `subject_type` (single: character) AND `mood` (MULTI — conflict!)
            await _create_axis(env, dst["id"], "subject_type", "single", [
                {"key": "character", "label": "Character", "desc": ""},
            ])
            await _create_axis(env, dst["id"], "mood", "multi", [
                {"key": "calm", "label": "Calm", "desc": ""},
            ])

            # Copy first from both sources at once.
            rc = await env.client.post(
                f"{API}/images/batch/copy-dataset",
                json={"image_ids": [img1, img2], "target_dataset_id": dst["id"], "subfolder": ""},
            )
            assert rc.status_code == 200, rc.text
            body_c = rc.json()
            assert body_c["copied"] == 2
            assert any("mood" in w for w in body_c["attribute_conflicts"])

            dst_imgs = (await env.client.get(f"{API}/images/", params={"dataset_id": dst["id"]})).json()
            assert len(dst_imgs) == 2
            got_subj = sorted(row["attr_summary"]["subject_type"][0] for row in dst_imgs)
            assert got_subj == ["prop", "scenery"]
            assert all("mood" not in row["attr_summary"] for row in dst_imgs)

            # Now move both originals into dst too.
            rm = await env.client.post(
                f"{API}/images/batch/move-dataset",
                json={"image_ids": [img1, img2], "target_dataset_id": dst["id"], "subfolder": "moved"},
            )
            assert rm.status_code == 200, rm.text
            body_m = rm.json()
            assert body_m["moved"] == 2
            assert any("mood" in w for w in body_m["attribute_conflicts"])

            # Verify moved images point ONLY at dst's axes (zero foreign-dataset axis_ids).
            async with env.Session() as db:
                bad_rows = (await db.execute(
                    select(ImageAttribute.id)
                    .join(AttributeAxis, AttributeAxis.id == ImageAttribute.axis_id)
                    .where(
                        ImageAttribute.image_id.in_([img1, img2]),
                        AttributeAxis.dataset_id != dst["id"],
                    )
                )).all()
                assert bad_rows == []
            assert (await _img_attrs(env, img1))["subject_type"][0]["value_key"] == "prop"
            assert "mood" not in (await _img_attrs(env, img1))
            assert (await _img_attrs(env, img2))["subject_type"][0]["value_key"] == "scenery"

    run(scenario())


def test_duplicate_dataset_on_disk_and_from_snapshot_carries_attributes(tmp_path):
    async def scenario():
        async with api_env(tmp_path, foreign_keys=True) as env:
            src = await env.create_dataset("dup-src")
            img_id = (await upload_image(env, src["id"], "a.png"))["id"]
            ax = await _create_axis(env, src["id"], "subject_type")
            await _assign(env, src["id"], ax["id"], [img_id], ["character"])

            async with env.Session() as db:
                v1 = await version_service.create_snapshot(db, src["id"], "v1", "")

            # Change live to `scenery` so on-disk duplicate != snapshot duplicate!
            await _assign(env, src["id"], ax["id"], [img_id], ["scenery"])

            async with env.Session() as db:
                src_ds = await db.get(Dataset, src["id"])
                res_disk = await dataset_service.duplicate_dataset(
                    db, src_ds, "dup-disk", job_id="j-disk"
                )
                res_snap = await dataset_service.duplicate_dataset(
                    db, src_ds, "dup-snap", source_version_id=v1.id, job_id="j-snap"
                )

            disk_imgs = (await env.client.get(
                f"{API}/images/", params={"dataset_id": res_disk["dataset_id"]}
            )).json()
            assert disk_imgs[0]["attr_summary"] == {"subject_type": ["scenery"]}

            snap_imgs = (await env.client.get(
                f"{API}/images/", params={"dataset_id": res_snap["dataset_id"]}
            )).json()
            assert snap_imgs[0]["attr_summary"] == {"subject_type": ["character"]}

    run(scenario())


def test_copy_mode_crop_derivative_copies_attributes_as_stale(tmp_path):
    async def scenario():
        async with api_env(tmp_path, foreign_keys=True) as env:
            ds = await env.create_dataset("crop-deriv")
            img_id = (await upload_image(env, ds["id"], "a.png"))["id"]
            ax = await _create_axis(env, ds["id"], "subject_type")
            await _assign(env, ds["id"], ax["id"], [img_id], ["character"])

            rc = await env.client.post(
                f"{API}/images/{img_id}/crop",
                json={"x": 0, "y": 0, "width": 8, "height": 8, "replace": False},
            )
            assert rc.status_code == 200, rc.text
            child_id = rc.json()["id"]

            parent_attrs = await _img_attrs(env, img_id)
            child_attrs = await _img_attrs(env, child_id)
            assert parent_attrs["subject_type"][0]["stale"] is False
            assert child_attrs["subject_type"][0]["value_key"] == "character"
            assert child_attrs["subject_type"][0]["stale"] is True

    run(scenario())


def test_copy_and_duplicate_keep_tags_fresh_for_tagged_and_null_pixel_tag(tmp_path):
    """Finding 1 + rebuild-path staleness gap: copy-dataset, duplicate from disk, and
    duplicate from snapshot must keep copied tags fresh (`stale=False`) for both
    post-migration images (non-NULL `pixel_tag`) and pre-migration images (`pixel_tag=None`),
    while copy-mode derivatives of a pre-migration image still mark tags stale."""
    async def scenario():
        async with api_env(tmp_path, foreign_keys=True) as env:
            src = await env.create_dataset("fresh-src")
            img_tagged = (await upload_image(env, src["id"], "tagged.png"))["id"]
            img_legacy = (await upload_image(env, src["id"], "legacy.png"))["id"]
            async with env.Session() as db:
                await db.execute(
                    update(Image).where(Image.id == img_legacy).values(pixel_tag=None)
                )
                await db.commit()

            ax = await _create_axis(env, src["id"], "subject_type")
            await _assign(env, src["id"], ax["id"], [img_tagged, img_legacy], ["character"])

            async def _all_stale_flags(dataset_id: str) -> list[bool]:
                rows = (await env.client.get(f"{API}/images/", params={"dataset_id": dataset_id})).json()
                flags: list[bool] = []
                for row in rows:
                    attrs = await _img_attrs(env, row["id"])
                    flags.extend(e["stale"] for entries in attrs.values() for e in entries)
                return flags

            assert await _all_stale_flags(src["id"]) == [False, False]

            # 1. Cross-dataset copy
            dst = await env.create_dataset("fresh-copy-dst")
            rc = await env.client.post(
                f"{API}/images/batch/copy-dataset",
                json={"image_ids": [img_tagged, img_legacy], "target_dataset_id": dst["id"], "subfolder": ""},
            )
            assert rc.status_code == 200, rc.text
            assert await _all_stale_flags(dst["id"]) == [False, False]
            assert (await env.client.get(
                f"{API}/images/ids", params={"dataset_id": dst["id"], "attr_stale": "true"}
            )).json()["ids"] == []

            # 2. Duplicate from disk
            async with env.Session() as db:
                src_ds = await db.get(Dataset, src["id"])
                res_disk = await dataset_service.duplicate_dataset(
                    db, src_ds, "fresh-dup-disk", job_id="j-fresh-disk"
                )
            assert await _all_stale_flags(res_disk["dataset_id"]) == [False, False]

            # 3. Duplicate from snapshot
            async with env.Session() as db:
                ver = await version_service.create_snapshot(db, src["id"], "v1", "")
                src_ds = await db.get(Dataset, src["id"])
                res_snap = await dataset_service.duplicate_dataset(
                    db, src_ds, "fresh-dup-snap", source_version_id=ver.id, job_id="j-fresh-snap"
                )
            assert await _all_stale_flags(res_snap["dataset_id"]) == [False, False]

            # 4. Copy-mode derivative of a pre-migration (NULL pixel_tag) image still gets a
            # fresh default pixel_tag and marks its copied attributes stale.
            r_crop = await env.client.post(
                f"{API}/images/{img_legacy}/crop",
                json={"x": 0, "y": 0, "width": 8, "height": 8, "replace": False},
            )
            assert r_crop.status_code == 200, r_crop.text
            child_attrs = await _img_attrs(env, r_crop.json()["id"])
            assert child_attrs["subject_type"][0]["stale"] is True

    run(scenario())


def test_restore_after_crop_freshness_normal_and_pre_phase3_snapshot(tmp_path):
    """Restore staleness gap: cropping in place rotates `pixel_tag`, then restoring a
    normal snapshot restores both `pixel_tag` and attributes (`stale=False`), whereas
    restoring a pre-Phase-3 snapshot (`attributes=None`) over replaced pixels rotates
    `pixel_tag` in `_forget_unrecorded_verdict` so live attributes become `stale=True`."""
    async def scenario():
        async with api_env(tmp_path, foreign_keys=True) as env:
            ds = await env.create_dataset("restore-stale-gap")
            img_id = (await upload_image(env, ds["id"], "a.png"))["id"]
            ax = await _create_axis(env, ds["id"], "subject_type")
            await _assign(env, ds["id"], ax["id"], [img_id], ["character"])

            # Manual mode so snapshots store file hashes in the object store.
            assert (await env.client.patch(
                f"{API}/settings/thresholds", json={"versioning_mode": "manual"}
            )).status_code == 200
            async with env.Session() as db:
                v1 = await version_service.create_snapshot(db, ds["id"], "v1", "")

            # Crop in place: replaces bytes and rotates pixel_tag -> live tag becomes stale.
            rc = await env.client.post(
                f"{API}/images/{img_id}/crop",
                json={"x": 0, "y": 0, "width": 8, "height": 8, "replace": True},
            )
            assert rc.status_code == 200, rc.text
            assert (await _img_attrs(env, img_id))["subject_type"][0]["stale"] is True

            # Normal restore puts original bytes, attributes, and pixel_tag back -> fresh!
            async with env.Session() as db:
                res = await version_service.restore_snapshot(
                    db, ds["id"], v1.id, pre_restore_snapshot=False
                )
            assert res["files_restored"] == 1
            attrs_normal = await _img_attrs(env, img_id)
            assert attrs_normal["subject_type"][0]["value_key"] == "character"
            assert attrs_normal["subject_type"][0]["stale"] is False

            # Crop in place again, then re-tag on the cropped pixels (so tag is fresh).
            rc2 = await env.client.post(
                f"{API}/images/{img_id}/crop",
                json={"x": 0, "y": 0, "width": 6, "height": 6, "replace": True},
            )
            assert rc2.status_code == 200, rc2.text
            await _assign(env, ds["id"], ax["id"], [img_id], ["scenery"])
            assert (await _img_attrs(env, img_id))["subject_type"][0]["stale"] is False

            # Simulate a pre-Phase-3 snapshot (`attributes IS NULL`, `pixel_tag IS NULL`).
            async with env.Session() as db:
                await db.execute(
                    update(VersionImageState)
                    .where(VersionImageState.version_id == v1.id)
                    .values(attributes=None, pixel_tag=None)
                )
                await db.commit()
                res2 = await version_service.restore_snapshot(
                    db, ds["id"], v1.id, pre_restore_snapshot=False
                )
            assert res2["files_restored"] == 1
            attrs_legacy = await _img_attrs(env, img_id)
            assert attrs_legacy["subject_type"][0]["value_key"] == "scenery"
            assert attrs_legacy["subject_type"][0]["stale"] is True

    run(scenario())


def test_move_and_copy_past_64_value_cap_leave_no_undefined_value(tmp_path):
    """Finding 2: when merging an axis hits the 64-value cap, move and copy drop/skip
    assignments for values that did not fit so no row carries an undefined `value_key`."""
    async def scenario():
        for route in ("copy-dataset", "move-dataset"):
            async with api_env(tmp_path / route, foreign_keys=True) as env:
                src = await env.create_dataset("cap-src")
                dst = await env.create_dataset("cap-dst")
                img_id = (await upload_image(env, src["id"], "a.png"))["id"]
                src_ax = await _create_axis(
                    env, src["id"], "k", "single", [{"key": "extra", "label": "Extra", "desc": ""}]
                )
                await _assign(env, src["id"], src_ax["id"], [img_id], ["extra"])
                dst_ax = await _create_axis(
                    env,
                    dst["id"],
                    "k",
                    "single",
                    [{"key": f"v{n}", "label": f"V{n}", "desc": ""} for n in range(64)],
                )
                r = await env.client.post(
                    f"{API}/images/batch/{route}",
                    json={"image_ids": [img_id], "target_dataset_id": dst["id"], "subfolder": ""},
                )
                assert r.status_code == 200, r.text
                assert any("could not be merged" in m for m in r.json()["attribute_conflicts"])
                async with env.Session() as db:
                    left = (await db.scalars(
                        select(ImageAttribute.value_key).where(ImageAttribute.axis_id == dst_ax["id"])
                    )).all()
                assert left == [], f"{route} left undefined value(s): {left}"

    run(scenario())


def test_restore_reports_dropped_values_and_deleted_axes(tmp_path, caplog):
    """Finding 3: restoring a snapshot whose axis or allowed value was removed logs a
    warning and reports the dropped row count in `restore_snapshot`'s result."""
    async def scenario():
        async with api_env(tmp_path, foreign_keys=True) as env:
            ds = await env.create_dataset("restore-drop")
            img_id = (await upload_image(env, ds["id"], "a.png"))["id"]
            ax_subj = await _create_axis(env, ds["id"], "subject", "single", [
                {"key": "character", "label": "Character", "desc": ""},
                {"key": "scenery", "label": "Scenery", "desc": ""},
            ])
            ax_mood = await _create_axis(env, ds["id"], "mood", "single", [
                {"key": "calm", "label": "Calm", "desc": ""},
            ])
            await _assign(env, ds["id"], ax_subj["id"], [img_id], ["scenery"])
            await _assign(env, ds["id"], ax_mood["id"], [img_id], ["calm"])

            async with env.Session() as db:
                ver = await version_service.create_snapshot(db, ds["id"], "v1", "")

            # Prune `scenery` from `subject`, and delete `mood` altogether.
            r_prune = await env.client.patch(
                f"{API}/datasets/{ds['id']}/attributes/axes/{ax_subj['id']}",
                json={"allowed_values": [{"key": "character", "label": "Character", "desc": ""}], "prune_removed": True},
            )
            assert r_prune.status_code == 200, r_prune.text
            assert r_prune.json()["pruned_assignments"] == 1
            assert (await env.client.delete(
                f"{API}/datasets/{ds['id']}/attributes/axes/{ax_mood['id']}"
            )).status_code == 204

            caplog.clear()
            with caplog.at_level(logging.WARNING):
                async with env.Session() as db:
                    res = await version_service.restore_snapshot(
                        db, ds["id"], ver.id, pre_restore_snapshot=False
                    )
            assert res["attributes_dropped"] == 2
            msgs = [
                rec.getMessage() for rec in caplog.records
                if rec.name == "backend.services.attribute_service"
            ]
            assert any("deleted axis" in m for m in msgs), msgs
            assert any("no longer allowed" in m for m in msgs), msgs

    run(scenario())
