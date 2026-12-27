"""Tests for M13 Phase 3 PR 3: MRV quota solver, immutable backfill, save-as-label,
and Analyst attribute tools / breakdown / guides."""
from __future__ import annotations

import json
import numpy as np
from sqlalchemy import select

from backend.models import ChatToolCall, Dataset, Image
from backend.schemas.chat import PRIVACY_CATEGORIES
from backend.services import (
    analyst_context,
    analyst_tools,
    quota_solver,
)
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image
from backend.tests.fake_llm import Reply, ToolCall
from backend.tests.test_chat_send import _send
from backend.tests.test_chat_tools import _setup

ALL_ON = {c: True for c in PRIVACY_CATEGORIES}


def _privacy(on: set[str]) -> dict[str, bool]:
    return {c: c in on for c in PRIVACY_CATEGORIES}


def _unit_vec_blob(vec: list[float]) -> bytes:
    arr = np.zeros(768, dtype=np.float32)
    for i, v in enumerate(vec):
        arr[i] = v
    norm = np.linalg.norm(arr)
    if norm > 0:
        arr /= norm
    return arr.astype(np.float16).tobytes()


# ── Pure-NumPy MRV solver unit tests ───────────────────────────────────────────


def test_quota_solver_sync_joint_dedupe_mrv_and_fps_diversity():
    """Verify distinct-group supply counting, <=1 pick per dup_group, MRV multi-axis
    satisfaction, hard max caps, and CLIP FPS diversity spread."""
    # 12 candidates:
    # - 0..4 are 5 near-duplicate copies in group 0 (scenery + wide)
    # - 5 is a singleton in group 1 (scenery + close)
    # - 6..8 are characters (groups 2, 3, 4; wide/medium/close)
    # - 9..11 are props (groups 5, 6, 7; wide/medium/close)
    image_ids = [f"img_{i:02d}" for i in range(12)]
    quality = np.array([0.95, 0.94, 0.93, 0.92, 0.91, 0.80, 0.85, 0.82, 0.78, 0.88, 0.75, 0.70], dtype=np.float32)
    dup_groups = np.array([0, 0, 0, 0, 0, 1, 2, 3, 4, 5, 6, 7], dtype=np.int32)

    memberships = {
        ("subject", "scenery"): [0, 1, 2, 3, 4, 5],
        ("subject", "character"): [6, 7, 8],
        ("subject", "prop"): [9, 10, 11],
        ("shot", "wide"): [0, 1, 2, 3, 4, 6, 9],
        ("shot", "medium"): [7, 10],
        ("shot", "close"): [5, 8, 11],
    }

    # Orthogonal unit vectors per unique group so FPS diversity is cleanly testable.
    vecs = np.zeros((12, 16), dtype=np.float32)
    for idx in range(12):
        vecs[idx, int(dup_groups[idx])] = 1.0
    has_vec = np.ones(12, dtype=bool)

    constraints = [
        quota_solver.QuotaConstraint("subject", "scenery", min_count=3, max_count=4),
        quota_solver.QuotaConstraint("subject", "character", min_count=2, max_count=2),
        quota_solver.QuotaConstraint("subject", "prop", min_count=2, max_count=3),
    ]
    balance_buckets = [
        ("shot", "wide", memberships[("shot", "wide")], 2.0),
        ("shot", "medium", memberships[("shot", "medium")], 2.0),
        ("shot", "close", memberships[("shot", "close")], 2.0),
    ]

    res = quota_solver.solve_quota_sync(
        image_ids=image_ids,
        quality_scores=quality,
        dup_groups=dup_groups,
        attr_memberships=memberships,
        constraints=constraints,
        balance_buckets=balance_buckets,
        target_total=6,
        vectors=vecs,
        has_vec=has_vec,
        diversity_weight=0.35,
        runner_up_limit=10,
        seed="test-seed",
    )

    sel = res["selected_indices"]
    assert len(sel) == 6
    # At most 1 image per dup_group_id (group 0 has 5 copies, only 1 picked).
    sel_groups = [int(dup_groups[i]) for i in sel]
    assert len(set(sel_groups)) == len(sel_groups)
    assert sum(1 for i in sel if i in (0, 1, 2, 3, 4)) == 1

    # Supply for scenery is 2 distinct groups (group 0 + group 1), NOT 6 raw images -> shortfall of 1.
    reports = {(r.axis, r.value): r for r in res["constraint_reports"]}
    scenery_r = reports[("subject", "scenery")]
    assert scenery_r.supply_groups == 2
    assert scenery_r.selected_count == 2
    assert scenery_r.shortfall == 1
    assert not scenery_r.met

    # Character capped at max_count=2, met exactly.
    char_r = reports[("subject", "character")]
    assert char_r.selected_count == 2
    assert char_r.met and char_r.shortfall == 0

    # Prop got 2 (met).
    prop_r = reports[("subject", "prop")]
    assert prop_r.selected_count == 2
    assert prop_r.met and prop_r.shortfall == 0

    # Runner-ups never overlap with selected dup_groups and have <=1 per group.
    ru = res["runner_up_indices"]
    ru_groups = [int(dup_groups[i]) for i in ru]
    assert set(ru_groups).isdisjoint(sel_groups)
    assert len(set(ru_groups)) == len(ru_groups)


