"""Tests for persistent analyst image sets (Decision 25 Step 6):

- Storage, chunked bulk member inserts, chat/dataset cascades, snapshot-restore
  recovery (no FK to `images`), and cross-dataset isolation.
- Query-plan guard proving `set_filter` uses `chat_image_set_members` indexes.
- `search_visual` numbering its full match as a fixed set, rank-ordered sampling,
  narrowing via `count_images`, action card recipe + `add_label` + Undo, and tool digest.
- Privacy safeguards: transitive `privacy_categories` enforced by `_stored_refusal`,
  user vs. model vs. history recipe redaction, and cross-chat phrase redaction.
- Gone-set fail-closed handling across `/images/`, `/image-sets/{id}`, `chat_refs`,
  tools, attached filters, and pending actions.
"""
import json

import numpy as np
import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, delete, func, select

import backend.models  # noqa: F401
from backend.database import Base
from backend.models import (
    Chat,
    ChatAction,
    ChatImageSet,
    ChatImageSetMember,
    ChatMessage,
    ChatToolCall,
    Image,
    ImageLabel,
    Label,
)
from backend.schemas.health import FilterSpec
from backend.schemas.image import ImageListParams
from backend.services import (
    analyst_actions,
    analyst_context,
    analyst_refs,
    analyst_tools,
    image_set_service,
)
from backend.services.image_filters import _page_ids_query
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image
from backend.tests.test_image_sort_plan import _plan

ALL_ON = {c: True for c in (
    "numbers", "identity", "notes", "tags", "captions", "file_names", "sources", "prompts", "images"
)}


def _unit_vec(axis: int, dim: int = 768, noise: float = 0.0) -> bytes:
    v = np.zeros(dim, dtype=np.float32)
    v[axis] = 1.0
    if noise:
        v[(axis + 1) % dim] = noise
    v /= np.linalg.norm(v)
    return v.astype(np.float16).tobytes()


