"""Tests for Decision 25 Step 8: `make_set` tool, `make_set_service`, recipe rendering,
Step 5 refusal pointers, and single-copy `_FILTER_SCHEMA` (dropping `sample_captions.filter`).
"""
import json
import re

from sqlalchemy import select

from backend.models import (
    Chat,
    ChatImageSet,
    ChatToolCall,
    ContentGroup,
    ContentGroupMember,
    ContentGrouping,
    Dataset,
    Image,
    ImageLabel,
    Label,
    LookForResult,
    LookForRun,
    Video,
)
from backend.services import analyst_context, analyst_refs, analyst_tools, image_set_service
from backend.services.analyst_tools import TOOLS, run_tool
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image

ALL_ON = {c: True for c in (
    "numbers", "identity", "notes", "tags", "captions", "file_names", "sources", "prompts", "images"
)}


def _privacy(on: set[str]) -> dict[str, bool]:
    return {c: (c in on) for c in ALL_ON}


async def _make_chat(env, ds_id: str) -> str:
    async with env.Session() as db:
        chat = Chat(dataset_id=ds_id, title="test-make-set")
        db.add(chat)
        await db.commit()
        return chat.id


async def _call(env, ds_id: str, chat_id: str, name: str, args: dict, privacy: dict[str, bool] = ALL_ON):
    async with env.Session() as db:
        ds = await db.get(Dataset, ds_id)
        out = await run_tool(db, ds, name, json.dumps(args), privacy, chat_id=chat_id)
        await db.commit()
        return out


def _first_filter_num(text: str) -> int:
    m = re.search(r"\[\[filter:(\d+)\]\]", text)
    assert m, text
    return int(m.group(1))


