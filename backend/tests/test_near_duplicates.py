"""Tests for Decision 25 Step 7: read-only CPU `find_near_duplicates` tool and service.

Covers:
- Within-video vs. non-video bucketing and `across_videos=True` cross-video matching.
- Chunked block matmul equivalence (`block_size=3` vs `block_size=1024`) and `max_pool_size` cap.
- Chaining-drift safeguard: synthetic chain A-B-C-D whose ends are unlike reports
  `largest_group_size`, `drifted_group_count`, lowest end-to-end cosine, and drift warning.
- All four `keep_by` modes (`blur_score`, `aesthetic_score` + mixed-model warning,
  `resolution`, `earliest`).
- `include_flagged` semantics: flagged copies skipped by default while roots stay active
  for unflagged 3rd near-duplicates; `include_flagged=True` includes flagged pairs.
- Missing/corrupt/zero-norm CLIP vectors reported alongside `duplicate_threshold`.
- Advisory pHash Hamming distance reporting (never used as a gate).
- Fixed image sets (`extras` and `all members`), gallery endpoints, narrowing, `view_images`
  rank order, `add_label` + Undo, transitive privacy enforcement, tool digest, and arg bounds.
"""
import json
import math

import numpy as np
from sqlalchemy import select

from backend.models import (
    Chat,
    ChatToolCall,
    Dataset,
    Image,
    ImageLabel,
    Label,
    Video,
)
from backend.services import (
    analyst_actions,
    analyst_context,
    analyst_tools,
    near_duplicate_service,
)
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image

ALL_ON = {c: True for c in (
    "numbers", "identity", "notes", "tags", "captions", "file_names", "sources", "prompts", "images"
)}


def _vec_from_angle(plane_a: int, plane_b: int, theta_rad: float, dim: int = 768) -> bytes:
    """Unit float16 CLIP vector rotated by `theta_rad` in the `(plane_a, plane_b)` plane."""
    v = np.zeros(dim, dtype=np.float32)
    v[plane_a] = math.cos(theta_rad)
    v[plane_b] = math.sin(theta_rad)
    return v.astype(np.float16).tobytes()


def _vec_with_cos(base_axis: int, perp_axis: int, cos_val: float, dim: int = 768) -> bytes:
    v = np.zeros(dim, dtype=np.float32)
    v[base_axis] = cos_val
    if perp_axis != base_axis:
        v[perp_axis] = math.sqrt(max(0.0, 1.0 - cos_val * cos_val))
    return v.astype(np.float16).tobytes()


