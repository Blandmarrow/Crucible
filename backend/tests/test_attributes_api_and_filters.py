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
                json.dumps([{"axis": "subject_type", "op": "in", "values": [f"v{k}" for k in range(65)]}]),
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


def test_attr_filter_all_uses_single_subquery_and_matches_exact_set(tmp_path):
    """Finding 4: `op="all"` matches images carrying every requested value and does not
    blow SQLite's 1000-node expression-tree limit at max clauses (20) x max values (64)."""
    async def scenario():
        async with api_env(tmp_path, foreign_keys=True) as env:
            ds_id = (await env.create_dataset("attr-all-depth"))["id"]
            i1 = (await upload_image(env, ds_id, "a.png"))["id"]
            i2 = (await upload_image(env, ds_id, "b.png"))["id"]

            r_ax = await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/axes",
                json={
                    "key": "tags",
                    "display_name": "Tags",
                    "kind": "multi",
                    "allowed_values": [{"key": f"v{n}", "label": f"V{n}", "desc": ""} for n in range(64)],
                },
            )
            assert r_ax.status_code == 201, r_ax.text
            ax_id = r_ax.json()["id"]

            await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/assign",
                json={"image_ids": [i1], "axis_id": ax_id, "set_values": ["v0", "v1"]},
            )
            await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/assign",
                json={"image_ids": [i2], "axis_id": ax_id, "set_values": ["v0"]},
            )

            # Functional check: `all` requires every value in the clause.
            r_match = await env.client.get(
                f"{API}/images/ids",
                params={"dataset_id": ds_id, "attr_filter": json.dumps([
                    {"axis": "tags", "op": "all", "values": ["v0", "v1"]}
                ])},
            )
            assert r_match.status_code == 200, r_match.text
            assert r_match.json()["ids"] == [i1]

            # Stress check: 20 `all` clauses x 64 values (1,280 values total) succeeds cleanly.
            clause = {"axis": "tags", "op": "all", "values": [f"v{n}" for n in range(64)]}
            payload = json.dumps([clause] * 20)
            r_cnt = await env.client.get(
                f"{API}/images/count",
                params={"dataset_id": ds_id, "attr_filter": payload},
            )
            assert r_cnt.status_code == 200, r_cnt.text
            assert r_cnt.json()["count"] == 0

            r_prev = await env.client.get(
                f"{API}/export/preview/{ds_id}",
                params={"attr_filter": payload},
            )
            assert r_prev.status_code == 200, r_prev.text
            assert r_prev.json()["will_export"] == 0

    run(scenario())


def test_attribute_404_messages_have_no_stray_quotes(tmp_path):
    """Finding 5: `KeyError` 404 details must not carry Python's `str(KeyError)` quotes."""
    async def scenario():
        async with api_env(tmp_path, foreign_keys=True) as env:
            ds_id = (await env.create_dataset("attr-404"))["id"]
            r1 = await env.client.get(
                f"{API}/datasets/{ds_id}/attributes/summary",
                params={"axis_a": "x", "axis_b": "y"},
            )
            assert r1.status_code == 404
            assert not r1.json()["detail"].startswith("'"), r1.json()["detail"]

            r2 = await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/assign",
                json={"image_ids": ["nope"], "axis_id": "missing-axis", "clear": True},
            )
            assert r2.status_code == 404
            assert not r2.json()["detail"].startswith("'"), r2.json()["detail"]

    run(scenario())