def test_make_set_live_filter_fast_path_and_step5_refusal_pointers(tmp_path):
    """Pure `all_of` that fits in one `FilterSpec` returns a live filter without creating a
    `ChatImageSet`; conflicting `all_of` falls back to a fixed set; Step 5 `_merge_filters`
    conflicting-key refusals now name `make_set`."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("fast-path")
            i1 = await upload_image(env, ds["id"], "a1.png", png_bytes((10, 20, 30)), subfolder="ep01")
            i2 = await upload_image(env, ds["id"], "a2.png", png_bytes((40, 50, 60)), subfolder="ep02")
            await env.client.put(f"{API}/captions/image/{i1['id']}", json={"caption_text": "hello"})
            await env.client.put(f"{API}/captions/image/{i2['id']}", json={"caption_text": "world"})
            chat_id = await _make_chat(env, ds["id"])

            c_sub1 = await _call(env, ds["id"], chat_id, "count_images", {"filter": {"subfolder": "ep01"}})
            c_sub2 = await _call(env, ds["id"], chat_id, "count_images", {"filter": {"subfolder": "ep02"}})
            c_cap = await _call(env, ds["id"], chat_id, "count_images", {"filter": {"captioned": True}})
            f_sub1 = _first_filter_num(c_sub1.text)
            f_sub2 = _first_filter_num(c_sub2.text)
            f_cap = _first_filter_num(c_cap.text)

            # Disjoint all_of -> live filter, 0 ChatImageSet rows created.
            live = await _call(env, ds["id"], chat_id, "make_set", {"all_of": [f_sub1, f_cap]})
            assert not live.error
            assert "1 images match" in live.text and "Live filter" in live.text
            f_live = _first_filter_num(live.text)
            async with env.Session() as db:
                sets = (await db.execute(select(ChatImageSet).where(ChatImageSet.chat_id == chat_id))).scalars().all()
                assert sets == []
                spec = await analyst_refs.resolve_filter(db, chat_id, f_live)
                assert spec == {"captioned": True, "subfolder": "ep01"}

            # Step 5 conflicting-key refusal in count_images now names `make_set`.
            conflict = await _call(
                env, ds["id"], chat_id, "count_images",
                {"filter_number": f_sub1, "filter": {"subfolder": "ep02"}},
            )
            assert conflict.error and "subfolder" in conflict.text and "make_set" in conflict.text

            # `any_of` creates a fixed set covering both ep01 and ep02.
            union_out = await _call(env, ds["id"], chat_id, "make_set", {"any_of": [f_sub1, f_sub2]})
            assert not union_out.error and "2 images in" in union_out.text and "Fixed set" in union_out.text
            f_union = _first_filter_num(union_out.text)
            async with env.Session() as db:
                spec = await analyst_refs.resolve_filter(db, chat_id, f_union)
                assert spec and "image_set" in spec
                set_row = await image_set_service.get_set(db, ds["id"], spec["image_set"])
                assert set_row is not None and set_row.kind == "make_set" and set_row.member_count == 2
                # User chip gets full folder names; model result redacts them.
                user_desc = await analyst_refs.describe_filter_for_db(db, ds["id"], spec, chat_id=chat_id)
                assert '"ep01"' in user_desc and '"ep02"' in user_desc and " OR " in user_desc
                model_desc = await analyst_refs.describe_filter_for_model(db, chat_id, ds["id"], spec, ALL_ON)
                assert "ep01" not in model_desc and "ep02" not in model_desc

            # Conflicting `all_of` (two different subfolders) falls back cleanly to 0 matches (no set created).
            empty_out = await _call(env, ds["id"], chat_id, "make_set", {"all_of": [f_sub1, f_sub2]})
            assert not empty_out.error and "0 images match" in empty_out.text

    run(scenario())


def test_make_set_build_a_set_and_percentile_ranking(tmp_path):
    """Covers `all_of` + `any_of` + `none_of`, 1–3 `rank_by` fields with midrank percentile
    averaging on ties, missing-score exclusion counts, mixed `aesthetic_model` warning,
    deterministic `random`, `take`, `take_percent` (nearest whole number), and `per`."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("build-a-set")
            specs = [
                ("scene_a", "sa_01.png", 8.8, 240.0, 5.0, "laion", True),
                ("scene_a", "sa_02.png", 8.2, 200.0, 10.0, "laion", False),
                ("scene_a", "sa_03.png", 7.6, 170.0, 20.0, "laion", False),
                ("scene_a", "sa_04.png", 7.1, 130.0, 30.0, "laion", False),
                ("scene_a", "sa_05.png", 5.0, 220.0, 15.0, "laion", False),
                ("scene_b", "sb_01.png", 8.5, 90.0, 8.0, "laion", False),
                ("scene_b", "sb_02.png", 8.4, 210.0, 12.0, "laion", False),
                ("scene_b", "sb_03.png", 7.9, 185.0, 18.0, "laion", False),
                ("scene_b", "sb_04.png", 7.3, 140.0, 25.0, "laion", False),
                ("scene_b", "sb_05.png", 8.6, 230.0, 4.0, "laion", True),
                ("", "root_01.png", 9.0, 300.0, 2.0, "laion", False),
                ("scene_a", "sa_unscored.png", 8.0, None, None, "laion", False),
            ]
            ids: dict[str, str] = {}
            for sub, fname, _a, _b, _n, _m, _w in specs:
                row = await upload_image(env, ds["id"], fname, png_bytes((20, 30, 40)), subfolder=sub)
                ids[fname] = row["id"]
            async with env.Session() as db:
                for _sub, fname, aes, blur, noise, model, wm in specs:
                    img = await db.get(Image, ids[fname])
                    img.aesthetic_score = aes
                    img.aesthetic_model = model
                    img.blur_score = blur
                    img.noise_score = noise
                    if wm:
                        img.quality_flags = {"has_watermark": True}
                await db.commit()

            chat_id = await _make_chat(env, ds["id"])
            f_a = _first_filter_num((await _call(env, ds["id"], chat_id, "count_images", {"filter": {"subfolder": "scene_a"}})).text)
            f_b = _first_filter_num((await _call(env, ds["id"], chat_id, "count_images", {"filter": {"subfolder": "scene_b"}})).text)
            f_scores = _first_filter_num((await _call(env, ds["id"], chat_id, "count_images", {
                "filter": {"scores": [{"field": "aesthetic_score", "min": 7.0}, {"field": "blur_score", "min": 120.0}]},
            })).text)
            f_wm = _first_filter_num((await _call(env, ds["id"], chat_id, "count_images", {"filter": {"quality_flag": "has_watermark"}})).text)

            # Build-a-set: top 2 sharpest per folder in scene_a/scene_b, aesthetic>=7, blur>=120, no watermark.
            out = await _call(env, ds["id"], chat_id, "make_set", {
                "all_of": [f_scores],
                "any_of": [f_a, f_b],
                "none_of": [f_wm],
                "rank_by": [{"field": "blur_score"}],
                "take": 2,
                "per": "folder",
            })
            assert not out.error and "4 images in" in out.text
            f_set = _first_filter_num(out.text)
            async with env.Session() as db:
                spec = await analyst_refs.resolve_filter(db, chat_id, f_set)
                user_desc = await analyst_refs.describe_filter_for_db(db, ds["id"], spec, chat_id=chat_id)
                assert "top 2 per folder by blur" in user_desc and "excluding flagged has_watermark" in user_desc
            r = await env.client.get(f"{API}/images/", params={"dataset_id": ds["id"], "image_set": spec["image_set"]})
            assert {x["filename"] for x in r.json()} == {"sa_02.png", "sa_03.png", "sb_02.png", "sb_03.png"}

            # Missing rank_by score is dropped and counted; multi-score mixed direction percentile averaging.
            out_miss = await _call(env, ds["id"], chat_id, "make_set", {
                "any_of": [f_a],
                "rank_by": [
                    {"field": "aesthetic_score", "direction": "desc"},
                    {"field": "noise_score", "direction": "asc"},
                ],
                "take": 2,
            })
            assert not out_miss.error
            assert "Left out 1 image missing a required rank_by score" in out_miss.text
            assert "noise_score (1)" in out_miss.text
            # sa_01 has highest aesthetic (8.8) AND lowest noise (5.0) -> #1!
            f_multi = _first_filter_num(out_miss.text)
            async with env.Session() as db:
                spec_m = await analyst_refs.resolve_filter(db, chat_id, f_multi)
            r_m = await env.client.get(
                f"{API}/images/", params={"dataset_id": ds["id"], "image_set": spec_m["image_set"]}
            )
            assert ids["sa_01.png"] in {x["id"] for x in r_m.json()}

            # Mixed aesthetic_model triggers explicit warning.
            async with env.Session() as db:
                img = await db.get(Image, ids["sa_02.png"])
                img.aesthetic_model = "siglip"
                await db.commit()
            out_warn = await _call(env, ds["id"], chat_id, "make_set", {
                "all_of": [f_scores],
                "rank_by": [{"field": "aesthetic_score"}],
                "take": 3,
            })
            assert not out_warn.error
            assert "multiple models (laion, siglip)" in out_warn.text

            # `take_percent` rounds to nearest whole number (30% of 5 = 1.5 -> 2; 10% of 5 = 0.5 -> 1).
            out_pct = await _call(env, ds["id"], chat_id, "make_set", {
                "all_of": [f_a],
                "rank_by": [{"field": "blur_score"}],
                "take_percent": 30,
            })
            assert not out_pct.error and "2 images in" in out_pct.text  # 5 scored in scene_a * 0.30 = 1.5 -> 2

            # Deterministic `random=True` over dataset universe (no filter lists required).
            r1 = await _call(env, ds["id"], chat_id, "make_set", {"random": True, "take": 3})
            r2 = await _call(env, ds["id"], chat_id, "make_set", {"random": True, "take": 3})
            assert not r1.error and not r2.error
            async with env.Session() as db:
                s1 = await analyst_refs.resolve_filter(db, chat_id, _first_filter_num(r1.text))
                s2 = await analyst_refs.resolve_filter(db, chat_id, _first_filter_num(r2.text))
            ids1 = (await env.client.get(f"{API}/images/ids", params={"dataset_id": ds["id"], "image_set": s1["image_set"]})).json()["ids"]
            ids2 = (await env.client.get(f"{API}/images/ids", params={"dataset_id": ds["id"], "image_set": s2["image_set"]})).json()["ids"]
            assert ids1 == ids2 and len(ids1) == 3

    run(scenario())


