"""The chat's image and filter numbers (M12 follow-up batch B, docs/dev/analyst/refs.md).

A number is per chat and per kind, the same image or filter keeps its number, a number
the chat never gave out reaches nothing, and an image that left the dataset resolves to
"no longer here" until a restore brings its row back under the same id.
"""
import json

from sqlalchemy import select

from backend.models import Chat, ChatRef, Dataset, Image
from backend.schemas.chat import PRIVACY_CATEGORIES
from backend.services import analyst_refs
from backend.services.analyst_refs import describe_filter
from backend.services.analyst_tools import run_tool
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image

ALL_ON = {c: True for c in PRIVACY_CATEGORIES}


async def _setup(env, n_images=3):
    ds = await env.create_dataset("refs")
    for i in range(n_images):
        await upload_image(env, ds["id"], name=f"img_{i}.png", data=png_bytes((i * 60, 20, 20)))
    async with env.Session() as db:
        chat = Chat(dataset_id=ds["id"])
        db.add(chat)
        await db.commit()
        ids = (await db.execute(select(Image.id).where(Image.dataset_id == ds["id"])
                                .order_by(Image.filename))).scalars().all()
        return ds["id"], chat.id, list(ids)


def test_numbers_are_per_chat_and_kept(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds_id, chat_id, ids = await _setup(env)
            async with env.Session() as db:
                first = await analyst_refs.number_images(db, chat_id, [ids[1], ids[0]])
                assert first == {ids[1]: 1, ids[0]: 2}
                # The same image keeps its number; a new one takes the next.
                again = await analyst_refs.number_images(db, chat_id, [ids[0], ids[2], ids[0]])
                assert again == {ids[0]: 2, ids[2]: 3}
                # Filters count on their own, and the same filter in another order is the same.
                a = await analyst_refs.number_filter(db, chat_id, {"captioned": True, "short_side_max": 768})
                b = await analyst_refs.number_filter(db, chat_id, {"short_side_max": 768, "captioned": True})
                c = await analyst_refs.number_filter(db, chat_id, {})
                assert (a, b, c) == (1, 1, 2)
                # Another chat starts again from 1.
                other = Chat(dataset_id=ds_id)
                db.add(other)
                await db.flush()
                assert await analyst_refs.number_images(db, other.id, [ids[2]]) == {ids[2]: 1}
                await db.commit()

                img, why = await analyst_refs.resolve_image(db, chat_id, ds_id, 3)
                assert img is not None and img.id == ids[2] and why is None
                img, why = await analyst_refs.resolve_image(db, chat_id, ds_id, 9)
                assert img is None and "has no image 9" in why

    run(scenario())


def test_an_image_that_left_resolves_to_nothing_until_it_returns(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds_id, chat_id, ids = await _setup(env)
            other = await env.create_dataset("elsewhere")
            async with env.Session() as db:
                await analyst_refs.number_images(db, chat_id, ids)
                await db.commit()

            # Moved to another dataset: a chat is about its own dataset.
            async with env.Session() as db:
                (await db.get(Image, ids[0])).dataset_id = other["id"]
                await db.commit()
                _img, why = await analyst_refs.resolve_image(db, chat_id, ds_id, 1)
                assert "no longer in this dataset" in why

            # Deleted, then back under its old id, as a restore re-inserts it.
            async with env.Session() as db:
                # Every column, deferred ones included, read as plain values.
                kept = dict((await db.execute(
                    select(*Image.__table__.columns).where(Image.id == ids[1]))).mappings().one())
                await db.delete(await db.get(Image, ids[1]))
                await db.commit()
                _img, why = await analyst_refs.resolve_image(db, chat_id, ds_id, 2)
                assert "no longer in this dataset" in why
                refs = await analyst_refs.chat_refs(db, chat_id, ds_id)
                assert refs["images"][1] == {"n": 2, "image_id": None, "file_name": None}
                db.add(Image(**kept))
                await db.commit()
                img, _why = await analyst_refs.resolve_image(db, chat_id, ds_id, 2)
                assert img is not None and img.id == ids[1]

            # The numbers go with the chat.
            async with env.Session() as db:
                await db.delete(await db.get(Chat, chat_id))
                await db.commit()
                assert (await db.execute(select(ChatRef).where(ChatRef.chat_id == chat_id))).first() is None

    run(scenario())


def test_the_tools_number_what_they_show(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds_id, chat_id, ids = await _setup(env)
            async with env.Session() as db:
                for img in (await db.execute(select(Image).where(Image.dataset_id == ds_id))).scalars():
                    img.caption_text = f"caption of {img.filename}"
                await db.commit()

            async def call(name, args):
                async with env.Session() as db:
                    ds = await db.get(Dataset, ds_id)
                    out = await run_tool(db, ds, name, json.dumps(args), ALL_ON, chat_id=chat_id)
                    await db.commit()
                    return out

            sample = await call("sample_captions", {"limit": 3})
            assert sample.text.count("[[image:") == 3
            # The same images keep their numbers on the next call.
            assert (await call("sample_captions", {"limit": 3})).text == sample.text

            count = await call("count_images", {"filter": {"captioned": True, "short_side_max": 768}})
            assert not count.error and "3 images match [[filter:1]]." in count.text
            assert "The filter: captioned · short side under 768 px" in count.text
            again = await call("count_images", {"filter": {"short_side_max": 768, "captioned": True}})
            assert "[[filter:1]]" in again.text

            one = await call("get_image", {"image": 1})
            assert not one.error and "[[image:1]]" in one.text and "16×16 px" in one.text
            by_name = await call("get_image", {"file_name": "IMG_2.png"})
            assert not by_name.error and "img_2.png" in by_name.text

            # The page gets every number, resolved.
            r = await env.client.get(f"{API}/chats/{chat_id}")
            assert r.status_code == 200, r.text
            refs = r.json()["refs"]
            assert [i["n"] for i in refs["images"]] == [1, 2, 3]
            assert {i["file_name"] for i in refs["images"]} == {"img_0.png", "img_1.png", "img_2.png"}
            assert refs["filters"] == [{
                "n": 1, "spec": {"captioned": True, "short_side_max": 768},
                "label": "captioned · short side under 768 px", "replaced": False,
                "is_set": False, "gone": False}]

    run(scenario())


def test_describe_filter_says_what_it_opens():
    assert describe_filter({}) == "all images"
    assert describe_filter({"captioned": False, "license_missing": True}) == "uncaptioned · no license"
    assert describe_filter({"score_field": "blur_score", "max_score_lt": 0.25}) == "blur score under 0.25"
    assert describe_filter({"score_is_null": True}) == "no aesthetic score"
    # As the filter builder reads them: a threshold beside score_is_null is ignored.
    assert describe_filter({"score_is_null": True, "max_score_lt": 0.5}) == "no aesthetic score"
    assert describe_filter({"caption_match": "needs_check", "in_rejects": False}) == (
        "outside rejects/ · caption needs a check")
    # A key it does not know is shown as itself, never dropped.
    assert describe_filter({"made_up": 3}) == "made_up: 3"
    # Widened fields: inclusive/exclusive bounds, label_match=all, custom license redaction, video, content group.
    assert describe_filter({"file_size_min": 1024, "file_size_max": 2_097_152}) == "file size 1 KB–2 MB"
    assert describe_filter({"mp_min": 1.0, "mp_max": 4.0}) == "megapixels ≥ 1 and < 4 MP"
    assert describe_filter({"format_filter": "png", "label_missing": True}) == "format PNG · no labels"
    assert describe_filter({"label_filter": '["a","b"]', "label_match": "all"}, {"a": "Cat", "b": "Night"}) == (
        'labeled "Cat" and "Night"')
    assert describe_filter({"license_filter": '["CC-BY-4.0","other:secret"]'}) == (
        "license CC BY 4.0 or a custom license")
    assert describe_filter({"license_filter": '["other:secret"]'}, {}) == "license secret"
    assert describe_filter({"source_video_id": "v1"}, {}, video_names={"v1": "clip.mp4"}) == 'frames from "clip.mp4"'
    assert describe_filter({"content_group": "g1", "content_typical": "most"}, {},
                           content_groups={"g1": (0, "custom", "Portraits")}) == (
        'most typical 25% of content group "Portraits"')
    assert describe_filter({"content_group": "g1", "content_typical": "least", "captioned": False}) == (
        "uncaptioned · least typical 25% of a content group")
    assert describe_filter({"content_group": "g1", "content_typical": "least", "captioned": False}, {},
                           content_groups={"g1": (0, "custom", "Portraits")}) == (
        'uncaptioned · least typical 25% of content group "Portraits"')
    assert describe_filter({"content_group": "g_gone"}, {}, content_groups={}) == "a replaced content group"


def test_attached_gallery_filter_preview_and_send(tmp_path, fake_llm):
    """Attaching a gallery filter peeks its number on preview (writing no ChatRef rows),
    reports privacy warnings for disabled categories, stores `attached_filter` on send,
    and renders both pending and historical attachment lines."""
    from backend.models import ChatRef, OpenAIProvider

    async def scenario():
        async with api_env(tmp_path) as env:
            ds_id, chat_id, _ids = await _setup(env)
            async with env.Session() as db:
                p = OpenAIProvider(
                    name="local", base_url="http://localhost:9/v1", default_model="fake-1",
                    tools_probe={"fake-1": {"ok": False, "checked_at": "2026-01-01T00:00:00+00:00", "detail": "test setup"}},
                )
                db.add(p)
                await db.flush()
                chat = await db.get(Chat, chat_id)
                chat.provider_id = p.id
                chat.model = "fake-1"
                # Turn off file_names to exercise filter_privacy_warnings.
                chat.privacy = {
                    "numbers": True, "identity": True, "notes": True, "tags": True,
                    "captions": True, "file_names": False, "sources": True, "prompts": True, "images": False,
                }
                await db.commit()

            # Preview peeks [[filter:1]], writes 0 ChatRef rows, and flags file_names warning.
            spec = {"subfolder": "portraits", "captioned": False}
            r = await env.client.post(f"{API}/chats/{chat_id}/preview-context",
                                      json={"draft": "Look at these", "filter_spec": spec})
            assert r.status_code == 200, r.text
            body = r.json()
            assert body["dropped_filter"] is False
            assert body["filter_privacy_warnings"] == ["file_names"]
            user_msg = body["messages"][-1]["content"]
            assert "Attached filter: [[filter:1]]" in user_msg
            assert 'in "portraits" and below' in user_msg
            async with env.Session() as db:
                assert (await db.execute(select(ChatRef).where(ChatRef.chat_id == chat_id))).scalars().all() == []

            # Preview drops a filter pointing at a missing/replaced content group without failing.
            r = await env.client.post(f"{API}/chats/{chat_id}/preview-context",
                                      json={"draft": "hi", "filter_spec": {"content_group": "missing-group"}})
            assert r.status_code == 200 and r.json()["dropped_filter"] is True

            # Send rejects a replaced content group with 422.
            r = await env.client.post(f"{API}/chats/{chat_id}/messages",
                                      json={"content": "hi", "filter_spec": {"content_group": "missing-group"}})
            assert r.status_code == 422

            # Send with valid filter stores attached_filter and numbers it once.
            r = await env.client.post(f"{API}/chats/{chat_id}/messages",
                                      json={"content": "Check these", "filter_spec": spec})
            assert r.status_code == 200, r.text
            detail = (await env.client.get(f"{API}/chats/{chat_id}")).json()
            user_rows = [m for m in detail["messages"] if m["role"] == "user"]
            assert len(user_rows) == 1 and user_rows[0]["attached_filter"] == 1
            assert len(detail["refs"]["filters"]) == 1
            assert detail["refs"]["filters"][0]["n"] == 1
            assert detail["refs"]["filters"][0]["replaced"] is False

            # Subsequent preview shows the earlier attachment line in history — and redacts
            # disabled categories (file_names is off, so "portraits" is withheld in history!).
            r = await env.client.post(f"{API}/chats/{chat_id}/preview-context", json={"draft": "Next question"})
            assert r.status_code == 200
            history_user = next(m["content"] for m in r.json()["messages"] if m["role"] == "user")
            assert "Attached filter earlier: [[filter:1]]" in history_user
            assert "portraits" not in history_user
            assert "in the subfolder given" in history_user

            # Reject invalid "other:" license and unbounded mp_min cleanly (422, never 400/500).
            for bad_spec in ({"license_filter": '["other:"]'}, {"mp_min": 1e20}):
                r = await env.client.post(f"{API}/chats/{chat_id}/preview-context",
                                          json={"draft": "hi", "filter_spec": bad_spec})
                assert r.status_code == 422, (bad_spec, r.status_code, r.text)

    run(scenario())


def test_canonicalize_filter_dedupes_and_strips_defaults():
    """Equivalent filters (reordered lists, default flags, jpg/JPEG case) canonicalize to
    the same dict/key, and `describe_filter` preserves both `max_score` and `max_score_lt`."""
    a = analyst_refs.canonicalize_filter({
        "label_filter": '["b", "a", "a"]',
        "label_match": "any",
        "license_filter": '["MIT", "CC-BY-4.0"]',
        "score_filters": json.dumps([
            {"field": "blur_score", "min": 50},
            {"field": "aesthetic_score", "max": 8},
            {"field": "noise_score"},  # blank bounds stripped
        ]),
        "look_for_answer": "yes",
        "score_is_null": False,
        "detection_score_null": False,
        "format_filter": "jpg",
        "search": "fox",
    })
    b = analyst_refs.canonicalize_filter({
        "label_filter": '["a", "b"]',
        "license_filter": '["CC-BY-4.0", "MIT"]',
        "score_filters": json.dumps([
            {"field": "aesthetic_score", "max": 8},
            {"field": "blur_score", "min": 50},
        ]),
        "format_filter": "JPEG",
        "search": "fox",
    })
    assert a == b
    assert analyst_refs.filter_key(a) == analyst_refs.filter_key(b)
    assert "label_match" not in a and "look_for_answer" not in a
    assert "score_is_null" not in a and "detection_score_null" not in a
    assert a["format_filter"] == "JPEG"
    # Blank score_filters alone canonicalizes to empty {}.
    assert analyst_refs.canonicalize_filter({"score_filters": '[{"field":"aesthetic_score"}]'}) == {}
    # `describe_filter` never drops `max_score_lt` when `min_score` and `max_score` are both set.
    desc = describe_filter({"score_field": "blur_score", "min_score": 10, "max_score": 80, "max_score_lt": 75})
    assert "10–80" in desc and "under 75" in desc


def test_filter_spec_validation_rejects_bad_inputs():
    """`FilterSpec` validates JSON lists, bounds, field names, and mutually exclusive pairs."""
    import pytest
    from pydantic import ValidationError

    from backend.schemas.health import FilterSpec

    bad_specs = [
        {"score_filters": "not-json"},
        {"score_filters": json.dumps([{"field": "aesthetic_score", "min": 1}] * 21)},
        {"score_filters": json.dumps([{"field": "not_a_score", "min": 1}])},
        {"score_filters": json.dumps([{"field": "aesthetic_score", "min": True}])},
        {"score_filters": json.dumps([{"field": "aesthetic_score", "min": 1e9}])},
        {"license_filter": json.dumps(["CC-BY-4.0"] * 51)},
        {"label_filter": json.dumps([f"id{i}" for i in range(101)])},
        {"label_missing": True, "label_filter": '["a"]'},
        {"license_missing": True, "license_filter": '["CC-BY-4.0"]'},
        {"look_for_answer": "no"},
        {"content_typical": "most"},
    ]
    for spec in bad_specs:
        with pytest.raises(ValidationError):
            FilterSpec(**spec)


def test_describe_filter_for_privacy_and_categories(tmp_path):
    """`describe_filter_for_privacy` redacts every disabled privacy category while keeping
    public vocabulary (built-in licenses, Auto group numbers, same-chat look-for phrases)."""
    from backend.models import (
        ChatAction,
        ChatMessage,
        ContentGroup,
        ContentGrouping,
        Label,
        LookForRun,
        Video,
    )

    async def scenario():
        async with api_env(tmp_path) as env:
            ds_id, chat_id, _ids = await _setup(env)
            async with env.Session() as db:
                lbl_a = Label(name="SECRETLBL_A")
                lbl_b = Label(name="SECRETLBL_B")
                vid = Video(dataset_id=ds_id, filename="SECRETVID.mp4", file_path="SECRETVID.mp4")
                db.add_all([lbl_a, lbl_b, vid])
                await db.flush()

                msg = ChatMessage(chat_id=chat_id, seq=0, role="assistant", content="ok", status="complete")
                db.add(msg)
                await db.flush()
                act = ChatAction(message_id=msg.id, seq=0, action="look_for", arg="CHAT_PHRASE", scope_kind="all", status="done")
                db.add(act)
                await db.flush()
                own_run = LookForRun(
                    dataset_id=ds_id, phrase="CHAT_PHRASE", exclude=None, model="m", config="c",
                    scope={}, trial_size=0, ordered=False, chat_action_id=act.id,
                )
                gal_run = LookForRun(
                    dataset_id=ds_id, phrase="GAL_PHRASE", exclude=None, model="m", config="c",
                    scope={}, trial_size=0, ordered=False, chat_action_id=None,
                )
                db.add_all([own_run, gal_run])
                await db.flush()
                act.result = {"look_for_run_id": own_run.id}

                cg_custom = ContentGrouping(dataset_id=ds_id, mode="custom", k=2, image_total=3, vector_count=3, seconds=0.05)
                db.add(cg_custom)
                await db.flush()
                g_cust = ContentGroup(grouping_id=cg_custom.id, index=0, kind="custom", size=2,
                                      name="CUSTOM_CG_SECRET", category="Custom", terms=[])
                g_other = ContentGroup(grouping_id=cg_custom.id, index=1, kind="other", size=1,
                                       name="Other / Unmatched", category="Custom", terms=[])
                g_auto = ContentGroup(grouping_id=cg_custom.id, index=2, kind="auto", size=2,
                                      name="AUTO_TAG_SECRET", category="Tags", terms=["tag1"])
                db.add_all([g_cust, g_other, g_auto])
                await db.commit()

                none_on = {c: False for c in PRIVACY_CATEGORIES}

                # Search requires file_names + captions; redacted when either is off.
                s_spec = {"search": "SECRET_SEARCH"}
                assert {"numbers", "file_names", "captions"} <= await analyst_refs.attached_filter_categories(
                    db, chat_id, ds_id, s_spec)
                s_priv = await analyst_refs.describe_filter_for_privacy(db, chat_id, ds_id, s_spec, none_on)
                assert "SECRET_SEARCH" not in s_priv and "matching a search query" in s_priv

                # Video requires file_names.
                v_spec = {"source_video_id": vid.id}
                assert "file_names" in await analyst_refs.attached_filter_categories(db, chat_id, ds_id, v_spec)
                v_priv = await analyst_refs.describe_filter_for_privacy(db, chat_id, ds_id, v_spec, none_on)
                assert "SECRETVID" not in v_priv and "frames from the video given" in v_priv

                # Labels (any/all) and detections require tags.
                l_spec = {"label_filter": json.dumps([lbl_a.id, lbl_b.id]), "label_match": "all",
                          "detection_label": "SECRET_DET", "detection_label_exact": True}
                assert "tags" in await analyst_refs.attached_filter_categories(db, chat_id, ds_id, l_spec)
                l_priv = await analyst_refs.describe_filter_for_privacy(db, chat_id, ds_id, l_spec, none_on)
                assert "SECRETLBL" not in l_priv and "SECRET_DET" not in l_priv
                assert "with all the labels given" in l_priv and "with matching detection" in l_priv

                # Mixed built-in + custom license: built-in stays visible, custom redacted when sources off.
                lic_spec = {"license_filter": json.dumps(["CC-BY-4.0", "other:SECRET_LIC"])}
                assert "sources" in await analyst_refs.attached_filter_categories(db, chat_id, ds_id, lic_spec)
                lic_priv = await analyst_refs.describe_filter_for_privacy(db, chat_id, ds_id, lic_spec, none_on)
                assert "CC BY 4.0" in lic_priv and "a custom license" in lic_priv and "SECRET_LIC" not in lic_priv

                # Look-for: same-chat run keeps its phrase; gallery run requires identity.
                own_priv = await analyst_refs.describe_filter_for_privacy(
                    db, chat_id, ds_id, {"look_for_run": own_run.id}, none_on)
                assert "CHAT_PHRASE" in own_priv
                assert "identity" not in await analyst_refs.attached_filter_categories(
                    db, chat_id, ds_id, {"look_for_run": own_run.id})
                gal_priv = await analyst_refs.describe_filter_for_privacy(
                    db, chat_id, ds_id, {"look_for_run": gal_run.id}, none_on)
                assert "GAL_PHRASE" not in gal_priv and "look-for" in gal_priv.lower()
                assert "identity" in await analyst_refs.attached_filter_categories(
                    db, chat_id, ds_id, {"look_for_run": gal_run.id})

                # Content groups: custom -> identity, auto/Tags -> tags, other -> no extra category.
                c_priv = await analyst_refs.describe_filter_for_privacy(
                    db, chat_id, ds_id, {"content_group": g_cust.id}, none_on)
                assert "CUSTOM_CG_SECRET" not in c_priv and "content group Group 1" in c_priv
                assert "identity" in await analyst_refs.attached_filter_categories(
                    db, chat_id, ds_id, {"content_group": g_cust.id})

                a_priv = await analyst_refs.describe_filter_for_privacy(
                    db, chat_id, ds_id, {"content_group": g_auto.id}, none_on)
                assert "AUTO_TAG_SECRET" not in a_priv and "content group Group 3" in a_priv
                assert "tags" in await analyst_refs.attached_filter_categories(
                    db, chat_id, ds_id, {"content_group": g_auto.id})

                o_cats = await analyst_refs.attached_filter_categories(
                    db, chat_id, ds_id, {"content_group": g_other.id})
                assert o_cats == {"numbers"}

    run(scenario())


def test_check_attachable_filter_and_replaced_ref_flag(tmp_path):
    """`check_attachable_filter` drops deleted/foreign videos and look-for runs and empty
    canonical specs on preview; `GET /chats/{id}` sets `FilterRefOut.replaced=True` after
    a regroup deletes the old content group."""
    from backend.models import ContentGroup, ContentGrouping, LookForRun, Video

    async def scenario():
        async with api_env(tmp_path) as env:
            ds_id, chat_id, _ids = await _setup(env)
            other_ds = await env.create_dataset("foreign_refs")

            async with env.Session() as db:
                f_vid = Video(dataset_id=other_ds["id"], filename="f.mp4", file_path="f.mp4")
                f_run = LookForRun(dataset_id=other_ds["id"], phrase="hat", exclude=None,
                                   model="m", config="c", scope={}, trial_size=0, ordered=False)
                cg = ContentGrouping(dataset_id=ds_id, mode="custom", k=1, image_total=3, vector_count=3, seconds=0.05)
                db.add_all([f_vid, f_run, cg])
                await db.flush()
                grp = ContentGroup(grouping_id=cg.id, index=0, kind="custom", size=3,
                                   name="OldGroup", category="Custom", terms=[])
                db.add(grp)
                await db.flush()
                grp_id = grp.id
                await analyst_refs.number_filter(db, chat_id, {"content_group": grp_id})
                await db.commit()

            # Before regroup: replaced is False.
            refs = (await env.client.get(f"{API}/chats/{chat_id}")).json()["refs"]["filters"]
            assert refs[0]["replaced"] is False

            # Preview drops foreign video, foreign look-for run, and blank score_filters row.
            for spec in (
                {"source_video_id": f_vid.id},
                {"look_for_run": f_run.id},
                {"score_filters": '[{"field":"aesthetic_score"}]'},
            ):
                r = await env.client.post(f"{API}/chats/{chat_id}/preview-context",
                                          json={"draft": "hi", "filter_spec": spec})
                assert r.status_code == 200 and r.json()["dropped_filter"] is True, (spec, r.text)

            # Delete the content group (simulating a regroup) -> FilterRefOut.replaced becomes True.
            async with env.Session() as db:
                assert await analyst_refs.missing_filter_target(db, ds_id, {"content_group": grp_id}) is None
                assert await analyst_refs.missing_filter_target(db, ds_id, {"source_video_id": f_vid.id}) == "source_video_id"
                assert await analyst_refs.missing_filter_target(db, ds_id, {"look_for_run": f_run.id}) == "look_for_run"
                await db.delete(await db.get(ContentGroup, grp_id))
                await db.commit()
                assert await analyst_refs.missing_filter_target(db, ds_id, {"content_group": grp_id}) == "content_group"
            refs_after = (await env.client.get(f"{API}/chats/{chat_id}")).json()["refs"]["filters"]
            assert refs_after[0]["replaced"] is True
            assert refs_after[0]["label"] == "a replaced content group"

    run(scenario())


def test_attached_filter_failed_turn_privacy_withholding_and_peek_order(tmp_path, fake_llm):
    """Covers three attached-filter invariants:
    1) A failed earlier turn with an attached filter NEVER leaks unredacted names or counts
       after privacy is tightened (regression for failed-turn resend bug).
    2) Tightening a category exposed by a completed attached-filter turn withholds that reply
       in history on the next turn.
    3) Preview `peek_filter` coordinates `ahead` with `_look_for_lines` so preview and send
       assign identical `[[filter:N]]` numbers (both distinct and matching)."""
    from backend.models import ChatAction, ChatMessage, LookForResult, LookForRun, OpenAIProvider

    async def scenario():
        async with api_env(tmp_path) as env:
            ds_id, chat_id, ids = await _setup(env)
            async with env.Session() as db:
                p = OpenAIProvider(
                    name="local", base_url="http://localhost:9/v1", default_model="fake-1",
                    tools_probe={"fake-1": {"ok": False, "checked_at": "2026-01-01T00:00:00+00:00", "detail": "test setup"}},
                )
                db.add(p)
                await db.flush()
                chat = await db.get(Chat, chat_id)
                chat.provider_id = p.id
                chat.model = "fake-1"
                chat.privacy = {**ALL_ON, "images": False}
                # Seed a chat-owned look-for run so `_look_for_lines` will number a filter.
                m0 = ChatMessage(chat_id=chat_id, seq=0, role="assistant", content="ran look-for", status="complete")
                db.add(m0)
                await db.flush()
                act = ChatAction(message_id=m0.id, seq=0, action="look_for", arg="fox", scope_kind="all", status="done")
                db.add(act)
                await db.flush()
                lf = LookForRun(dataset_id=ds_id, phrase="fox", exclude=None, model="m", config="c",
                                scope={}, trial_size=0, ordered=False, chat_action_id=act.id)
                db.add(lf)
                await db.flush()
                act.result = {"look_for_run_id": lf.id}
                db.add(LookForResult(run_id=lf.id, image_id=ids[0], rank=0, answer="yes"))
                await db.commit()
                lf_id = lf.id

            # 3) Preview with a distinct draft_filter: draft gets [[filter:1]], look-for gets [[filter:2]].
            distinct_spec = {"subfolder": "CLIENT_SECRET"}
            prev = (await env.client.post(f"{API}/chats/{chat_id}/preview-context",
                                          json={"draft": "check", "filter_spec": distinct_spec})).json()
            assert "Attached filter: [[filter:1]]" in prev["messages"][-1]["content"]
            assert "Its yeses: [[filter:2]]." in prev["messages"][0]["content"]

            # Preview with the SAME filter as the look-for run deduplicates both to [[filter:1]].
            same_prev = (await env.client.post(f"{API}/chats/{chat_id}/preview-context",
                                               json={"draft": "check", "filter_spec": {"look_for_run": lf_id}})).json()
            assert "Attached filter: [[filter:1]]" in same_prev["messages"][-1]["content"]
            assert "Its yeses: [[filter:1]]." in same_prev["messages"][0]["content"]

            # Now turn off file_names and send `distinct_spec` — send must match preview's numbering
            # (draft [[filter:1]], look-for [[filter:2]]) and mark file_names sent on the reply's manifest.
            await env.client.patch(f"{API}/chats/{chat_id}", json={"privacy": {**ALL_ON, "file_names": False, "images": False}})
            r = await env.client.post(f"{API}/chats/{chat_id}/messages",
                                      json={"content": "Inspect subfolder", "filter_spec": distinct_spec})
            assert r.status_code == 200, r.text
            detail = (await env.client.get(f"{API}/chats/{chat_id}")).json()
            user_m = [m for m in detail["messages"] if m["role"] == "user"][-1]
            assert user_m["attached_filter"] == 1
            lf_ref = next(f for f in detail["refs"]["filters"] if f["spec"].get("look_for_run") == lf_id)
            assert lf_ref["n"] == 2

            # 2) Because file_names is off now and the reply's manifest recorded file_names sent
            #    (via the attached filter), the next preview withholds that answering reply!
            next_prev = (await env.client.post(f"{API}/chats/{chat_id}/preview-context",
                                               json={"draft": "follow up"})).json()
            assert next_prev["manifest"]["history_withheld"] >= 1

            # 1) Simulate a failed turn with an attached filter on a second chat, then turn off
            #    file_names before previewing/sending the next turn -> must NOT leak folder name or count.
            r_c2 = await env.client.post(f"{API}/datasets/{ds_id}/chats", json={"provider_id": p.id})
            chat2_id = r_c2.json()["id"]
            async with env.Session() as db:
                fnum = await analyst_refs.number_filter(db, chat2_id, {"subfolder": "FAILED_SECRET"})
                db.add(ChatMessage(chat_id=chat2_id, seq=0, role="user", content="first try",
                                   status="complete", attached_filter=fnum))
                db.add(ChatMessage(chat_id=chat2_id, seq=1, role="assistant", content="",
                                   status="error", error_kind="provider"))
                chat2 = await db.get(Chat, chat2_id)
                chat2.privacy = {c: (c == "numbers") for c in PRIVACY_CATEGORIES}
                await db.commit()

            p2 = (await env.client.post(f"{API}/chats/{chat2_id}/preview-context",
                                        json={"draft": "retry without filter"})).json()
            joined = "\n".join(m["content"] for m in p2["messages"])
            assert "FAILED_SECRET" not in joined
            assert "Attached filter earlier: [[filter:1]] (in the subfolder given)." in joined
            assert "matching images" not in joined

    run(scenario())


def test_step5_score_filters_dedup_and_look_for_no_preview_peek_parity(tmp_path, fake_llm):
    """Decision 25 Step 5:
    1) `canonicalize_filter` deduplicates identical `score_filters` entries.
    2) `describe_filter` formats combined two-score + subfolder + look-for-no specs cleanly.
    3) Preview `peek_filter` coordinates `ahead` across BOTH yeses and noes in `_look_for_lines`
       alongside a `draft_filter`, matching the exact numbers assigned on send."""
    from backend.models import ChatAction, ChatMessage, LookForResult, LookForRun, OpenAIProvider

    c1 = analyst_refs.canonicalize_filter({"score_filters": json.dumps([
        {"field": "blur_score", "min": 120},
        {"field": "aesthetic_score", "min": 7.0},
        {"field": "blur_score", "min": 120.0},
    ])})
    c2 = analyst_refs.canonicalize_filter({"score_filters": json.dumps([
        {"field": "aesthetic_score", "min": 7},
        {"field": "blur_score", "min": 120},
    ])})
    assert c1 == c2

    combined_spec = {
        "look_for_run": "run-1",
        "look_for_answer": "no",
        "subfolder": "ep01",
        **c1,
    }
    named_words = analyst_refs.describe_filter(combined_spec, {}, {"run-1": "motion blur"})
    assert 'answered no by looking for "motion blur"' in named_words
    assert 'in "ep01" and below' in named_words
    assert "aesthetic score ≥ 7" in named_words and "blur score ≥ 120" in named_words
    redacted_words = analyst_refs.describe_filter(combined_spec)
    assert "answered no by a look-for run" in redacted_words
    assert "in the subfolder given" in redacted_words and "ep01" not in redacted_words

    async def scenario():
        async with api_env(tmp_path) as env:
            ds_id, chat_id, ids = await _setup(env)
            async with env.Session() as db:
                p = OpenAIProvider(
                    name="local", base_url="http://localhost:9/v1", default_model="fake-1",
                    tools_probe={"fake-1": {"ok": False, "checked_at": "2026-01-01T00:00:00+00:00", "detail": "test setup"}},
                )
                db.add(p)
                await db.flush()
                chat = await db.get(Chat, chat_id)
                chat.provider_id = p.id
                chat.model = "fake-1"
                chat.privacy = {**ALL_ON, "images": False}
                m0 = ChatMessage(chat_id=chat_id, seq=0, role="assistant", content="ran look-for", status="complete")
                db.add(m0)
                await db.flush()
                act = ChatAction(message_id=m0.id, seq=0, action="look_for", arg="blur", scope_kind="all", status="done")
                db.add(act)
                await db.flush()
                lf = LookForRun(dataset_id=ds_id, phrase="blur", exclude=None, model="m", config="c",
                                scope={}, trial_size=0, ordered=False, chat_action_id=act.id)
                db.add(lf)
                await db.flush()
                act.result = {"look_for_run_id": lf.id}
                db.add_all([
                    LookForResult(run_id=lf.id, image_id=ids[0], rank=0, answer="yes"),
                    LookForResult(run_id=lf.id, image_id=ids[1], rank=1, answer="no"),
                ])
                await db.commit()
                lf_id = lf.id

            # Preview with distinct draft_filter: draft -> 1, yeses -> 2, noes -> 3.
            distinct = {"captioned": False}
            prev = (await env.client.post(
                f"{API}/chats/{chat_id}/preview-context",
                json={"draft": "hi", "filter_spec": distinct},
            )).json()
            assert "Attached filter: [[filter:1]]" in prev["messages"][-1]["content"]
            assert "Its yeses: [[filter:2]]. Its noes: [[filter:3]]." in prev["messages"][0]["content"]

            # Preview with draft_filter matching the NO filter deduplicates both to 1, yeses -> 2.
            no_spec = {"look_for_run": lf_id, "look_for_answer": "no"}
            prev_same = (await env.client.post(
                f"{API}/chats/{chat_id}/preview-context",
                json={"draft": "hi", "filter_spec": no_spec},
            )).json()
            assert "Attached filter: [[filter:1]]" in prev_same["messages"][-1]["content"]
            assert "Its yeses: [[filter:2]]. Its noes: [[filter:1]]." in prev_same["messages"][0]["content"]

            # Real send with `distinct` assigns the exact same numbers: draft=1, yeses=2, noes=3.
            r = await env.client.post(
                f"{API}/chats/{chat_id}/messages",
                json={"content": "hi", "filter_spec": distinct},
            )
            assert r.status_code == 200, r.text
            detail = (await env.client.get(f"{API}/chats/{chat_id}")).json()
            by_n = {f["n"]: f["spec"] for f in detail["refs"]["filters"]}
            assert by_n[1] == {"captioned": False}
            assert by_n[2] == {"look_for_run": lf_id}
            assert by_n[3] == {"look_for_run": lf_id, "look_for_answer": "no"}

    run(scenario())
