"""HTTP CRUD, assignment, cross-tab, filter validation, and Export tests for Attributes (M13 Phase 3)."""
import json

from backend.models import Chat, ChatImageSet, ChatImageSetMember, Image, ImageAttribute
from backend.schemas.health import FilterSpec
from backend.tests.conftest import API, api_env, run, upload_image, wait_for_job


def test_axis_crud_rubric_hash_and_prune_protection(tmp_path):
    async def scenario():
        async with api_env(tmp_path, foreign_keys=True) as env:
            ds = await env.create_dataset("attr-crud")
            ds_id = ds["id"]
            i1 = (await upload_image(env, ds_id, "a.png"))["id"]
            i2 = (await upload_image(env, ds_id, "b.png"))["id"]

            # Create single axis
            r = await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/axes",
                json={
                    "key": "subject_type",
                    "display_name": "Subject Type",
                    "kind": "single",
                    "allowed_values": [
                        {"key": "character", "label": "Character", "desc": "Person"},
                        {"key": "scenery", "label": "Scenery", "desc": "Background"},
                    ],
                    "rubric": "Pick primary subject.",
                },
            )
            assert r.status_code == 201, r.text
            ax = r.json()
            orig_hash = ax["rubric_hash"]
            assert ax["untagged_count"] == 2

            # Duplicate key -> 409
            r_dup = await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/axes",
                json={
                    "key": "subject_type",
                    "display_name": "Dup",
                    "kind": "single",
                    "allowed_values": [{"key": "other", "label": "Other", "desc": ""}],
                },
            )
            assert r_dup.status_code == 409

            # Bad slug key -> 400
            r_bad = await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/axes",
                json={
                    "key": "123-bad!",
                    "display_name": "Bad",
                    "kind": "single",
                    "allowed_values": [{"key": "a", "label": "A", "desc": ""}],
                },
            )
            assert r_bad.status_code == 400

            # Seed one manual and one model assignment
            r_as = await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/assign",
                json={"image_ids": [i1], "axis_id": ax["id"], "set_values": ["character"]},
            )
            assert r_as.status_code == 200
            async with env.Session() as db:
                img2 = await db.get(Image, i2)
                db.add(ImageAttribute(
                    image_id=i2,
                    axis_id=ax["id"],
                    value_key="scenery",
                    source="model",
                    model="qwen4",
                    rubric_hash=orig_hash,
                    pixel_tag=img2.pixel_tag,
                ))
                await db.commit()

            # Renaming display_name does NOT rotate rubric_hash or mark model stale.
            r_p1 = await env.client.patch(
                f"{API}/datasets/{ds_id}/attributes/axes/{ax['id']}",
                json={"display_name": "Main Subject"},
            )
            assert r_p1.status_code == 200
            assert r_p1.json()["rubric_hash"] == orig_hash
            assert r_p1.json()["stale_count"] == 0

            # Editing rubric rotates rubric_hash -> marks model row (i2) stale, keeps manual row (i1) fresh!
            r_p2 = await env.client.patch(
                f"{API}/datasets/{ds_id}/attributes/axes/{ax['id']}",
                json={"rubric": "Updated strict rubric."},
            )
            assert r_p2.status_code == 200
            assert r_p2.json()["rubric_hash"] != orig_hash
            assert r_p2.json()["stale_count"] == 1

            # Removing an in-use value without prune_removed -> 409
            r_rm_block = await env.client.patch(
                f"{API}/datasets/{ds_id}/attributes/axes/{ax['id']}",
                json={"allowed_values": [{"key": "character", "label": "Character", "desc": ""}]},
            )
            assert r_rm_block.status_code == 409

            # With prune_removed=True -> 200 and clears `scenery` assignment
            r_rm_ok = await env.client.patch(
                f"{API}/datasets/{ds_id}/attributes/axes/{ax['id']}",
                json={
                    "allowed_values": [{"key": "character", "label": "Character", "desc": ""}],
                    "prune_removed": True,
                },
            )
            assert r_rm_ok.status_code == 200
            assert r_rm_ok.json()["pruned_assignments"] == 1
            assert r_rm_ok.json()["tagged_count"] == 1

            # Delete axis -> 204
            r_del = await env.client.delete(f"{API}/datasets/{ds_id}/attributes/axes/{ax['id']}")
            assert r_del.status_code == 204
            assert (await env.client.get(f"{API}/datasets/{ds_id}/attributes/axes")).json()["axes"] == []

    run(scenario())