def test_make_set_look_for_not_safeguard(tmp_path):
    """In `none_of`, excluding a look-for run keeps only images that answered the opposite
    (`no` when excluding `yes`, `yes` when excluding `no`), leaving unanswered / failed /
    out-of-run images out and reporting the exact count."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("lf-combine")
            ids: list[str] = []
            for i in range(8):
                row = await upload_image(
                    env, ds["id"], f"pip_{i:02d}.png", png_bytes((i * 25, 40, 60)),
                    subfolder="sub_a" if i < 6 else "sub_b",
                )
                ids.append(row["id"])

            async with env.Session() as db:
                runs = [
                    ("smiling",            ["yes", "yes", "yes", "yes", "yes", "yes", "no",  None]),
                    ("text overlay",       ["no",  "no",  "yes", "no",  None,  "no",  "no",  None]),
                    ("blurred background", ["no",  "no",  "no",  "yes", "no",  "failed", "no", None]),
                ]
                run_ids: list[str] = []
                for phrase, answers in runs:
                    rr = LookForRun(
                        dataset_id=ds["id"], phrase=phrase, exclude=None,
                        model="m", config="c", scope={}, trial_size=0, ordered=False,
                    )
                    db.add(rr)
                    await db.flush()
                    run_ids.append(rr.id)
                    for rank, (iid, ans) in enumerate(zip(ids, answers)):
                        db.add(LookForResult(run_id=rr.id, image_id=iid, rank=rank, answer=ans))
                await db.commit()

            chat_id = await _make_chat(env, ds["id"])
            async with env.Session() as db:
                f_smile_yes = await analyst_refs.number_filter(db, chat_id, {"look_for_run": run_ids[0]})
                f_text_yes = await analyst_refs.number_filter(db, chat_id, {"look_for_run": run_ids[1]})
                f_text_no = await analyst_refs.number_filter(db, chat_id, {"look_for_run": run_ids[1], "look_for_answer": "no"})
                f_blur_yes = await analyst_refs.number_filter(db, chat_id, {"look_for_run": run_ids[2]})
                f_blur_no = await analyst_refs.number_filter(db, chat_id, {"look_for_run": run_ids[2], "look_for_answer": "no"})
                f_sub_a_text_yes = await analyst_refs.number_filter(db, chat_id, {"look_for_run": run_ids[1], "subfolder": "sub_a"})
                await db.commit()

            # Way 1: all_of=[smile_yes, text_no, blur_no] -> pip_00, pip_01.
            w1 = await _call(env, ds["id"], chat_id, "make_set", {"all_of": [f_smile_yes, f_text_no, f_blur_no]})
            assert not w1.error and "2 images in" in w1.text
            async with env.Session() as db:
                spec1 = await analyst_refs.resolve_filter(db, chat_id, _first_filter_num(w1.text))
            imgs1 = (await env.client.get(f"{API}/images/", params={"dataset_id": ds["id"], "image_set": spec1["image_set"]})).json()
            assert {x["filename"] for x in imgs1} == {"pip_00.png", "pip_01.png"}

            # Way 2: all_of=[smile_yes], none_of=[text_yes, blur_yes] -> ALSO pip_00, pip_01,
            # leaving out pip_04 (None on text overlay) and pip_05 (failed on blurred background)
            # and explicitly counting 2 unanswered images!
            w2 = await _call(env, ds["id"], chat_id, "make_set", {
                "all_of": [f_smile_yes],
                "none_of": [f_text_yes, f_blur_yes],
            })
            assert not w2.error and "2 images in" in w2.text
            assert "Left out 2 images with no answer on an excluded look-for run" in w2.text
            async with env.Session() as db:
                spec2 = await analyst_refs.resolve_filter(db, chat_id, _first_filter_num(w2.text))
            imgs2 = (await env.client.get(f"{API}/images/", params={"dataset_id": ds["id"], "image_set": spec2["image_set"]})).json()
            assert {x["filename"] for x in imgs2} == {"pip_00.png", "pip_01.png"}

            # Symmetric: none_of=[text_no] keeps only text_yes (pip_02), counts unanswered (pip_04, pip_07),
            # and emits the double-negation guidance note.
            w3 = await _call(env, ds["id"], chat_id, "make_set", {"none_of": [f_text_no]})
            assert not w3.error and "1 image in" in w3.text
            assert "already a look-for 'no' filter" in w3.text
            assert "Left out 2 images with no answer on an excluded look-for run" in w3.text

            # Compound none_of (`subfolder="sub_a"` + `text_yes`): images outside sub_a (pip_06, pip_07)
            # are KEPT even though pip_07 was unanswered on text overlay; inside sub_a, pip_02 (yes)
            # and pip_04 (unanswered, counted = 1) are excluded!
            w4 = await _call(env, ds["id"], chat_id, "make_set", {"none_of": [f_sub_a_text_yes]})
            assert not w4.error and "6 images in" in w4.text
            assert "Left out 1 image with no answer on an excluded look-for run" in w4.text
            async with env.Session() as db:
                spec4 = await analyst_refs.resolve_filter(db, chat_id, _first_filter_num(w4.text))
            imgs4 = (await env.client.get(f"{API}/images/", params={"dataset_id": ds["id"], "image_set": spec4["image_set"]})).json()
            assert {x["filename"] for x in imgs4} == {
                "pip_00.png", "pip_01.png", "pip_03.png", "pip_05.png", "pip_06.png", "pip_07.png",
            }

    run(scenario())


def test_make_set_per_video_label_content_group_and_privacy(tmp_path):
    """Covers `per` across video, label (overlapping labels deduplicated), and content_group
    (plus error when no active grouping), privacy refusals and transitive set privacy, and
    tool digest."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("per-groups")
            imgs: list[str] = []
            for i in range(6):
                row = await upload_image(env, ds["id"], f"g{i}.png", png_bytes((i * 30, 50, 70)))
                imgs.append(row["id"])

            async with env.Session() as db:
                v1 = Video(dataset_id=ds["id"], filename="ep1.mp4", file_path="videos/ep1.mp4")
                v2 = Video(dataset_id=ds["id"], filename="ep2.mp4", file_path="videos/ep2.mp4")
                db.add_all([v1, v2])
                await db.flush()
                # g0, g1 -> v1; g2, g3 -> v2; g4, g5 -> non-video (dropped for per='video').
                for idx, (blur, vid) in enumerate([
                    (200.0, v1.id), (150.0, v1.id), (220.0, v2.id), (100.0, v2.id), (180.0, None), (90.0, None),
                ]):
                    row = await db.get(Image, imgs[idx])
                    row.blur_score = blur
                    row.source_video_id = vid
                lbl_a = Label(name="lbl-alpha")
                lbl_b = Label(name="lbl-beta")
                db.add_all([lbl_a, lbl_b])
                await db.flush()
                # g0 has BOTH lbl_a and lbl_b (highest blur in lbl_a and #2 in lbl_b); g2 has lbl_b (highest blur in lbl_b);
                # g1 has lbl_a; g3..g5 unlabeled (dropped for per='label').
                db.add_all([
                    ImageLabel(image_id=imgs[0], label_id=lbl_a.id),
                    ImageLabel(image_id=imgs[0], label_id=lbl_b.id),
                    ImageLabel(image_id=imgs[1], label_id=lbl_a.id),
                    ImageLabel(image_id=imgs[2], label_id=lbl_b.id),
                ])
                await db.commit()

            chat_id = await _make_chat(env, ds["id"])

            # per="content_group" errors cleanly when no active grouping exists.
            no_cg = await _call(env, ds["id"], chat_id, "make_set", {"take": 1, "per": "content_group"})
            assert no_cg.error and "no active content grouping" in no_cg.text

            # per="video" drops 2 non-video images and picks top 1 per video (g0 and g2).
            by_vid = await _call(env, ds["id"], chat_id, "make_set", {
                "rank_by": [{"field": "blur_score"}], "take": 1, "per": "video",
            })
            assert not by_vid.error and "2 images in" in by_vid.text
            assert "Left out 2 images with no source video" in by_vid.text
            f_vid = _first_filter_num(by_vid.text)
            async with env.Session() as db:
                spec_v = await analyst_refs.resolve_filter(db, chat_id, f_vid)
                set_v = await image_set_service.get_set(db, ds["id"], spec_v["image_set"])
                assert "file_names" in set_v.privacy_categories
            # Narrowing that set when file_names is turned OFF must be refused by _stored_refusal!
            refused = await _call(
                env, ds["id"], chat_id, "count_images", {"filter_number": f_vid}, _privacy({"numbers"})
            )
            assert refused.error and "file_names" in refused.text

            # per="label" deduplicates overlapping memberships and drops 3 unlabeled images.
            by_lbl = await _call(env, ds["id"], chat_id, "make_set", {
                "rank_by": [{"field": "blur_score"}], "take": 1, "per": "label",
            })
            assert not by_lbl.error and "2 images in" in by_lbl.text  # g0 (top lbl_a) + g2 (top lbl_b)
            assert "Left out 3 images with no label" in by_lbl.text
            # per="label" refused when tags is OFF; per="folder" refused when file_names is OFF.
            ref_lbl = await _call(
                env, ds["id"], chat_id, "make_set", {"take": 1, "per": "label"}, _privacy({"numbers"})
            )
            assert ref_lbl.error and "tags" in ref_lbl.text
            ref_fld = await _call(
                env, ds["id"], chat_id, "make_set", {"take": 1, "per": "folder"}, _privacy({"numbers"})
            )
            assert ref_fld.error and "file names" in ref_fld.text

            # Seed an active content grouping (Independent mode: g0 in both groups) and test per="content_group".
            async with env.Session() as db:
                cg = ContentGrouping(
                    dataset_id=ds["id"], mode="custom", strictness="balanced",
                    k=2, image_total=6, vector_count=4, seconds=0.01,
                )
                db.add(cg)
                await db.flush()
                g1 = ContentGroup(grouping_id=cg.id, index=0, kind="custom", size=2, name="SecretCG", category="Custom", terms=[])
                g2 = ContentGroup(grouping_id=cg.id, index=1, kind="custom", size=2, name="OtherCG", category="Custom", terms=[])
                db.add_all([g1, g2])
                await db.flush()
                db.add_all([
                    ContentGroupMember(group_id=g1.id, image_id=imgs[0], cosine=0.9, rank=0),
                    ContentGroupMember(group_id=g1.id, image_id=imgs[1], cosine=0.8, rank=1),
                    ContentGroupMember(group_id=g2.id, image_id=imgs[0], cosine=0.85, rank=0),
                    ContentGroupMember(group_id=g2.id, image_id=imgs[2], cosine=0.75, rank=1),
                ])
                await db.commit()

            # Works with numbers-only privacy and never leaks custom group names!
            by_cg = await _call(
                env, ds["id"], chat_id, "make_set",
                {"rank_by": [{"field": "blur_score"}], "take": 1, "per": "content_group"},
                _privacy({"numbers"}),
            )
            assert not by_cg.error and "2 images in" in by_cg.text
            assert "Left out 3 images with no content group" in by_cg.text
            assert "SecretCG" not in by_cg.text and "OtherCG" not in by_cg.text

            # Tool digest formats make_set without reading arguments.
            c_ok = ChatToolCall(
                message_id=1, round=0, call_id="c1", name="make_set",
                arguments='{"all_of":[1],"per":"folder","take":2}',
                status="ok", result_text=by_vid.text,
            )
            c_zero = ChatToolCall(
                message_id=1, round=0, call_id="c2", name="make_set",
                arguments='{"all_of":[1,2]}',
                status="ok", result_text="Result of make_set\n- 0 images match the combined conditions (no set created).",
            )
            digest = analyst_context.format_tool_digest([c_ok, c_zero])
            assert digest == f"[Tools used: make_set -> [[filter:{f_vid}]] (2 images); make_set (0 images)]"

    run(scenario())


