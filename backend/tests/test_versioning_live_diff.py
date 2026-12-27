"""Unit and integration tests for `version_service.diff_version_to_live` and the shared
`_diff_state_maps` comparison core (Part B)."""
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from backend.models import Detection, Image, ImageLabel, Label
from backend.models.versioning import VersionImageState
from backend.services import version_service
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image


def test_live_diff_cols_cover_every_compare_field():
    """Structural parity guard: every field in `_DIFF_COMPARE_FIELDS` is either selected in
    `_LIVE_DIFF_COLS` or explicitly constructed from its join table / mirror columns."""
    live_col_names = {col.key for col in version_service._LIVE_DIFF_COLS}
    derived = {"label_ids", "detections", "caption_match", "attributes"}
    missing = set(version_service._DIFF_COMPARE_FIELDS) - live_col_names - derived
    assert not missing, f"_LIVE_DIFF_COLS is missing: {sorted(missing)}"


def test_diff_version_to_live_tracks_all_changes_and_handles_nulls(tmp_path):
    """Covers added, removed, modified (caption, scores, scores_stale, label_ids,
    detections, caption_match, deferred source_meta without MissingGreenlet,
    processing_history, subfolder), pre-migration NULL suppression, no file hashing,
    and dataset ownership checks."""
    async def scenario():
        async with api_env(tmp_path) as env:
            await env.client.patch(f"{API}/settings/thresholds", json={"versioning_mode": "manual"})
            ds = await env.create_dataset("live_diff_ds")
            other_ds = await env.create_dataset("other_ds")

            img_a = await upload_image(env, ds["id"], name="a.png", data=png_bytes((200, 10, 10)))
            img_b = await upload_image(env, ds["id"], name="b.png", data=png_bytes((10, 200, 10)))
            img_c = await upload_image(env, ds["id"], name="c.png", data=png_bytes((10, 10, 200)))

            async with env.Session() as db:
                lbl1 = Label(name="alpha")
                lbl2 = Label(name="beta")
                db.add_all([lbl1, lbl2])
                await db.flush()

                row_a = await db.get(Image, img_a["id"])
                row_a.caption_text = "original caption"
                row_a.aesthetic_score = 5.5
                row_a.aesthetic_model = "laion"
                row_a.blur_score = 120.0
                row_a.scores_stale = False
                row_a.source_meta = {"scraper": "v1"}
                row_a.quality_flags = {}
                row_a.caption_match_verdict = "yes"
                row_a.caption_match_logodds = 2.1
                row_a.caption_match_model = "gemma"
                row_a.caption_match_at = datetime(2026, 12, 1, tzinfo=timezone.utc).replace(tzinfo=None)
                db.add(ImageLabel(image_id=row_a.id, label_id=lbl1.id))
                db.add(Detection(image_id=row_a.id, label="face", bbox=[0.1, 0.1, 0.4, 0.4],
                                 score=0.9, model="m", task="t"))
                await db.commit()

                snap = await version_service.create_snapshot(db, ds["id"], "v1", "")

                # Immediately after snapshot: zero diffs!
                clean = await version_service.diff_version_to_live(db, ds["id"], snap.id)
                assert clean["summary"] == {"added": 0, "removed": 0, "modified": 0, "unchanged": 3}

                # Foreign dataset_id is rejected.
                with pytest.raises(ValueError, match="not found"):
                    await version_service.diff_version_to_live(db, other_ds["id"], snap.id)

            # Mutate the live dataset:
            # 1) Add image d
            img_d = await upload_image(env, ds["id"], name="d.png", data=png_bytes((50, 50, 50)))
            # 2) Delete image c
            r = await env.client.delete(f"{API}/images/{img_c['id']}")
            assert r.status_code in (200, 204), r.text
            # 3) Modify image a across caption, scores, scores_stale, labels, detections,
            #    caption_match, deferred source_meta, processing_history, and subfolder.
            # 4) Overwrite image b's file bytes on disk without DB changes (live diff does not re-hash).
            async with env.Session() as db:
                row_a = await db.get(Image, img_a["id"])
                row_a.caption_text = "edited caption"
                row_a.aesthetic_score = 7.2
                row_a.scores_stale = True
                row_a.source_meta = {"scraper": "v2", "extra": 123}
                row_a.processing_history = [{"op": "crop", "at": "2026-12-20T00:00:00"}]
                row_a.subfolder = "curated"
                row_a.caption_match_verdict = "no"
                row_a.caption_match_logodds = -1.5
                # Swap label alpha -> beta, and add a second detection.
                lbl2 = await db.scalar(select(Label).where(Label.name == "beta"))
                await db.execute(ImageLabel.__table__.delete().where(ImageLabel.image_id == row_a.id))
                db.add(ImageLabel(image_id=row_a.id, label_id=lbl2.id))
                db.add(Detection(image_id=row_a.id, label="hand", bbox=[0.5, 0.5, 0.8, 0.8],
                                 score=0.8, model="m", task="t"))

                row_b = await db.get(Image, img_b["id"])
                # Rewrite bytes on disk without changing DB state.
                with open(row_b.file_path, "wb") as fh:
                    fh.write(png_bytes((99, 99, 99)))
                # Simulate pre-migration NULLs on image b's snapshot row (detections=None,
                # caption_match=None, quality_flags=None) vs live {} / [] — must NOT produce false diffs.
                state_b = await db.scalar(
                    select(VersionImageState).where(
                        VersionImageState.version_id == snap.id,
                        VersionImageState.image_id == img_b["id"],
                    )
                )
                state_b.detections = None
                state_b.caption_match = None
                state_b.quality_flags = None
                row_b.quality_flags = {}
                await db.commit()

            # Fresh async session to prove `source_meta` (deferred=True on Image) never
            # raises MissingGreenlet in `diff_version_to_live`.
            async with env.Session() as db:
                diff = await version_service.diff_version_to_live(db, ds["id"], snap.id)

            assert diff["summary"] == {"added": 1, "removed": 1, "modified": 1, "unchanged": 1}
            assert [r["image_id"] for r in diff["added"]] == [img_d["id"]]
            assert [r["image_id"] for r in diff["removed"]] == [img_c["id"]]

            mod = diff["modified"][0]
            assert mod["image_id"] == img_a["id"]
            ch = mod["changes"]
            assert ch["caption_text"] == {"from": "original caption", "to": "edited caption"}
            assert ch["aesthetic_score"] == {"from": 5.5, "to": 7.2}
            assert ch["scores_stale"] == {"from": False, "to": True}
            assert ch["source_meta"] == {"changed": True}
            assert ch["subfolder"] == {"from": "", "to": "curated"}
            assert ch["label_ids"] == {"from": "alpha", "to": "beta"}
            assert ch["detections"] == {"from": "1: face", "to": "2: face, hand"}
            assert "yes +2.10" in ch["caption_match"]["from"] and "no -1.50" in ch["caption_match"]["to"]
            assert "processing_history" in ch
            assert "file" not in ch  # live diff never re-hashes files on disk

    run(scenario())