def test_export_rejects_unknown_attr_axis_or_value_while_gallery_stays_lenient(tmp_path):
    """Decision A: Export preview and export start return 400 on unknown axis/value keys
    so typos in `not_in`/`missing` cannot silently export excluded images; gallery stays lenient."""
    async def scenario():
        async with api_env(tmp_path, foreign_keys=True) as env:
            ds_id = (await env.create_dataset("attr-strict-export"))["id"]
            i1 = (await upload_image(env, ds_id, "a.png"))["id"]
            await upload_image(env, ds_id, "b.png")
            r_ax = await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/axes",
                json={
                    "key": "rating",
                    "display_name": "Rating",
                    "kind": "single",
                    "allowed_values": [
                        {"key": "explicit", "label": "Explicit", "desc": ""},
                        {"key": "safe", "label": "Safe", "desc": ""},
                    ],
                },
            )
            assert r_ax.status_code == 201, r_ax.text
            await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/assign",
                json={"image_ids": [i1], "axis_id": r_ax.json()["id"], "set_values": ["explicit"]},
            )

            bad_clauses_list = [
                [{"axis": "ratng", "op": "not_in", "values": ["explicit"]}],
                [{"axis": "rating", "op": "not_in", "values": ["explict"]}],
                [{"axis": "ratng", "op": "missing"}],
            ]
            for clauses in bad_clauses_list:
                # Gallery stays lenient (200)
                r_gal = await env.client.get(
                    f"{API}/images/count",
                    params={"dataset_id": ds_id, "attr_filter": json.dumps(clauses)},
                )
                assert r_gal.status_code == 200, (clauses, r_gal.text)

                # Export preview rejects with 400
                r_prev = await env.client.get(
                    f"{API}/export/preview/{ds_id}",
                    params={"attr_filter": json.dumps(clauses)},
                )
                assert r_prev.status_code == 400, (clauses, r_prev.status_code, r_prev.text)

                # Export start rejects with 400 before queueing a job
                r_exp = await env.client.post(
                    f"{API}/export/plain",
                    json={
                        "dataset_id": ds_id,
                        "output_dir": str(tmp_path / "out-strict"),
                        "attr_filter": clauses,
                    },
                )
                assert r_exp.status_code == 400, (clauses, r_exp.status_code, r_exp.text)

    run(scenario())


def test_reserved_axis_key_uncertain_rejected_while_value_key_allowed(tmp_path):
    """Finding 9: `uncertain` is reserved as an axis key (clashes with vision batching's
    optional `uncertain` flag), while still valid as a value key inside an axis."""
    async def scenario():
        async with api_env(tmp_path, foreign_keys=True) as env:
            ds_id = (await env.create_dataset("attr-reserved-key"))["id"]
            bad = await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/axes",
                json={
                    "key": "uncertain",
                    "display_name": "Uncertain",
                    "kind": "single",
                    "allowed_values": [{"key": "yes"}, {"key": "no"}],
                },
            )
            assert bad.status_code == 400 and "reserved" in bad.json()["detail"].lower()

            ok = await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/axes",
                json={
                    "key": "clarity",
                    "display_name": "Clarity",
                    "kind": "single",
                    "allowed_values": [{"key": "clear"}, {"key": "uncertain"}],
                },
            )
            assert ok.status_code == 201, ok.text

    run(scenario())


def test_tag_runs_endpoints_404_on_unknown_dataset(tmp_path):
    """F-06: `POST /tag-runs/estimate` (even with >SELECT_ALL_ID_CAP image_ids) and
    `GET /tag-runs` return 404 for an unknown `dataset_id`."""
    from backend.services.image_filters import SELECT_ALL_ID_CAP

    async def scenario():
        async with api_env(tmp_path, foreign_keys=True) as env:
            missing_ds = "00000000-0000-0000-0000-000000000404"

            r_list = await env.client.get(f"{API}/datasets/{missing_ds}/attributes/tag-runs")
            assert r_list.status_code == 404, r_list.text

            r_est = await env.client.post(
                f"{API}/datasets/{missing_ds}/attributes/tag-runs/estimate",
                json={"provider_id": "prov-1", "model": "vision-model"},
            )
            assert r_est.status_code == 404, r_est.text

            # Oversized image_ids list must still 404 (dataset existence check runs BEFORE cap check).
            r_est_over = await env.client.post(
                f"{API}/datasets/{missing_ds}/attributes/tag-runs/estimate",
                json={
                    "provider_id": "prov-1",
                    "model": "vision-model",
                    "image_ids": [f"img-{i}" for i in range(SELECT_ALL_ID_CAP + 1)],
                },
            )
            assert r_est_over.status_code == 404, r_est_over.text

    run(scenario())