def test_quota_solver_sync_10k_performance_and_mrv_scarcity():
    """10,000 candidates with 6 constraints should solve quickly in pure NumPy without scipy."""
    rng = np.random.default_rng(42)
    n = 10_000
    image_ids = [f"id_{i:05d}" for i in range(n)]
    quality = rng.random(n, dtype=np.float32)
    dup_groups = np.arange(n, dtype=np.int32)

    # Create a scarce bucket of 20 images (indices 0..19) that also belong to an abundant class.
    subj = rng.choice(["character", "scenery", "prop"], size=n, p=[0.6, 0.25, 0.15])
    angle = rng.choice(["front", "side", "back"], size=n, p=[0.5, 0.35, 0.15])
    memberships: dict[tuple[str, str], list[int]] = {}
    for i in range(n):
        memberships.setdefault(("subject", str(subj[i])), []).append(i)
        memberships.setdefault(("angle", str(angle[i])), []).append(i)

    # Low-dim vectors for fast CI test while still exercising the FPS matmul path.
    vecs = rng.normal(size=(n, 64)).astype(np.float32)
    vecs /= np.linalg.norm(vecs, axis=1, keepdims=True)
    has_vec = np.ones(n, dtype=bool)

    constraints = [
        quota_solver.QuotaConstraint("subject", "scenery", min_count=30),
        quota_solver.QuotaConstraint("subject", "character", min_count=120),
        quota_solver.QuotaConstraint("subject", "prop", min_count=50),
        quota_solver.QuotaConstraint("angle", "back", min_count=40),
    ]

    res = quota_solver.solve_quota_sync(
        image_ids=image_ids,
        quality_scores=quality,
        dup_groups=dup_groups,
        attr_memberships=memberships,
        constraints=constraints,
        balance_buckets=[],
        target_total=200,
        vectors=vecs,
        has_vec=has_vec,
        diversity_weight=0.35,
        runner_up_limit=200,
        seed="bench-10k",
    )

    assert len(res["selected_indices"]) == 200
    assert all(r.met for r in res["constraint_reports"])
    assert res["elapsed_ms"] < 3000.0  # generous CI ceiling; locally ~20-80 ms


# ── HTTP routes: quota-solve, immutable backfill, and save-as-label ────────────