def test_diff_version_to_live_all_deleted_and_null_image_id(tmp_path):
    """When all live images are deleted, every snapshot row reports removed; a legacy
    snapshot row with `image_id=None` falls back to `file_path`."""
    async def scenario():
        async with api_env(tmp_path) as env:
            await env.client.patch(f"{API}/settings/thresholds", json={"versioning_mode": "manual"})
            ds = await env.create_dataset("empty_live_ds")
            img_a = await upload_image(env, ds["id"], name="a.png", data=png_bytes((10, 20, 30)))
            img_b = await upload_image(env, ds["id"], name="b.png", data=png_bytes((40, 50, 60)))

            async with env.Session() as db:
                snap = await version_service.create_snapshot(db, ds["id"], "v1", "")
                # Simulate a snapshot row with NULL image_id (legacy / deleted FK).
                state_b = await db.scalar(
                    select(VersionImageState).where(
                        VersionImageState.version_id == snap.id,
                        VersionImageState.image_id == img_b["id"],
                    )
                )
                state_b.image_id = None
                await db.commit()

            for iid in (img_a["id"], img_b["id"]):
                r = await env.client.delete(f"{API}/images/{iid}")
                assert r.status_code in (200, 204), r.text

            async with env.Session() as db:
                diff = await version_service.diff_version_to_live(db, ds["id"], snap.id)

            assert diff["summary"] == {"added": 0, "removed": 2, "modified": 0, "unchanged": 0}
            removed_names = {r["filename"] for r in diff["removed"]}
            assert removed_names == {"a.png", "b.png"}
            row_b = next(r for r in diff["removed"] if r["filename"] == "b.png")
            assert row_b["image_id"] is None

    run(scenario())


def test_diff_version_to_live_multi_model_detections_unchanged(tmp_path):
    """Live diff must sort detections with `canonical_detections` (matching `create_snapshot`)
    so an unchanged image with detections from multiple models never reports a false diff."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("multi_model_det_ds")
            img = await upload_image(env, ds["id"], name="a.png", data=png_bytes((30, 60, 90)))
            async with env.Session() as db:
                # Model order ("florence2" < "gdino") disagrees with label order ("apple" < "person").
                db.add_all([
                    Detection(
                        image_id=img["id"], label="person", bbox=[0.1, 0.1, 0.5, 0.5],
                        score=0.9, model="florence2", task="od",
                    ),
                    Detection(
                        image_id=img["id"], label="apple", bbox=[0.2, 0.2, 0.4, 0.4],
                        score=0.8, model="gdino", task="od",
                    ),
                ])
                await db.commit()

                snap = await version_service.create_snapshot(db, ds["id"], "v1", "")
                diff = await version_service.diff_version_to_live(db, ds["id"], snap.id)
                assert diff["summary"] == {"added": 0, "removed": 0, "modified": 0, "unchanged": 1}
                assert diff["modified"] == []

    run(scenario())