def test_create_and_update_axis_stats_in_multi_axis_dataset(tmp_path):
    """F-06: `create_axis` (`is_new=True`) and `update_axis` (`is_new=False`) return
    accurate single-axis stats isolated from other axes in a multi-axis dataset."""
    async def scenario():
        async with api_env(tmp_path, foreign_keys=True) as env:
            ds_id = (await env.create_dataset("attr-multi-axis-stats"))["id"]
            i1 = (await upload_image(env, ds_id, "a.png"))["id"]
            i2 = (await upload_image(env, ds_id, "b.png"))["id"]
            i3 = (await upload_image(env, ds_id, "c.png"))["id"]

            # Create axis 1 and populate assignments (1 manual fresh, 1 model stale).
            r_ax1 = await env.client.post(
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
            assert r_ax1.status_code == 201, r_ax1.text
            ax1 = r_ax1.json()
            assert ax1["value_counts"] == {}
            assert ax1["tagged_count"] == 0
            assert ax1["untagged_count"] == 3
            assert ax1["stale_count"] == 0

            await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/assign",
                json={"image_ids": [i1], "axis_id": ax1["id"], "set_values": ["char"]},
            )
            async with env.Session() as db:
                img2 = await db.get(Image, i2)
                db.add(ImageAttribute(
                    image_id=i2,
                    axis_id=ax1["id"],
                    value_key="bg",
                    source="model",
                    model="vision-m",
                    rubric_hash="outdated-hash",
                    pixel_tag=img2.pixel_tag,
                ))
                await db.commit()

            # Create axis 2 while axis 1 already has assignments -> fresh empty stats.
            r_ax2 = await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/axes",
                json={
                    "key": "lighting",
                    "display_name": "Lighting",
                    "kind": "multi",
                    "allowed_values": [
                        {"key": "day", "label": "Day"},
                        {"key": "night", "label": "Night"},
                        {"key": "neon", "label": "Neon"},
                    ],
                    "rubric": "Initial lighting rubric.",
                },
            )
            assert r_ax2.status_code == 201, r_ax2.text
            ax2 = r_ax2.json()
            assert ax2["value_counts"] == {}
            assert ax2["tagged_count"] == 0
            assert ax2["untagged_count"] == 3
            assert ax2["stale_count"] == 0

            # Assign multi-valued manual tags on i1 (2 values on 1 image), plus 2 fresh model rows on i2 & i3.
            await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/assign",
                json={"image_ids": [i1], "axis_id": ax2["id"], "set_values": ["day", "neon"]},
            )
            async with env.Session() as db:
                img2 = await db.get(Image, i2)
                img3 = await db.get(Image, i3)
                db.add_all([
                    ImageAttribute(
                        image_id=i2,
                        axis_id=ax2["id"],
                        value_key="day",
                        source="model",
                        model="vision-m",
                        rubric_hash=ax2["rubric_hash"],
                        pixel_tag=img2.pixel_tag,
                    ),
                    ImageAttribute(
                        image_id=i3,
                        axis_id=ax2["id"],
                        value_key="night",
                        source="model",
                        model="vision-m",
                        rubric_hash=ax2["rubric_hash"],
                        pixel_tag=img3.pixel_tag,
                    ),
                ])
                await db.commit()

            # Update axis 2 rubric -> rotates rubric_hash so i2 & i3 become stale, i1 stays fresh.
            r_up2 = await env.client.patch(
                f"{API}/datasets/{ds_id}/attributes/axes/{ax2['id']}",
                json={"rubric": "Revised lighting rubric."},
            )
            assert r_up2.status_code == 200, r_up2.text
            up2 = r_up2.json()
            assert up2["value_counts"] == {"day": 2, "neon": 1, "night": 1}
            assert up2["tagged_count"] == 3
            assert up2["untagged_count"] == 0
            assert up2["stale_count"] == 2
            assert up2["pruned_assignments"] == 0

            # Update axis 1 display_name -> returns axis 1's own stats, isolated from axis 2.
            r_up1 = await env.client.patch(
                f"{API}/datasets/{ds_id}/attributes/axes/{ax1['id']}",
                json={"display_name": "Primary Subject"},
            )
            assert r_up1.status_code == 200, r_up1.text
            up1 = r_up1.json()
            assert up1["value_counts"] == {"char": 1, "bg": 1}
            assert up1["tagged_count"] == 2
            assert up1["untagged_count"] == 1
            assert up1["stale_count"] == 1
            assert up1["pruned_assignments"] == 0

    run(scenario())