def test_make_set_validation_and_sample_captions_filter_removed(tmp_path):
    """Invalid `make_set` argument combinations fail cleanly; `_FILTER_SCHEMA` is sent only
    once across `tool_specs`; `sample_captions` rejects inline `filter` with a helpful hint."""
    specs = analyst_tools.tool_specs(ALL_ON, vision=True)
    # `_FILTER_SCHEMA` has `caption_tokens_min`; verify it appears in exactly one tool (`count_images`).
    tools_with_filter_schema = [
        s["function"]["name"] for s in specs
        if "caption_tokens_min" in json.dumps(s["function"]["parameters"])
    ]
    assert tools_with_filter_schema == ["count_images"]
    assert "filter" not in TOOLS["sample_captions"].parameters["properties"]

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("val")
            chat_id = await _make_chat(env, ds["id"])
            cases = [
                ("make_set", {}, "at least one"),
                ("make_set", {"per": "folder"}, "requires take"),
                ("make_set", {"take": 5, "take_percent": 10}, "not both"),
                ("make_set", {"rank_by": [{"field": "blur_score"}], "random": True}, "not both"),
                ("make_set", {"rank_by": [{"field": "blur_score"}, {"field": "blur_score"}]}, "duplicate"),
                ("make_set", {"all_of": [999]}, "no filter 999"),
                ("sample_captions", {"filter": {"captioned": True}}, "count_images"),
                ("sample_captions", {"captioned": True}, "count_images"),
            ]
            for name, args, expect in cases:
                out = await _call(env, ds["id"], chat_id, name, args)
                assert out.error and expect in out.text, (name, args, out.text)

    run(scenario())
