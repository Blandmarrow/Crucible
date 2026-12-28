"""Tests for M13 UI Placement Pass B backend additions:

- `GET /datasets/{id}/image-sets/{set_id}` live `part_counts`
- `GET /datasets/{id}/attributes/axes` & `/summary` distinct `stale_image_count`
- `GET /images/` `attr_stale` + `sort_order` ordering in `attr_summary`
- `GET /images/{id}` `stale_reason` (`pixel_edited` / `rubric_changed` / `both` / `None`)
- `POST /datasets/{id}/attributes/verify` (atomic mark-verified + busy guard)
- `GET /datasets/{id}/health` `stale_attributes` finding + cache invalidation
"""
from __future__ import annotations

from sqlalchemy import update

from backend.models import (
    AttributeAxis,
    ChatImageSet,
    ChatImageSetMember,
    Image,
    ImageAttribute,
)
from backend.services import dataset_busy
from backend.tests.conftest import API, api_env, run, upload_image


def test_image_set_part_counts_live(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("set-parts")
            im1 = await upload_image(env, ds["id"], "a.png")
            im2 = await upload_image(env, ds["id"], "b.png")
            im3 = await upload_image(env, ds["id"], "c.png")

            async with env.Session() as db:
                quota_set = ChatImageSet(
                    dataset_id=ds["id"],
                    kind="quota_set",
                    recipe={"target": 2},
                    member_count=3,
                )
                db.add(quota_set)
                await db.flush()
                db.add_all([
                    ChatImageSetMember(set_id=quota_set.id, image_id=im1["id"], part="keep", rank=0),
                    ChatImageSetMember(set_id=quota_set.id, image_id=im2["id"], part="keep", rank=1),
                    ChatImageSetMember(set_id=quota_set.id, image_id=im3["id"], part="runner_up", rank=2),
                ])

                plain_set = ChatImageSet(
                    dataset_id=ds["id"],
                    kind="make_set",
                    recipe={"label": "Plain"},
                    member_count=1,
                )
                db.add(plain_set)
                await db.flush()
                db.add(ChatImageSetMember(set_id=plain_set.id, image_id=im1["id"], part=None, rank=0))
                await db.commit()
                q_id = quota_set.id
                p_id = plain_set.id

            r = await env.client.get(f"{API}/datasets/{ds['id']}/image-sets/{q_id}?part=keep")
            assert r.status_code == 200, r.text
            body = r.json()
            assert body["exists"] is True
            assert body["kind"] == "quota_set"
            assert body["part_counts"] == {"keep": 2, "runner_up": 1}

            # Deleting one member updates live part_counts immediately.
            dr = await env.client.delete(f"{API}/images/{im2['id']}")
            assert dr.status_code in (200, 204), dr.text
            r2 = await env.client.get(f"{API}/datasets/{ds['id']}/image-sets/{q_id}?part=keep")
            assert r2.status_code == 200
            assert r2.json()["part_counts"] == {"keep": 1, "runner_up": 1}

            # Partless set returns empty part_counts.
            rp = await env.client.get(f"{API}/datasets/{ds['id']}/image-sets/{p_id}")
            assert rp.status_code == 200
            assert rp.json()["part_counts"] == {}

    run(scenario())


def test_stale_attributes_reasons_verify_and_health_finding(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("attr-pass-b")
            im1 = await upload_image(env, ds["id"], "one.png")
            im2 = await upload_image(env, ds["id"], "two.png")
            im3 = await upload_image(env, ds["id"], "three.png")

            # 0-axis fast path: stale_image_count is 0, attr_stale False, no stale_attributes finding.
            ax0 = (await env.client.get(f"{API}/datasets/{ds['id']}/attributes/axes")).json()
            assert ax0["stale_image_count"] == 0
            imgs0 = (await env.client.get(f"{API}/images/?dataset_id={ds['id']}")).json()
            assert all(item["attr_stale"] is False for item in imgs0)
            h0 = (await env.client.get(f"{API}/datasets/{ds['id']}/health")).json()
            assert all(f["id"] != "stale_attributes" for f in h0["findings"])

            # Create two axes with explicit reverse alphabetical sort_order to verify sort_order preservation.
            a_cam = (await env.client.post(
                f"{API}/datasets/{ds['id']}/attributes/axes",
                json={
                    "key": "zeta_camera",
                    "display_name": "Camera",
                    "kind": "single",
                    "sort_order": 0,
                    "rubric": "Original rubric",
                    "allowed_values": [{"key": "front", "label": "Front"}, {"key": "side", "label": "Side"}],
                },
            )).json()
            a_light = (await env.client.post(
                f"{API}/datasets/{ds['id']}/attributes/axes",
                json={
                    "key": "alpha_light",
                    "display_name": "Light",
                    "kind": "single",
                    "sort_order": 1,
                    "rubric": "Day or night",
                    "allowed_values": [{"key": "day", "label": "Day"}, {"key": "night", "label": "Night"}],
                },
            )).json()

            # Manually assign im1 on both axes, and seed AI rows on im2 & im3.
            r_assign = await env.client.post(
                f"{API}/datasets/{ds['id']}/attributes/assign",
                json={"image_ids": [im1["id"]], "axis_id": a_cam["id"], "set_values": ["front"]},
            )
            assert r_assign.status_code == 200, r_assign.text
            r_assign2 = await env.client.post(
                f"{API}/datasets/{ds['id']}/attributes/assign",
                json={"image_ids": [im1["id"]], "axis_id": a_light["id"], "set_values": ["day"]},
            )
            assert r_assign2.status_code == 200, r_assign2.text

            async with env.Session() as db:
                ax_cam_row = await db.get(AttributeAxis, a_cam["id"])
                ax_light_row = await db.get(AttributeAxis, a_light["id"])
                im2_row = await db.get(Image, im2["id"])
                db.add_all([
                    # im2: model row on camera with OLD rubric_hash + matching pixel_tag -> rubric_changed
                    ImageAttribute(
                        image_id=im2["id"],
                        axis_id=a_cam["id"],
                        value_key="side",
                        source="model",
                        model="fake-vlm",
                        confidence=0.91,
                        rubric_hash="stale-hash",
                        pixel_tag=im2_row.pixel_tag,
                    ),
                    # im3: model row with BOTH mismatched pixel_tag AND mismatched rubric_hash -> both
                    ImageAttribute(
                        image_id=im3["id"],
                        axis_id=a_cam["id"],
                        value_key="front",
                        source="model",
                        model="fake-vlm",
                        confidence=0.82,
                        rubric_hash="old-hash",
                        pixel_tag="old-tag",
                    ),
                    # im3 also stale on second axis to confirm distinct image counting!
                    ImageAttribute(
                        image_id=im3["id"],
                        axis_id=a_light["id"],
                        value_key="night",
                        source="model",
                        model="fake-vlm",
                        confidence=0.77,
                        rubric_hash=ax_light_row.rubric_hash,
                        pixel_tag="old-tag",
                    ),
                ])
                # Rotate im1's pixel_tag -> im1 manual rows become pixel_edited!
                await db.execute(
                    update(Image).where(Image.id == im1["id"]).values(pixel_tag="rotated-1")
                )
                await db.execute(
                    update(Image).where(Image.id == im3["id"]).values(pixel_tag="rotated-3")
                )
                assert ax_cam_row is not None
                await db.commit()

            # Distinct stale_image_count must be 3 (not 5 rows across axes).
            ax_list = (await env.client.get(f"{API}/datasets/{ds['id']}/attributes/axes")).json()
            assert ax_list["stale_image_count"] == 3
            ax_sum = (await env.client.get(f"{API}/datasets/{ds['id']}/attributes/summary")).json()
            assert ax_sum["stale_image_count"] == 3

            # List images returns attr_stale=True on all 3 and preserves sort_order (zeta_camera before alpha_light).
            imgs = (await env.client.get(f"{API}/images/?dataset_id={ds['id']}")).json()
            by_id = {i["id"]: i for i in imgs}
            assert by_id[im1["id"]]["attr_stale"] is True
            assert by_id[im2["id"]]["attr_stale"] is True
            assert by_id[im3["id"]]["attr_stale"] is True
            assert list(by_id[im1["id"]]["attr_summary"].keys()) == ["zeta_camera", "alpha_light"]

            # Detail endpoint returns exact stale_reason per entry.
            d1 = (await env.client.get(f"{API}/images/{im1['id']}")).json()
            assert d1["attributes"]["zeta_camera"][0]["stale"] is True
            assert d1["attributes"]["zeta_camera"][0]["stale_reason"] == "pixel_edited"

            d2 = (await env.client.get(f"{API}/images/{im2['id']}")).json()
            assert d2["attributes"]["zeta_camera"][0]["stale"] is True
            assert d2["attributes"]["zeta_camera"][0]["stale_reason"] == "rubric_changed"

            d3 = (await env.client.get(f"{API}/images/{im3['id']}")).json()
            assert d3["attributes"]["zeta_camera"][0]["stale"] is True
            assert d3["attributes"]["zeta_camera"][0]["stale_reason"] == "both"
            assert d3["attributes"]["alpha_light"][0]["stale_reason"] == "pixel_edited"

            # Health report includes stale_attributes warning matching GET /images/count?attr_stale=true.
            h1 = (await env.client.get(f"{API}/datasets/{ds['id']}/health")).json()
            stale_f = next((f for f in h1["findings"] if f["id"] == "stale_attributes"), None)
            assert stale_f is not None
            assert stale_f["severity"] == "warn"
            assert stale_f["count"] == 3
            assert stale_f["numbers"]["pixel_edited"] == 2   # im1, im3
            assert stale_f["numbers"]["rubric_changed"] == 2  # im2, im3
            assert stale_f["filter_spec"]["attr_stale"] is True

            cnt = (await env.client.get(f"{API}/images/count?dataset_id={ds['id']}&attr_stale=true")).json()
            assert cnt["count"] == stale_f["count"]

            # Busy guard blocks POST /verify with 409.
            with dataset_busy.busy(ds["id"], "test_lock"):
                r_busy = await env.client.post(
                    f"{API}/datasets/{ds['id']}/attributes/verify",
                    json={"image_ids": [im2["id"]]},
                )
                assert r_busy.status_code == 409

            # Verify im2 (single axis): flips source to manual, clears staleness & model fields.
            r_v2 = await env.client.post(
                f"{API}/datasets/{ds['id']}/attributes/verify",
                json={"image_ids": [im2["id"]], "axis_id": a_cam["id"]},
            )
            assert r_v2.status_code == 200, r_v2.text
            assert r_v2.json() == {"verified_images": 1, "verified_rows": 1}

            d2_after = (await env.client.get(f"{API}/images/{im2['id']}")).json()
            entry2 = d2_after["attributes"]["zeta_camera"][0]
            assert entry2["stale"] is False
            assert entry2["stale_reason"] is None
            assert entry2["source"] == "manual"
            assert entry2["model"] is None
            assert entry2["confidence"] is None

            # Cached Health report invalidates automatically after verify.
            h2 = (await env.client.get(f"{API}/datasets/{ds['id']}/health")).json()
            stale_f2 = next((f for f in h2["findings"] if f["id"] == "stale_attributes"), None)
            assert stale_f2 is not None
            assert stale_f2["count"] == 2
            assert stale_f2["numbers"]["rubric_changed"] == 1

            # Verify im1 and im3 (whole-image verify).
            r_v_all = await env.client.post(
                f"{API}/datasets/{ds['id']}/attributes/verify",
                json={"image_ids": [im1["id"], im3["id"]]},
            )
            assert r_v_all.status_code == 200, r_v_all.text
            assert r_v_all.json()["verified_images"] == 2
            assert r_v_all.json()["verified_rows"] == 4

            # Stale finding disappears completely once all images are verified.
            h3 = (await env.client.get(f"{API}/datasets/{ds['id']}/health")).json()
            assert all(f["id"] != "stale_attributes" for f in h3["findings"])
            ax_list_after = (await env.client.get(f"{API}/datasets/{ds['id']}/attributes/axes")).json()
            assert ax_list_after["stale_image_count"] == 0

    run(scenario())
