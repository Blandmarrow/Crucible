"""Tests for M13 Phase 3 PR 3: MRV quota solver, immutable backfill, save-as-label,
and Analyst attribute tools / breakdown / guides."""
from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import pathlib
import sqlite3
import subprocess
import sys
import time
import types
from types import SimpleNamespace

import numpy as np
import pytest
import sqlalchemy as sa
from sqlalchemy import select

from backend.models import ChatToolCall, Dataset, Image, ImageAttribute
from backend.schemas.chat import PRIVACY_CATEGORIES
from backend.services import (
    analyst_context,
    analyst_refs,
    analyst_tools,
    near_duplicate_service,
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

    cpu_t0 = time.process_time()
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
    cpu_ms = (time.process_time() - cpu_t0) * 1000.0

    assert len(res["selected_indices"]) == 200
    assert all(r.met for r in res["constraint_reports"])
    # Assert on CPU time (immune to VM steal/preemption on shared CI runners) while keeping
    # a strict O(N*K) regression bound (~30-80ms locally) plus a generous wall-clock backstop.
    assert cpu_ms < 3000.0, f"CPU time {cpu_ms:.1f} ms exceeded 3000 ms"
    assert res["elapsed_ms"] < 15000.0, f"wall time {res['elapsed_ms']:.1f} ms exceeded 15000 ms"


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


# ── Regression tests (review findings 2, 5, 6, 7, 10, 14a/b/c, 15, 16, 17, 18) ──


def test_fps_diversity_spreads_across_clusters():
    """Finding 2 & 13: FPS max_sim updates in-place so picks spread across every cluster."""
    rng = np.random.default_rng(0)
    centers = np.eye(3, 16, dtype=np.float32)
    vecs = np.concatenate([centers[k] + rng.normal(0.0, 0.01, (20, 16)) for k in range(3)]).astype(np.float32)
    vecs /= np.linalg.norm(vecs, axis=1, keepdims=True)
    quality = np.concatenate([np.full(20, 0.52), np.full(20, 0.51), np.full(20, 0.50)]).astype(np.float32)

    res_div = quota_solver.solve_quota_sync(
        image_ids=[f"i{i}" for i in range(60)],
        quality_scores=quality,
        dup_groups=np.arange(60, dtype=np.int32),
        attr_memberships={},
        constraints=[],
        balance_buckets=[],
        target_total=9,
        vectors=vecs,
        has_vec=np.ones(60, dtype=bool),
        diversity_weight=0.35,
    )
    assert {i // 20 for i in res_div["selected_indices"]} == {0, 1, 2}

    res_nodiv = quota_solver.solve_quota_sync(
        image_ids=[f"i{i}" for i in range(60)],
        quality_scores=quality,
        dup_groups=np.arange(60, dtype=np.int32),
        attr_memberships={},
        constraints=[],
        balance_buckets=[],
        target_total=9,
        vectors=vecs,
        has_vec=np.ones(60, dtype=bool),
        diversity_weight=0.0,
    )
    assert {i // 20 for i in res_nodiv["selected_indices"]} == {0}


def test_cross_axis_cap_vs_min_cat_dog_and_randomized_stress():
    """Finding 5: cap-aware MRV + augmenting-swap repair yields zero false shortfalls."""
    C = quota_solver.QuotaConstraint

    # Handover example: 200 front cats, 100 side cats, 1000 front dogs.
    # 50 side cats + 50 front dogs satisfies cat>=50, dog>=50, front<=50.
    members = {
        ("s", "cat"): list(range(300)),
        ("s", "dog"): list(range(300, 1300)),
        ("a", "front"): list(range(200)) + list(range(300, 1300)),
        ("a", "side"): list(range(200, 300)),
    }
    res = quota_solver.solve_quota_sync(
        image_ids=[f"i{i}" for i in range(1300)],
        quality_scores=np.random.default_rng(1).random(1300).astype(np.float32),
        dup_groups=np.arange(1300, dtype=np.int32),
        attr_memberships=members,
        constraints=[C("s", "cat", 50), C("s", "dog", 50), C("a", "front", 0, 50)],
        balance_buckets=[],
        target_total=100,
        diversity_weight=0.0,
        runner_up_limit=20,
    )
    assert [(r.value, r.shortfall) for r in res["constraint_reports"] if r.shortfall] == []
    assert len(res["selected_indices"]) == 100
    assert sum(1 for i in res["selected_indices"] if i < 200 or i >= 300) <= 50

    # Randomized adversarial cap-vs-min stress check (planted feasible solution with
    # higher-quality decoys tempting caps across 2-axis and 3-axis instances).
    rng = np.random.default_rng(77)
    for case in range(200):
        n_axes = 2 if case < 140 else 3
        target = int(rng.integers(10, 30))
        n_vals = [int(rng.integers(2, 5)) for _ in range(n_axes)]
        planted = np.column_stack([rng.integers(0, k, size=target) for k in n_vals])
        n_decoy = int(rng.integers(target, 3 * target))
        decoys = np.column_stack([rng.integers(0, k, size=n_decoy) for k in n_vals])
        tags = np.vstack([planted, decoys])
        n = len(tags)
        quality = np.concatenate([rng.uniform(0.0, 0.35, target), rng.uniform(0.65, 1.0, n_decoy)]).astype(np.float32)

        cs = []
        for v in range(n_vals[0]):
            cnt = int((planted[:, 0] == v).sum())
            if cnt > 0:
                cs.append(C("a0", f"v{v}", min_count=cnt))
        for v in range(n_vals[1]):
            cnt = int((planted[:, 1] == v).sum())
            cs.append(C("a1", f"v{v}", min_count=0, max_count=cnt))
        if n_axes == 3:
            for v in range(n_vals[2]):
                cnt = int((planted[:, 2] == v).sum())
                if v % 2 == 0 and cnt > 0:
                    cs.append(C("a2", f"v{v}", min_count=cnt))
                else:
                    cs.append(C("a2", f"v{v}", min_count=0, max_count=cnt))

        m_map: dict[tuple[str, str], list[int]] = {}
        for ax in range(n_axes):
            for v in range(n_vals[ax]):
                idxs = np.flatnonzero(tags[:, ax] == v).tolist()
                if idxs:
                    m_map[(f"a{ax}", f"v{v}")] = idxs

        r_case = quota_solver.solve_quota_sync(
            image_ids=[f"c{case}_{i}" for i in range(n)],
            quality_scores=quality,
            dup_groups=np.arange(n, dtype=np.int32),
            attr_memberships=m_map,
            constraints=cs,
            balance_buckets=[],
            target_total=target,
            diversity_weight=0.0,
            runner_up_limit=0,
        )
        assert all(rep.shortfall == 0 for rep in r_case["constraint_reports"]), (
            f"False shortfall on case {case}: {r_case['constraint_reports']}"
        )
        assert all(
            rep.max_count is None or rep.selected_count <= rep.max_count
            for rep in r_case["constraint_reports"]
        )


def test_percent_hamilton_apportionment_and_overflow_rejection():
    """Finding 6: largest-remainder rounding on single axes avoids spurious >target_total errors."""
    axes = {
        "s": SimpleNamespace(
            kind="single",
            allowed_values=[{"key": "a"}, {"key": "b"}, {"key": "c"}],
        ),
    }
    # 50% + 50% on target=5 -> 3 + 2 (valid).
    out = quota_solver._normalize_constraints(
        [{"axis": "s", "value": "a", "min_percent": 50}, {"axis": "s", "value": "b", "min_percent": 50}],
        axes,
        5,
    )
    assert [c.min_count for c in out] == [3, 2]
    assert sum(c.min_count for c in out) == 5

    # 33.33% x 3 on target=10 -> 4 + 3 + 3.
    out3 = quota_solver._normalize_constraints(
        [{"axis": "s", "value": v, "min_percent": 33.33} for v in ("a", "b", "c")],
        axes,
        10,
    )
    assert sorted(c.min_count for c in out3) == [3, 3, 4]

    # Exact sum > 100% (60% + 60%) is still rejected.
    with pytest.raises(ValueError, match="exceeds target_total"):
        quota_solver._normalize_constraints(
            [{"axis": "s", "value": "a", "min_percent": 60}, {"axis": "s", "value": "b", "min_percent": 60}],
            axes,
            5,
        )

    # Explicit max_count smaller than apportioned min is still rejected.
    with pytest.raises(ValueError, match="exceeds max"):
        quota_solver._normalize_constraints(
            [
                {"axis": "s", "value": "a", "min_percent": 50, "max_count": 1},
                {"axis": "s", "value": "b", "min_percent": 50},
            ],
            axes,
            5,
        )


def test_balance_axes_soft_target_neutral_and_skewed_quality():
    """Finding 7 (Decision B): Phase B1 fills balance targets even under skewed quality."""
    buckets = [
        ("s", "a", list(range(1800)), 50.0),
        ("s", "b", list(range(1800, 2000)), 50.0),
    ]
    # Neutral quality
    q_neutral = np.random.default_rng(1).random(2000).astype(np.float32)
    res_n = quota_solver.solve_quota_sync(
        image_ids=[f"i{i}" for i in range(2000)],
        quality_scores=q_neutral,
        dup_groups=np.arange(2000, dtype=np.int32),
        attr_memberships={},
        constraints=[],
        balance_buckets=buckets,
        target_total=100,
        diversity_weight=0.0,
    )
    b_count_n = sum(1 for i in res_n["selected_indices"] if i >= 1800)
    assert b_count_n == 50

    # Strongly skewed quality: all A in [0.9, 1.0], all B in [0.0, 0.1]
    rng = np.random.default_rng(2)
    q_skew = np.concatenate([rng.uniform(0.9, 1.0, 1800), rng.uniform(0.0, 0.1, 200)]).astype(np.float32)
    res_s = quota_solver.solve_quota_sync(
        image_ids=[f"i{i}" for i in range(2000)],
        quality_scores=q_skew,
        dup_groups=np.arange(2000, dtype=np.int32),
        attr_memberships={},
        constraints=[],
        balance_buckets=buckets,
        target_total=100,
        diversity_weight=0.0,
    )
    b_count_s = sum(1 for i in res_s["selected_indices"] if i >= 1800)
    assert b_count_s == 50

    # Clamped by hard max_count on B (max 20) -> B gets 20, Phase B2 fills remaining 30 from A.
    res_cap = quota_solver.solve_quota_sync(
        image_ids=[f"i{i}" for i in range(2000)],
        quality_scores=q_skew,
        dup_groups=np.arange(2000, dtype=np.int32),
        attr_memberships={("s", "b"): list(range(1800, 2000))},
        constraints=[quota_solver.QuotaConstraint("s", "b", min_count=0, max_count=20)],
        balance_buckets=buckets,
        target_total=100,
        diversity_weight=0.0,
    )
    assert len(res_cap["selected_indices"]) == 100
    assert sum(1 for i in res_cap["selected_indices"] if i >= 1800) == 20


def test_migration_a7c9e2b4d6f8_downgrade_deletes_standalone_sets_and_members(tmp_path, monkeypatch):
    """Finding 10: downgrade removes standalone (chat_id IS NULL) sets & members cleanly.

    Loaded with importlib and driven against a real SQLite file through a stand-in
    `alembic.op` so it always runs in CI's `backend-tests` job (which installs no alembic).
    """
    mig_path = (
        pathlib.Path(quota_solver.__file__).resolve().parents[1]
        / "alembic" / "versions" / "a7c9e2b4d6f8_nullable_image_set_chat_id.py"
    )
    spec = importlib.util.spec_from_file_location("_mig_a7c9e2b4d6f8", mig_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    db = tmp_path / "mig_f10.db"
    con = sqlite3.connect(db)
    con.execute("PRAGMA foreign_keys = ON")
    con.execute(
        "CREATE TABLE chat_image_sets ("
        "id TEXT PRIMARY KEY, chat_id TEXT NULL, dataset_id TEXT NOT NULL, "
        "kind TEXT NOT NULL, recipe TEXT NOT NULL, privacy_categories TEXT NOT NULL, "
        "member_count INTEGER NOT NULL, created_at TEXT NOT NULL)"
    )
    con.execute(
        "CREATE TABLE chat_image_set_members ("
        "set_id TEXT NOT NULL REFERENCES chat_image_sets(id), "
        "image_id TEXT NOT NULL, group_id INTEGER NOT NULL, part TEXT NOT NULL, "
        "score REAL, rank INTEGER NOT NULL, PRIMARY KEY (set_id, image_id))"
    )
    con.execute(
        "INSERT INTO chat_image_sets (id, chat_id, dataset_id, kind, recipe, privacy_categories, member_count, created_at) "
        "VALUES ('standalone_set', NULL, 'ds1', 'quota_set', '{}', '[]', 1, '2026-01-01 00:00:00')"
    )
    con.execute(
        "INSERT INTO chat_image_set_members (set_id, image_id, group_id, part, score, rank) "
        "VALUES ('standalone_set', 'img1', 0, 'keep', 0.9, 0)"
    )
    con.execute(
        "INSERT INTO chat_image_sets (id, chat_id, dataset_id, kind, recipe, privacy_categories, member_count, created_at) "
        "VALUES ('chat_set', 'chat1', 'ds1', 'quota_set', '{}', '[]', 1, '2026-01-01 00:00:00')"
    )
    con.execute(
        "INSERT INTO chat_image_set_members (set_id, image_id, group_id, part, score, rank) "
        "VALUES ('chat_set', 'img2', 0, 'keep', 0.8, 0)"
    )
    con.commit()
    con.close()

    altered: list[tuple[str, str, bool | None]] = []
    engine = sa.create_engine(f"sqlite:///{db}")
    try:
        with engine.begin() as conn:
            conn.execute(sa.text("PRAGMA foreign_keys = ON"))

            @contextlib.contextmanager
            def _batch_alter_table(table_name: str, schema: str | None = None):
                def _alter_column(col: str, *, existing_type=None, nullable: bool | None = None, **_kw):
                    if nullable is False:
                        nulls = conn.execute(
                            sa.text(f"SELECT COUNT(*) FROM {table_name} WHERE {col} IS NULL")
                        ).scalar_one()
                        assert nulls == 0, f"{table_name}.{col} still has {nulls} NULL rows before NOT NULL"
                    altered.append((table_name, col, nullable))

                yield SimpleNamespace(alter_column=_alter_column)

            fake_alembic = types.ModuleType("alembic")
            fake_alembic.op = SimpleNamespace(
                execute=lambda sql: conn.execute(sa.text(sql)),
                batch_alter_table=_batch_alter_table,
            )
            monkeypatch.setitem(sys.modules, "alembic", fake_alembic)
            mod.downgrade()
    finally:
        engine.dispose()

    assert altered == [("chat_image_sets", "chat_id", False)]
    con = sqlite3.connect(db)
    remaining_sets = [r[0] for r in con.execute("SELECT id FROM chat_image_sets").fetchall()]
    remaining_members = [r[0] for r in con.execute("SELECT set_id FROM chat_image_set_members").fetchall()]
    con.close()
    assert remaining_sets == ["chat_set"]
    assert remaining_members == ["chat_set"]


def test_migration_a7c9e2b4d6f8_alembic_cli_roundtrip(tmp_path):
    """Full Alembic upgrade/downgrade roundtrip when Alembic is installed."""
    pytest.importorskip("alembic.command")
    root = pathlib.Path(quota_solver.__file__).resolve().parents[2]
    db = tmp_path / "mig_f10_cli.db"
    env = {**os.environ, "DATABASE_URL": f"sqlite+aiosqlite:///{db.as_posix()}"}

    def _alembic(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "alembic", *args],
            cwd=root / "backend",
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )

    up = _alembic("upgrade", "a7c9e2b4d6f8")
    assert up.returncode == 0, up.stderr[-300:]

    con = sqlite3.connect(db)
    con.execute(
        "INSERT INTO chat_image_sets (id, chat_id, dataset_id, kind, recipe, privacy_categories, member_count, created_at) "
        "VALUES ('standalone_set', NULL, 'ds1', 'quota_set', '{}', '[]', 1, '2026-01-01 00:00:00')"
    )
    con.execute(
        "INSERT INTO chat_image_set_members (set_id, image_id, group_id, part, score, rank) "
        "VALUES ('standalone_set', 'img1', 0, 'keep', 0.9, 0)"
    )
    con.execute(
        "INSERT INTO chat_image_sets (id, chat_id, dataset_id, kind, recipe, privacy_categories, member_count, created_at) "
        "VALUES ('chat_set', 'chat1', 'ds1', 'quota_set', '{}', '[]', 1, '2026-01-01 00:00:00')"
    )
    con.execute(
        "INSERT INTO chat_image_set_members (set_id, image_id, group_id, part, score, rank) "
        "VALUES ('chat_set', 'img2', 0, 'keep', 0.8, 0)"
    )
    con.commit()
    con.close()

    down = _alembic("downgrade", "f3b8c2d9a4e1")
    assert down.returncode == 0, down.stderr[-300:]

    con = sqlite3.connect(db)
    remaining_sets = [r[0] for r in con.execute("SELECT id FROM chat_image_sets").fetchall()]
    remaining_members = [r[0] for r in con.execute("SELECT set_id FROM chat_image_set_members").fetchall()]
    with pytest.raises(sqlite3.IntegrityError):
        con.execute(
            "INSERT INTO chat_image_sets (id, chat_id, dataset_id, kind, recipe, privacy_categories, member_count, created_at) "
            "VALUES ('bad_set', NULL, 'ds1', 'quota_set', '{}', '[]', 0, '2026-01-01 00:00:00')"
        )
    con.close()
    assert remaining_sets == ["chat_set"]
    assert remaining_members == ["chat_set"]


def test_backfill_preserves_survivors_excludes_dropped_twins_and_zero_cap_runner_ups(tmp_path):
    """Findings 14a/b/c and 15: dropped twins excluded, survivors kept across tag/scope changes,
    and max_count==0 values excluded from runner_ups."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("bf-f14-f15")
            ds_id = ds["id"]
            ids = [
                (await upload_image(env, ds_id, name=f"i{i:02d}.png", data=png_bytes((i * 20, 50, 90))))["id"]
                for i in range(10)
            ]
            async with env.Session() as db:
                for i, iid in enumerate(ids):
                    row = await db.get(Image, iid)
                    row.aesthetic_score = 9.0 - i * 0.1
                    row.blur_score = 300.0 - i
                    # Images 0 and 1 share identical CLIP vector (near-duplicate twins).
                    vec = [0.0] * 12
                    vec[0 if i < 2 else i] = 1.0
                    row.clip_embedding = _unit_vec_blob(vec)
                await db.commit()

            r_ax = await env.client.post(f"{API}/datasets/{ds_id}/attributes/axes", json={
                "key": "s",
                "display_name": "S",
                "kind": "single",
                "allowed_values": [{"key": "a", "label": "A"}, {"key": "b", "label": "B"}],
            })
            assert r_ax.status_code == 201
            ax_id = r_ax.json()["id"]

            # Tag 0..6 as 'a', 7..9 as 'b'.
            await env.client.post(f"{API}/datasets/{ds_id}/attributes/assign", json={
                "image_ids": ids[:7], "axis_id": ax_id, "set_values": ["a"],
            })
            await env.client.post(f"{API}/datasets/{ds_id}/attributes/assign", json={
                "image_ids": ids[7:], "axis_id": ax_id, "set_values": ["b"],
            })

            # Solve with max_count=0 on 'b' and scope label_missing=True.
            r_solve = await env.client.post(f"{API}/datasets/{ds_id}/attributes/quota-solve", json={
                "target_total": 3,
                "constraints": [{"axis": "s", "value": "b", "max_count": 0}],
                "scope_spec": {"label_missing": True},
                "dedupe_similarity": 0.96,
            })
            assert r_solve.status_code == 200, r_solve.text
            s = r_solve.json()
            keep = [
                x["id"]
                for x in (await env.client.get(
                    f"{API}/images/",
                    params={"dataset_id": ds_id, "image_set": s["set_id"], "image_set_part": "keep"},
                )).json()
            ]
            ru = [
                x["id"]
                for x in (await env.client.get(
                    f"{API}/images/",
                    params={"dataset_id": ds_id, "image_set": s["set_id"], "image_set_part": "runner_up"},
                )).json()
            ]
            # Finding 15: zero-capped 'b' images never appear in runner-ups.
            assert not (set(ids[7:]) & set(ru))

            # Pick the kept image from the twin pair (0 or 1) to drop (14a).
            dropped = next(i for i in keep if i in ids[:2])
            survivors = [i for i in keep if i != dropped]

            # 14b: re-tag one survivor to zero-capped 'b'.
            await env.client.post(f"{API}/datasets/{ds_id}/attributes/assign", json={
                "image_ids": [survivors[0]], "axis_id": ax_id, "set_values": ["b"],
            })
            # 14c: label all keeps so survivors leave `scope_spec={"label_missing": True}`.
            r_lbl = await env.client.post(
                f"{API}/datasets/{ds_id}/image-sets/{s['set_id']}/save-as-label",
                json={"name": "kept-v1", "part": "keep"},
            )
            assert r_lbl.status_code == 200

            r_bf = await env.client.post(f"{API}/datasets/{ds_id}/attributes/quota-backfill", json={
                "parent_set_id": s["set_id"],
                "drop_image_ids": [dropped],
            })
            assert r_bf.status_code == 200, r_bf.text
            child = r_bf.json()
            child_keep = [
                x["id"]
                for x in (await env.client.get(
                    f"{API}/images/",
                    params={"dataset_id": ds_id, "image_set": child["set_id"], "image_set_part": "keep"},
                )).json()
            ]
            child_ru = [
                x["id"]
                for x in (await env.client.get(
                    f"{API}/images/",
                    params={"dataset_id": ds_id, "image_set": child["set_id"], "image_set_part": "runner_up"},
                )).json()
            ]
            # 14a: neither the dropped image nor its near-duplicate twin appears in keep or runner_up.
            assert not (set(ids[:2]) & set(child_keep))
            assert not (set(ids[:2]) & set(child_ru))
            # 14b & 14c: every surviving keep is preserved despite tag & scope changes.
            assert set(survivors) <= set(child_keep)
            assert len(child_keep) == 3

    run(scenario())


def test_stale_tag_counts_bad_scope_spec_and_pairwise_limit_error(tmp_path, monkeypatch):
    """Findings 5 (analyst message), 16 (stale counts), 17 (scope_spec validation),
    and 18 (MAX_POOL_SIZE error rewrite)."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env, probe=False, privacy=ALL_ON)
            ds_id = ds["id"]
            ids = [
                (await upload_image(env, ds_id, name=f"s{i}.png", data=png_bytes((30 + i * 30, 60, 100))))["id"]
                for i in range(4)
            ]

            r_ax = await env.client.post(f"{API}/datasets/{ds_id}/attributes/axes", json={
                "key": "mood",
                "display_name": "Mood",
                "kind": "single",
                "allowed_values": [{"key": "bright", "label": "Bright"}, {"key": "dark", "label": "Dark"}],
            })
            assert r_ax.status_code == 201
            ax_id = r_ax.json()["id"]

            r_ax2 = await env.client.post(f"{API}/datasets/{ds_id}/attributes/axes", json={
                "key": "angle",
                "display_name": "Angle",
                "kind": "single",
                "allowed_values": [{"key": "front", "label": "Front"}],
            })
            assert r_ax2.status_code == 201
            ax2_id = r_ax2.json()["id"]

            # Assign manual tags then simulate one pixel_tag stale and one model rubric_hash stale.
            await env.client.post(f"{API}/datasets/{ds_id}/attributes/assign", json={
                "image_ids": ids[:2], "axis_id": ax_id, "set_values": ["bright"],
            })
            await env.client.post(f"{API}/datasets/{ds_id}/attributes/assign", json={
                "image_ids": ids[2:], "axis_id": ax_id, "set_values": ["dark"],
            })
            await env.client.post(f"{API}/datasets/{ds_id}/attributes/assign", json={
                "image_ids": ids, "axis_id": ax2_id, "set_values": ["front"],
            })

            async with env.Session() as db:
                # Image 0: pixel_tag rotated -> stale manual tag.
                im0 = await db.get(Image, ids[0])
                im0.pixel_tag = "rotated_px"
                # Image 2: model-tagged with outdated rubric_hash -> stale model tag.
                attr2 = (await db.execute(
                    select(ImageAttribute).where(
                        ImageAttribute.image_id == ids[2],
                        ImageAttribute.axis_id == ax_id,
                    )
                )).scalar_one()
                attr2.source = "model"
                attr2.rubric_hash = "old_rubric_hash0"
                # Image 3: manual tag with different rubric_hash -> NOT stale (manual ignores rubric).
                attr3 = (await db.execute(
                    select(ImageAttribute).where(
                        ImageAttribute.image_id == ids[3],
                        ImageAttribute.axis_id == ax_id,
                    )
                )).scalar_one()
                attr3.rubric_hash = "old_rubric_hash0"
                # Seed CLIP vectors for Finding 18 test later.
                for i, iid in enumerate(ids):
                    im = await db.get(Image, iid)
                    vec = [0.0] * 8
                    vec[i] = 1.0
                    im.clip_embedding = _unit_vec_blob(vec)
                await db.commit()

                # Finding 16: solver keeps using stale tags and reports exact candidate + selected counts.
                res = await quota_solver.solve_and_save_quota_set(
                    db,
                    dataset_id=ds_id,
                    target_total=4,
                    constraints=[
                        {"axis": "mood", "value": "bright", "min_count": 2},
                        {"axis": "mood", "value": "dark", "min_count": 2},
                    ],
                    dedupe_similarity=None,
                    save_set=False,
                )
                assert len(res.selected_ids) == 4
                assert res.stale_candidate_count == 2
                assert res.stale_selected_count == 2

                # Analyst tool reports stale counts + cross-axis cap shortfall cause (Findings 16 & 5).
                ds_row = await db.get(Dataset, ds_id)
                out_stale = await analyst_tools.run_tool(
                    db,
                    ds_row,
                    "solve_quota",
                    json.dumps({
                        "target_total": 4,
                        "constraints": [
                            {"axis": "mood", "value": "bright", "min_count": 2},
                            {"axis": "angle", "value": "front", "max_count": 1},
                        ],
                        "no_dedupe": True,
                    }),
                    ALL_ON,
                    chat_id=chat_id,
                    has_attributes=True,
                )
                assert not out_stale.error
                assert "stale attribute tags" in out_stale.text
                assert "cross-axis caps or solver limits" in out_stale.text

                # Finding 17: bad scope_spec raises ValueError in solver service.
                for bad_spec in ({"dataset_id": "other"}, {"nope": 1}):
                    with pytest.raises(ValueError, match="Invalid scope_spec"):
                        await quota_solver.solve_and_save_quota_set(
                            db,
                            dataset_id=ds_id,
                            target_total=2,
                            constraints=[],
                            scope_spec=bad_spec,
                            dedupe_similarity=None,
                            save_set=False,
                        )

                # Finding 18: MAX_POOL_SIZE pairwise limit error is rewritten with solver guidance.
                def _fake_nd(*_args, **_kwargs):
                    return near_duplicate_service.NearDupResult(
                        total_candidates=4,
                        skipped_flagged=0,
                        with_vector=4,
                        missing_vector=0,
                        similarity_min=0.96,
                        across_videos=False,
                        keep_by="blur_score",
                        include_flagged=True,
                        groups=(),
                        total_extras=0,
                        total_grouped=0,
                        largest_group_size=0,
                        largest_group_min_cos=None,
                        drifted_group_count=0,
                        worst_drift_cos=None,
                        mixed_aesthetic_models=(),
                        error=(
                            "A single comparison pool has 30,000 images with CLIP vectors, "
                            "above the 25,000-image pairwise limit. Narrow the scope with filter_number."
                        ),
                    )

                monkeypatch.setattr(near_duplicate_service, "compute_near_duplicates_sync", _fake_nd)
                with pytest.raises(ValueError) as exc_info:
                    await quota_solver.solve_and_save_quota_set(
                        db,
                        dataset_id=ds_id,
                        target_total=2,
                        constraints=[],
                        dedupe_similarity=0.96,
                        save_set=False,
                    )
                msg = str(exc_info.value)
                assert "30,000" in msg
                assert "Near-dupe threshold" in msg
                assert "dedupe_similarity=null" in msg
                assert "no_dedupe=true" in msg
                assert "dedupe_across_videos=false" in msg
                assert "filter_number" not in msg

            # Finding 17 HTTP check: bad scope_spec rejected with 400 or 422.
            for bad_spec in ({"dataset_id": "other"}, {"nope": 1}):
                r_bad = await env.client.post(
                    f"{API}/datasets/{ds_id}/attributes/quota-solve",
                    json={"target_total": 2, "scope_spec": bad_spec},
                )
                assert r_bad.status_code in (400, 422), r_bad.text

    run(scenario())


def test_cr1_cr4_cr8_quota_set_redaction_runner_up_neutral_div_and_zero_cap_balance(tmp_path):
    """CR-1 (same-chat quota_set redaction when identity is off), CR-4 (missing-vector
    runner-up neutral 0.5 diversity parity), and CR-8 (zero-capped values excluded from
    balance_axes denominator)."""
    # CR-4: missing-vector runner-up gets neutral 0.5 diversity (matching _score_pool),
    # NOT raw 1.0 * quality_score.
    vecs = np.zeros((3, 4), dtype=np.float32)
    vecs[0, 0] = 1.0  # selected (highest quality)
    vecs[1, 1] = 1.0  # orthogonal vector runner-up -> div = 1.0
    # idx 2 has NO vector -> neutral div = 0.5
    has_vec = np.array([True, True, False], dtype=bool)
    quality = np.array([0.95, 0.70, 0.75], dtype=np.float32)
    # With w_div=0.35, w_qual=0.65:
    # - idx 1 (orthogonal vec): 0.65 * 0.70 + 0.35 * 1.0 = 0.805
    # - idx 2 (missing vec):    0.65 * 0.75 + 0.35 * 0.5 = 0.6625 (old bug scored it 0.75)
    res_ru = quota_solver.solve_quota_sync(
        image_ids=["i0", "i1", "i2"],
        quality_scores=quality,
        dup_groups=np.arange(3, dtype=np.int32),
        attr_memberships={},
        constraints=[],
        balance_buckets=[],
        target_total=1,
        vectors=vecs,
        has_vec=has_vec,
        diversity_weight=0.35,
        runner_up_limit=2,
    )
    assert res_ru["selected_indices"] == [0]
    assert res_ru["runner_up_indices"] == [1, 2]
    assert abs(res_ru["runner_up_scores"][0] - 0.805) < 1e-4
    assert abs(res_ru["runner_up_scores"][1] - 0.6625) < 1e-4

    # CR-8: zero-capped value excluded from `present_vals` denominator in `_build_balance_buckets`.
    axes_map = {
        "s": SimpleNamespace(
            kind="single",
            allowed_values=[{"key": "a"}, {"key": "b"}, {"key": "c"}],
        ),
    }
    buckets = quota_solver._build_balance_buckets(
        ["s"],
        axes_map,
        {("s", "a"): [0, 1], ("s", "b"): [2, 3], ("s", "c"): [4, 5]},
        [quota_solver.QuotaConstraint("s", "c", min_count=0, max_count=0)],
        target_total=10,
    )
    assert [(ax, vk, share) for ax, vk, _, share in buckets] == [("s", "a", 5.0), ("s", "b", 5.0)]

    # CR-1: same-chat quota_set still redacts axis/value keys when identity is turned off.
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env, probe=False, privacy=ALL_ON)
            ds_id = ds["id"]
            ids = [
                (await upload_image(env, ds_id, name=f"r{i}.png", data=png_bytes((20 + i * 50, 70, 90))))["id"]
                for i in range(2)
            ]
            r_ax = await env.client.post(f"{API}/datasets/{ds_id}/attributes/axes", json={
                "key": "secret_axis",
                "display_name": "Secret Axis",
                "kind": "single",
                "allowed_values": [{"key": "secret_val", "label": "Secret Val"}],
            })
            assert r_ax.status_code == 201
            ax_id = r_ax.json()["id"]
            await env.client.post(f"{API}/datasets/{ds_id}/attributes/assign", json={
                "image_ids": ids, "axis_id": ax_id, "set_values": ["secret_val"],
            })

            async with env.Session() as db:
                solved = await quota_solver.solve_and_save_quota_set(
                    db,
                    dataset_id=ds_id,
                    target_total=2,
                    constraints=[{"axis": "secret_axis", "value": "secret_val", "min_count": 1}],
                    balance_axes=["secret_axis"],
                    dedupe_similarity=None,
                    chat_id=chat_id,
                    save_set=True,
                )
                assert solved.set_id is not None
                await db.commit()

                spec = {"image_set": solved.set_id, "image_set_part": "keep"}
                priv_no_id = _privacy({"numbers"})

                # Both `describe_filter_for_model` and `describe_filter_for_privacy` must redact
                # `secret_axis` and `secret_val` even when `set_row.chat_id == chat_id`.
                desc_model = await analyst_refs.describe_filter_for_model(
                    db, chat_id, ds_id, spec, priv_no_id
                )
                assert "secret_axis" not in desc_model and "secret_val" not in desc_model
                assert "1 quota" in desc_model and "1 balanced axis" in desc_model

                desc_priv = await analyst_refs.describe_filter_for_privacy(
                    db, chat_id, ds_id, spec, priv_no_id
                )
                assert "secret_axis" not in desc_priv and "secret_val" not in desc_priv
                assert "1 quota" in desc_priv and "1 balanced axis" in desc_priv

                # With identity ON, axis/value keys are shown normally.
                desc_on = await analyst_refs.describe_filter_for_model(
                    db, chat_id, ds_id, spec, ALL_ON
                )
                assert "secret_axis" in desc_on and "secret_val" in desc_on

    run(scenario())