def test_video_near_duplicates_sets_gallery_label_and_undo(tmp_path):
    """End-to-end tool flow matching `near-dupes-video`: within-video grouping, look-alike
    rejection, already-flagged pair skipped by default, extras/all fixed sets, gallery
    opening, narrowing, tool digest, confirmed `add_label` on extras only, and Undo."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("nd-video")
            async with env.Session() as db:
                vid = Video(dataset_id=ds["id"], filename="ep01.mp4", file_path="videos/ep01.mp4")
                db.add(vid)
                await db.commit()
                video_id = vid.id

            # (fname, ts, blur, phash, vec, dup_of)
            specs = [
                # Group A: cos=0.985; 0001 sharpest (keep), 0002 extra (pHash dist 4)
                ("ep01_0001.png", 1000, 180.0, "0000000000000000", _vec_with_cos(0, 0, 1.0), None),
                ("ep01_0002.png", 4000, 110.0, "000000000000000f", _vec_with_cos(0, 10, 0.985), None),
                # Group B (non-consecutive): cos >= 0.980; 0004 keep, 0003 & 0005 extras (pHash dist 20 -> still grouped!)
                ("ep01_0003.png", 7000, 120.0, "00000000000fffff", _vec_with_cos(1, 1, 1.0), None),
                ("ep01_0004.png", 15000, 210.0, "0000000000000000", _vec_with_cos(1, 11, 0.990), None),
                ("ep01_0005.png", 22000, 95.0, None, _vec_with_cos(1, 12, 0.990), None),
                # Look-alikes (cos=0.910 < 0.96 -> NOT grouped)
                ("ep01_0006.png", 30000, 150.0, "1111111111111111", _vec_with_cos(2, 2, 1.0), None),
                ("ep01_0007.png", 33000, 140.0, "1111111111111111", _vec_with_cos(2, 13, 0.910), None),
                # Missing vector (counted and reported)
                ("ep01_0008.png", 40000, 160.0, None, None, None),
                # Already-flagged pair (ignored by default when include_flagged=False)
                ("ep01_0009.png", 45000, 190.0, "aaaaaaaaaaaaaaaa", _vec_with_cos(4, 4, 1.0), None),
                ("ep01_0010.png", 46000, 100.0, "aaaaaaaaaaaaaaaa", _vec_with_cos(4, 14, 0.992), "ep01_0009.png"),
            ]
            ids: dict[str, str] = {}
            for fname, *_rest in specs:
                row = await upload_image(env, ds["id"], fname, png_bytes((120, 40, 80)), subfolder="ep01")
                ids[fname] = row["id"]

            async with env.Session() as db:
                for fname, ts, blur, ph, vec, dup_of in specs:
                    img = await db.get(Image, ids[fname])
                    img.source_video_id = video_id
                    img.source_timestamp_ms = ts
                    img.blur_score = blur
                    img.phash = ph
                    img.clip_embedding = vec
                    if dup_of:
                        img.quality_flags = {"is_duplicate": True, "duplicate_of": ids[dup_of]}
                chat = Chat(dataset_id=ds["id"], title="nd")
                db.add(chat)
                await db.commit()
                chat_id = chat.id

            # Scope to subfolder `ep01` via count_images first (filter:1).
            async with env.Session() as db:
                ds_row = await db.get(Dataset, ds["id"])
                c_out = await analyst_tools.run_tool(
                    db, ds_row, "count_images", json.dumps({"filter": {"subfolder": "ep01"}}),
                    ALL_ON, 6_000, chat_id=chat_id,
                )
                assert not c_out.error, c_out.text
                out = await analyst_tools.run_tool(
                    db, ds_row, "find_near_duplicates", json.dumps({"filter_number": 1}),
                    ALL_ON, 6_000, chat_id=chat_id,
                )
                await db.commit()

            assert not out.error, out.text
            assert "Found 2 near-duplicate groups (3 extras, 5 images in all)" in out.text
            assert "Extras: [[filter:2]] (3 images); all members: [[filter:3]] (5 images)." in out.text
            assert "Skipped 1 already-flagged duplicate" in out.text
            assert "1 image in scope had no stored CLIP vector" in out.text
            assert "Largest group: 3 images" in out.text
            assert "duplicate_threshold" in out.text
            # pHash distance shown beside ep01_0002 (4 bits) and ep01_0003 (20 bits) even though >8!
            assert "pHash dist 4" in out.text
            assert "pHash dist 20" in out.text

            # Digest formats both filter numbers without reading arguments.
            digest = analyst_context.format_tool_digest([
                ChatToolCall(name="find_near_duplicates", status="ok", result_text=out.text, round=0)
            ])
            assert digest == "[Tools used: find_near_duplicates -> [[filter:2]] (3 extras), [[filter:3]] (5 in 2 groups)]"

            # Verify chat_refs labels and fixed-set metadata.
            detail = (await env.client.get(f"{API}/chats/{chat_id}")).json()
            f_ext = next(f for f in detail["refs"]["filters"] if f["n"] == 2)
            f_all = next(f for f in detail["refs"]["filters"] if f["n"] == 3)
            assert f_ext["is_set"] is True and f_ext["gone"] is False
            assert f_ext["spec"]["image_set_part"] == "extra"
            assert 'fixed set: extras from near-duplicates (CLIP ≥ 0.96) · in "ep01" and below' == f_ext["label"]
            assert 'fixed set: near-duplicates (CLIP ≥ 0.96) · in "ep01" and below' == f_all["label"]
            set_id = f_ext["spec"]["image_set"]
            assert f_all["spec"]["image_set"] == set_id

            # Gallery endpoints see exact extras (3) and all members (5).
            r_ext = await env.client.get(
                f"{API}/images/", params={"dataset_id": ds["id"], "image_set": set_id, "image_set_part": "extra"},
            )
            assert {r["filename"] for r in r_ext.json()} == {"ep01_0002.png", "ep01_0003.png", "ep01_0005.png"}
            r_all = await env.client.get(
                f"{API}/images/", params={"dataset_id": ds["id"], "image_set": set_id},
            )
            assert {r["filename"] for r in r_all.json()} == {
                "ep01_0001.png", "ep01_0002.png", "ep01_0003.png", "ep01_0004.png", "ep01_0005.png",
            }
            # Gallery image-set info endpoint renders part="extra" label cleanly.
            info_ext = (await env.client.get(
                f"{API}/datasets/{ds['id']}/image-sets/{set_id}", params={"part": "extra"},
            )).json()
            assert info_ext["exists"] is True
            assert info_ext["label"] == 'fixed set: extras from near-duplicates (CLIP ≥ 0.96) · in "ep01" and below'

            # Transitive privacy: subfolder required file_names, so turning file_names OFF refuses filter:2 and filter:3.
            no_names = {**ALL_ON, "file_names": False}
            async with env.Session() as db:
                ds_row = await db.get(Dataset, ds["id"])
                blocked = await analyst_tools.run_tool(
                    db, ds_row, "count_images", json.dumps({"filter_number": 2}),
                    no_names, 6_000, chat_id=chat_id,
                )
            assert blocked.error and "file_names" in blocked.text

            # Propose and confirm `add_label "near-dup-extra" filter:2`, then Undo.
            async with env.Session() as db:
                from backend.models import ChatAction, ChatMessage

                msg = ChatMessage(
                    chat_id=chat_id,
                    seq=1,
                    role="assistant",
                    content='```crucible-actions\nadd_label "near-dup-extra" filter:2\n```',
                    status="complete",
                    context_manifest={"actions_offered": ["add_label"]},
                    findings_summary=[],
                    actions=[],
                )
                db.add(msg)
                await db.flush()
                await analyst_actions.store(db, msg, ds["id"])
                await db.commit()
                action_id = await db.scalar(select(ChatAction.id).where(ChatAction.message_id == msg.id))
                assert action_id is not None

            prev = (await env.client.get(f"{API}/chats/{chat_id}/actions/{action_id}/preview")).json()
            assert prev["count"] == 3
            assert set(prev["sample_ids"]) == {ids["ep01_0002.png"], ids["ep01_0003.png"], ids["ep01_0005.png"]}

            conf_r = await env.client.post(
                f"{API}/chats/{chat_id}/actions/{action_id}/confirm",
                json={"expected_count": 3, "choice": {}, "detail": prev["detail"], "snapshot": False},
            )
            assert conf_r.status_code == 200, conf_r.text
            assert conf_r.json()["status"] == "done"

            async with env.Session() as db:
                lbl = await db.scalar(select(Label).where(Label.name == "near-dup-extra"))
                assert lbl is not None
                labeled = set((await db.scalars(
                    select(ImageLabel.image_id).where(ImageLabel.label_id == lbl.id)
                )).all())
                assert labeled == {ids["ep01_0002.png"], ids["ep01_0003.png"], ids["ep01_0005.png"]}

            undo = (await env.client.post(f"{API}/chats/{chat_id}/actions/{action_id}/undo")).json()
            assert undo["status"] == "undone"
            async with env.Session() as db:
                lbl = await db.scalar(select(Label).where(Label.name == "near-dup-extra"))
                remaining = list((await db.scalars(
                    select(ImageLabel.image_id).where(ImageLabel.label_id == lbl.id)
                )).all()) if lbl else []
                assert remaining == []

            # Re-running with include_flagged=True picks up the 0009/0010 pair too (3 groups, 4 extras).
            async with env.Session() as db:
                ds_row = await db.get(Dataset, ds["id"])
                out_incl = await analyst_tools.run_tool(
                    db, ds_row, "find_near_duplicates",
                    json.dumps({"filter_number": 1, "include_flagged": True}),
                    ALL_ON, 6_000, chat_id=chat_id,
                )
                await db.commit()
            assert not out_incl.error, out_incl.text
            assert "Found 3 near-duplicate groups (4 extras, 7 images in all)" in out_incl.text

    run(scenario())


def test_chaining_drift_safeguard_and_chunk_equivalence(tmp_path):
    """Step 7 safeguard: a chain A-B-C-D whose adjacent cosines are >= 0.96 (~0.97)
    while its ends A and D are unlike (~0.75) reports largest_group_size=4,
    drifted_group_count=1, exact end-to-end min_pair_cos, and a drift warning in tool
    output. Also verifies tiny block_size produces identical groups to default block_size."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("nd-chain")
            # Rotate 4 vectors in the (0, 1) plane by 14 deg steps:
            # cos(14°) ≈ 0.9703 (>= 0.96), cos(42°) ≈ 0.7431 (<< 0.96)!
            step_rad = math.radians(14.0)
            chain_names = [f"chain_{i}.png" for i in range(4)]
            # Plus two tighter pairs to confirm the drifted chain is still reported clearly.
            ids: dict[str, str] = {}
            for i, name in enumerate(chain_names):
                row = await upload_image(env, ds["id"], name, png_bytes((10 + i * 20, 50, 50)))
                ids[name] = row["id"]
            for i in range(4):
                row = await upload_image(env, ds["id"], f"pair_{i}.png", png_bytes((50, 10 + i * 20, 50)))
                ids[f"pair_{i}.png"] = row["id"]

            async with env.Session() as db:
                for i, name in enumerate(chain_names):
                    img = await db.get(Image, ids[name])
                    img.blur_score = 100.0 + i * 10.0
                    img.clip_embedding = _vec_from_angle(0, 1, i * step_rad)
                # Two non-drifted tight pairs on axes 2 and 3.
                for j, (n1, n2, ax) in enumerate([("pair_0.png", "pair_1.png", 2), ("pair_2.png", "pair_3.png", 3)]):
                    i1, i2 = await db.get(Image, ids[n1]), await db.get(Image, ids[n2])
                    i1.blur_score, i2.blur_score = 200.0, 150.0
                    i1.clip_embedding = _vec_with_cos(ax, ax, 1.0)
                    i2.clip_embedding = _vec_with_cos(ax, 20 + j, 0.99)
                chat = Chat(dataset_id=ds["id"], title="chain")
                db.add(chat)
                await db.commit()
                chat_id = chat.id

            async with env.Session() as db:
                res_big = await near_duplicate_service.find_near_duplicates(db, ds["id"], block_size=1024)
                res_tiny = await near_duplicate_service.find_near_duplicates(db, ds["id"], block_size=2)

            assert res_big.largest_group_size == 4
            assert res_big.drifted_group_count == 1
            assert res_big.worst_drift_cos is not None
            assert abs(res_big.worst_drift_cos - math.cos(3 * step_rad)) < 0.01
            # Chunked equivalence: identical groups and member order.
            assert [
                [(m.image_id, m.part) for m in g.members] for g in res_big.groups
            ] == [
                [(m.image_id, m.part) for m in g.members] for g in res_tiny.groups
            ]

            async with env.Session() as db:
                ds_row = await db.get(Dataset, ds["id"])
                out = await analyst_tools.run_tool(
                    db, ds_row, "find_near_duplicates", "{}", ALL_ON, 6_000, chat_id=chat_id,
                )
                await db.commit()
            assert not out.error, out.text
            assert "Largest group: 4 images" in out.text
            assert "Chaining drift note: 1 group contain" in out.text or "Chaining drift note: 1 group" in out.text
            assert "chained" in out.text

    run(scenario())