def test_storage_chunked_insert_cascade_restore_and_cross_dataset(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds_a = await env.create_dataset("ds-a")
            ds_b = await env.create_dataset("ds-b")
            img_a1 = await upload_image(env, ds_a["id"], "a1.png", png_bytes((10, 20, 30)))
            img_a2 = await upload_image(env, ds_a["id"], "a2.png", png_bytes((40, 50, 60)))
            img_b1 = await upload_image(env, ds_b["id"], "b1.png", png_bytes((70, 80, 90)))

            async with env.Session() as db:
                chat = Chat(dataset_id=ds_a["id"], title="c1")
                db.add(chat)
                await db.flush()

                # >1,200 members spanning 3 insert chunks, plus duplicate image_id dedupe.
                members = [
                    (img_a1["id"], 0, "keep", 0.99, 0),
                    (img_a1["id"], 0, "extra", 0.50, 1),  # duplicate id ignored
                    (img_a2["id"], 0, "extra", 0.91, 1),
                    (img_b1["id"], None, None, 0.80, 2),  # foreign dataset image ignored on read
                ] + [(f"synthetic-img-{i:04d}", None, None, 0.1, i + 3) for i in range(1_250)]

                s = await image_set_service.create_set(
                    db,
                    chat_id=chat.id,
                    dataset_id=ds_a["id"],
                    kind="visual_search",
                    recipe={"phrases": ["red"], "strictness": "balanced"},
                    privacy_categories=["numbers"],
                    members=members,
                )
                await db.commit()
                set_id = s.id
                chat_id = chat.id
                assert s.member_count == 1_253

            # Dataset A sees a1 and a2 (not foreign b1 or non-existent synthetic ids).
            r_all = await env.client.get(f"{API}/images/", params={"dataset_id": ds_a["id"], "image_set": set_id})
            assert [r["id"] for r in r_all.json()] and {r["id"] for r in r_all.json()} == {img_a1["id"], img_a2["id"]}
            r_keep = await env.client.get(
                f"{API}/images/count",
                params={"dataset_id": ds_a["id"], "image_set": set_id, "image_set_part": "keep"},
            )
            assert r_keep.json()["count"] == 1
            r_extra = await env.client.get(
                f"{API}/images/ids",
                params={"dataset_id": ds_a["id"], "image_set": set_id, "image_set_part": "extra"},
            )
            assert r_extra.json()["ids"] == [img_a2["id"]]

            # Dataset B cannot read Dataset A's set: 0 matches and exists=False.
            r_b = await env.client.get(f"{API}/images/count", params={"dataset_id": ds_b["id"], "image_set": set_id})
            assert r_b.json()["count"] == 0
            r_b_info = await env.client.get(f"{API}/datasets/{ds_b['id']}/image-sets/{set_id}")
            assert r_b_info.status_code == 200
            assert r_b_info.json()["exists"] is False

            # Delete and re-insert image under the same ID (snapshot restore pattern): membership recovers.
            async with env.Session() as db:
                row = await db.get(Image, img_a2["id"])
                saved = {
                    "id": row.id, "dataset_id": row.dataset_id, "filename": row.filename,
                    "original_filename": row.original_filename, "file_path": row.file_path,
                    "subfolder": row.subfolder, "caption_text": row.caption_text,
                    "caption_style": row.caption_style, "captioned_by": row.captioned_by,
                }
                await db.delete(row)
                await db.commit()
            assert (await env.client.get(
                f"{API}/images/count", params={"dataset_id": ds_a["id"], "image_set": set_id}
            )).json()["count"] == 1

            async with env.Session() as db:
                db.add(Image(**saved))
                await db.commit()
            assert (await env.client.get(
                f"{API}/images/count", params={"dataset_id": ds_a["id"], "image_set": set_id}
            )).json()["count"] == 2

            # Deleting the chat cascades both chat_image_sets and chat_image_set_members.
            del_r = await env.client.delete(f"{API}/chats/{chat_id}")
            assert del_r.status_code == 204
            async with env.Session() as db:
                assert await db.scalar(select(func.count()).select_from(ChatImageSet)) == 0
                assert await db.scalar(select(func.count()).select_from(ChatImageSetMember)) == 0

            # Dataset delete also cascades sets.
            async with env.Session() as db:
                c2 = Chat(dataset_id=ds_a["id"], title="c2")
                db.add(c2)
                await db.flush()
                await image_set_service.create_set(
                    db, chat_id=c2.id, dataset_id=ds_a["id"], kind="make_set",
                    recipe={"summary": "top 10"}, privacy_categories=["numbers"],
                    members=[(img_a1["id"], None, None, None, 0)],
                )
                await db.commit()
            assert (await env.client.delete(f"{API}/datasets/{ds_a['id']}")).status_code == 204
            async with env.Session() as db:
                assert await db.scalar(select(func.count()).select_from(ChatImageSet)) == 0
                assert await db.scalar(select(func.count()).select_from(ChatImageSetMember)) == 0

    run(scenario())


def test_image_set_filter_query_plan_uses_member_index():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    try:
        with engine.connect() as conn:
            plan_all = _plan(conn, _page_ids_query(ImageListParams(dataset_id="d", image_set="s1")))
            assert any("chat_image_set_members" in step and "SEARCH" in step for step in plan_all), plan_all
            assert not any(step.startswith("SCAN chat_image_set_members") for step in plan_all), plan_all

            plan_part = _plan(conn, _page_ids_query(
                ImageListParams(dataset_id="d", image_set="s1", image_set_part="extra")
            ))
            assert any("ix_chat_image_set_members_set_part_rank" in step for step in plan_part), plan_part
            assert not any(step.startswith("SCAN chat_image_set_members") for step in plan_part), plan_part
    finally:
        engine.dispose()


def test_search_visual_numbers_full_match_narrows_samples_and_labels(tmp_path):
    """Step 6 'Done when': search_visual numbers its full match as a fixed set (larger
    than `limit`), opens in gallery + narrows with normal filters, samples in rank order,
    records filter number in tool digest, and takes confirmed `add_label` + Undo."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("vis-set")
            # 15 images in cluster A (decreasing cosine to axis 0) + 6 in cluster B (axis 1).
            a_ids: list[str] = []
            b_ids: list[str] = []
            for i in range(15):
                img = await upload_image(env, ds["id"], f"a_{i:02d}.png", png_bytes((i, 10, 20)))
                a_ids.append(img["id"])
            for i in range(6):
                img = await upload_image(env, ds["id"], f"b_{i:02d}.png", png_bytes((200, i, 30)))
                b_ids.append(img["id"])

            async with env.Session() as db:
                for rank, iid in enumerate(a_ids):
                    row = await db.get(Image, iid)
                    row.clip_embedding = _unit_vec(0, noise=rank * 0.01)
                    # Caption only the first 5 so gallery/count narrowing can split the set.
                    row.caption_text = f"caption {rank}" if rank < 5 else ""
                for rank, iid in enumerate(b_ids):
                    row = await db.get(Image, iid)
                    row.clip_embedding = _unit_vec(1, noise=rank * 0.01)
                chat = Chat(dataset_id=ds["id"], title="vis")
                db.add(chat)
                await db.flush()
                await analyst_refs.number_images(db, chat.id, [a_ids[0]])
                await db.commit()
                chat_id = chat.id

            # Call search_visual with limit=4: preview lists 4 top + 4 borderline, while set holds all 15.
            async with env.Session() as db:
                ds_row = await db.get(backend.models.Dataset, ds["id"])
                res = await analyst_tools.run_tool(
                    db, ds_row, "search_visual",
                    json.dumps({"example_images": [1], "strictness": "balanced", "limit": 4}),
                    ALL_ON, 6_000, chat_id=chat_id,
                )
                await db.commit()

            assert not res.error, res.text
            assert "15 matches at strictness=balanced -> [[filter:1]] (fixed set)" in res.text
            assert "Fixed set (its members do not update live)" in res.text
            assert "fixed set: visual search like image 1 (balanced)" in res.text

            # Tool digest records the issued filter number.
            digest = analyst_context.format_tool_digest([
                ChatToolCall(name="search_visual", status="ok", result_text=res.text, round=0)
            ])
            assert "search_visual -> [[filter:1]] (15 matches)" in digest

            # chat_refs marks filter 1 as a live fixed set with Crucible's recipe.
            chat_detail = (await env.client.get(f"{API}/chats/{chat_id}")).json()
            fref = next(f for f in chat_detail["refs"]["filters"] if f["n"] == 1)
            assert fref["is_set"] is True and fref["gone"] is False
            set_id = fref["spec"]["image_set"]
            assert "fixed set: visual search like image 1 (balanced)" in fref["label"]

            # Gallery endpoints see all 15, and normal gallery filters narrow further (5 captioned).
            assert (await env.client.get(
                f"{API}/images/count", params={"dataset_id": ds["id"], "image_set": set_id}
            )).json()["count"] == 15
            assert (await env.client.get(
                f"{API}/images/count", params={"dataset_id": ds["id"], "image_set": set_id, "captioned": "true"}
            )).json()["count"] == 5

            # Gallery image-set info endpoint returns exists=True and recipe (no chat -> count wording).
            info = (await env.client.get(f"{API}/datasets/{ds['id']}/image-sets/{set_id}")).json()
            assert info["exists"] is True and info["member_count"] == 15
            assert "fixed set: visual search like 1 example image (balanced)" in info["label"]

            # sample_captions walks the set in rank order (best CLIP matches first).
            async with env.Session() as db:
                ds_row = await db.get(backend.models.Dataset, ds["id"])
                samp = await analyst_tools.run_tool(
                    db, ds_row, "sample_captions",
                    json.dumps({"filter_number": 1, "limit": 3, "page": 1}),
                    ALL_ON, 6_000, chat_id=chat_id,
                )
                await db.commit()
            assert "15 images match [[filter:1]]; 3 sampled, ordered by set rank." in samp.text
            assert "a_00.png" in samp.text and "a_01.png" in samp.text and "a_02.png" in samp.text

            # count_images narrows the fixed set and labels it as a live filter over a fixed set.
            async with env.Session() as db:
                ds_row = await db.get(backend.models.Dataset, ds["id"])
                narrow = await analyst_tools.run_tool(
                    db, ds_row, "count_images",
                    json.dumps({"filter_number": 1, "filter": {"captioned": False}}),
                    ALL_ON, 6_000, chat_id=chat_id,
                )
                await db.commit()
            assert "10 images match [[filter:2]]." in narrow.text
            assert "Live filter over a fixed set (the set stays fixed; extra conditions update live)" in narrow.text
            assert "Fixed set (its members do not update live)" not in narrow.text
            assert "fixed set: visual search like image 1 (balanced) · uncaptioned" in narrow.text

            # Action `add_label` on filter:1 previews with the set recipe, labels all 15, and Undoes cleanly.
            async with env.Session() as db:
                msg = ChatMessage(
                    chat_id=chat_id, seq=0, role="assistant", status="complete",
                    content='```crucible-actions\nadd_label "cluster-a" filter:1\n```',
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
            assert prev["count"] == 15 and not prev["stale"]
            assert prev["filter_spec"] == {"image_set": set_id}
            assert any("fixed set: visual search like image 1 (balanced)" in n for n in prev["detail"]["notes"])

            conf = await env.client.post(
                f"{API}/chats/{chat_id}/actions/{action_id}/confirm",
                json={"expected_count": 15, "choice": {}, "detail": prev["detail"], "snapshot": False},
            )
            assert conf.status_code == 200, conf.text
            assert conf.json()["status"] == "done"

            async with env.Session() as db:
                lbl = (await db.execute(select(Label).where(Label.name == "cluster-a"))).scalar_one()
                tagged = set((await db.execute(
                    select(ImageLabel.image_id).where(ImageLabel.label_id == lbl.id)
                )).scalars().all())
            assert tagged == set(a_ids)

            undo = await env.client.post(f"{API}/chats/{chat_id}/actions/{action_id}/undo")
            assert undo.status_code == 200 and undo.json()["status"] == "undone"
            async with env.Session() as db:
                assert await db.scalar(select(func.count()).select_from(ImageLabel)) == 0

    run(scenario())


def test_image_set_privacy_stored_refusal_and_recipe_redaction(tmp_path):
    """Safeguards:
    - Privacy categories of source filters (and parent sets) travel onto ChatImageSet and
      are enforced by `_stored_refusal` when chat privacy narrows.
    - User chips name folders/labels; model output and history redact disabled categories
      and redact another chat's visual-search phrases when Identity is off.
    """
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("priv-sets")
            imgs = []
            for i in range(6):
                img = await upload_image(env, ds["id"], f"p{i}.png", png_bytes((i * 20, 10, 10)))
                imgs.append(img["id"])
            async with env.Session() as db:
                lbl = Label(name="LABSECRET", color="#ff0000")
                db.add(lbl)
                await db.flush()
                for i, iid in enumerate(imgs):
                    row = await db.get(Image, iid)
                    row.subfolder = "SUBSECRET" if i < 4 else "other"
                    row.caption_text = "CAPSECRET text" if i < 4 else "plain"
                    row.clip_embedding = _unit_vec(0 if i < 3 else 1)
                    if i < 4:
                        db.add(ImageLabel(image_id=iid, label_id=lbl.id))
                chat1 = Chat(dataset_id=ds["id"], title="chat1")
                chat2 = Chat(dataset_id=ds["id"], title="chat2")
                db.add_all([chat1, chat2])
                await db.flush()
                await analyst_refs.number_images(db, chat1.id, [imgs[0]])
                await db.commit()
                c1_id, c2_id = chat1.id, chat2.id

            # Build filter 1 (subfolder + labels), then set 1 from filter 1, then nested set 2 from set 1.
            async with env.Session() as db:
                ds_row = await db.get(backend.models.Dataset, ds["id"])
                c_res = await analyst_tools.run_tool(
                    db, ds_row, "count_images",
                    json.dumps({"filter": {"subfolder": "SUBSECRET", "labels": ["LABSECRET"]}}),
                    ALL_ON, 6_000, chat_id=c1_id,
                )
                assert not c_res.error
                sv1 = await analyst_tools.run_tool(
                    db, ds_row, "search_visual",
                    json.dumps({"example_images": [1], "filter_number": 1, "strictness": "loose"}),
                    ALL_ON, 6_000, chat_id=c1_id,
                )
                assert not sv1.error and "[[filter:2]]" in sv1.text
                # Model copy must NEVER leak folder or label names!
                assert "SUBSECRET" not in sv1.text and "LABSECRET" not in sv1.text
                assert "in the subfolder given" in sv1.text and "with the labels given" in sv1.text

                # Nested visual search built from set 1 (filter 2) inherits file_names + tags!
                sv2 = await analyst_tools.run_tool(
                    db, ds_row, "search_visual",
                    json.dumps({"example_images": [1], "filter_number": 2, "strictness": "loose"}),
                    ALL_ON, 6_000, chat_id=c1_id,
                )
                assert not sv2.error and "[[filter:3]]" in sv2.text
                await db.commit()

            # User chip (chat_refs) names both SUBSECRET and LABSECRET!
            detail = (await env.client.get(f"{API}/chats/{c1_id}")).json()
            ref2 = next(f for f in detail["refs"]["filters"] if f["n"] == 2)
            assert "SUBSECRET" in ref2["label"] and "LABSECRET" in ref2["label"]
            set1_id = ref2["spec"]["image_set"]

            # Tighten privacy: turn file_names OFF -> both set 1 and nested set 2 are refused by tools.
            no_fn = {**ALL_ON, "file_names": False}
            no_tags = {**ALL_ON, "tags": False}
            async with env.Session() as db:
                ds_row = await db.get(backend.models.Dataset, ds["id"])
                for fnum in (2, 3):
                    for tool_name, payload in (
                        ("count_images", {"filter_number": fnum, "filter": {"captioned": True}}),
                        ("sample_captions", {"filter_number": fnum}),
                        ("search_visual", {"example_images": [1], "filter_number": fnum}),
                    ):
                        r_fn = await analyst_tools.run_tool(
                            db, ds_row, tool_name, json.dumps(payload), no_fn, 6_000, chat_id=c1_id
                        )
                        assert r_fn.error and "file_names" in r_fn.text, (tool_name, fnum, r_fn.text)
                        r_tg = await analyst_tools.run_tool(
                            db, ds_row, tool_name, json.dumps(payload), no_tags, 6_000, chat_id=c1_id
                        )
                        assert r_tg.error and "tags" in r_tg.text, (tool_name, fnum, r_tg.text)

                # Create a phrase-based set in chat1 and test cross-chat redaction in chat2.
                phrase_set = await image_set_service.create_set(
                    db, chat_id=c1_id, dataset_id=ds["id"], kind="visual_search",
                    recipe={"phrases": ["PHRASESECRET"], "strictness": "balanced", "scope_spec": {"subfolder": "SUBSECRET"}},
                    privacy_categories=["file_names", "numbers"],
                    members=[(imgs[0], None, None, 1.0, 0)],
                )
                await db.commit()

                # Same chat with file_names off: redacts SUBSECRET, keeps own phrase.
                h_same = await analyst_refs.describe_filter_for_privacy(
                    db, c1_id, ds["id"], {"image_set": phrase_set.id}, no_fn
                )
                assert "SUBSECRET" not in h_same and "PHRASESECRET" in h_same

                # Different chat with identity off: redacts BOTH PHRASESECRET and SUBSECRET.
                no_ident_fn = {**ALL_ON, "identity": False, "file_names": False}
                h_other = await analyst_refs.describe_filter_for_privacy(
                    db, c2_id, ds["id"], {"image_set": phrase_set.id}, no_ident_fn
                )
                assert "PHRASESECRET" not in h_other and "SUBSECRET" not in h_other
                assert "a visual search" in h_other

                # attached_filter_categories includes file_names (from set) + identity (cross-chat).
                cats_other = await analyst_refs.attached_filter_categories(
                    db, c2_id, ds["id"], {"image_set": phrase_set.id}
                )
                assert {"numbers", "file_names", "identity"} <= cats_other

                # Also verify set1_id attached_filter_categories carries file_names + tags.
                cats_set1 = await analyst_refs.attached_filter_categories(
                    db, c1_id, ds["id"], {"image_set": set1_id}
                )
                assert {"numbers", "file_names", "tags"} <= cats_set1

    run(scenario())


def test_gone_set_matches_nothing_across_query_endpoint_tools_refs_and_actions(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("gone-set")
            img = await upload_image(env, ds["id"], "g1.png", png_bytes((1, 2, 3)))
            async with env.Session() as db:
                chat = Chat(dataset_id=ds["id"], title="c")
                db.add(chat)
                await db.flush()
                s = await image_set_service.create_set(
                    db, chat_id=chat.id, dataset_id=ds["id"], kind="visual_search",
                    recipe={"phrases": ["glow"], "strictness": "balanced"},
                    privacy_categories=["numbers"],
                    members=[(img["id"], None, None, 0.9, 0)],
                )
                await analyst_refs.number_filter(db, chat.id, {"image_set": s.id})
                msg = ChatMessage(
                    chat_id=chat.id, seq=0, role="assistant", status="complete",
                    content='```crucible-actions\nadd_label "x" filter:1\n```',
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
                chat_id, set_id = chat.id, s.id

            # Delete the set row directly to simulate a deleted set still referenced by link/chat.
            async with env.Session() as db:
                await db.execute(delete(ChatImageSet).where(ChatImageSet.id == set_id))
                await db.commit()

            # 1. Gallery queries match nothing.
            assert (await env.client.get(
                f"{API}/images/", params={"dataset_id": ds["id"], "image_set": set_id}
            )).json() == []
            assert (await env.client.get(
                f"{API}/images/count", params={"dataset_id": ds["id"], "image_set": set_id}
            )).json()["count"] == 0
            assert (await env.client.get(
                f"{API}/images/ids", params={"dataset_id": ds["id"], "image_set": set_id}
            )).json()["ids"] == []

            # 2. Image-set info endpoint returns exists=False.
            info = (await env.client.get(f"{API}/datasets/{ds['id']}/image-sets/{set_id}")).json()
            assert info["exists"] is False and "deleted image set" in info["label"]

            # 3. chat_refs marks it gone=True and is_set=True.
            detail = (await env.client.get(f"{API}/chats/{chat_id}")).json()
            fref = detail["refs"]["filters"][0]
            assert fref["is_set"] is True and fref["gone"] is True
            assert "deleted image set" in fref["label"]

            # 4. Tools refuse cleanly with actionable message.
            async with env.Session() as db:
                ds_row = await db.get(backend.models.Dataset, ds["id"])
                for tool_name, payload in (
                    ("count_images", {"filter_number": 1, "filter": {"captioned": False}}),
                    ("sample_captions", {"filter_number": 1}),
                    ("search_visual", {"example_images": [1], "filter_number": 1}),
                ):
                    r = await analyst_tools.run_tool(
                        db, ds_row, tool_name, json.dumps(payload), ALL_ON, 6_000, chat_id=chat_id
                    )
                    assert r.error and "no longer available" in r.text, (tool_name, r.text)

                # 5. check_attachable_filter drops on preview, 422s on send.
                canon, dropped = await analyst_refs.check_attachable_filter(
                    db, ds["id"], {"image_set": set_id}, strict=False
                )
                assert canon is None and dropped is True
                with pytest.raises(Exception) as exc_info:
                    await analyst_refs.check_attachable_filter(db, ds["id"], {"image_set": set_id}, strict=True)
                assert getattr(exc_info.value, "status_code", None) == 422

            # 6. Pending action becomes stale and refuses confirm.
            prev = (await env.client.get(f"{API}/chats/{chat_id}/actions/{action_id}/preview")).json()
            assert prev["stale"] is True and prev["count"] == 0
            conf = await env.client.post(
                f"{API}/chats/{chat_id}/actions/{action_id}/confirm",
                json={"expected_count": 1, "choice": {}, "detail": {}, "snapshot": False},
            )
            assert conf.status_code == 409

    run(scenario())


def test_tool_filter_filter_spec_and_canonicalize_for_image_set():
    # ToolFilter refuses raw image_set / image_set_part.
    with pytest.raises(ValidationError):
        analyst_tools.ToolFilter(image_set="set-1")
    with pytest.raises(ValidationError):
        analyst_tools.ToolFilter(image_set_part="extra")

    # FilterSpec accepts valid combinations and refuses orphan/invalid part.
    fs = FilterSpec(image_set="set-1", image_set_part="extra")
    assert fs.image_set == "set-1" and fs.image_set_part == "extra"
    with pytest.raises(ValidationError):
        FilterSpec(image_set_part="keep")
    with pytest.raises(ValidationError):
        FilterSpec(image_set="set-1", image_set_part="other")  # type: ignore[arg-type]

    # canonicalize_filter strips blank image_set and orphan image_set_part.
    assert analyst_refs.canonicalize_filter({"image_set": "  ", "image_set_part": "extra"}) == {}
    assert analyst_refs.canonicalize_filter({"image_set_part": "keep"}) == {}
    assert analyst_refs.canonicalize_filter({"image_set": "s1", "image_set_part": "keep"}) == {
        "image_set": "s1",
        "image_set_part": "keep",
    }
    assert analyst_refs.describe_filter({"image_set": "s1"}) == "fixed set: image set"
    assert analyst_refs.describe_filter({"image_set": "s1", "image_set_part": "extra"}) == (
        "fixed set: extras from image set"
    )


def test_image_set_256_privacy_matrix(tmp_path):
    """All 256 combinations of privacy toggles over a fixed image set built from
    privacy-gated filters (`subfolder` + `labels`) and a cross-chat phrase set."""
    import itertools

    toggles = ("numbers", "identity", "notes", "tags", "captions", "file_names", "sources", "prompts")

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("mat256")
            img1 = await upload_image(env, ds["id"], "FILESENT_A.png", png_bytes((10, 20, 30)))
            img2 = await upload_image(env, ds["id"], "FILESENT_B.png", png_bytes((40, 50, 60)))
            async with env.Session() as db:
                lbl = Label(name="LABSENT_M", color="#00ff00")
                db.add(lbl)
                await db.flush()
                for iid in (img1["id"], img2["id"]):
                    row = await db.get(Image, iid)
                    row.subfolder = "SUBSENT_M"
                    row.caption_text = "CAPSENT_M caption"
                    row.clip_embedding = _unit_vec(0)
                    db.add(ImageLabel(image_id=iid, label_id=lbl.id))
                c_main = Chat(dataset_id=ds["id"], title="main")
                c_other = Chat(dataset_id=ds["id"], title="other")
                db.add_all([c_main, c_other])
                await db.flush()
                # Set 1: owned by c_main, built from subfolder + label (file_names + tags).
                s1 = await image_set_service.create_set(
                    db,
                    chat_id=c_main.id,
                    dataset_id=ds["id"],
                    kind="visual_search",
                    recipe={
                        "phrases": ["OWNPHRASE"],
                        "strictness": "balanced",
                        "scope_spec": {"subfolder": "SUBSENT_M", "label_filter": json.dumps([lbl.id])},
                    },
                    privacy_categories=["file_names", "numbers", "tags"],
                    members=[(img1["id"], None, None, 1.0, 0), (img2["id"], None, None, 0.9, 1)],
                )
                # Set 2: owned by c_other with a private phrase (numbers-only query, identity-gated phrase).
                s2 = await image_set_service.create_set(
                    db,
                    chat_id=c_other.id,
                    dataset_id=ds["id"],
                    kind="visual_search",
                    recipe={"phrases": ["OTHERCHATSENT"], "strictness": "balanced"},
                    privacy_categories=["numbers"],
                    members=[(img1["id"], None, None, 1.0, 0)],
                )
                f1 = await analyst_refs.number_filter(db, c_main.id, {"image_set": s1.id})
                f2 = await analyst_refs.number_filter(db, c_main.id, {"image_set": s2.id})
                await analyst_refs.number_images(db, c_main.id, [img1["id"]])
                await db.commit()
                c_main_id = c_main.id

            async with env.Session() as db:
                ds_row = await db.get(backend.models.Dataset, ds["id"])
                for bits in itertools.product((False, True), repeat=len(toggles)):
                    priv = {**{k: b for k, b in zip(toggles, bits)}, "images": False}
                    for tool_name, payload, need_set1 in (
                        ("count_images", {"filter_number": f1, "filter": {"captioned": True}}, True),
                        ("sample_captions", {"filter_number": f1}, True),
                        ("list_images", {"filter_number": f1}, True),
                        ("count_images", {"filter_number": f2, "filter": {"captioned": True}}, False),
                    ):
                        out = await analyst_tools.run_tool(
                            db, ds_row, tool_name, json.dumps(payload), priv, 6_000, chat_id=c_main_id,
                        )
                        low = out.text.lower()
                        # Dataset folder/label names must NEVER appear in tool output (model copy).
                        assert "subsent_m" not in low, (priv, tool_name, out.text)
                        assert "labsent_m" not in low, (priv, tool_name, out.text)
                        if not priv["file_names"]:
                            assert "filesent_" not in low, (priv, tool_name, out.text)
                        if not priv["captions"]:
                            assert "capsent_m" not in low, (priv, tool_name, out.text)
                        if not priv["identity"]:
                            assert "otherchatsent" not in low, (priv, tool_name, out.text)
                        if need_set1 and (not priv["file_names"] or not priv["tags"]):
                            assert out.error, (priv, tool_name, out.text)

    run(scenario())


def test_cross_chat_example_numbers_and_deep_nested_sets(tmp_path):
    """Findings 1 and 3:
    - Example image numbers in a visual-search set only appear in the chat that created
      the set; other chats (and the gallery chip) say "like 1 example image" instead,
      decided per set across nested sets.
    - Chaining more than 4 nested visual-search sets never misreports an ancestor as
      "deleted image set".
    """
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("cross-and-deep")
            ids = [
                (await upload_image(env, ds["id"], f"x_{i:02d}.png", png_bytes((i * 5, 10, 20))))["id"]
                for i in range(12)
            ]
            async with env.Session() as db:
                for k, iid in enumerate(ids):
                    (await db.get(Image, iid)).clip_embedding = _unit_vec(0 if k < 8 else 1, noise=k * 0.01)
                a = Chat(dataset_id=ds["id"], title="A")
                b = Chat(dataset_id=ds["id"], title="B")
                db.add_all([a, b])
                await db.flush()
                await analyst_refs.number_images(db, a.id, [ids[0]])    # image 1 in chat A
                await analyst_refs.number_images(db, b.id, [ids[11]])   # image 1 in chat B (different image)
                await db.commit()
                c_a, c_b = a.id, b.id

            async def run_sv(chat_id: str, args: dict) -> str:
                async with env.Session() as db:
                    ds_row = await db.get(backend.models.Dataset, ds["id"])
                    out = await analyst_tools.run_tool(
                        db, ds_row, "search_visual", json.dumps(args), ALL_ON, 6_000, chat_id=chat_id,
                    )
                    assert not out.error, out.text
                    await db.commit()
                    return out.text

            # Chat A creates an example-only visual search (no phrases).
            sv_a = await run_sv(c_a, {"example_images": [1], "strictness": "loose"})
            assert "like image 1" in sv_a

            # Number chat A's set in chat B and inspect every reading surface.
            async with env.Session() as db:
                spec_a = await analyst_refs.resolve_filter(db, c_a, 1)
                assert spec_a is not None
                f_b = await analyst_refs.number_filter(db, c_b, spec_a)
                ds_row = await db.get(backend.models.Dataset, ds["id"])
                out_b = await analyst_tools.run_tool(
                    db, ds_row, "count_images", json.dumps({"filter_number": f_b}),
                    ALL_ON, 6_000, chat_id=c_b,
                )
                assert not out_b.error, out_b.text
                priv_b = await analyst_refs.describe_filter_for_privacy(db, c_b, ds["id"], spec_a, ALL_ON)
                db_b = await analyst_refs.describe_filter_for_db(db, ds["id"], spec_a, chat_id=c_b)
                db_a = await analyst_refs.describe_filter_for_db(db, ds["id"], spec_a, chat_id=c_a)
                await db.commit()

            assert "image 1" not in out_b.text and "like 1 example image" in out_b.text
            assert "image 1" not in priv_b and "like 1 example image" in priv_b
            assert "image 1" not in db_b and "like 1 example image" in db_b
            assert "like image 1" in db_a

            detail_b = (await env.client.get(f"{API}/chats/{c_b}")).json()
            chip_b = next(f for f in detail_b["refs"]["filters"] if f["n"] == f_b)
            assert "image 1" not in chip_b["label"] and "like 1 example image" in chip_b["label"]

            gallery_info = (await env.client.get(
                f"{API}/datasets/{ds['id']}/image-sets/{spec_a['image_set']}"
            )).json()
            assert "image 1" not in gallery_info["label"] and "like 1 example image" in gallery_info["label"]

            # Nested set created in chat B inside chat A's set: B's outer set names image 1,
            # while A's inner set uses the count wording.
            nested_out = await run_sv(c_b, {"example_images": [1], "filter_number": f_b, "strictness": "loose"})
            assert "visual search like image 1" in nested_out
            assert "like 1 example image" in nested_out

            # Chain 6 nested searches inside chat A: none should report "deleted".
            last = 1
            for depth in range(2, 7):
                text = await run_sv(c_a, {"example_images": [1], "filter_number": last, "strictness": "loose"})
                refs = (await env.client.get(f"{API}/chats/{c_a}")).json()["refs"]["filters"]
                f_latest = max(refs, key=lambda r: r["n"])
                last = f_latest["n"]
                info = (await env.client.get(
                    f"{API}/datasets/{ds['id']}/image-sets/{f_latest['spec']['image_set']}"
                )).json()
                assert "deleted" not in text, (depth, text)
                assert "deleted" not in f_latest["label"], (depth, f_latest["label"])
                assert "deleted" not in info["label"], (depth, info["label"])

    run(scenario())


def test_list_images_on_fixed_set_rank_override_and_stale(tmp_path):
    """Decision 25 Step 14: `list_images` on a fixed `ChatImageSet` defaults to set rank
    order, allows overriding with `sort_by`, and refuses a deleted set cleanly."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("list-set")
            ids = {}
            for name, blur in (("a.png", 100.0), ("b.png", 300.0), ("c.png", 200.0)):
                row = await upload_image(env, ds["id"], name, png_bytes((10, 20, 30)))
                ids[name] = row["id"]
            async with env.Session() as db:
                for name, blur in (("a.png", 100.0), ("b.png", 300.0), ("c.png", 200.0)):
                    (await db.get(Image, ids[name])).blur_score = blur
                chat = Chat(dataset_id=ds["id"], title="list-set")
                db.add(chat)
                await db.flush()
                # Set rank order: c (0), a (1), b (2)
                img_set = await image_set_service.create_set(
                    db, chat_id=chat.id, dataset_id=ds["id"], kind="make_set",
                    recipe={"all_of_specs": []}, privacy_categories=["numbers"],
                    members=[
                        (ids["c.png"], None, None, 0.9, 0),
                        (ids["a.png"], None, None, 0.5, 1),
                        (ids["b.png"], None, None, 0.2, 2),
                    ],
                )
                fnum = await analyst_refs.number_filter(db, chat.id, {"image_set": img_set.id})
                await db.commit()
                chat_id, set_id = chat.id, img_set.id

            async with env.Session() as db:
                ds_row = await db.get(backend.models.Dataset, ds["id"])
                out_rank = await analyst_tools.run_tool(
                    db, ds_row, "list_images", json.dumps({"filter_number": fnum}),
                    ALL_ON, 6_000, chat_id=chat_id,
                )
                assert not out_rank.error and "ordered by set rank" in out_rank.text, out_rank.text
                pos = [out_rank.text.index(f) for f in ("c.png", "a.png", "b.png")]
                assert pos == sorted(pos), out_rank.text

                out_blur = await analyst_tools.run_tool(
                    db, ds_row, "list_images",
                    json.dumps({"filter_number": fnum, "sort_by": "blur_score"}),
                    ALL_ON, 6_000, chat_id=chat_id,
                )
                assert not out_blur.error and "ordered by blur_score (desc)" in out_blur.text, out_blur.text
                pos_b = [out_blur.text.index(f) for f in ("b.png", "c.png", "a.png")]
                assert pos_b == sorted(pos_b), out_blur.text

                # Deleting the set makes `list_images` refuse cleanly.
                set_row = await db.get(backend.models.ChatImageSet, set_id)
                await db.delete(set_row)
                await db.commit()
                out_stale = await analyst_tools.run_tool(
                    db, ds_row, "list_images", json.dumps({"filter_number": fnum}),
                    ALL_ON, 6_000, chat_id=chat_id,
                )
                assert out_stale.error and "no longer available" in out_stale.text, out_stale.text

    run(scenario())