def test_assign_single_multi_and_crosstab(tmp_path):
    async def scenario():
        async with api_env(tmp_path, foreign_keys=True) as env:
            ds = await env.create_dataset("attr-assign")
            ds_id = ds["id"]
            i1 = (await upload_image(env, ds_id, "a.png"))["id"]
            i2 = (await upload_image(env, ds_id, "b.png"))["id"]
            await upload_image(env, ds_id, "c.png")

            ax_s = (await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/axes",
                json={
                    "key": "subject",
                    "display_name": "Subject",
                    "kind": "single",
                    "allowed_values": [
                        {"key": "char", "label": "Char", "desc": ""},
                        {"key": "bg", "label": "BG", "desc": ""},
                    ],
                },
            )).json()
            ax_m = (await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/axes",
                json={
                    "key": "tags",
                    "display_name": "Tags",
                    "kind": "multi",
                    "allowed_values": [
                        {"key": "day", "label": "Day", "desc": ""},
                        {"key": "night", "label": "Night", "desc": ""},
                        {"key": "rain", "label": "Rain", "desc": ""},
                    ],
                },
            )).json()

            # Single axis rejects 2 values
            r_bad = await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/assign",
                json={"image_ids": [i1], "axis_id": ax_s["id"], "set_values": ["char", "bg"]},
            )
            assert r_bad.status_code == 400

            # Multi axis add/remove/clear
            assert (await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/assign",
                json={"image_ids": [i1, i2], "axis_id": ax_m["id"], "add": ["day", "rain"]},
            )).status_code == 200
            assert (await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/assign",
                json={"image_ids": [i2], "axis_id": ax_m["id"], "remove": ["rain"]},
            )).status_code == 200
            assert (await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/assign",
                json={"image_ids": [i1], "axis_id": ax_s["id"], "set_values": ["char"]},
            )).status_code == 200
            assert (await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/assign",
                json={"image_ids": [i2], "axis_id": ax_s["id"], "set_values": ["bg"]},
            )).status_code == 200

            # Summary + 2-axis cross-tab
            r_sum = await env.client.get(
                f"{API}/datasets/{ds_id}/attributes/summary",
                params={"axis_a": "subject", "axis_b": "tags"},
            )
            assert r_sum.status_code == 200, r_sum.text
            ct = r_sum.json()["crosstab"]
            assert ct["matrix"]["char"]["day"] == 1
            assert ct["matrix"]["char"]["rain"] == 1
            assert ct["matrix"]["bg"]["day"] == 1
            assert ct["matrix"]["bg"]["rain"] == 0
            assert ct["matrix"]["__untagged__"]["__untagged__"] == 1  # i3

            # Clear removes assignment
            assert (await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/assign",
                json={"image_ids": [i1], "axis_id": ax_s["id"], "clear": True},
            )).status_code == 200
            assert "subject" not in (await env.client.get(f"{API}/images/{i1}")).json()["attributes"]

            # No-op assign and single add+remove are rejected with 400
            assert (await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/assign",
                json={"image_ids": [i1], "axis_id": ax_s["id"]},
            )).status_code == 400
            assert (await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/assign",
                json={"image_ids": [i1], "axis_id": ax_s["id"], "add": ["char"], "remove": ["bg"]},
            )).status_code == 400

    run(scenario())


def test_attr_filter_privacy_redaction_and_runner_up_description(tmp_path):
    """Verify `describe_filter_for_privacy` redacts `attr_filter` when `identity` is off,
    `attached_filter_categories` marks `identity`, and `describe_set` renders `runner_up`."""
    from backend.schemas.chat import PRIVACY_CATEGORIES
    from backend.services import analyst_refs, image_set_service

    async def scenario():
        async with api_env(tmp_path, foreign_keys=True) as env:
            ds = await env.create_dataset("attr-priv")
            ds_id = ds["id"]
            async with env.Session() as db:
                chat = Chat(dataset_id=ds_id, title="priv-chat")
                db.add(chat)
                await db.flush()
                spec = {
                    "attr_filter": json.dumps([
                        {"axis": "secret_character", "op": "in", "values": ["alice"]}
                    ])
                }
                cats = await analyst_refs.attached_filter_categories(db, chat.id, ds_id, spec)
                assert "identity" in cats

                priv_no_id = {c: (c != "identity") for c in PRIVACY_CATEGORIES}
                priv_all = {c: True for c in PRIVACY_CATEGORIES}
                redacted = await analyst_refs.describe_filter_for_privacy(
                    db, chat.id, ds_id, spec, priv_no_id
                )
                assert "secret_character" not in redacted
                assert "alice" not in redacted
                assert "attribute filter" in redacted

                full = await analyst_refs.describe_filter_for_privacy(
                    db, chat.id, ds_id, spec, priv_all
                )
                assert "secret_character" in full
                assert "alice" in full

                iset = ChatImageSet(
                    chat_id=chat.id,
                    dataset_id=ds_id,
                    kind="quota_set",
                    recipe={},
                    privacy_categories=["numbers", "identity"],
                    member_count=5,
                )
                assert "runner-ups from " in image_set_service.describe_set(iset, "runner_up")
                assert "runner-ups from " in image_set_service.describe_set_brief(iset, "runner_up")

    run(scenario())