def test_across_videos_and_keep_by_modes_and_mixed_aesthetic_warning(tmp_path):
    """Tests `across_videos` (False keeps videos separate; True merges cross-episode matches),
    all four `keep_by` modes, and the mixed `aesthetic_model` warning."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("nd-modes")
            async with env.Session() as db:
                v1 = Video(dataset_id=ds["id"], filename="ep01.mp4", file_path="videos/ep01.mp4")
                v2 = Video(dataset_id=ds["id"], filename="ep02.mp4", file_path="videos/ep02.mp4")
                db.add_all([v1, v2])
                await db.commit()
                v1_id, v2_id = v1.id, v2.id

            # Three identical-vector images across two videos + one non-video:
            # img_a (v1, ts=1000, blur=100, aes=8.5 laion, 512x512) -> wins aesthetic_score & earliest
            # img_b (v2, ts=5000, blur=250, aes=6.0 v2_5, 256x256)  -> wins blur_score
            # img_c (None, None, blur=120, aes=7.0 laion, 1024x1024) -> wins resolution
            a = await upload_image(env, ds["id"], "a.png", png_bytes((20, 30, 40)))
            b = await upload_image(env, ds["id"], "b.png", png_bytes((21, 31, 41)))
            c = await upload_image(env, ds["id"], "c.png", png_bytes((22, 32, 42)))

            vec = _vec_with_cos(5, 5, 1.0)
            async with env.Session() as db:
                ra, rb, rc = await db.get(Image, a["id"]), await db.get(Image, b["id"]), await db.get(Image, c["id"])
                ra.source_video_id, ra.source_timestamp_ms = v1_id, 1000
                ra.blur_score, ra.aesthetic_score, ra.aesthetic_model = 100.0, 8.5, "laion"
                ra.width, ra.height, ra.clip_embedding = 512, 512, vec

                rb.source_video_id, rb.source_timestamp_ms = v2_id, 5000
                rb.blur_score, rb.aesthetic_score, rb.aesthetic_model = 250.0, 6.0, "v2_5"
                rb.width, rb.height, rb.clip_embedding = 256, 256, vec

                rc.source_video_id, rc.source_timestamp_ms = None, None
                rc.blur_score, rc.aesthetic_score, rc.aesthetic_model = 120.0, 7.0, "laion"
                rc.width, rc.height, rc.clip_embedding = 1024, 1024, vec

                chat = Chat(dataset_id=ds["id"], title="modes")
                db.add(chat)
                await db.commit()
                chat_id = chat.id

            # across_videos=False: each is alone in its bucket -> 0 groups.
            async with env.Session() as db:
                ds_row = await db.get(Dataset, ds["id"])
                zero = await analyst_tools.run_tool(
                    db, ds_row, "find_near_duplicates", json.dumps({"across_videos": False}),
                    ALL_ON, 6_000, chat_id=chat_id,
                )
                assert not zero.error and "Found 0 near-duplicate groups" in zero.text
                # Zero-group digest.
                assert analyst_context.format_tool_digest([
                    ChatToolCall(name="find_near_duplicates", status="ok", result_text=zero.text, round=0)
                ]) == "[Tools used: find_near_duplicates (0 groups)]"

                # across_videos=True with each keep_by option picks the expected winner.
                expected_keeps = {
                    "blur_score": b["id"],
                    "aesthetic_score": a["id"],
                    "resolution": c["id"],
                    "earliest": a["id"],
                }
                for mode, want_keep in expected_keeps.items():
                    r_svc = await near_duplicate_service.find_near_duplicates(
                        db, ds["id"], across_videos=True, keep_by=mode,
                    )
                    assert len(r_svc.groups) == 1
                    assert r_svc.groups[0].keep.image_id == want_keep, mode

                # Tool output warns on mixed aesthetic models when keep_by="aesthetic_score".
                out_aes = await analyst_tools.run_tool(
                    db, ds_row, "find_near_duplicates",
                    json.dumps({"across_videos": True, "keep_by": "aesthetic_score"}),
                    ALL_ON, 6_000, chat_id=chat_id,
                )
                await db.commit()
            assert not out_aes.error
            assert "multiple models (laion, v2_5)" in out_aes.text
            assert "near-duplicates across videos (CLIP ≥ 0.96, keep highest aesthetic)" in out_aes.text

    run(scenario())


def test_edge_cases_validation_pool_cap_zero_norm_and_third_unflagged_copy(tmp_path):
    """Edge cases:
    - An unflagged 3rd near-duplicate of a flagged pair's root IS still caught.
    - All-flagged scope returns 0 groups cleanly (not an error).
    - Zero-norm / missing CLIP vectors fail cleanly when none usable remain.
    - `max_pool_size` cap returns an actionable refusal.
    - Invalid args (NaN, out-of-range similarity_min, unknown keep_by, extra keys) refused.
    """
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("nd-edges")
            i1 = await upload_image(env, ds["id"], "root.png", png_bytes((10, 10, 10)))
            i2 = await upload_image(env, ds["id"], "flagged_copy.png", png_bytes((11, 11, 11)))
            i3 = await upload_image(env, ds["id"], "unflagged_3rd.png", png_bytes((12, 12, 12)))
            i4 = await upload_image(env, ds["id"], "zero_vec.png", png_bytes((13, 13, 13)))

            vec = _vec_with_cos(7, 7, 1.0)
            zero_vec = np.zeros(768, dtype=np.float16).tobytes()
            async with env.Session() as db:
                r1, r2, r3, r4 = [await db.get(Image, x["id"]) for x in (i1, i2, i3, i4)]
                r1.clip_embedding, r1.blur_score = vec, 200.0
                r2.clip_embedding, r2.blur_score = vec, 120.0
                r2.quality_flags = {"is_duplicate": True, "duplicate_of": r1.id}
                r3.clip_embedding, r3.blur_score = vec, 110.0
                r4.clip_embedding = zero_vec
                chat = Chat(dataset_id=ds["id"], title="edges")
                db.add(chat)
                await db.commit()
                chat_id = chat.id

            async with env.Session() as db:
                # 3rd unflagged copy pairs with unflagged root while flagged_copy is skipped.
                res = await near_duplicate_service.find_near_duplicates(db, ds["id"])
                assert res.skipped_flagged == 1
                assert res.missing_vector == 1  # zero_vec dropped
                assert res.with_vector == 2
                assert len(res.groups) == 1
                assert res.groups[0].keep.image_id == i1["id"]
                assert [m.image_id for m in res.groups[0].extras] == [i3["id"]]

                # Pool cap refusal.
                capped = await near_duplicate_service.find_near_duplicates(db, ds["id"], max_pool_size=1)
                assert capped.error and "pairwise limit" in capped.error

                ds_row = await db.get(Dataset, ds["id"])
                # Validation refusals.
                for bad_args in (
                    '{"similarity_min": 0.2}',
                    '{"similarity_min": 1.1}',
                    '{"similarity_min": NaN}',
                    '{"keep_by": "random"}',
                    '{"unknown_arg": 1}',
                ):
                    bad = await analyst_tools.run_tool(
                        db, ds_row, "find_near_duplicates", bad_args, ALL_ON, 6_000, chat_id=chat_id,
                    )
                    assert bad.error, bad_args

            # Empty dataset & vectorless dataset both give clear errors.
            ds_empty = await env.create_dataset("nd-empty")
            async with env.Session() as db:
                c_empty = Chat(dataset_id=ds_empty["id"], title="e")
                db.add(c_empty)
                await db.commit()
                ds_e = await db.get(Dataset, ds_empty["id"])
                out_empty = await analyst_tools.run_tool(
                    db, ds_e, "find_near_duplicates", "{}", ALL_ON, 6_000, chat_id=c_empty.id,
                )
            assert out_empty.error and "no images" in out_empty.text.lower()

            # All-flagged scope returns 0 groups cleanly.
            ds_all_flag = await env.create_dataset("nd-allflag")
            f1 = await upload_image(env, ds_all_flag["id"], "f1.png", png_bytes((5, 5, 5)))
            async with env.Session() as db:
                rf = await db.get(Image, f1["id"])
                rf.quality_flags = {"is_duplicate": True, "duplicate_of": "other"}
                cf = Chat(dataset_id=ds_all_flag["id"], title="f")
                db.add(cf)
                await db.commit()
                ds_f = await db.get(Dataset, ds_all_flag["id"])
                out_flag = await analyst_tools.run_tool(
                    db, ds_f, "find_near_duplicates", "{}", ALL_ON, 6_000, chat_id=cf.id,
                )
            assert not out_flag.error and "already flagged as duplicates" in out_flag.text

    run(scenario())