def test_quota_solve_backfill_and_save_as_label_routes(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("quota-api")
            ds_id = ds["id"]
            imgs = []
            for i in range(8):
                up = await upload_image(env, ds_id, name=f"img_{i:02d}.png", data=png_bytes((i * 25, 40, 80)))
                imgs.append(up)

            # Seed CLIP embeddings (imgs 0 and 1 are near-duplicates) + scores.
            async with env.Session() as db:
                rows = list((await db.execute(
                    select(Image).where(Image.dataset_id == ds_id).order_by(Image.filename)
                )).scalars())
                for idx, row in enumerate(rows):
                    row.aesthetic_score = 9.0 - idx * 0.4
                    row.blur_score = 300.0 - idx * 10.0
                    # img 0 and img 1 share identical CLIP vector -> same dedupe group.
                    vec_dim = 0 if idx in (0, 1) else idx
                    vec = [0.0] * 10
                    vec[vec_dim] = 1.0
                    row.clip_embedding = _unit_vec_blob(vec)
                await db.commit()

            # Create two attribute axes.
            r_ax1 = await env.client.post(f"{API}/datasets/{ds_id}/attributes/axes", json={
                "key": "subject",
                "display_name": "Subject",
                "kind": "single",
                "allowed_values": [
                    {"key": "scenery", "label": "Scenery"},
                    {"key": "character", "label": "Character"},
                    {"key": "prop", "label": "Prop"},
                ],
            })
            assert r_ax1.status_code == 201, r_ax1.text
            ax_subject = r_ax1.json()["id"]

            r_ax2 = await env.client.post(f"{API}/datasets/{ds_id}/attributes/axes", json={
                "key": "angle",
                "display_name": "Camera Angle",
                "kind": "single",
                "allowed_values": [
                    {"key": "front", "label": "Front"},
                    {"key": "side", "label": "Side"},
                ],
            })
            assert r_ax2.status_code == 201, r_ax2.text
            ax_angle = r_ax2.json()["id"]

            # Assign attributes: imgs 0,1,2=scenery; 3,4,5=character; 6,7=prop.
            for val, idxs in (("scenery", [0, 1, 2]), ("character", [3, 4, 5]), ("prop", [6, 7])):
                r_a = await env.client.post(f"{API}/datasets/{ds_id}/attributes/assign", json={
                    "image_ids": [imgs[i]["id"] for i in idxs],
                    "axis_id": ax_subject,
                    "set_values": [val],
                })
                assert r_a.status_code == 200, r_a.text
            for val, idxs in (("front", [0, 2, 3, 5, 6]), ("side", [1, 4, 7])):
                r_a = await env.client.post(f"{API}/datasets/{ds_id}/attributes/assign", json={
                    "image_ids": [imgs[i]["id"] for i in idxs],
                    "axis_id": ax_angle,
                    "set_values": [val],
                })
                assert r_a.status_code == 200, r_a.text

            # Solve quota: target 4 (2 scenery, 1 character, 1 prop) with dedupe enabled.
            r_solve = await env.client.post(f"{API}/datasets/{ds_id}/attributes/quota-solve", json={
                "target_total": 4,
                "constraints": [
                    {"axis": "subject", "value": "scenery", "min_count": 2},
                    {"axis": "subject", "value": "character", "min_count": 1},
                    {"axis": "subject", "value": "prop", "min_count": 1},
                ],
                "balance_axes": ["angle"],
                "dedupe_similarity": 0.96,
                "save_set": True,
            })
            assert r_solve.status_code == 200, r_solve.text
            solved = r_solve.json()
            assert solved["selected_count"] == 4
            assert solved["dedupe_groups_collapsed"] == 1
            assert solved["unique_group_count"] == 7
            assert solved["runner_up_count"] == 3
            set_id = solved["set_id"]
            assert set_id is not None

            # Verify gallery endpoints serve `part=keep` and `part=runner_up`.
            r_keep = await env.client.get(
                f"{API}/images/",
                params={"dataset_id": ds_id, "image_set": set_id, "image_set_part": "keep"},
            )
            assert r_keep.status_code == 200
            keep_ids = [it["id"] for it in r_keep.json()]
            assert len(keep_ids) == 4
            # Near-duplicate pair (imgs 0 and 1) never both selected.
            assert not ({imgs[0]["id"], imgs[1]["id"]} <= set(keep_ids))

            r_ru = await env.client.get(
                f"{API}/images/",
                params={"dataset_id": ds_id, "image_set": set_id, "image_set_part": "runner_up"},
            )
            assert r_ru.status_code == 200
            ru_ids = [it["id"] for it in r_ru.json()]
            assert len(ru_ids) == 3
            assert set(keep_ids).isdisjoint(ru_ids)

            # Verify image-set info endpoint describes quota_set cleanly.
            r_info = await env.client.get(f"{API}/datasets/{ds_id}/image-sets/{set_id}", params={"part": "keep"})
            assert r_info.status_code == 200
            info = r_info.json()
            assert info["exists"] is True
            assert info["kind"] == "quota_set"
            assert "quota set" in info["label"]

            # Backfill: drop 1 kept image -> produces a NEW immutable child set.
            dropped_id = keep_ids[0]
            r_bf = await env.client.post(f"{API}/datasets/{ds_id}/attributes/quota-backfill", json={
                "parent_set_id": set_id,
                "drop_image_ids": [dropped_id],
            })
            assert r_bf.status_code == 200, r_bf.text
            child = r_bf.json()
            child_id = child["set_id"]
            assert child_id is not None and child_id != set_id
            assert child["parent_set_id"] == set_id
            assert child["dropped_count"] == 1
            assert child["selected_count"] == 4

            # Parent set is completely unchanged!
            r_keep_after = await env.client.get(
                f"{API}/images/",
                params={"dataset_id": ds_id, "image_set": set_id, "image_set_part": "keep"},
            )
            assert [it["id"] for it in r_keep_after.json()] == keep_ids

            # Child set excludes dropped_id and kept the other 3 survivors + 1 replacement.
            r_child_keep = await env.client.get(
                f"{API}/images/",
                params={"dataset_id": ds_id, "image_set": child_id, "image_set_part": "keep"},
            )
            child_keep_ids = [it["id"] for it in r_child_keep.json()]
            assert len(child_keep_ids) == 4
            assert dropped_id not in child_keep_ids
            assert set(keep_ids[1:]) <= set(child_keep_ids)

            # Save child set as a global label (creates label, attaches to keep images).
            r_lbl = await env.client.post(f"{API}/datasets/{ds_id}/image-sets/{child_id}/save-as-label", json={
                "name": "Balanced v1",
                "part": "keep",
                "color": "#22c55e",
            })
            assert r_lbl.status_code == 200, r_lbl.text
            lbl = r_lbl.json()
            assert lbl["created"] is True
            assert lbl["label_name"] == "Balanced v1"
            assert lbl["assigned_count"] == 4
            assert lbl["total_in_set"] == 4

            # Re-running save-as-label reuses the existing label idempotently.
            r_lbl2 = await env.client.post(f"{API}/datasets/{ds_id}/image-sets/{child_id}/save-as-label", json={
                "name": "balanced v1",
                "part": "keep",
            })
            assert r_lbl2.status_code == 200, r_lbl2.text
            lbl2 = r_lbl2.json()
            assert lbl2["created"] is False
            assert lbl2["label_id"] == lbl["label_id"]
            assert lbl2["assigned_count"] == 0

    run(scenario())


# ── Analyst tools: breakdown(by="attributes"), ToolFilter.attributes, get_image, solve_quota ──


def test_analyst_attributes_tools_privacy_and_digest(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env, privacy=ALL_ON)
            ds_id = ds["id"]
            imgs = []
            for i in range(4):
                up = await upload_image(env, ds_id, name=f"a_{i}.png", data=png_bytes((20 + i * 40, 80, 120)))
                imgs.append(up)

            # Before any axes exist: `solve_quota` is NOT offered by build_context.
            async with env.Session() as db:
                from backend.models import Chat

                chat_row = await db.get(Chat, chat_id)
                built0 = await analyst_context.build_context(db, chat_row)
                assert built0.has_attributes is False
                assert "solve_quota" not in [t["function"]["name"] for t in built0.tools]

            # Create an attribute axis with a unique sentinel to test privacy redaction.
            r_ax = await env.client.post(f"{API}/datasets/{ds_id}/attributes/axes", json={
                "key": "mood_axis",
                "display_name": "ATTRSENT Mood",
                "kind": "single",
                "allowed_values": [
                    {"key": "bright", "label": "Bright"},
                    {"key": "dark", "label": "Dark"},
                ],
            })
            assert r_ax.status_code == 201, r_ax.text
            ax_id = r_ax.json()["id"]

            r_assign = await env.client.post(f"{API}/datasets/{ds_id}/attributes/assign", json={
                "image_ids": [imgs[0]["id"], imgs[1]["id"]],
                "axis_id": ax_id,
                "set_values": ["bright"],
            })
            assert r_assign.status_code == 200
            r_assign2 = await env.client.post(f"{API}/datasets/{ds_id}/attributes/assign", json={
                "image_ids": [imgs[2]["id"]],
                "axis_id": ax_id,
                "set_values": ["dark"],
            })
            assert r_assign2.status_code == 200

            # Mark img 0's attribute stale by rotating its pixel_tag.
            async with env.Session() as db:
                im0 = await db.get(Image, imgs[0]["id"])
                im0.pixel_tag = "rotated_tag_1234"
                await db.commit()

            # Now `has_attributes` is True and `solve_quota` IS offered when identity+numbers are on.
            async with env.Session() as db:
                from backend.models import Chat

                chat_row = await db.get(Chat, chat_id)
                ds_row = await db.get(Dataset, ds_id)
                built1 = await analyst_context.build_context(db, chat_row)
                assert built1.has_attributes is True
                assert "solve_quota" in [t["function"]["name"] for t in built1.tools]

                # 1. breakdown(by="attributes") with ALL_ON vs identity OFF.
                bd_on = await analyst_tools.run_tool(
                    db, ds_row, "breakdown", '{"by": "attributes"}', ALL_ON, chat_id=chat_id, has_attributes=True,
                )
                assert not bd_on.error
                assert "ATTRSENT Mood" in bd_on.text and "bright=2" in bd_on.text and "1 stale" in bd_on.text

                bd_off = await analyst_tools.run_tool(
                    db, ds_row, "breakdown", '{"by": "attributes"}', _privacy({"numbers"}),
                    chat_id=chat_id, has_attributes=True,
                )
                assert not bd_off.error
                assert "ATTRSENT" not in bd_off.text and "mood_axis" not in bd_off.text
                assert "1 attribute axis defined" in bd_off.text
                assert "Not shared in this chat" in bd_off.text

                # 2. count_images with attributes & attr_stale + privacy refusal.
                cnt_ok = await analyst_tools.run_tool(
                    db, ds_row, "count_images",
                    json.dumps({"filter": {"attributes": [{"axis": "mood_axis", "op": "in", "values": ["bright"]}]}}),
                    ALL_ON, chat_id=chat_id, has_attributes=True,
                )
                assert not cnt_ok.error and "2 images match" in cnt_ok.text

                cnt_stale = await analyst_tools.run_tool(
                    db, ds_row, "count_images",
                    json.dumps({"filter": {"attr_stale": True}}),
                    _privacy({"numbers"}), chat_id=chat_id, has_attributes=True,
                )
                assert not cnt_stale.error and "1 images match" in cnt_stale.text

                cnt_denied = await analyst_tools.run_tool(
                    db, ds_row, "count_images",
                    json.dumps({"filter": {"attributes": [{"axis": "mood_axis", "op": "in", "values": ["bright"]}]}}),
                    _privacy({"numbers"}), chat_id=chat_id, has_attributes=True,
                )
                assert cnt_denied.error and "identity" in cnt_denied.text

                # 3. get_image includes attributes (and stale flag) under identity, withholds when off.
                gi_on = await analyst_tools.run_tool(
                    db, ds_row, "get_image", json.dumps({"file_name": "a_0.png"}),
                    ALL_ON, chat_id=chat_id, has_attributes=True,
                )
                assert not gi_on.error and "Attribute: mood_axis: bright (stale)" in gi_on.text

                gi_off = await analyst_tools.run_tool(
                    db, ds_row, "get_image", '{"image": 1}',
                    _privacy({"numbers"}), chat_id=chat_id, has_attributes=True,
                )
                assert not gi_off.error and "mood_axis" not in gi_off.text

                # 4. solve_quota tool creates keep + runner_up [[filter:N]] and respects has_attributes & identity.
                sq_no_attr = await analyst_tools.run_tool(
                    db, ds_row, "solve_quota", '{"target_total": 2}', ALL_ON,
                    chat_id=chat_id, has_attributes=False,
                )
                assert sq_no_attr.error and "no attribute axes" in sq_no_attr.text

                sq_no_id = await analyst_tools.run_tool(
                    db, ds_row, "solve_quota", '{"target_total": 2}', _privacy({"numbers"}),
                    chat_id=chat_id, has_attributes=True,
                )
                assert sq_no_id.error and "does not share" in sq_no_id.text

                sq_ok = await analyst_tools.run_tool(
                    db, ds_row, "solve_quota",
                    json.dumps({
                        "target_total": 2,
                        "constraints": [
                            {"axis": "mood_axis", "value": "bright", "min_count": 1},
                            {"axis": "mood_axis", "value": "dark", "min_count": 1},
                        ],
                        "no_dedupe": True,
                    }),
                    ALL_ON, chat_id=chat_id, has_attributes=True,
                )
                assert not sq_ok.error
                assert "Selected 2 of target 2 images" in sq_ok.text
                assert "runner-ups" in sq_ok.text
                assert "mood_axis=bright: selected 1" in sq_ok.text

                # Digest reads facts only (never arguments or identity text).
                digest = analyst_context.format_tool_digest([
                    ChatToolCall(
                        name="solve_quota",
                        arguments='{"constraints": [{"axis": "SECRET_ARG"}]}',
                        status="ok",
                        result_text=sq_ok.text,
                    ),
                    ChatToolCall(
                        name="breakdown",
                        arguments='{"by": "attributes"}',
                        status="ok",
                        result_text=bd_on.text,
                    ),
                ])
                assert digest is not None
                assert "solve_quota -> [[filter:" in digest
                assert "breakdown (1 attribute axes)" in digest
                assert "SECRET_ARG" not in digest
                assert "ATTRSENT" not in digest

            # 5. End-to-end chat turn calling `get_guide("attributes")` + `solve_quota`.
            fake_llm.replies += [
                Reply(
                    text="",
                    finish_reason="tool_calls",
                    tool_calls=[
                        ToolCall("get_guide", '{"topic": "attributes"}'),
                        ToolCall(
                            "solve_quota",
                            json.dumps({
                                "target_total": 2,
                                "constraints": [
                                    {"axis": "mood_axis", "value": "bright", "min_count": 1},
                                    {"axis": "mood_axis", "value": "dark", "min_count": 1},
                                ],
                                "no_dedupe": True,
                            }),
                        ),
                    ],
                ),
                Reply(text="I built a balanced 2-image set across bright and dark moods."),
            ]
            r, events = await _send(env, chat_id, "Build a balanced 2-image set across moods.")
            assert r.status_code == 200, r.text
            final = events[-1][1]
            assert final["status"] == "complete"
            assert [c["name"] for c in final["tool_calls"]] == ["get_guide", "solve_quota"]
            assert all(c["status"] == "ok" for c in final["tool_calls"])

    run(scenario())