def test_attr_filter_validation_and_export_with_attr_and_image_set(tmp_path):
    async def scenario():
        async with api_env(tmp_path, foreign_keys=True) as env:
            ds = await env.create_dataset("attr-export")
            ds_id = ds["id"]
            i1 = (await upload_image(env, ds_id, "one.png"))["id"]
            i2 = (await upload_image(env, ds_id, "two.png"))["id"]
            i3 = (await upload_image(env, ds_id, "three.png"))["id"]

            ax = (await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/axes",
                json={
                    "key": "subject_type",
                    "display_name": "Subject",
                    "kind": "single",
                    "allowed_values": [
                        {"key": "character", "label": "Character", "desc": ""},
                        {"key": "scenery", "label": "Scenery", "desc": ""},
                    ],
                },
            )).json()
            await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/assign",
                json={"image_ids": [i1], "axis_id": ax["id"], "set_values": ["character"]},
            )
            await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/assign",
                json={"image_ids": [i2], "axis_id": ax["id"], "set_values": ["scenery"]},
            )

            # Bad attr_filter payloads -> 400 identically on /, /count, /ids, and export preview
            bad_payloads = [
                "not-json",
                json.dumps([{"axis": "subject_type", "op": "bogus", "values": ["x"]}]),
                json.dumps([{"axis": "subject_type", "op": "missing", "values": ["x"]}]),
                json.dumps([{"axis": "subject_type", "op": "in", "values": [""]}]),
                json.dumps([{"axis": "subject_type", "op": "in", "values": [f"v{k}" for k in range(51)]}]),
                json.dumps([{"axis": f"a{k}", "op": "present"} for k in range(21)]),
            ]
            for bad in bad_payloads:
                for path in (f"{API}/images/", f"{API}/images/count", f"{API}/images/ids"):
                    resp = await env.client.get(path, params={"dataset_id": ds_id, "attr_filter": bad})
                    assert resp.status_code == 400, f"{path} accepted {bad}"
                resp_ex = await env.client.get(
                    f"{API}/export/preview/{ds_id}", params={"attr_filter": bad}
                )
                assert resp_ex.status_code == 400, f"export preview accepted {bad}"
                try:
                    FilterSpec(attr_filter=bad)
                    assert False, f"FilterSpec accepted {bad}"
                except ValueError:
                    pass

            # Export preview + actual export with attr_filter
            clauses = [{"axis": "subject_type", "op": "in", "values": ["character"]}]
            prev = (await env.client.get(
                f"{API}/export/preview/{ds_id}", params={"attr_filter": json.dumps(clauses)}
            )).json()
            assert prev["image_count"] == 1
            assert prev["will_export"] == 1

            out_dir = tmp_path / "exp-attr"
            r_exp = await env.client.post(
                f"{API}/export/plain",
                json={"dataset_id": ds_id, "output_dir": str(out_dir), "attr_filter": clauses},
            )
            assert r_exp.status_code == 200, r_exp.text
            job = await wait_for_job(env, r_exp.json()["job_id"])
            assert job["status"] == "completed"
            assert job["result_data"]["exported"] == 1
            assert len(list((out_dir / "images").glob("*.png"))) == 1

            # Export preview + actual export with image_set + image_set_part="runner_up"
            async with env.Session() as db:
                chat = Chat(dataset_id=ds_id, title="exp-set")
                db.add(chat)
                await db.flush()
                iset = ChatImageSet(
                    chat_id=chat.id,
                    dataset_id=ds_id,
                    kind="quota_set",
                    recipe={"target": 1},
                    privacy_categories=["numbers", "identity"],
                    member_count=2,
                )
                db.add(iset)
                await db.flush()
                db.add_all([
                    ChatImageSetMember(set_id=iset.id, image_id=i1, part="keep", rank=0),
                    ChatImageSetMember(set_id=iset.id, image_id=i3, part="runner_up", rank=1),
                ])
                await db.commit()
                set_id = iset.id

            prev_set = (await env.client.get(
                f"{API}/export/preview/{ds_id}",
                params={"image_set": set_id, "image_set_part": "runner_up"},
            )).json()
            assert prev_set["will_export"] == 1

            out_set = tmp_path / "exp-set"
            r_exp_set = await env.client.post(
                f"{API}/export/plain",
                json={
                    "dataset_id": ds_id,
                    "output_dir": str(out_set),
                    "image_set": set_id,
                    "image_set_part": "runner_up",
                },
            )
            assert r_exp_set.status_code == 200, r_exp_set.text
            job2 = await wait_for_job(env, r_exp_set.json()["job_id"])
            assert job2["status"] == "completed"
            assert job2["result_data"]["exported"] == 1

    run(scenario())
