"""Tests for M13 Phase 4 PR 2: `propose_plan`, Plan-and-Run executor, calibration
extrapolation, Tier 1 double opt-in + Undo + snapshot, drift guards, budgets, and async wakeups."""
from __future__ import annotations

import asyncio
import json

import numpy as np
import pytest
from sqlalchemy import func, select

from backend.ml.chat_stream import ChatStreamError
from backend.models import (
    AnalystPlan,
    AttributeTagRun,
    BackgroundJob,
    Chat,
    ChatActionChange,
    ChatImageSet,
    ChatImageSetMember,
    ChatMessage,
    Dataset,
    Image,
    ImageLabel,
    LlmUsage,
    OpenAIProvider,
    VisualAuditRun,
)
from backend.schemas.chat import PRIVACY_CATEGORIES
from backend.services import (
    analyst_actions,
    analyst_context,
    analyst_guides,
    analyst_plan_service,
    analyst_refs,
    analyst_tools,
    attribute_service,
    caption_service,
    chat_runner,
    dataset_busy,
)
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image, wait_for_job
from backend.tests.fake_llm import Reply, ToolCall
from backend.tests.test_chat_send import _send
from backend.tests.test_chat_tools import _setup
from backend.workers.job_queue import INTERRUPTED_MSG

ALL_ON = {c: True for c in PRIVACY_CATEGORIES}


def _vec(seed: int) -> bytes:
    rng = np.random.default_rng(seed)
    v = rng.standard_normal(768).astype(np.float32)
    v /= np.linalg.norm(v) + 1e-8
    return v.astype(np.float16).tobytes()


async def _wait_for_plan_status(
    env, chat_id: str, plan_id: str, expected: set[str], *, timeout: float = 5.0
) -> dict:
    deadline = asyncio.get_running_loop().time() + timeout
    last: dict = {}
    while asyncio.get_running_loop().time() < deadline:
        last = (await env.client.get(f"{API}/chats/{chat_id}/plans/{plan_id}")).json()
        if last.get("status") in expected:
            return last
        await asyncio.sleep(0.01)
    return last


async def _enable_vision_provider(
    env, provider: dict | str, model: str = "fake-vision", *, billed: bool = False
) -> None:
    provider_id = provider["id"] if isinstance(provider, dict) else provider
    async with env.Session() as db:
        prov = await db.get(OpenAIProvider, provider_id)
        assert prov is not None
        prov.send_images = True
        prov.billed = billed
        prov.vision_probe = {
            model: {
                "ok": True,
                "checked_at": "2026-12-28T00:00:00Z",
                "detail": "ok",
                "image_tokens": 64,
                "image_tokens_512": 64,
                "max_image_px": 512,
                "vision_regime": "fixed_low",
                "recommended_batch_mode": "1x1",
            }
        }
        prov.tools_probe = {model: {"ok": True, "checked_at": "2026-12-28T00:00:00Z"}}
        prov.default_model = model
        await db.commit()


async def _seed_clip_and_scores(env, ds_id: str, total_count: int) -> list[str]:
    """Ensure the dataset has exactly `total_count` images, all with valid CLIP vectors and scores."""
    async with env.Session() as db:
        existing_ids = list(
            (await db.execute(select(Image.id).where(Image.dataset_id == ds_id).order_by(Image.filename)))
            .scalars()
            .all()
        )
    need = max(0, total_count - len(existing_ids))
    ids = list(existing_ids)
    for i in range(need):
        idx = len(existing_ids) + i
        colour = ((idx * 37) % 255, (idx * 73) % 255, (idx * 113) % 255)
        img = await upload_image(env, ds_id, name=f"img_{idx:03d}.png", data=png_bytes(colour))
        ids.append(img["id"])
    async with env.Session() as db:
        for i, iid in enumerate(ids):
            row = await db.get(Image, iid)
            assert row is not None
            row.clip_embedding = _vec(i + 10)
            row.aesthetic_score = 5.0 + (i % 5) * 0.5
            row.aesthetic_model = "laion"
            row.blur_score = 150.0 + i
            row.noise_score = 0.01
            row.uniformity_score = 0.2
            row.color_score = 0.5
            row.saturation_score = 0.5
            row.luminance_score = 0.5
            row.scores_stale = False
        await db.commit()
    return ids


def test_plan_drafting_kill_switch(tmp_path, monkeypatch):
    """Default `PLAN_DRAFTING_ENABLED` is True (PR 3 shipped Plan Card UI); setting it
    False still hides `propose_plan` and `get_guide("plan")` and refuses both."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env, probe=False, privacy=ALL_ON)
            assert analyst_tools.PLAN_DRAFTING_ENABLED is True
            monkeypatch.setattr(analyst_tools, "PLAN_DRAFTING_ENABLED", False)
            assert "propose_plan" not in {
                t.name for t in analyst_tools.offered(ALL_ON, vision=True, has_attributes=True)
            }
            specs = analyst_tools.tool_specs(ALL_ON, vision=True, has_attributes=True)
            spec_by_name = {s["function"]["name"]: s["function"] for s in specs}
            assert "propose_plan" not in spec_by_name
            assert "plan" not in [g.topic for g in analyst_guides.offered_guides(ALL_ON)]
            assert "plan" not in spec_by_name["get_guide"]["parameters"]["properties"]["topic"]["enum"]

            async with env.Session() as db:
                ds_row = await db.get(Dataset, ds["id"])
                plan_args = {
                    "title": "Hidden Plan",
                    "goal": "Should be refused while disabled",
                    "steps": [{"kind": "make_set", "title": "Pick 1", "params": {"take": 1}}],
                }
                r_plan = await analyst_tools.run_tool(
                    db, ds_row, "propose_plan", json.dumps(plan_args), ALL_ON, chat_id=chat_id
                )
                assert r_plan.error and "not enabled" in r_plan.text.lower()
                assert r_plan.staged_plan is None

                r_guide = await analyst_tools.run_tool(
                    db, ds_row, "get_guide", json.dumps({"topic": "plan"}), ALL_ON, chat_id=chat_id
                )
                assert r_guide.error and "not available yet" in r_guide.text.lower()

    run(scenario())


def test_propose_plan_validation_vram_clip_privacy_and_tier_rules(tmp_path, monkeypatch):
    monkeypatch.setattr(analyst_tools, "PLAN_DRAFTING_ENABLED", True)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env, probe=False, privacy=ALL_ON)

            async with env.Session() as db:
                from backend.models import Dataset

                ds_row = await db.get(Dataset, ds["id"])

                # 1. VRAM order rejection: ensure_scores AFTER tag_attributes.
                bad_vram = {
                    "title": "Bad VRAM order",
                    "goal": "Test VRAM guard",
                    "steps": [
                        {
                            "kind": "create_axes",
                            "title": "Axes",
                            "params": {
                                "axes": [{
                                    "key": "subject",
                                    "kind": "single",
                                    "allowed_values": [{"key": "a"}, {"key": "other"}],
                                }]
                            },
                        },
                        {"kind": "tag_attributes", "title": "Tag", "params": {"axes": ["subject"]}},
                        {"kind": "ensure_scores", "title": "Score late", "params": {"checks": ["embeddings"]}},
                    ],
                }
                r1 = await analyst_tools.run_tool(
                    db, ds_row, "propose_plan", json.dumps(bad_vram), ALL_ON, chat_id=chat_id
                )
                assert r1.error and "VRAM" in r1.text and r1.staged_plan is None

                # 2. CLIP coverage rejection: solve_quota without embeddings and no prior ensure_scores.
                bad_clip = {
                    "title": "Missing CLIP",
                    "goal": "Test CLIP guard",
                    "steps": [
                        {
                            "kind": "create_axes",
                            "title": "Axes",
                            "params": {
                                "axes": [{
                                    "key": "subject",
                                    "kind": "single",
                                    "allowed_values": [{"key": "a"}, {"key": "other"}],
                                }]
                            },
                        },
                        {
                            "kind": "solve_quota",
                            "title": "Quota",
                            "params": {
                                "target_total": 2,
                                "constraints": [{"axis": "subject", "value": "a", "min_count": 1}],
                            },
                        },
                    ],
                }
                r2 = await analyst_tools.run_tool(
                    db, ds_row, "propose_plan", json.dumps(bad_clip), ALL_ON, chat_id=chat_id
                )
                assert r2.error and "CLIP embeddings" in r2.text

                # 3. Tier 2 permanently excluded from apply_action.
                bad_tier2 = {
                    "title": "No Tier 2",
                    "goal": "Test Tier 2 exclusion",
                    "steps": [
                        {
                            "kind": "apply_action",
                            "title": "Delete copies",
                            "params": {"action": "delete_duplicate_copies", "scope": "all"},
                        }
                    ],
                }
                r3 = await analyst_tools.run_tool(
                    db, ds_row, "propose_plan", json.dumps(bad_tier2), ALL_ON, chat_id=chat_id
                )
                assert r3.error and "not allowed in auto-run plans" in r3.text

                # 4. Privacy check: create_axes refused when `identity` is OFF.
                num_only = {c: (c == "numbers") for c in PRIVACY_CATEGORIES}
                r4 = await analyst_tools.run_tool(
                    db, ds_row, "propose_plan", json.dumps(bad_clip), num_only, chat_id=chat_id
                )
                assert r4.error and "identity" in r4.text

                # 5. Valid plan with Tier 1 step stages cleanly and warns that setting is OFF.
                good_tier1 = {
                    "title": "Valid Tier 1 plan",
                    "goal": "Tag and label",
                    "steps": [
                        {"kind": "ensure_scores", "title": "Ensure CLIP", "params": {"checks": ["embeddings"]}},
                        {
                            "kind": "apply_action",
                            "title": "Label all",
                            "params": {"action": "add_label", "arg": "curated", "scope": "all"},
                        },
                    ],
                }
                r5 = await analyst_tools.run_tool(
                    db, ds_row, "propose_plan", json.dumps(good_tier1), ALL_ON, chat_id=chat_id
                )
                assert not r5.error
                assert r5.staged_plan is not None
                assert r5.staged_plan["steps"][1]["tier"] == 1
                assert "currently OFF" in r5.text

                # 6. Max 2 backfill_quota rounds enforced at validation.
                too_many_backfills = {
                    "title": "Too many backfills",
                    "goal": "Test cap",
                    "steps": [
                        {"kind": "ensure_scores", "title": "CLIP", "params": {"checks": ["embeddings"]}},
                        {
                            "kind": "create_axes",
                            "title": "Axes",
                            "params": {
                                "axes": [{
                                    "key": "subject",
                                    "kind": "single",
                                    "allowed_values": [{"key": "a"}, {"key": "other"}],
                                }]
                            },
                        },
                        {"kind": "solve_quota", "title": "Quota", "params": {"target_total": 2}},
                        {"kind": "visual_audit", "title": "Audit 1", "params": {"audit_goal": "sharp", "from_step": 2}},
                        {"kind": "backfill_quota", "title": "BF 1", "params": {"from_step": 2, "audit_step": 3}},
                        {"kind": "backfill_quota", "title": "BF 2", "params": {"from_step": 4, "audit_step": 3}},
                        {"kind": "backfill_quota", "title": "BF 3", "params": {"from_step": 5, "audit_step": 3}},
                    ],
                }
                r6 = await analyst_tools.run_tool(
                    db, ds_row, "propose_plan", json.dumps(too_many_backfills), ALL_ON, chat_id=chat_id
                )
                assert r6.error and "At most 2 backfill_quota rounds" in r6.text

    run(scenario())


def test_commit_bound_draft_staging_and_tool_digest(fake_llm, tmp_path, monkeypatch):
    monkeypatch.setattr(analyst_tools, "PLAN_DRAFTING_ENABLED", True)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env, privacy=ALL_ON)
            await _seed_clip_and_scores(env, ds["id"], 2)

            plan_args = {
                "title": "Clean Curation Plan",
                "goal": "Find near duplicates",
                "steps": [
                    {"kind": "ensure_scores", "title": "Check scores", "params": {"checks": ["embeddings"]}},
                    {"kind": "find_near_duplicates", "title": "Find dupes", "params": {}},
                ],
            }
            # 1. Clean completion persists the draft AnalystPlan attached to the assistant message.
            fake_llm.replies += [
                Reply(
                    text="",
                    finish_reason="tool_calls",
                    tool_calls=[ToolCall("propose_plan", json.dumps(plan_args))],
                ),
                Reply(text="I drafted a 2-step plan for you to approve."),
            ]
            r, events = await _send(env, chat_id, "Draft a plan to check duplicates.")
            assert r.status_code == 200, r.text
            final = events[-1][1]
            assert final["status"] == "complete"
            assert len(final["plans"]) == 1
            plan = final["plans"][0]
            assert plan["status"] == "draft"
            assert plan["title"] == "Clean Curation Plan"
            assert len(plan["steps"]) == 2
            assert plan["steps"][0]["details"], "SSE done event must include enriched step details"

            # Verify digest reads facts only (never raw args) and context lists active/recent plan.
            async with env.Session() as db:
                msg = await db.get(ChatMessage, final["id"])
                assert msg is not None
                digest = analyst_context.format_tool_digest(msg.tool_calls)
                assert digest == "[Tools used: propose_plan (Clean Curation Plan, 2 steps)]"

                chat = await db.get(Chat, chat_id)
                built = await analyst_context.build_context(db, chat, draft="Next question")
                sys_text = built.messages[0].content
                assert "## Active / recent plans" in sys_text
                assert "Clean Curation Plan" in sys_text

            # 2. Failed reply (empty response error) must NOT persist staged plan.
            fake_llm.replies += [
                Reply(
                    text="",
                    finish_reason="tool_calls",
                    tool_calls=[ToolCall("propose_plan", json.dumps({**plan_args, "title": "Should Not Persist"}))],
                ),
                Reply(text=""),  # triggers error_kind="empty"
            ]
            r2, events2 = await _send(env, chat_id, "Draft another plan.")
            assert r2.status_code == 200
            final2 = events2[-1][1]
            assert final2["status"] == "error"
            assert final2.get("plans") == []

            plans_list = (await env.client.get(f"{API}/chats/{chat_id}/plans")).json()
            assert [p["title"] for p in plans_list] == ["Clean Curation Plan"]

            # Reject draft via REST.
            rej = await env.client.post(f"{API}/chats/{chat_id}/plans/{plan['id']}/reject")
            assert rej.status_code == 200 and rej.json()["status"] == "rejected"

    run(scenario())


def test_full_tier0_chain_audit_backfill_and_kv_cache_wakeup(fake_llm, tmp_path, monkeypatch):
    """End-to-end Tier 0 plan: ensure_scores (skipped since already scored) -> create_axes ->
    tag_attributes (<=60 runs full) -> solve_quota -> visual_audit -> backfill_quota (immutable
    child set) -> async completion wakeup preserving exact system prompt & tool specs."""
    monkeypatch.setattr(analyst_tools, "PLAN_DRAFTING_ENABLED", True)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds, prov_id, chat_id = await _setup(env, privacy=ALL_ON)
            await _enable_vision_provider(env, prov_id, "fake-vision")
            await _seed_clip_and_scores(env, ds["id"], 6)

            plan_args = {
                "title": "Balanced LoRA Subset",
                "goal": "Pick 3 balanced clean images",
                "steps": [
                    {"kind": "ensure_scores", "title": "Ensure scores", "params": {"checks": ["technical", "aesthetic", "embeddings"]}},
                    {
                        "kind": "create_axes",
                        "title": "Define category axis",
                        "params": {
                            "axes": [{
                                "key": "category",
                                "display_name": "Category",
                                "kind": "single",
                                "allowed_values": [
                                    {"key": "character", "label": "Character"},
                                    {"key": "scenery", "label": "Scenery"},
                                    {"key": "other", "label": "Other"},
                                ],
                                "rubric": "Classify image subject.",
                            }]
                        },
                    },
                    {"kind": "tag_attributes", "title": "Tag category", "params": {"axes": ["category"], "batch_mode": "1x1"}},
                    {
                        "kind": "solve_quota",
                        "title": "Solve 3-image quota",
                        "params": {
                            "target_total": 3,
                            "constraints": [
                                {"axis": "category", "value": "character", "min_count": 2},
                                {"axis": "category", "value": "scenery", "min_count": 1},
                            ],
                        },
                    },
                    {
                        "kind": "visual_audit",
                        "title": "Visual audit",
                        "params": {"audit_goal": "No blur or artifacts", "from_step": 3, "batch_mode": "1x1"},
                    },
                    {
                        "kind": "backfill_quota",
                        "title": "Backfill dropped",
                        "params": {"from_step": 3, "audit_step": 4},
                    },
                ],
            }

            # 1. Draft plan via interactive turn (captures interactive tool specs for KV-cache comparison).
            fake_llm.replies += [
                Reply(text="", finish_reason="tool_calls", tool_calls=[ToolCall("propose_plan", json.dumps(plan_args))]),
                Reply(text="Plan ready for approval."),
            ]
            r, events = await _send(env, chat_id, "Draft a balanced curation plan.")
            assert r.status_code == 200
            plan_id = events[-1][1]["plans"][0]["id"]
            chat_reqs_before = [req["json"] for req in fake_llm.requests if req["path"].endswith("/chat/completions")]
            interactive_req = chat_reqs_before[-1]

            # 2. Queue fake LLM replies for:
            #    - 6 tag_attributes 1x1 calls (4 character, 2 scenery)
            #    - 3 visual_audit 1x1 calls (drop the 1st, keep the other 2)
            #    - 1 audit-review pause wakeup reply (Decision C)
            #    - 1 async completion wakeup reply after resuming backfill
            for i in range(6):
                val = "character" if i < 4 else "scenery"
                fake_llm.replies.append(Reply(text=json.dumps({"category": val})))
            fake_llm.replies += [
                Reply(text=json.dumps({"verdict": "drop", "reason": "Blurry edges"})),
                Reply(text=json.dumps({"verdict": "keep", "reason": "Sharp and clean"})),
                Reply(text=json.dumps({"verdict": "keep", "reason": "Good framing"})),
                Reply(text="Audit found 1 drop; review verdicts before running backfill."),
                Reply(text="All steps finished! Here is your final backfilled set."),
            ]

            app_r = await env.client.post(f"{API}/chats/{chat_id}/plans/{plan_id}/approve", json={})
            assert app_r.status_code == 200, app_r.text
            assert app_r.json()["status"] == "running"

            # Wait for tag_attributes job, then visual_audit job, which pauses for review (Decision C).
            step2_job = app_r.json()["steps"][2]["job_id"]
            assert app_r.json()["steps"][0]["status"] == "skipped"  # already scored!
            assert app_r.json()["steps"][1]["status"] == "done"     # create_axes
            assert step2_job is not None
            await wait_for_job(env, step2_job, timeout=30)

            audit_job = None
            for _ in range(50):
                p_now = (await env.client.get(f"{API}/chats/{chat_id}/plans/{plan_id}")).json()
                audit_job = p_now["steps"][4]["job_id"]
                if audit_job:
                    break
                await asyncio.sleep(0.01)
            assert audit_job is not None
            await wait_for_job(env, audit_job, timeout=30)
            paused_plan = await _wait_for_plan_status(env, chat_id, plan_id, {"paused"})
            await analyst_plan_service.drain_wakeups()
            assert paused_plan["status"] == "paused", paused_plan
            assert not dataset_busy.has_plan_busy(ds["id"], plan_id)
            assert paused_plan["steps"][4]["status"] == "done"
            assert paused_plan["steps"][5]["status"] == "pending"
            audit_run_id = paused_plan["steps"][4]["result_json"]["audit_run_id"]
            assert paused_plan["summary_json"]["audit_review_run_id"] == audit_run_id
            assert paused_plan["summary_json"]["audit_review_step_index"] == 4

            # Before backfill runs, visual audit REST inspection shows overrides unlocked.
            aud_before = await env.client.get(f"{API}/datasets/{ds['id']}/visual-audits/{audit_run_id}")
            assert aud_before.status_code == 200
            assert aud_before.json()["overrides_locked"] is False
            assert aud_before.json()["drop_count"] == 1 and aud_before.json()["keep_count"] == 2

            # Resume to run backfill_quota and finish the plan.
            res_r = await env.client.post(f"{API}/chats/{chat_id}/plans/{plan_id}/resume", json={})
            assert res_r.status_code == 200, res_r.text
            await _wait_for_plan_status(env, chat_id, plan_id, {"completed", "waking"})
            await analyst_plan_service.drain_wakeups()

            final_plan = (await env.client.get(f"{API}/chats/{chat_id}/plans/{plan_id}")).json()
            assert final_plan["status"] == "completed", final_plan
            assert not dataset_busy.has_plan_busy(ds["id"], plan_id)
            assert "audit_review_run_id" not in (final_plan.get("summary_json") or {})
            assert [s["status"] for s in final_plan["steps"]] == [
                "skipped", "done", "done", "done", "done", "done"
            ]

            # Immutable child set: backfill created a DIFFERENT set_id pointing to parent_set_id.
            parent_set_id = final_plan["steps"][3]["result_json"]["set_id"]
            child_set_id = final_plan["steps"][5]["result_json"]["set_id"]
            assert parent_set_id and child_set_id and child_set_id != parent_set_id
            assert final_plan["steps"][5]["result_json"]["parent_set_id"] == parent_set_id
            assert final_plan["steps"][5]["result_json"]["dropped_count"] == 1
            assert final_plan["steps"][5]["result_json"]["selected_count"] == 3

            # After backfill runs, overrides are locked (409).
            aud_get = await env.client.get(f"{API}/datasets/{ds['id']}/visual-audits/{audit_run_id}")
            assert aud_get.status_code == 200
            aud_data = aud_get.json()
            assert aud_data["overrides_locked"] is True
            assert aud_data["overrides_locked_reason"]
            dropped_item = next(r for r in aud_data["results"] if r["effective_verdict"] == "drop")
            ov = await env.client.post(
                f"{API}/datasets/{ds['id']}/visual-audits/{audit_run_id}/override",
                json={"image_id": dropped_item["image_id"], "verdict": "keep"},
            )
            assert ov.status_code == 409

            # Completion wakeup message landed in chat & used `source="plan_job"`, identical tool names!
            chat_detail = (await env.client.get(f"{API}/chats/{chat_id}")).json()
            assert any("final backfilled set" in m["content"] for m in chat_detail["messages"])

            chat_reqs_all = [req["json"] for req in fake_llm.requests if req["path"].endswith("/chat/completions")]
            wakeup_req = chat_reqs_all[-1]
            # Same system prompt head and tool schema prefix (KV-cache preservation).
            interactive_sys_head = interactive_req["messages"][0]["content"].split("# Context")[0]
            wakeup_sys_head = wakeup_req["messages"][0]["content"].split("# Context")[0]
            assert interactive_sys_head == wakeup_sys_head
            interactive_tool_names = [t["function"]["name"] for t in (interactive_req.get("tools") or [])]
            wakeup_tool_names = [t["function"]["name"] for t in (wakeup_req.get("tools") or [])]
            assert set(interactive_tool_names).issubset(set(wakeup_tool_names))

            async with env.Session() as db:
                usages = list(
                    (await db.execute(select(LlmUsage).where(LlmUsage.plan_id == plan_id))).scalars().all()
                )
                assert usages and all(u.source == "plan_job" for u in usages)

    run(scenario())


def test_calibration_pause_extrapolation_and_promote_above_60_images(fake_llm, tmp_path):
    """When `tag_attributes` targets >60 images, it runs 30-image calibration first, pauses
    at `awaiting_calibration` (releasing dataset_busy) with extrapolated quota shortfalls,
    and resumes to full tagging on `promote_calibration=True`."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, prov_id, chat_id = await _setup(env, privacy=ALL_ON)
            await _enable_vision_provider(env, prov_id, "fake-vision")
            await _seed_clip_and_scores(env, ds["id"], 62)

            async with env.Session() as db:
                from backend.services import attribute_service

                await attribute_service.create_axis(
                    db,
                    ds["id"],
                    key="shot",
                    display_name="Shot",
                    kind="single",
                    allowed_values=[
                        {"key": "closeup", "label": "Closeup"},
                        {"key": "wide", "label": "Wide"},
                        {"key": "other", "label": "Other"},
                    ],
                    rubric="Shot distance",
                )
                msg = ChatMessage(chat_id=chat_id, seq=0, role="assistant", content="Plan", status="complete")
                db.add(msg)
                await db.flush()
                plan = await analyst_plan_service.create_draft_plan(
                    db,
                    chat_id=chat_id,
                    message_id=msg.id,
                    dataset_id=ds["id"],
                    draft={
                        "title": "Large Pool Calibration",
                        "goal": "Calibrate then tag 62 images",
                        "estimated_tokens": 5000,
                        "steps": [
                            {
                                "step_index": 0,
                                "kind": "tag_attributes",
                                "tier": 0,
                                "title": "Tag shot",
                                "params": {"axes": ["shot"], "batch_mode": "1x1", "calibration_size": 5},
                            },
                            {
                                "step_index": 1,
                                "kind": "solve_quota",
                                "tier": 0,
                                "title": "Solve quota",
                                "params": {
                                    "target_total": 50,
                                    "constraints": [
                                        {"axis": "shot", "value": "wide", "min_count": 40},
                                    ],
                                },
                            },
                        ],
                    },
                )
                await db.commit()
                plan_id = plan.id

            # 5 calibration responses: all "closeup" -> projected 0 wide vs min 40 shortfall!
            for _ in range(5):
                fake_llm.replies.append(Reply(text=json.dumps({"shot": "closeup"})))
            fake_llm.replies.append(Reply(text="Calibration finished; wide shots are projected short."))

            r = await env.client.post(f"{API}/chats/{chat_id}/plans/{plan_id}/approve", json={})
            assert r.status_code == 200, r.text
            cal_job = r.json()["steps"][0]["job_id"]
            assert r.json()["steps"][0]["result_json"]["mode"] == "calibration"
            await wait_for_job(env, cal_job, timeout=30)
            paused = await _wait_for_plan_status(env, chat_id, plan_id, {"awaiting_calibration"})
            await analyst_plan_service.drain_wakeups()
            assert paused["status"] == "awaiting_calibration"
            assert not dataset_busy.has_plan_busy(ds["id"], plan_id)
            extrap = paused["steps"][0]["result_json"]["calibration_extrapolation"]
            assert extrap["sample_size"] == 5 and extrap["pool_size"] == 62
            assert any("shot=wide" in w for w in extrap["warnings"])

            # Promote to full tagging (57 remaining images + completion wakeup).
            for i in range(57):
                fake_llm.replies.append(Reply(text=json.dumps({"shot": "wide" if i < 45 else "closeup"})))
            fake_llm.replies.append(Reply(text="Full tagging and quota completed."))

            res_r = await env.client.post(
                f"{API}/chats/{chat_id}/plans/{plan_id}/resume",
                json={"promote_calibration": True},
            )
            assert res_r.status_code == 200, res_r.text
            full_job = res_r.json()["steps"][0]["job_id"]
            assert full_job and full_job != cal_job
            await wait_for_job(env, full_job, timeout=60)
            done = await _wait_for_plan_status(env, chat_id, plan_id, {"completed", "waking"})
            await analyst_plan_service.drain_wakeups()
            done = (await env.client.get(f"{API}/chats/{chat_id}/plans/{plan_id}")).json()
            assert done["status"] == "completed"
            assert done["steps"][1]["result_json"]["selected_count"] == 50

    run(scenario())


def test_tier1_double_opt_in_undo_and_pre_plan_snapshot(fake_llm, tmp_path):
    """Tier 1 `apply_action` requires BOTH Settings toggle AND Plan Card opt-in, takes one
    pre-plan snapshot when versioning is enabled, and writes linked `ChatAction` +
    `ChatActionChange` rows so standard chat Undo reverses it cleanly."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env, privacy=ALL_ON)
            img_ids = await _seed_clip_and_scores(env, ds["id"], 3)
            # Enable manual versioning so pre-plan snapshot runs.
            await env.client.patch(
                f"{API}/settings/thresholds",
                json={"versioning_mode": "manual", "analyst_snapshot_before_action": True},
            )

            async with env.Session() as db:
                msg = ChatMessage(chat_id=chat_id, seq=0, role="assistant", content="Plan", status="complete")
                db.add(msg)
                await db.flush()
                plan = await analyst_plan_service.create_draft_plan(
                    db,
                    chat_id=chat_id,
                    message_id=msg.id,
                    dataset_id=ds["id"],
                    draft={
                        "title": "Label Curated Set",
                        "goal": "Label all images",
                        "estimated_tokens": 0,
                        "steps": [
                            {
                                "step_index": 0,
                                "kind": "apply_action",
                                "tier": 1,
                                "title": "Add curated label",
                                "params": {"action": "add_label", "arg": "plan-curated", "scope": "all"},
                            }
                        ],
                    },
                )
                await db.commit()
                plan_id = plan.id

            # 1. Refused when global setting is OFF (even if checkbox ticked).
            r_off = await env.client.post(
                f"{API}/chats/{chat_id}/plans/{plan_id}/approve", json={"allow_tier1": True}
            )
            assert r_off.status_code == 409 and "Settings" in r_off.text

            # 2. Turn global setting ON, still refused when per-plan checkbox is False.
            await env.client.patch(f"{API}/settings/thresholds", json={"analyst_plan_allow_tier1": True})
            r_uncheck = await env.client.post(
                f"{API}/chats/{chat_id}/plans/{plan_id}/approve", json={"allow_tier1": False}
            )
            assert r_uncheck.status_code == 409 and "confirmation box" in r_uncheck.text

            # 3. Both ON -> runs cleanly, takes pre-plan snapshot, writes ChatAction + ChatActionChange.
            fake_llm.replies.append(Reply(text="Labeled all 3 images with plan-curated."))
            r_ok = await env.client.post(
                f"{API}/chats/{chat_id}/plans/{plan_id}/approve", json={"allow_tier1": True}
            )
            assert r_ok.status_code == 200, r_ok.text
            await analyst_plan_service.drain_wakeups()

            done = (await env.client.get(f"{API}/chats/{chat_id}/plans/{plan_id}")).json()
            assert done["status"] == "completed"
            assert done["pre_plan_version_id"] is not None
            action_id = done["steps"][0]["chat_action_id"]
            assert action_id is not None

            async with env.Session() as db:
                changes = list(
                    (await db.execute(select(ChatActionChange).where(ChatActionChange.action_id == action_id)))
                    .scalars()
                    .all()
                )
                # 3 label_added rows + 1 label_created row.
                assert len(changes) >= 3
                assert sum(1 for c in changes if c.kind == "label_added") == 3
                lbl_count = len(
                    (await db.execute(select(ImageLabel).where(ImageLabel.image_id.in_(img_ids)))).scalars().all()
                )
                assert lbl_count == 3

            # 4. Standard chat Undo endpoint reverses the plan's Tier 1 edit!
            undo_r = await env.client.post(f"{API}/chats/{chat_id}/actions/{action_id}/undo")
            assert undo_r.status_code == 200, undo_r.text
            assert undo_r.json()["status"] == "undone"
            async with env.Session() as db:
                lbl_after = len(
                    (await db.execute(select(ImageLabel).where(ImageLabel.image_id.in_(img_ids)))).scalars().all()
                )
                assert lbl_after == 0

    run(scenario())


def test_plan_budget_pause_extend_resume_and_drift_guard(fake_llm, tmp_path):
    """Plan hitting `max_tokens_budget` pauses cleanly (`paused_budget`), releases busy,
    refuses resume on drift (tightened privacy), and resumes to completion once budget is raised."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, prov_id, chat_id = await _setup(env, privacy=ALL_ON)
            await _enable_vision_provider(env, prov_id, "fake-vision", billed=True)
            await _seed_clip_and_scores(env, ds["id"], 3)

            async with env.Session() as db:
                from backend.services import attribute_service

                await attribute_service.create_axis(
                    db,
                    ds["id"],
                    key="mood",
                    display_name="Mood",
                    kind="single",
                    allowed_values=[{"key": "bright", "label": "Bright"}, {"key": "dark", "label": "Dark"}],
                    rubric="Mood",
                )
                msg = ChatMessage(chat_id=chat_id, seq=0, role="assistant", content="Plan", status="complete")
                db.add(msg)
                await db.flush()
                plan = await analyst_plan_service.create_draft_plan(
                    db,
                    chat_id=chat_id,
                    message_id=msg.id,
                    dataset_id=ds["id"],
                    draft={
                        "title": "Budgeted Tag Plan",
                        "goal": "Tag mood under tight budget",
                        "estimated_tokens": 500,
                        "steps": [{
                            "step_index": 0,
                            "kind": "tag_attributes",
                            "tier": 0,
                            "title": "Tag mood",
                            "params": {"axes": ["mood"], "batch_mode": "1x1"},
                        }],
                    },
                )
                await db.commit()
                plan_id = plan.id

            # First call returns 200 tokens -> hits plan budget of 150 after 1st image.
            fake_llm.replies += [
                Reply(text=json.dumps({"mood": "bright"}), prompt_tokens=150, completion_tokens=50),
                Reply(text=json.dumps({"mood": "dark"}), prompt_tokens=50, completion_tokens=20),
                Reply(text=json.dumps({"mood": "bright"}), prompt_tokens=50, completion_tokens=20),
                Reply(text="Budgeted plan completed!"),
            ]

            r = await env.client.post(
                f"{API}/chats/{chat_id}/plans/{plan_id}/approve",
                json={"max_tokens_budget": 150},
            )
            assert r.status_code == 200, r.text
            job1 = r.json()["steps"][0]["job_id"]
            await wait_for_job(env, job1, timeout=30)

            pb = await _wait_for_plan_status(env, chat_id, plan_id, {"paused_budget"})
            assert pb["status"] == "paused_budget"
            assert not dataset_busy.has_plan_busy(ds["id"], plan_id)
            assert pb["tokens_used"] >= 150

            # Interactive chat billed budget MUST remain 0 (plan_job isolation!).
            async with env.Session() as db:
                assert await chat_runner.billed_used(db, chat_id=chat_id) == 0
                assert await chat_runner.billed_used_for_plan(db, plan_id) >= 150

            # Drift guard: tightening privacy (`identity=False`) blocks resume with 409.
            await env.client.patch(f"{API}/chats/{chat_id}", json={"privacy": {**ALL_ON, "identity": False}})
            drift_r = await env.client.post(
                f"{API}/chats/{chat_id}/plans/{plan_id}/resume",
                json={"max_tokens_budget": 5000},
            )
            assert drift_r.status_code == 409 and "drift" in drift_r.text.lower()

            # Restore privacy and resume with raised budget -> finishes remaining 2 images!
            await env.client.patch(f"{API}/chats/{chat_id}", json={"privacy": ALL_ON})
            res_r = await env.client.post(
                f"{API}/chats/{chat_id}/plans/{plan_id}/resume",
                json={"max_tokens_budget": 5000},
            )
            assert res_r.status_code == 200, res_r.text
            job2 = res_r.json()["steps"][0]["job_id"]
            assert job2 and job2 != job1
            await wait_for_job(env, job2, timeout=30)
            await _wait_for_plan_status(env, chat_id, plan_id, {"completed", "waking"})
            await analyst_plan_service.drain_wakeups()

            done = (await env.client.get(f"{API}/chats/{chat_id}/plans/{plan_id}")).json()
            assert done["status"] == "completed"

    run(scenario())


def test_plan_pause_cancel_and_dataset_delete_cleanup(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, _prov, chat_id = await _setup(env, probe=False, privacy=ALL_ON)
            await _seed_clip_and_scores(env, ds["id"], 2)

            async with env.Session() as db:
                msg = ChatMessage(chat_id=chat_id, seq=0, role="assistant", content="Plan", status="complete")
                db.add(msg)
                await db.flush()
                plan = await analyst_plan_service.create_draft_plan(
                    db,
                    chat_id=chat_id,
                    message_id=msg.id,
                    dataset_id=ds["id"],
                    draft={
                        "title": "Cancel Test Plan",
                        "goal": "Test pause and cancel",
                        "estimated_tokens": 0,
                        "steps": [
                            {"step_index": 0, "kind": "find_near_duplicates", "tier": 0, "title": "Dupes", "params": {}},
                        ],
                    },
                )
                plan.status = "running"
                dataset_busy.acquire_plan_busy(ds["id"], plan.id)
                await db.commit()
                plan_id = plan.id

            # Pause releases busy hold.
            p_r = await env.client.post(f"{API}/chats/{chat_id}/plans/{plan_id}/pause")
            assert p_r.status_code == 200 and p_r.json()["status"] == "paused"
            assert not dataset_busy.has_plan_busy(ds["id"], plan_id)

            # Cancel transitions to cancelled.
            c_r = await env.client.post(f"{API}/chats/{chat_id}/plans/{plan_id}/cancel")
            assert c_r.status_code == 200 and c_r.json()["status"] == "cancelled"
            assert c_r.json()["steps"][0]["status"] == "cancelled"

            # Deleting dataset with a plan cleans up cleanly (204).
            del_r = await env.client.delete(f"{API}/datasets/{ds['id']}")
            assert del_r.status_code == 204
            assert not dataset_busy.has_plan_busy(ds["id"])

    run(scenario())


def test_zero_drop_audit_skips_backfill_and_wakeup_handles_active_chat(fake_llm, tmp_path, monkeypatch):
    """When visual_audit drops 0 images, the following backfill_quota step is automatically
    skipped (carrying forward the quota set); and under Decision C, a mid-plan shortfall
    wakeup waiting past `WAKEUP_WAIT_S` on a busy chat waits for the active reply to end,
    writes a plain summary message without seq collision, and carries on (`running` -> `completed`)."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, prov, chat_id = await _setup(env, privacy=ALL_ON)
            await _enable_vision_provider(env, prov, "fake-vision")
            await _seed_clip_and_scores(env, ds["id"], 4)

            async with env.Session() as db:
                ax = await attribute_service.create_axis(
                    db,
                    ds["id"],
                    key="style",
                    display_name="Style",
                    kind="single",
                    allowed_values=[{"key": "clean", "label": "Clean"}, {"key": "other", "label": "Other"}],
                    rubric="Style",
                )
                imgs = list((await db.execute(select(Image).where(Image.dataset_id == ds["id"]))).scalars().all())
                await attribute_service.assign_attributes(
                    db, ds["id"], [i.id for i in imgs], axis_id=ax.id, set_values=["clean"]
                )
                msg = ChatMessage(chat_id=chat_id, seq=0, role="assistant", content="Plan", status="complete")
                db.add(msg)
                await db.flush()
                plan = await analyst_plan_service.create_draft_plan(
                    db,
                    chat_id=chat_id,
                    message_id=msg.id,
                    dataset_id=ds["id"],
                    draft={
                        "title": "Zero-drop audit plan",
                        "goal": "Quota then audit then optional backfill",
                        "estimated_tokens": 100,
                        "steps": [
                            {"step_index": 0, "kind": "solve_quota", "tier": 0, "title": "Quota", "params": {"target_total": 2}},
                            {
                                "step_index": 1,
                                "kind": "visual_audit",
                                "tier": 0,
                                "title": "Audit",
                                "params": {"audit_goal": "Clean", "from_step": 0, "batch_mode": "1x1"},
                            },
                            {
                                "step_index": 2,
                                "kind": "backfill_quota",
                                "tier": 0,
                                "title": "Backfill",
                                "params": {"from_step": 0, "audit_step": 1},
                            },
                        ],
                    },
                )
                await db.commit()
                plan_id = plan.id

            fake_llm.replies += [
                Reply(text=json.dumps({"verdict": "keep", "reason": "Clean"})),
                Reply(text=json.dumps({"verdict": "keep", "reason": "Sharp"})),
                Reply(text="Audit kept every image so backfill was skipped."),
            ]
            r = await env.client.post(f"{API}/chats/{chat_id}/plans/{plan_id}/approve", json={})
            assert r.status_code == 200, r.text
            audit_job = r.json()["steps"][1]["job_id"]
            assert audit_job is not None
            await wait_for_job(env, audit_job, timeout=30)
            await _wait_for_plan_status(env, chat_id, plan_id, {"completed", "waking"})
            await analyst_plan_service.drain_wakeups()

            done = (await env.client.get(f"{API}/chats/{chat_id}/plans/{plan_id}")).json()
            assert done["status"] == "completed"
            assert [s["status"] for s in done["steps"]] == ["done", "done", "skipped"]
            assert done["steps"][2]["result_json"]["set_id"] == done["steps"][0]["result_json"]["set_id"]
            assert done["steps"][2]["result_json"]["filter_ref"] == done["steps"][0]["result_json"]["filter_ref"]

            # Decision C: mid-plan shortfall wakeup (`next_status="running"`) while `_starting[chat_id]`
            # is held longer than `WAKEUP_WAIT_S`. Once `_starting` releases, the wakeup writes a plain
            # summary message and carries on (`running` -> executes remaining step -> `completed`).
            async with env.Session() as db:
                next_seq = int(
                    await db.scalar(
                        select(func.coalesce(func.max(ChatMessage.seq), -1)).where(ChatMessage.chat_id == chat_id)
                    )
                ) + 1
                msg2 = ChatMessage(chat_id=chat_id, seq=next_seq, role="assistant", content="Plan 2", status="complete")
                db.add(msg2)
                await db.flush()
                plan2 = await analyst_plan_service.create_draft_plan(
                    db,
                    chat_id=chat_id,
                    message_id=msg2.id,
                    dataset_id=ds["id"],
                    draft={
                        "title": "Shortfall carry-on plan",
                        "goal": "Continue after busy-chat shortfall wakeup",
                        "estimated_tokens": 0,
                        "steps": [
                            {"step_index": 0, "kind": "make_set", "tier": 0, "title": "First", "params": {"take": 2}},
                            {"step_index": 1, "kind": "make_set", "tier": 0, "title": "Remaining", "params": {"take": 1}},
                        ],
                    },
                )
                plan2.steps[0].status = "done"
                plan2.current_step_index = 1
                plan2.status = "waking"
                plan2.privacy_snapshot = dict(ALL_ON)
                dataset_busy.acquire_plan_busy(ds["id"], plan2.id)
                await db.commit()
                plan2_id = plan2.id

            fake_llm.replies.append(Reply(text="Remaining step finished cleanly."))
            monkeypatch.setattr(chat_runner, "WAKEUP_WAIT_S", 0.05)
            marker = chat_runner._Starting(dataset_id=ds["id"])
            chat_runner._starting[chat_id] = marker

            async def _release_starting():
                await asyncio.sleep(0.12)
                if chat_runner._starting.get(chat_id) is marker:
                    chat_runner._starting.pop(chat_id, None)
                marker.done.set()

            releaser = asyncio.create_task(_release_starting())
            try:
                tok = analyst_plan_service._bump_wakeup_token(plan2_id)
                await chat_runner.run_plan_wakeup(
                    plan2_id,
                    reason="shortfall",
                    summary_lines=["Shortfall notice"],
                    next_status="running",
                    expect_waking=True,
                    wakeup_token=tok,
                )
                await releaser
                await analyst_plan_service.drain_wakeups()
            finally:
                if chat_runner._starting.get(chat_id) is marker:
                    chat_runner._starting.pop(chat_id, None)
                marker.done.set()

            p2_out = (await env.client.get(f"{API}/chats/{chat_id}/plans/{plan2_id}")).json()
            assert p2_out["status"] == "completed", p2_out
            assert p2_out["steps"][1]["status"] == "done"
            assert not dataset_busy.has_plan_busy(ds["id"], plan2_id)
            chat_msgs = (await env.client.get(f"{API}/chats/{chat_id}")).json()["messages"]
            assert any("Shortfall notice" in m["content"] for m in chat_msgs)

    run(scenario())



# ── Regression & step-scope harness ────────────────────────────────────────────

_TAG_MOOD = {"axes": ["mood"], "batch_mode": "1x1"}
_LABEL_ALL = {"action": "add_label", "arg": "x", "scope": "all"}
_EMPTY_FILTER = {"score_field": "blur_score", "min_score": 99999}
_PROPOSE_TIER1 = {
    "title": "T",
    "goal": "g",
    "steps": [{"kind": "apply_action", "title": "L", "params": _LABEL_ALL}],
}


class _PlanWorld:
    """Compact helper for one dataset, chat, and provider across plan regression tests."""

    def __init__(self, env, ds: str, prov: dict | str, chat: str, ids: list[str]):
        self.env, self.ds, self.chat, self.ids = env, ds, chat, ids
        self.prov = prov["id"] if isinstance(prov, dict) else prov

    async def plan(self, *steps: tuple[str, dict]) -> str:
        async with self.env.Session() as db:
            seq = await db.scalar(
                select(func.coalesce(func.max(ChatMessage.seq), -1)).where(ChatMessage.chat_id == self.chat)
            )
            msg = ChatMessage(chat_id=self.chat, seq=seq + 1, role="assistant", content="Plan", status="complete")
            db.add(msg)
            await db.flush()
            plan = await analyst_plan_service.create_draft_plan(
                db,
                chat_id=self.chat,
                message_id=msg.id,
                dataset_id=self.ds,
                draft={
                    "title": "P",
                    "goal": "g",
                    "steps": [
                        {"step_index": i, "kind": k, "tier": int(k == "apply_action"), "title": k, "params": p}
                        for i, (k, p) in enumerate(steps)
                    ],
                },
            )
            await db.commit()
            return plan.id

    async def post(self, plan_id: str, verb: str, **body):
        return await self.env.client.post(f"{API}/chats/{self.chat}/plans/{plan_id}/{verb}", json=body)

    async def get(self, plan_id: str) -> dict:
        return (await self.env.client.get(f"{API}/chats/{self.chat}/plans/{plan_id}")).json()

    async def run_plan(self, *steps: tuple[str, dict]) -> dict:
        pid = await self.plan(*steps)
        r = await self.post(pid, "approve", allow_tier1=True)
        assert r.status_code == 200, r.text
        await _wait_for_plan_status(
            self.env,
            self.chat,
            pid,
            {"completed", "paused", "paused_error", "paused_budget", "awaiting_calibration"},
            timeout=15,
        )
        await analyst_plan_service.drain_wakeups()
        return await self.get(pid)

    async def filter(self, spec: dict) -> int:
        async with self.env.Session() as db:
            n = await analyst_refs.number_filter(db, self.chat, spec)
            await db.commit()
            return n

    async def count(self, model) -> int:
        async with self.env.Session() as db:
            return int(await db.scalar(select(func.count()).select_from(model)))

    async def settings(self, **body):
        r = await self.env.client.patch(f"{API}/settings/thresholds", json=body)
        assert r.status_code == 200, r.text


def _run_plan_scenario(tmp_path, body, *, images: int = 4, vision: bool = True, axis: bool = False):
    async def go():
        async with api_env(tmp_path) as env:
            ds, prov, chat = await _setup(env, privacy=ALL_ON)
            if vision:
                await _enable_vision_provider(env, prov, "fake-vision")
            ids = await _seed_clip_and_scores(env, ds["id"], images)
            w = _PlanWorld(env, ds["id"], prov, chat, ids)
            await w.settings(analyst_plan_allow_tier1=True, versioning_mode="off")
            if axis:
                async with env.Session() as db:
                    await attribute_service.create_axis(
                        db,
                        ds["id"],
                        key="mood",
                        display_name="Mood",
                        kind="single",
                        allowed_values=[{"key": "bright", "label": "B"}, {"key": "dark", "label": "D"}],
                        rubric="r",
                    )
                    await db.commit()
            await body(w)

    run(go())


def _mood_replies(n: int, delay: float = 0.0) -> list[Reply]:
    return [Reply(text=json.dumps({"mood": "bright"}), chunk_delay=delay) for _ in range(n)]


def _keep_replies(n: int) -> list[Reply]:
    return [Reply(text=json.dumps({"verdict": "keep", "reason": "ok"})) for _ in range(n)]


def _plan_brief(p: dict):
    return p["status"], p.get("pause_reason"), [(s["kind"], s["status"], s.get("error_msg")) for s in p["steps"]]


def _propose_tier1_reply() -> Reply:
    return Reply(
        text="",
        finish_reason="tool_calls",
        tool_calls=[ToolCall("propose_plan", json.dumps(_PROPOSE_TIER1))],
    )


# ── Migrated review regression tests (Findings 1–15c) ──────────────────────────


def test_versions_page_lists_pre_plan_snapshot(fake_llm, tmp_path):
    """Finding 1: Versions endpoint serializes `source="analyst_plan"` cleanly."""
    async def body(w: _PlanWorld):
        await w.settings(versioning_mode="manual", analyst_snapshot_before_action=True)
        await w.run_plan(("apply_action", _LABEL_ALL))
        r = await w.env.client.get(f"{API}/datasets/{w.ds}/versions")
        assert r.status_code == 200, r.text
        items = r.json()["items"] if isinstance(r.json(), dict) else r.json()
        assert any(v["source"] == "analyst_plan" for v in items)

    _run_plan_scenario(tmp_path, body, vision=False)


def test_find_near_duplicates_step_runs(fake_llm, tmp_path):
    """Finding 2: `find_near_duplicates` step populates group/extra counts and set members."""
    async def body(w: _PlanWorld):
        async with w.env.Session() as db:
            for iid in w.ids[:2]:
                (await db.get(Image, iid)).clip_embedding = _vec(1)
            await db.commit()
        p = await w.run_plan(("find_near_duplicates", {}))
        assert p["status"] == "completed", _plan_brief(p)
        res = p["steps"][0]["result_json"]
        assert res["groups_count"] == 1 and res["extras_count"] == 1
        assert res["set_id"] and res["filter_ref"]

    _run_plan_scenario(tmp_path, body, vision=False)


@pytest.mark.parametrize("how", ["from_step", "filter_number"])
def test_scoped_tag_attributes_runs(fake_llm, tmp_path, how):
    """Finding 3: `tag_attributes` scoped via `from_step` or `filter_number` passes a list of IDs."""
    async def body(w: _PlanWorld):
        fake_llm.replies += _mood_replies(4)
        if how == "from_step":
            p = await w.run_plan(("make_set", {"take": 2}), ("tag_attributes", {**_TAG_MOOD, "from_step": 0}))
            expected = 2
        else:
            # blur_score values are 150, 151, 152, 153 -> min_score=152 matches exactly 2 images.
            n = await w.filter({"score_field": "blur_score", "min_score": 152.0})
            p = await w.run_plan(("tag_attributes", {**_TAG_MOOD, "filter_number": n}))
            expected = 2
        assert p["status"] == "completed", _plan_brief(p)
        assert p["steps"][-1]["result_json"]["tagged_images"] == expected

    _run_plan_scenario(tmp_path, body, axis=True)


def test_empty_set_does_not_label_whole_dataset(fake_llm, tmp_path):
    """Finding 4a: empty `make_set` narrows `all_of_steps` / `any_of_steps` to 0 images, skips
    downstream `apply_action`, and leaves `none_of_steps` excluding nothing."""
    async def body(w: _PlanWorld):
        none = await w.filter(_EMPTY_FILTER)
        p = await w.run_plan(
            ("make_set", {"all_of": [none]}),
            ("make_set", {"all_of_steps": [0]}),
            ("apply_action", {"action": "add_label", "arg": "x", "from_step": 1}),
            ("make_set", {"any_of_steps": [0]}),
            ("make_set", {"none_of_steps": [0]}),
        )
        assert p["status"] == "completed", _plan_brief(p)
        # Non-vacuous check: step 0 genuinely produced an empty set.
        assert p["steps"][0]["result_json"]["set_id"] is None
        assert p["steps"][0]["result_json"]["selected_count"] == 0
        assert p["steps"][1]["result_json"]["set_id"] is None
        assert p["steps"][1]["result_json"]["selected_count"] == 0
        assert p["steps"][2]["status"] == "skipped"
        assert await w.count(ImageLabel) == 0
        # Empty `any_of_steps` -> 0 images; empty `none_of_steps` -> excludes nothing (keeps all 4).
        assert p["steps"][3]["result_json"]["set_id"] is None
        assert p["steps"][3]["result_json"]["selected_count"] == 0
        assert p["steps"][4]["result_json"]["selected_count"] == 4
        assert p["steps"][4]["result_json"]["set_id"] is not None

    _run_plan_scenario(tmp_path, body, vision=False)


def test_empty_set_does_not_solve_quota_over_whole_dataset(fake_llm, tmp_path):
    """Finding 4b: empty `from_step` skips `solve_quota` with 0 selected instead of solving whole dataset."""
    async def body(w: _PlanWorld):
        none = await w.filter(_EMPTY_FILTER)
        p = await w.run_plan(
            ("make_set", {"all_of": [none]}),
            ("solve_quota", {"target_total": 4, "from_step": 0, "no_dedupe": True, "diversity_weight": 0.0}),
        )
        assert p["status"] == "completed", _plan_brief(p)
        assert p["steps"][0]["result_json"]["set_id"] is None
        assert p["steps"][0]["result_json"]["selected_count"] == 0
        assert p["steps"][1]["status"] == "skipped", _plan_brief(p)
        assert (p["steps"][1]["result_json"] or {}).get("selected_count") == 0

    _run_plan_scenario(tmp_path, body, vision=False)


def test_empty_set_does_not_tag_whole_dataset(fake_llm, tmp_path):
    """Finding 4c: empty `from_step` skips `tag_attributes` with 0 `AttributeTagRun` rows."""
    async def body(w: _PlanWorld):
        fake_llm.replies += _mood_replies(4)
        none = await w.filter(_EMPTY_FILTER)
        p = await w.run_plan(("make_set", {"all_of": [none]}), ("tag_attributes", {**_TAG_MOOD, "from_step": 0}))
        assert p["status"] == "completed", _plan_brief(p)
        assert p["steps"][0]["result_json"]["set_id"] is None
        assert p["steps"][0]["result_json"]["selected_count"] == 0
        assert await w.count(AttributeTagRun) == 0
        assert p["steps"][1]["status"] == "skipped", _plan_brief(p)

    _run_plan_scenario(tmp_path, body, axis=True)


@pytest.mark.parametrize("how", ["pause", "cancel_job", "pause_in_calibration"])
def test_resume_does_not_skip_unfinished_step(fake_llm, tmp_path, how):
    """Finding 5: resuming after pause, job cancellation, or pause during calibration never
    skips past an unfinished step."""
    async def body(w: _PlanWorld):
        entered, release = asyncio.Event(), asyncio.Event()
        fake_llm.replies += [
            Reply(text=json.dumps({"mood": "bright"}), on_enter=entered, gate=release),
            *_mood_replies(74),
        ]
        cal = {"calibration_size": 5} if how == "pause_in_calibration" else {}
        pid = await w.plan(("tag_attributes", {**_TAG_MOOD, **cal}), ("make_set", {"take": 1}))
        job = (await w.post(pid, "approve")).json()["steps"][0]["job_id"]
        try:
            await asyncio.wait_for(entered.wait(), timeout=10.0)
            if how == "cancel_job":
                await w.env.client.delete(f"{API}/jobs/{job}")
            else:
                assert (await w.post(pid, "pause")).status_code == 200
        finally:
            release.set()
        await wait_for_job(w.env, job, timeout=30)
        if how == "pause_in_calibration":
            # Immediate cooperative pause stops calibration cleanly mid-way without advancing
            # to `make_set`.
            p_after = await _wait_for_plan_status(
                w.env, w.chat, pid, {"paused", "awaiting_calibration"}, timeout=15
            )
            await analyst_plan_service.drain_wakeups()
            assert p_after["steps"][1]["status"] == "pending", _plan_brief(p_after)
            assert not dataset_busy.has_plan_busy(w.ds, pid)
            if p_after["status"] == "paused":
                # Resuming a paused calibration finishes the remaining calibration images
                # and settles into `awaiting_calibration`.
                cal_res = await w.post(pid, "resume")
                assert cal_res.status_code == 200, cal_res.text
                cal_job = cal_res.json()["steps"][0]["job_id"]
                if cal_job:
                    await wait_for_job(w.env, cal_job, timeout=30)
                p_cal = await _wait_for_plan_status(w.env, w.chat, pid, {"awaiting_calibration"}, timeout=15)
                await analyst_plan_service.drain_wakeups()
            else:
                p_cal = p_after
            assert p_cal["status"] == "awaiting_calibration", _plan_brief(p_cal)
            assert [s["status"] for s in p_cal["steps"]] == ["awaiting_calibration", "pending"]
            assert not dataset_busy.has_plan_busy(w.ds, pid)
            # Promoting calibration via resume finishes full tagging and then `make_set`.
            res = await w.post(pid, "resume", promote_calibration=True)
            assert res.status_code == 200, res.text
            full_job = res.json()["steps"][0]["job_id"]
            assert full_job
            await wait_for_job(w.env, full_job, timeout=30)
            await _wait_for_plan_status(w.env, w.chat, pid, {"completed"}, timeout=15)
            await analyst_plan_service.drain_wakeups()
            p = await w.get(pid)
            assert p["status"] == "completed", _plan_brief(p)
            assert [s["status"] for s in p["steps"]] == ["done", "done"]
            return
        res = await w.post(pid, "resume")
        assert res.status_code == 200, res.text
        await _wait_for_plan_status(w.env, w.chat, pid, {"completed", "awaiting_calibration"}, timeout=15)
        await analyst_plan_service.drain_wakeups()
        p = await w.get(pid)
        tag, after = (s["status"] for s in p["steps"])
        assert not (after == "done" and tag != "done"), _plan_brief(p)
        assert p["status"] == "completed" and tag == "done" and after == "done", _plan_brief(p)

    _run_plan_scenario(tmp_path, body, axis=True, images=62 if how == "pause_in_calibration" else 4)


def test_zero_drop_audit_passes_quota_set_to_downstream_step(fake_llm, tmp_path):
    """Finding 6: zero-drop audit skips `backfill_quota` while forwarding its parent quota set."""
    async def body(w: _PlanWorld):
        fake_llm.replies += _keep_replies(2) + [Reply(text="done")]
        p = await w.run_plan(
            ("solve_quota", {"target_total": 2}),
            ("visual_audit", {"audit_goal": "g", "from_step": 0, "batch_mode": "1x1"}),
            ("backfill_quota", {"from_step": 0, "audit_step": 1}),
            ("apply_action", {"action": "add_label", "arg": "final", "from_step": 2}),
        )
        assert p["status"] == "completed", _plan_brief(p)
        assert p["steps"][2]["status"] == "skipped"
        assert await w.count(ImageLabel) == 2, _plan_brief(p)

    _run_plan_scenario(tmp_path, body)


def test_wakeup_uses_receiving_provider_privacy(fake_llm, tmp_path):
    """Finding 7: wakeup intersects receiving provider privacy with chat privacy so dataset
    names never leak to a billed remote provider."""
    async def body(w: _PlanWorld):
        await w.env.client.patch(f"{API}/chats/{w.chat}", json={"privacy": None})
        async with w.env.Session() as db:
            local = await db.get(OpenAIProvider, w.prov)
            local.billed = False
            remote = OpenAIProvider(
                name="Remote", base_url=local.base_url, api_key="k", default_model="remote-m", billed=True
            )
            db.add(remote)
            (await db.get(Dataset, w.ds)).name = "SECRETNAME"
            await db.commit()
            remote_id = remote.id
        fake_llm.replies += [Reply(text="ok")]
        pid = await w.plan(("make_set", {"take": 1}))
        assert (await w.post(pid, "approve", provider_id=remote_id, model="remote-m")).status_code == 200
        await analyst_plan_service.drain_wakeups()
        sent = [q["json"] for q in fake_llm.requests if q["path"].endswith("/chat/completions")]
        leaked = [q["model"] for q in sent if q["model"] == "remote-m" and "SECRETNAME" in json.dumps(q["messages"])]
        assert leaked == []

    _run_plan_scenario(tmp_path, body, vision=False)


def test_rolled_back_step_pauses_plan_and_releases_busy(fake_llm, tmp_path, monkeypatch):
    """Finding 8: step failure after rollback transitions plan to `paused_error` and releases busy."""
    async def locked(*_a, **_k):
        raise PermissionError("[WinError 32] file in use")

    async def body(w: _PlanWorld):
        async with w.env.Session() as db:
            for img in (await db.execute(select(Image))).scalars():
                img.caption_text = "a cat"
            await db.commit()
        monkeypatch.setattr(caption_service, "_write_sidecars_async", locked)
        pid = await w.plan(("apply_action", {"action": "add_trigger_word", "arg": "zxw", "scope": "all"}))
        r = await w.post(pid, "approve", allow_tier1=True)
        assert r.status_code == 200, r.text
        await analyst_plan_service.drain_wakeups()
        p = await w.get(pid)
        assert p["status"] == "paused_error", _plan_brief(p)
        assert p["steps"][0]["status"] == "failed"
        assert not dataset_busy.has_plan_busy(w.ds, pid)

    _run_plan_scenario(tmp_path, body, vision=False)


@pytest.mark.parametrize("how", ["same_plan", "two_plans"])
def test_concurrent_approve_only_one_wins(fake_llm, tmp_path, how):
    """Finding 9: concurrent approves on the same plan or dataset serialize cleanly ([200, 409])."""
    async def body(w: _PlanWorld):
        a = await w.plan(("make_set", {"take": 1}))
        b = a if how == "same_plan" else await w.plan(("make_set", {"take": 1}))
        rs = await asyncio.gather(w.post(a, "approve"), w.post(b, "approve"))
        await analyst_plan_service.drain_wakeups()
        assert sorted(r.status_code for r in rs) == [200, 409]

    _run_plan_scenario(tmp_path, body, vision=False)


def test_stale_wakeup_does_not_overwrite_completed_plan(fake_llm, tmp_path, monkeypatch):
    """Finding 10: a delayed earlier wakeup cannot overwrite a plan that already completed."""
    async def body(w: _PlanWorld):
        gate, real, calls = asyncio.Event(), chat_runner.stream_chat, []

        async def first_call_waits(*a, **k):
            calls.append(1)
            if len(calls) == 1:
                await gate.wait()
            return await real(*a, **k)

        monkeypatch.setattr(chat_runner, "stream_chat", first_call_waits)
        fake_llm.replies += [Reply(text="failed"), Reply(text="finished")]
        pid = await w.plan(("make_set", {"take": 1}), ("make_set", {"per": "content_group", "take": 1}))
        await w.post(pid, "approve")
        try:
            for _ in range(200):
                if calls:
                    break
                await asyncio.sleep(0.01)
            assert (await w.post(pid, "resume", skip_failed_step=True)).status_code == 200
            await asyncio.sleep(0.05)
        finally:
            gate.set()
        await analyst_plan_service.drain_wakeups()
        p = await w.get(pid)
        assert p["status"] == "completed", _plan_brief(p)

    _run_plan_scenario(tmp_path, body, vision=False)


def test_cancelling_one_plan_leaves_other_plan_wakeup_intact(fake_llm, tmp_path):
    """Finding 11: cancelling plan B only cancels plan B's wakeups, never plan A's."""
    async def body(w: _PlanWorld):
        a = await w.plan(("make_set", {"take": 1}))
        b = await w.plan(("make_set", {"take": 1}))
        marker = chat_runner._Starting(dataset_id=w.ds)
        chat_runner._starting[w.chat] = marker
        try:
            await w.post(a, "approve")
            await asyncio.sleep(0.03)
            assert (await w.post(b, "cancel")).status_code == 200
        finally:
            chat_runner._starting.pop(w.chat, None)
            marker.done.set()
        await analyst_plan_service.drain_wakeups()
        assert (await w.get(a))["status"] == "completed"
        assert not dataset_busy.has_plan_busy(w.ds, a)

    _run_plan_scenario(tmp_path, body, vision=False)


def test_plan_made_set_and_near_dupes_preserve_source_privacy(fake_llm, tmp_path):
    """Finding 12: sets produced by `make_set` and scoped `find_near_duplicates` inherit source
    filter privacy categories."""
    async def body(w: _PlanWorld):
        n = await w.filter({"search": "zebra"})
        async with w.env.Session() as db:
            for iid in w.ids[:2]:
                img = await db.get(Image, iid)
                img.caption_text = "zebra"
                img.clip_embedding = _vec(1)
            await db.commit()
        p = await w.run_plan(("make_set", {"all_of": [n]}), ("find_near_duplicates", {"filter_number": n}))
        assert p["status"] == "completed", _plan_brief(p)
        async with w.env.Session() as db:
            sets = list((await db.execute(select(ChatImageSet))).scalars().all())
        by_kind = {s.kind: s for s in sets}
        assert "captions" in by_kind["make_set"].privacy_categories
        assert "captions" in by_kind["near_duplicates"].privacy_categories

    _run_plan_scenario(tmp_path, body, vision=False)


def test_visual_audit_honors_narrowed_set_filter(fake_llm, tmp_path):
    """Finding 13: `visual_audit` evaluates narrowed filters on top of an `image_set` instead of
    auditing the whole set."""
    async def body(w: _PlanWorld):
        async with w.env.Session() as db:
            (await db.get(Image, w.ids[0])).caption_text = "zebra"
            await db.commit()
        p = await w.run_plan(("make_set", {"take": 4}))
        n = await w.filter({"image_set": p["steps"][0]["result_json"]["set_id"], "search": "zebra"})
        fake_llm.replies.clear()
        fake_llm.replies += _keep_replies(4)
        await w.run_plan(("visual_audit", {"audit_goal": "g", "filter_number": n, "batch_mode": "1x1"}))
        async with w.env.Session() as db:
            assert await db.scalar(select(VisualAuditRun.total_images)) == 1

    _run_plan_scenario(tmp_path, body)


@pytest.mark.parametrize(
    "kind,params",
    [
        (
            "solve_quota",
            {"target_total": 4, "constraints": [{"axis": "mood", "value": "dark", "min_count": 3, "max_count": 1}]},
        ),
        ("make_set", {"all_of": [999]}),
        ("apply_action", {"action": "remove_label", "arg": "no-such-label", "scope": "all"}),
    ],
    ids=["min_over_max", "unknown_filter", "missing_label"],
)
def test_draft_validation_refuses_impossible_plans(fake_llm, tmp_path, kind, params):
    """Finding 14: draft validation rejects impossible constraints, unknown filters, missing
    labels, and disabled filter privacy; allows `remove_label` for a label created earlier."""
    async def body(w: _PlanWorld):
        async with w.env.Session() as db:
            ds_row = await db.get(Dataset, w.ds)
            chat_row = await db.get(Chat, w.chat)
            res = await analyst_plan_service.validate_and_dry_run_plan(
                db,
                ds_row,
                chat_row,
                {"title": "t", "goal": "g", "steps": [{"kind": kind, "title": "s", "params": params}]},
                ALL_ON,
            )
            assert res.error is not None

            # `remove_label` IS valid when preceded by an `add_label` step creating that label.
            ok_pair = await analyst_plan_service.validate_and_dry_run_plan(
                db,
                ds_row,
                chat_row,
                {
                    "title": "Add then remove",
                    "goal": "g",
                    "steps": [
                        {"kind": "apply_action", "title": "Add", "params": {"action": "add_label", "arg": "temp-tag", "scope": "all"}},
                        {"kind": "apply_action", "title": "Remove", "params": {"action": "remove_label", "arg": "temp-tag", "scope": "all"}},
                    ],
                },
                ALL_ON,
            )
            assert ok_pair.error is None

            # Draft validation rejects a filter referencing a disabled privacy category (`captions`).
            f_cap = await analyst_refs.number_filter(db, w.chat, {"search": "zebra"})
            no_caps = {**ALL_ON, "captions": False}
            priv_res = await analyst_plan_service.validate_and_dry_run_plan(
                db,
                ds_row,
                chat_row,
                {"title": "Priv", "goal": "g", "steps": [{"kind": "make_set", "title": "S", "params": {"all_of": [f_cap]}}]},
                no_caps,
            )
            assert priv_res.error is not None and "captions" in priv_res.error.lower()

    _run_plan_scenario(tmp_path, body, axis=True)


def test_busy_chat_still_gets_finish_wakeup_message(fake_llm, tmp_path, monkeypatch):
    """Finding 15a: if chat stays busy past `WAKEUP_WAIT_S`, finish wakeup waits for idle and
    still delivers the completion summary message."""
    async def body(w: _PlanWorld):
        monkeypatch.setattr(chat_runner, "WAKEUP_WAIT_S", 0.05)
        pid = await w.plan(("make_set", {"take": 1}))
        before = await w.count(ChatMessage)
        marker = chat_runner._Starting(dataset_id=w.ds)
        chat_runner._starting[w.chat] = marker

        async def reply_ends():
            await asyncio.sleep(0.12)
            chat_runner._starting.pop(w.chat, None)
            marker.done.set()

        ender = asyncio.create_task(reply_ends())
        await w.post(pid, "approve")
        await ender
        await analyst_plan_service.drain_wakeups()
        assert await w.count(ChatMessage) == before + 1
        assert (await w.get(pid))["status"] == "completed"

    _run_plan_scenario(tmp_path, body, vision=False)


def test_wakeup_refuses_propose_plan_without_dropping_card(fake_llm, tmp_path, monkeypatch):
    """Finding 15b: with `PLAN_DRAFTING_ENABLED=True`, `propose_plan` called during a wakeup
    is refused (`in_wakeup=True`) without altering offered tools or promising a dropped Plan Card."""
    monkeypatch.setattr(analyst_tools, "PLAN_DRAFTING_ENABLED", True)

    async def body(w: _PlanWorld):
        fake_llm.requests.clear()
        fake_llm.replies += [_propose_tier1_reply(), Reply(text="done")]
        await w.run_plan(("make_set", {"take": 1}))
        chat_reqs = [q["json"] for q in fake_llm.requests if q["path"].endswith("/chat/completions")]
        assert chat_reqs
        # Tool schema stayed stable (KV-cache preserved): `propose_plan` remained offered,
        # while the handler refused the call cleanly during wakeup.
        assert any(
            t["function"]["name"] == "propose_plan"
            for t in (chat_reqs[0].get("tools") or [])
        )
        promised = any("Plan Card will attach" in json.dumps(q) for q in chat_reqs)
        assert not promised
        assert any("Cannot propose a new plan during an automated plan update" in json.dumps(q) for q in chat_reqs)
        assert await w.count(AnalystPlan) == 1

    _run_plan_scenario(tmp_path, body)


def test_draft_warnings_persisted_on_staged_plan(fake_llm, tmp_path, monkeypatch):
    """Finding 15c: `propose_plan` persists validation warnings in `summary_json["draft_warnings"]`."""
    monkeypatch.setattr(analyst_tools, "PLAN_DRAFTING_ENABLED", True)

    async def body(w: _PlanWorld):
        await w.settings(analyst_plan_allow_tier1=False)
        fake_llm.replies += [_propose_tier1_reply(), Reply(text="ok")]
        _r, events = await _send(w.env, w.chat, "Draft a plan.")
        warnings = events[-1][1]["plans"][0]["summary_json"]["draft_warnings"]
        assert warnings and any("currently OFF" in msg for msg in warnings)

    _run_plan_scenario(tmp_path, body)


# ── Decision D: find_near_duplicates downstream steps target extra copies ──────


def test_decision_d_find_near_duplicates_downstream_steps_target_extra_copies(fake_llm, tmp_path):
    """Decision D: `find_near_duplicates` -> `visual_audit(from_step)`, `apply_action(from_step)`,
    and `make_set(none_of_steps=[...])` all target the **extra copies**, leaving the kept copy intact."""
    async def body(w: _PlanWorld):
        # img 0 & img 1 are near-duplicates; img 1 has higher blur_score so img 1 = keep, img 0 = extra.
        async with w.env.Session() as db:
            img0 = await db.get(Image, w.ids[0])
            img1 = await db.get(Image, w.ids[1])
            img0.clip_embedding = _vec(1)
            img1.clip_embedding = _vec(1)
            img0.blur_score = 100.0
            img1.blur_score = 500.0
            await db.commit()
        extra_id = w.ids[0]
        keep_id = w.ids[1]

        fake_llm.replies += _keep_replies(1) + [Reply(text="Done inspecting extras.")]
        p = await w.run_plan(
            ("find_near_duplicates", {"keep_by": "blur_score"}),
            ("visual_audit", {"audit_goal": "Check extra copy", "from_step": 0, "batch_mode": "1x1"}),
            ("apply_action", {"action": "add_label", "arg": "dupe-extra", "from_step": 0}),
            ("make_set", {"none_of_steps": [0]}),
        )
        assert p["status"] == "completed", _plan_brief(p)
        assert p["steps"][0]["result_json"]["extras_count"] == 1

        # 1. visual_audit audited ONLY the extra copy (not the kept copy).
        audit_run_id = p["steps"][1]["result_json"]["audit_run_id"]
        aud = (await w.env.client.get(f"{API}/datasets/{w.ds}/visual-audits/{audit_run_id}")).json()
        assert aud["total_images"] == 1
        assert [r["image_id"] for r in aud["results"]] == [extra_id]

        # 2. apply_action labeled ONLY the extra copy.
        async with w.env.Session() as db:
            labeled_ids = list((await db.execute(select(ImageLabel.image_id))).scalars().all())
            assert labeled_ids == [extra_id]

            # 3. make_set(none_of_steps=[0]) excluded ONLY the extra copy (kept copy + other 2 remain).
            clean_set_id = p["steps"][3]["result_json"]["set_id"]
            assert clean_set_id is not None
            clean_members = list(
                (
                    await db.execute(
                        select(ChatImageSetMember.image_id).where(ChatImageSetMember.set_id == clean_set_id)
                    )
                )
                .scalars()
                .all()
            )
            assert set(clean_members) == {keep_id, w.ids[2], w.ids[3]}
            assert extra_id not in clean_members

    _run_plan_scenario(tmp_path, body)


# ── Systematic scope coverage across all 9 step kinds ──────────────────────────


def test_step_kind_scope_ensure_scores_unscoped_scoped_and_empty(fake_llm, tmp_path, monkeypatch):
    """`ensure_scores`: unscoped (`image_ids=None`), `from_step`, `filter_number`, and empty scope."""
    recorded_calls: list[list[str] | None] = []

    async def fake_start_plan_score_job(db, dataset_id, *, image_ids=None, **_kwargs):
        recorded_calls.append(image_ids)
        return {"job_id": None, "message": "stubbed"}

    monkeypatch.setattr(analyst_actions, "start_plan_score_job", fake_start_plan_score_job)

    async def body(w: _PlanWorld):
        n_two = await w.filter({"score_field": "blur_score", "min_score": 152.0})
        n_empty = await w.filter(_EMPTY_FILTER)
        p = await w.run_plan(
            ("ensure_scores", {"checks": ["technical"]}),
            ("make_set", {"take": 2}),
            ("ensure_scores", {"checks": ["technical"], "from_step": 1}),
            ("ensure_scores", {"checks": ["technical"], "filter_number": n_two}),
            ("make_set", {"all_of": [n_empty]}),
            ("ensure_scores", {"checks": ["technical"], "from_step": 4}),
        )
        assert p["status"] == "completed", _plan_brief(p)
        assert p["steps"][4]["result_json"]["set_id"] is None
        assert p["steps"][5]["status"] == "skipped"
        # 3 score calls (unscoped, from_step, filter_number); empty scope skipped before calling.
        assert len(recorded_calls) == 3
        assert recorded_calls[0] is None
        assert isinstance(recorded_calls[1], list) and len(recorded_calls[1]) == 2
        assert isinstance(recorded_calls[2], list) and recorded_calls[2] == sorted(w.ids[2:])

    _run_plan_scenario(tmp_path, body, vision=False)


def test_step_kind_scope_create_axes_unscoped_and_additive(fake_llm, tmp_path):
    """`create_axes`: creates new axes and additively reuses existing axes without duplicating."""
    async def body(w: _PlanWorld):
        p = await w.run_plan(
            (
                "create_axes",
                {
                    "axes": [
                        {
                            "key": "mood",
                            "kind": "single",
                            "allowed_values": [{"key": "bright"}, {"key": "dark"}],
                        },
                        {
                            "key": "lighting",
                            "kind": "single",
                            "allowed_values": [{"key": "soft"}, {"key": "hard"}],
                        },
                    ]
                },
            ),
        )
        assert p["status"] == "completed", _plan_brief(p)
        res = p["steps"][0]["result_json"]
        assert res["reused"] == ["mood"]
        assert res["created"] == ["lighting"]

    _run_plan_scenario(tmp_path, body, vision=False, axis=True)


def test_step_kind_scope_find_near_duplicates_unscoped_scoped_and_empty(fake_llm, tmp_path):
    """`find_near_duplicates`: unscoped (2 groups), scoped (`from_step` & `filter_number`, 1 group),
    and empty scope (`skipped` with 0 groups/extras)."""
    async def body(w: _PlanWorld):
        # Two duplicate pairs: (0, 1) with blur 150/151 and (2, 3) with blur 152/153.
        async with w.env.Session() as db:
            (await db.get(Image, w.ids[0])).clip_embedding = _vec(1)
            (await db.get(Image, w.ids[1])).clip_embedding = _vec(1)
            (await db.get(Image, w.ids[2])).clip_embedding = _vec(2)
            (await db.get(Image, w.ids[3])).clip_embedding = _vec(2)
            await db.commit()
        n_high = await w.filter({"score_field": "blur_score", "min_score": 152.0})
        n_empty = await w.filter(_EMPTY_FILTER)

        p = await w.run_plan(
            ("find_near_duplicates", {}),
            ("make_set", {"all_of": [n_high]}),
            ("find_near_duplicates", {"from_step": 1}),
            ("find_near_duplicates", {"filter_number": n_high}),
            ("make_set", {"all_of": [n_empty]}),
            ("find_near_duplicates", {"from_step": 4}),
            ("find_near_duplicates", {"filter_number": n_empty}),
        )
        assert p["status"] == "completed", _plan_brief(p)
        assert p["steps"][0]["result_json"]["groups_count"] == 2
        assert p["steps"][2]["result_json"]["groups_count"] == 1
        assert p["steps"][3]["result_json"]["groups_count"] == 1
        assert p["steps"][5]["status"] == "skipped" and p["steps"][5]["result_json"]["groups_count"] == 0
        assert p["steps"][6]["status"] == "skipped" and p["steps"][6]["result_json"]["groups_count"] == 0

    _run_plan_scenario(tmp_path, body, vision=False)


def test_step_kind_scope_solve_quota_unscoped_scoped_and_empty(fake_llm, tmp_path):
    """`solve_quota`: unscoped, scoped (`from_step` & `filter_number`), and empty scope."""
    async def body(w: _PlanWorld):
        n_high = await w.filter({"score_field": "blur_score", "min_score": 152.0})
        n_empty = await w.filter(_EMPTY_FILTER)
        p = await w.run_plan(
            ("solve_quota", {"target_total": 4, "no_dedupe": True, "diversity_weight": 0.0}),
            ("make_set", {"all_of": [n_high]}),
            ("solve_quota", {"target_total": 2, "from_step": 1, "no_dedupe": True, "diversity_weight": 0.0}),
            ("solve_quota", {"target_total": 2, "filter_number": n_high, "no_dedupe": True, "diversity_weight": 0.0}),
            ("make_set", {"all_of": [n_empty]}),
            ("solve_quota", {"target_total": 2, "from_step": 4, "no_dedupe": True, "diversity_weight": 0.0}),
        )
        assert p["status"] == "completed", _plan_brief(p)
        assert p["steps"][0]["result_json"]["selected_count"] == 4
        assert p["steps"][2]["result_json"]["selected_count"] == 2
        assert p["steps"][3]["result_json"]["selected_count"] == 2
        assert p["steps"][5]["status"] == "skipped" and p["steps"][5]["result_json"]["selected_count"] == 0

        async with w.env.Session() as db:
            from_step_ids = set(
                (
                    await db.execute(
                        select(ChatImageSetMember.image_id).where(
                            ChatImageSetMember.set_id == p["steps"][2]["result_json"]["set_id"]
                        )
                    )
                )
                .scalars()
                .all()
            )
            filter_ids = set(
                (
                    await db.execute(
                        select(ChatImageSetMember.image_id).where(
                            ChatImageSetMember.set_id == p["steps"][3]["result_json"]["set_id"]
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert from_step_ids == set(w.ids[2:])
            assert filter_ids == set(w.ids[2:])

    _run_plan_scenario(tmp_path, body, vision=False)


def test_step_kind_scope_visual_audit_and_backfill_variants(fake_llm, tmp_path):
    """`visual_audit` (`from_step`, `filter_number`, empty scope) and `backfill_quota` with empty parent."""
    async def body(w: _PlanWorld):
        n_high = await w.filter({"score_field": "blur_score", "min_score": 152.0})
        n_empty = await w.filter(_EMPTY_FILTER)
        fake_llm.replies += _keep_replies(4) + [Reply(text="Done.")]
        p = await w.run_plan(
            ("make_set", {"all_of": [n_high]}),
            ("visual_audit", {"audit_goal": "Check from_step", "from_step": 0, "batch_mode": "1x1"}),
            ("visual_audit", {"audit_goal": "Check filter", "filter_number": n_high, "batch_mode": "1x1"}),
            ("make_set", {"all_of": [n_empty]}),
            ("visual_audit", {"audit_goal": "Check empty", "from_step": 3, "batch_mode": "1x1"}),
            ("backfill_quota", {"from_step": 3, "audit_step": 4}),
        )
        assert p["status"] == "completed", _plan_brief(p)
        assert p["steps"][1]["result_json"]["audited_images"] == 2
        assert p["steps"][2]["result_json"]["audited_images"] == 2
        assert p["steps"][4]["status"] == "skipped"
        assert p["steps"][5]["status"] == "skipped"
        assert await w.count(VisualAuditRun) == 2

    _run_plan_scenario(tmp_path, body)


def test_step_kind_scope_make_set_and_apply_action_variants(fake_llm, tmp_path):
    """`make_set` (unscoped, `from_step`, `filter_number`) and `apply_action` (unscoped, `from_step`,
    `filter_number`, and empty scope skipped before taking any pre-plan snapshot)."""
    async def body(w: _PlanWorld):
        await w.settings(versioning_mode="manual", analyst_snapshot_before_action=True)
        n_empty = await w.filter(_EMPTY_FILTER)
        # Empty `apply_action` must skip BEFORE taking a pre-plan snapshot.
        p_empty = await w.run_plan(
            ("make_set", {"all_of": [n_empty]}),
            ("apply_action", {"action": "add_label", "arg": "never", "from_step": 0}),
            ("apply_action", {"action": "add_label", "arg": "never2", "filter_number": n_empty}),
        )
        assert p_empty["status"] == "completed", _plan_brief(p_empty)
        assert p_empty["steps"][1]["status"] == "skipped"
        assert p_empty["steps"][2]["status"] == "skipped"
        assert p_empty["pre_plan_version_id"] is None
        assert await w.count(ImageLabel) == 0

        # Non-empty `make_set` + `apply_action` across `from_step`, `filter_number`, and `scope="all"`.
        n_one = await w.filter({"score_field": "blur_score", "min_score": 153.0})
        p = await w.run_plan(
            ("make_set", {"take": 2}),
            ("make_set", {"from_step": 0, "take": 1}),
            ("apply_action", {"action": "add_label", "arg": "from-step-lbl", "from_step": 1}),
            ("apply_action", {"action": "add_label", "arg": "filter-lbl", "filter_number": n_one}),
            ("apply_action", {"action": "add_label", "arg": "all-lbl", "scope": "all"}),
        )
        assert p["status"] == "completed", _plan_brief(p)
        assert p["pre_plan_version_id"] is not None
        assert p["steps"][0]["result_json"]["selected_count"] == 2
        assert p["steps"][1]["result_json"]["selected_count"] == 1
        # 1 (from_step) + 1 (filter_number) + 4 (all) = 6 ImageLabel rows.
        assert await w.count(ImageLabel) == 6

    _run_plan_scenario(tmp_path, body, vision=False)


# ── Partial/cancelled wakeup accounting, reconcile, & live privacy drift ───────


def test_wakeup_partial_and_cancelled_token_usage_and_partial_message_cleanup(fake_llm, tmp_path, monkeypatch):
    """Failed or cancelled mid-stream wakeups record estimated `LlmUsage(source="plan_job", plan_id=...)`
    and close any stranded `partial` `ChatMessage` as `cancelled` while releasing `_starting`."""
    async def body(w: _PlanWorld):
        # Case 1: stream fails mid-stream after opening -> records estimated plan_job usage and completes fallback.
        async def failing_stream(_client, *, on_text, on_open, on_send, **_kwargs):
            on_send()
            on_open()
            on_text("Partial before crash")
            raise ChatStreamError("transient", "connection dropped", opened=True)

        monkeypatch.setattr(chat_runner, "stream_chat", failing_stream)
        p1 = await w.run_plan(("make_set", {"take": 1}))
        assert p1["status"] == "completed", _plan_brief(p1)
        async with w.env.Session() as db:
            u1 = list(
                (await db.execute(select(LlmUsage).where(LlmUsage.plan_id == p1["id"]))).scalars().all()
            )
            assert len(u1) == 1
            assert u1[0].source == "plan_job" and u1[0].estimated is True
            assert u1[0].tokens_in > 0 and u1[0].tokens_out > 0
            partials = list(
                (await db.execute(select(ChatMessage).where(ChatMessage.status == "partial"))).scalars().all()
            )
            assert partials == []

        # Case 2: stream cancelled mid-stream -> records estimated plan_job usage, closes `partial` as `cancelled`,
        # preserves partial text, and clears `_starting`.
        started = asyncio.Event()
        hold = asyncio.Event()

        async def blocking_stream(_client, *, on_text, on_open, on_send, **_kwargs):
            on_send()
            on_open()
            on_text("Halfway wakeup text")
            started.set()
            await hold.wait()

        monkeypatch.setattr(chat_runner, "stream_chat", blocking_stream)
        pid2 = await w.plan(("make_set", {"take": 1}))
        assert (await w.post(pid2, "approve")).status_code == 200
        await asyncio.wait_for(started.wait(), timeout=5.0)
        await analyst_plan_service.cancel_wakeups(plan_id=pid2)

        assert w.chat not in chat_runner._starting
        async with w.env.Session() as db:
            u2 = list(
                (await db.execute(select(LlmUsage).where(LlmUsage.plan_id == pid2))).scalars().all()
            )
            assert len(u2) == 1
            assert u2[0].source == "plan_job" and u2[0].estimated is True
            assert u2[0].tokens_in > 0 and u2[0].tokens_out > 0
            msgs = list(
                (
                    await db.execute(
                        select(ChatMessage).where(ChatMessage.chat_id == w.chat).order_by(ChatMessage.seq.asc())
                    )
                )
                .scalars()
                .all()
            )
            assert not any(m.status == "partial" for m in msgs)
            cancelled_msgs = [m for m in msgs if m.status == "cancelled"]
            assert len(cancelled_msgs) == 1
            assert "Halfway wakeup text" in cancelled_msgs[0].content
            assert (cancelled_msgs[0].tokens_in or 0) > 0 and (cancelled_msgs[0].tokens_out or 0) > 0

    _run_plan_scenario(tmp_path, body, vision=False)


def test_reconcile_interrupted_plans_settles_paused_plan_with_running_step(fake_llm, tmp_path):
    """`reconcile_interrupted_plans` settles a `paused` plan that still has a `running` step
    both when its child job finished and when its child job was interrupted at shutdown."""
    async def body(w: _PlanWorld):
        pid_done = await w.plan(("ensure_scores", {"checks": ["technical"]}), ("make_set", {"take": 1}))
        pid_intr = await w.plan(("ensure_scores", {"checks": ["technical"]}), ("make_set", {"take": 1}))
        async with w.env.Session() as db:
            job_done = BackgroundJob(
                job_type="score_images",
                dataset_id=w.ds,
                status="completed",
                config={"analyst_plan_id": pid_done},
            )
            job_intr = BackgroundJob(
                job_type="score_images",
                dataset_id=w.ds,
                status="failed",
                error_msg=INTERRUPTED_MSG,
                config={"analyst_plan_id": pid_intr},
            )
            db.add_all([job_done, job_intr])
            await db.flush()

            p_done = await db.get(AnalystPlan, pid_done)
            p_done.status = "paused"
            p_done.pause_reason = "Pausing after the current step finishes."
            p_done.steps[0].status = "running"
            p_done.steps[0].job_id = job_done.id
            dataset_busy.acquire_plan_busy(w.ds, pid_done)

            p_intr = await db.get(AnalystPlan, pid_intr)
            p_intr.status = "paused"
            p_intr.pause_reason = "Pausing after the current step finishes."
            p_intr.steps[0].status = "running"
            p_intr.steps[0].job_id = job_intr.id
            await db.commit()

            count = await analyst_plan_service.reconcile_interrupted_plans(db)
            assert count == 2

        p1 = await w.get(pid_done)
        assert p1["status"] == "paused"
        assert p1["steps"][0]["status"] == "done"
        assert p1["current_step_index"] == 1
        assert p1["pause_reason"] == "Paused by user after step 1 finished."
        assert not dataset_busy.has_plan_busy(w.ds, pid_done)

        p2 = await w.get(pid_intr)
        assert p2["status"] == "paused"
        assert p2["steps"][0]["status"] == "pending"
        assert p2["steps"][0]["job_id"] is None
        assert p2["pause_reason"] == "Paused by user (interrupted step reset to pending)."

    _run_plan_scenario(tmp_path, body, vision=False)


def test_between_step_privacy_drift_pauses_plan_before_next_step(fake_llm, tmp_path, monkeypatch):
    """`_advance_plan_steps` re-checks live chat privacy before every step and pauses cleanly
    if a required privacy category was turned off while an earlier step ran."""
    async def body(w: _PlanWorld):
        real_make_set = analyst_plan_service._exec_make_set

        async def make_set_then_tighten_privacy(db, plan, step):
            out = await real_make_set(db, plan, step)
            chat = await db.get(Chat, w.chat)
            chat.privacy = {**ALL_ON, "tags": False}
            return out

        monkeypatch.setitem(analyst_plan_service._STEP_EXECUTORS, "make_set", make_set_then_tighten_privacy)
        p = await w.run_plan(
            ("make_set", {"take": 2}),
            ("apply_action", {"action": "add_label", "arg": "blocked", "from_step": 0}),
        )
        assert p["status"] == "paused", _plan_brief(p)
        assert p["steps"][0]["status"] == "done"
        assert p["steps"][1]["status"] == "pending"
        assert "privacy tightened" in (p["pause_reason"] or "").lower()
        assert "tags" in (p["pause_reason"] or "").lower()
        assert await w.count(ImageLabel) == 0
        assert not dataset_busy.has_plan_busy(w.ds, p["id"])

    _run_plan_scenario(tmp_path, body, vision=False)


# ── Code review (#22) regression tests ─────────────────────────────────────────


def test_wakeup_prompt_redacts_private_fields_and_skips_llm_when_numbers_off(fake_llm, tmp_path):
    """#22 Must fix #2: wakeup prompts filter `plan.title`, `apply_action` summary,
    `calibration_ready` axis keys, and `paused_error` details against `eff_privacy`, and
    fall back to a local deterministic message (0 LLM calls) when `numbers` is off."""
    async def body(w: _PlanWorld):
        # 1. Receiving billed provider (default `numbers`-only privacy) must not see `plan.title`.
        await w.env.client.patch(f"{API}/chats/{w.chat}", json={"privacy": None})
        async with w.env.Session() as db:
            local = await db.get(OpenAIProvider, w.prov)
            local.billed = False
            remote = OpenAIProvider(
                name="BilledWakeup",
                base_url=local.base_url,
                api_key="k",
                default_model="billed-m",
                billed=True,
            )
            db.add(remote)
            await db.commit()
            remote_id = remote.id

        pid = await w.plan(("make_set", {"take": 1}))
        async with w.env.Session() as db:
            p_row = await db.get(AnalystPlan, pid)
            p_row.title = "SECRET_PLAN_TITLE_99"
            await db.commit()

        fake_llm.requests.clear()
        fake_llm.replies.append(Reply(text="Summary without title."))
        assert (await w.post(pid, "approve", provider_id=remote_id, model="billed-m")).status_code == 200
        await analyst_plan_service.drain_wakeups()

        sent = [q["json"] for q in fake_llm.requests if q["path"].endswith("/chat/completions")]
        assert sent, "Expected billed wakeup LLM call when numbers=True"
        assert "SECRET_PLAN_TITLE_99" not in json.dumps(sent)

        # 2. `build_wakeup_prompt_lines` redacts `apply_action` summary, `calibration_ready`
        #    axis/value keys, and `paused_error` details when their privacy categories are off.
        async with w.env.Session() as db:
            p_completed = await db.get(AnalystPlan, pid)
            p_completed.steps[0].kind = "apply_action"
            p_completed.steps[0].status = "done"
            p_completed.steps[0].params_json = {"action": "add_label", "arg": "SECRET_LABEL_99", "scope": "all"}
            p_completed.steps[0].result_json = {
                "action": "add_label",
                "summary": "Added label SECRET_LABEL_99 to 4 images",
            }
            num_only = {c: (c == "numbers") for c in PRIVACY_CATEGORIES}
            comp_lines = analyst_plan_service.build_wakeup_prompt_lines(
                p_completed, "completed", ["Plan completed: SECRET_PLAN_TITLE_99."], num_only
            )
            comp_blob = "\n".join(comp_lines)
            assert "SECRET_PLAN_TITLE_99" not in comp_blob
            assert "SECRET_LABEL_99" not in comp_blob

            cal_lines = analyst_plan_service.build_wakeup_prompt_lines(
                p_completed,
                "calibration_ready",
                [
                    "Calibration finished on step 1 (5 of 62 images).",
                    "- Shortfall projection: secret_axis=secret_val: projected ~0 in 62 images vs min 40",
                    "Review calibration corrections, then resume to run full tagging.",
                ],
                num_only,
            )
            cal_blob = "\n".join(cal_lines)
            assert "secret_axis" not in cal_blob and "secret_val" not in cal_blob

            err_lines = analyst_plan_service.build_wakeup_prompt_lines(
                p_completed,
                "paused_error",
                ["Plan paused on step 1 (apply_action): PermissionError on C:/SECRET_FILE_99.txt"],
                num_only,
            )
            err_blob = "\n".join(err_lines)
            assert "SECRET_FILE_99" not in err_blob

        # 3. When `eff_privacy["numbers"]` is False, `run_plan_wakeup` makes ZERO LLM calls
        #    and writes a local deterministic summary message instead.
        pid_no_num = await w.plan(("make_set", {"take": 1}))
        async with w.env.Session() as db:
            chat = await db.get(Chat, w.chat)
            chat.privacy = {c: False for c in PRIVACY_CATEGORIES}
            p_row2 = await db.get(AnalystPlan, pid_no_num)
            p_row2.status = "waking"
            p_row2.provider_id = w.prov
            p_row2.model = "fake-chat"
            await db.commit()

        before_msgs = await w.count(ChatMessage)
        fake_llm.requests.clear()
        tok = analyst_plan_service._bump_wakeup_token(pid_no_num)
        await chat_runner.run_plan_wakeup(
            pid_no_num,
            reason="completed",
            summary_lines=["Plan completed: local-only summary."],
            next_status="completed",
            expect_waking=True,
            wakeup_token=tok,
        )
        llm_calls = [q for q in fake_llm.requests if q["path"].endswith("/chat/completions")]
        assert llm_calls == []
        assert await w.count(ChatMessage) == before_msgs + 1
        assert (await w.get(pid_no_num))["status"] == "completed"

    _run_plan_scenario(tmp_path, body, vision=False)


def test_tier1_snapshot_skipped_for_set_threshold_and_reused_across_retry(fake_llm, tmp_path, monkeypatch):
    """#22 Should fix #3: `set_threshold` skips taking a pre-plan snapshot, and a failed Tier 1
    edit keeps its committed `pre_plan_version_id` so retrying does not create a second snapshot."""
    async def body(w: _PlanWorld):
        await w.settings(versioning_mode="manual", analyst_snapshot_before_action=True)

        # 1. `set_threshold` modifies no images -> no pre-plan snapshot taken.
        p_thresh = await w.run_plan(
            ("apply_action", {"action": "set_threshold", "arg": "blur_threshold", "arg2": "120"}),
        )
        assert p_thresh["status"] == "completed", _plan_brief(p_thresh)
        assert p_thresh["pre_plan_version_id"] is None
        vers_r = await w.env.client.get(f"{API}/datasets/{w.ds}/versions")
        assert vers_r.status_code == 200
        vers = vers_r.json()["items"] if isinstance(vers_r.json(), dict) else vers_r.json()
        assert [v for v in vers if v["source"] == "analyst_plan"] == []

        # 2. Failed Tier 1 image edit commits `pre_plan_version_id` first; retry reuses it.
        async with w.env.Session() as db:
            for img in (await db.execute(select(Image))).scalars():
                img.caption_text = "a cat"
            await db.commit()

        real_write = caption_service._write_sidecars_async
        fail_once = {"flag": True}

        async def flaky_write(*args, **kwargs):
            if fail_once["flag"]:
                fail_once["flag"] = False
                raise PermissionError("[WinError 32] file in use")
            return await real_write(*args, **kwargs)

        monkeypatch.setattr(caption_service, "_write_sidecars_async", flaky_write)
        pid = await w.plan(("apply_action", {"action": "add_trigger_word", "arg": "zxw", "scope": "all"}))
        assert (await w.post(pid, "approve", allow_tier1=True)).status_code == 200
        await analyst_plan_service.drain_wakeups()

        paused = await w.get(pid)
        assert paused["status"] == "paused_error", _plan_brief(paused)
        snap_id = paused["pre_plan_version_id"]
        assert snap_id is not None

        res = await w.post(pid, "resume")
        assert res.status_code == 200, res.text
        await analyst_plan_service.drain_wakeups()

        done = await w.get(pid)
        assert done["status"] == "completed", _plan_brief(done)
        assert done["pre_plan_version_id"] == snap_id
        vers_after = (await w.env.client.get(f"{API}/datasets/{w.ds}/versions")).json()
        vers_list = vers_after["items"] if isinstance(vers_after, dict) else vers_after
        plan_snaps = [v for v in vers_list if v["source"] == "analyst_plan"]
        assert len(plan_snaps) == 1 and plan_snaps[0]["id"] == snap_id

    _run_plan_scenario(tmp_path, body, vision=False)


def test_approve_with_overridden_provider_pins_its_default_model(fake_llm, tmp_path):
    """#22 Should fix #4: approving with an overridden `provider_id` and `model=None` pins
    that provider's `default_model`, never the chat's model from another provider."""
    async def body(w: _PlanWorld):
        async with w.env.Session() as db:
            chat = await db.get(Chat, w.chat)
            chat.model = "chat-provider-model"
            local = await db.get(OpenAIProvider, w.prov)
            other = OpenAIProvider(
                name="OtherProv",
                base_url=local.base_url,
                api_key="k",
                default_model="other-default-model",
                billed=False,
            )
            db.add(other)
            await db.commit()
            other_id = other.id

        pid = await w.plan(("make_set", {"take": 1}))
        r = await w.post(pid, "approve", provider_id=other_id)
        assert r.status_code == 200, r.text
        await analyst_plan_service.drain_wakeups()

        done = await w.get(pid)
        assert done["status"] == "completed", _plan_brief(done)
        assert done["provider_id"] == other_id
        assert done["model"] == "other-default-model"

    _run_plan_scenario(tmp_path, body, vision=False)


def test_stale_paused_error_wakeup_on_busy_chat_skipped_after_resume(fake_llm, tmp_path, monkeypatch):
    """#22 Should fix #6: a stale non-`running` (`paused_error`) wakeup waiting on a busy chat
    must not post its stale pause message once the user has already resumed/skipped the step."""
    async def body(w: _PlanWorld):
        monkeypatch.setattr(chat_runner, "WAKEUP_WAIT_S", 0.05)
        fake_llm.replies += [Reply(text="Plan completed cleanly.")]
        pid = await w.plan(
            ("make_set", {"per": "content_group", "take": 1}),
            ("make_set", {"take": 1}),
        )
        marker = chat_runner._Starting(dataset_id=w.ds)
        chat_runner._starting[w.chat] = marker
        try:
            # Step 0 fails (no content grouping) -> plan enters `paused_error` and schedules
            # a `paused_error` wakeup that blocks in the busy-chat wait.
            assert (await w.post(pid, "approve")).status_code == 200
            await asyncio.sleep(0.10)
            assert (await w.get(pid))["status"] == "paused_error"

            # User resumes skipping the failed step while chat is still busy -> invalidates token!
            res = await w.post(pid, "resume", skip_failed_step=True)
            assert res.status_code == 200, res.text
        finally:
            if chat_runner._starting.get(w.chat) is marker:
                chat_runner._starting.pop(w.chat, None)
            marker.done.set()

        await analyst_plan_service.drain_wakeups()
        done = await w.get(pid)
        assert done["status"] == "completed", _plan_brief(done)
        msgs = (await w.env.client.get(f"{API}/chats/{w.chat}")).json()["messages"]
        assert not any("Plan paused on step" in (m.get("content") or "") for m in msgs)

    _run_plan_scenario(tmp_path, body, vision=False)


# ── PR 3 Review Findings (1–12) & Decisions B, C, D ────────────────────────────


def test_decision_b_vision_steps_require_images_privacy(fake_llm, tmp_path, monkeypatch):
    """Decision B: `tag_attributes` and `visual_audit` require chat `images` privacy across
    drafting, approval, between-step live checks, and resume drift checks."""
    async def body(w: _PlanWorld):
        no_images = {**ALL_ON, "images": False}

        # 1. Draft validation refuses both vision step kinds when `images` is OFF.
        async with w.env.Session() as db:
            ds_row = await db.get(Dataset, w.ds)
            chat_row = await db.get(Chat, w.chat)
            res_tag = await analyst_plan_service.validate_and_dry_run_plan(
                db,
                ds_row,
                chat_row,
                {
                    "title": "Tag without images",
                    "goal": "g",
                    "steps": [{"kind": "tag_attributes", "title": "Tag", "params": _TAG_MOOD}],
                },
                no_images,
            )
            assert res_tag.error and "images" in res_tag.error.lower()

            res_aud = await analyst_plan_service.validate_and_dry_run_plan(
                db,
                ds_row,
                chat_row,
                {
                    "title": "Audit without images",
                    "goal": "g",
                    "steps": [
                        {"kind": "make_set", "title": "Pick", "params": {"take": 2}},
                        {"kind": "visual_audit", "title": "Audit", "params": {"audit_goal": "sharp", "from_step": 0}},
                    ],
                },
                no_images,
            )
            assert res_aud.error and "images" in res_aud.error.lower()

        # 2. Approval refuses when chat `images` privacy is OFF.
        await w.env.client.patch(f"{API}/chats/{w.chat}", json={"privacy": no_images})
        pid = await w.plan(("tag_attributes", _TAG_MOOD))
        r_app = await w.post(pid, "approve")
        assert r_app.status_code == 409 and "images" in r_app.text.lower()

        # 3. Between-step live privacy check pauses before a vision step if `images` turns OFF mid-plan.
        await w.env.client.patch(f"{API}/chats/{w.chat}", json={"privacy": ALL_ON})
        real_make_set = analyst_plan_service._exec_make_set

        async def make_set_then_disable_images(db, plan, step):
            out = await real_make_set(db, plan, step)
            c = await db.get(Chat, w.chat)
            c.privacy = dict(no_images)
            return out

        monkeypatch.setitem(analyst_plan_service._STEP_EXECUTORS, "make_set", make_set_then_disable_images)
        pid2 = await w.plan(
            ("make_set", {"take": 2}),
            ("visual_audit", {"audit_goal": "Check", "from_step": 0, "batch_mode": "1x1"}),
        )
        assert (await w.post(pid2, "approve")).status_code == 200
        await _wait_for_plan_status(w.env, w.chat, pid2, {"paused"})
        await analyst_plan_service.drain_wakeups()
        p2 = await w.get(pid2)
        assert p2["status"] == "paused"
        assert "images" in (p2["pause_reason"] or "").lower()
        assert p2["steps"][1]["status"] == "pending"

        # 4. Resume drift check refuses while `images` is OFF, and succeeds once re-enabled.
        r_drift = await w.post(pid2, "resume")
        assert r_drift.status_code == 409 and "images" in r_drift.text.lower()
        assert any("images" in d.lower() for d in p2["drift_warnings"])

        await w.env.client.patch(f"{API}/chats/{w.chat}", json={"privacy": ALL_ON})
        fake_llm.replies += _keep_replies(2) + [Reply(text="Audit done.")]
        r_ok = await w.post(pid2, "resume")
        assert r_ok.status_code == 200, r_ok.text
        aud_job = r_ok.json()["steps"][1]["job_id"]
        await wait_for_job(w.env, aud_job, timeout=30)
        await _wait_for_plan_status(w.env, w.chat, pid2, {"completed"})
        await analyst_plan_service.drain_wakeups()
        assert (await w.get(pid2))["status"] == "completed"

    _run_plan_scenario(tmp_path, body, axis=True)


def test_finding_1_cap_controls_in_all_resumable_states(fake_llm, tmp_path):
    """Finding 1: resuming from `awaiting_calibration`, `paused`, and `paused_error` (with
    `skip_failed_step=True`) when `tokens_used >= max_tokens_budget` returns 409 without a
    cap bump and succeeds with `max_tokens_budget` or `clear_tokens_budget`."""
    async def body(w: _PlanWorld):
        # 1. `awaiting_calibration`: calibration finishes under cap (3000), slow summary pushes over cap.
        pid_cal = await w.plan(("tag_attributes", {**_TAG_MOOD, "calibration_size": 3}))
        fake_llm.replies += [
            Reply(text=json.dumps({"mood": "bright"}), prompt_tokens=100, completion_tokens=20)
            for _ in range(3)
        ]
        fake_llm.replies.append(
            Reply(text="Calibration summary", prompt_tokens=3000, completion_tokens=500)
        )
        r_cal = await w.post(pid_cal, "approve", max_tokens_budget=2000)
        assert r_cal.status_code == 200, r_cal.text
        await wait_for_job(w.env, r_cal.json()["steps"][0]["job_id"], timeout=30)
        await _wait_for_plan_status(w.env, w.chat, pid_cal, {"awaiting_calibration"})
        await analyst_plan_service.drain_wakeups()

        p_cal = await w.get(pid_cal)
        assert p_cal["status"] == "awaiting_calibration"
        assert p_cal["tokens_used"] >= p_cal["max_tokens_budget"]

        # Plain promote fails with 409.
        r_block = await w.post(pid_cal, "resume", promote_calibration=True)
        assert r_block.status_code == 409 and "budget" in r_block.text.lower()

        # Raising cap in the same request promotes cleanly.
        fake_llm.replies += _mood_replies(60) + [Reply(text="All tagged.")]
        r_prom = await w.post(pid_cal, "resume", promote_calibration=True, max_tokens_budget=50_000)
        assert r_prom.status_code == 200, r_prom.text
        await wait_for_job(w.env, r_prom.json()["steps"][0]["job_id"], timeout=60)
        await _wait_for_plan_status(w.env, w.chat, pid_cal, {"completed"})
        await analyst_plan_service.drain_wakeups()
        assert (await w.get(pid_cal))["status"] == "completed"

        # 2. `paused` at cap: plain resume 409s; raising cap succeeds.
        pid_p = await w.plan(("make_set", {"take": 2}))
        async with w.env.Session() as db:
            pl = await db.get(AnalystPlan, pid_p)
            pl.status = "paused"
            pl.provider_id = w.prov
            pl.model = "fake-vision"
            pl.max_tokens_budget = 500
            pl.privacy_snapshot = dict(ALL_ON)
            await db.commit()
        await chat_runner.record_llm_usage(
            provider_id=w.prov,
            tokens_in=400,
            tokens_out=200,
            estimated=False,
            billed=False,
            source="plan_job",
            chat_id=w.chat,
            plan_id=pid_p,
        )
        assert (await w.post(pid_p, "resume")).status_code == 409
        fake_llm.replies.append(Reply(text="Done after pause cap bump."))
        assert (await w.post(pid_p, "resume", max_tokens_budget=5000)).status_code == 200
        await analyst_plan_service.drain_wakeups()
        assert (await w.get(pid_p))["status"] == "completed"

        # 3. `paused_error` at cap with `skip_failed_step=True`: plain skip 409s; clearing cap succeeds.
        pid_e = await w.plan(
            ("make_set", {"per": "content_group", "take": 1}),
            ("make_set", {"take": 1}),
        )
        fake_llm.replies.append(Reply(text="Error summary", prompt_tokens=800, completion_tokens=100))
        assert (await w.post(pid_e, "approve", max_tokens_budget=500)).status_code == 200
        await _wait_for_plan_status(w.env, w.chat, pid_e, {"paused_error"})
        await analyst_plan_service.drain_wakeups()
        assert (await w.post(pid_e, "resume", skip_failed_step=True)).status_code == 409
        fake_llm.replies.append(Reply(text="Skipped and completed."))
        r_skip = await w.post(pid_e, "resume", skip_failed_step=True, clear_tokens_budget=True)
        assert r_skip.status_code == 200, r_skip.text
        await analyst_plan_service.drain_wakeups()
        done_e = await w.get(pid_e)
        assert done_e["status"] == "completed"
        assert done_e["max_tokens_budget"] is None
        assert [s["status"] for s in done_e["steps"]] == ["skipped", "done"]

    _run_plan_scenario(tmp_path, body, images=62, axis=True)


def test_finding_3_wakeup_pending_on_plan_and_chat_endpoints(fake_llm, tmp_path, monkeypatch):
    """Finding 3: `wakeup_pending` is True on both `/plans/{id}` and `/chats/{id}` while an
    async wakeup (even after `paused_error`) is in flight, and flips False once done."""
    async def body(w: _PlanWorld):
        started = asyncio.Event()
        release = asyncio.Event()
        real_stream = chat_runner.stream_chat

        async def delayed_stream(*args, **kwargs):
            started.set()
            await release.wait()
            return await real_stream(*args, **kwargs)

        monkeypatch.setattr(chat_runner, "stream_chat", delayed_stream)
        fake_llm.replies.append(Reply(text="Delayed error summary arrived."))
        pid = await w.plan(("make_set", {"per": "content_group", "take": 1}))
        assert (await w.post(pid, "approve")).status_code == 200
        await asyncio.wait_for(started.wait(), timeout=5.0)

        plan_now = await w.get(pid)
        assert plan_now["status"] == "paused_error"
        assert plan_now["wakeup_pending"] is True

        chat_now = (await w.env.client.get(f"{API}/chats/{w.chat}")).json()
        attached_plans = [p for m in chat_now["messages"] for p in (m.get("plans") or []) if p["id"] == pid]
        assert len(attached_plans) == 1
        assert attached_plans[0]["wakeup_pending"] is True

        release.set()
        await analyst_plan_service.drain_wakeups()

        plan_done = await w.get(pid)
        assert plan_done["wakeup_pending"] is False
        chat_done = (await w.env.client.get(f"{API}/chats/{w.chat}")).json()
        attached_after = [p for m in chat_done["messages"] for p in (m.get("plans") or []) if p["id"] == pid]
        assert attached_after[0]["wakeup_pending"] is False
        assert any("Delayed error summary arrived." in m["content"] for m in chat_done["messages"])

    _run_plan_scenario(tmp_path, body, vision=False)


def test_decision_c_audit_review_pause_overrides_sync_and_lock(fake_llm, tmp_path):
    """Decision C / Finding 4: `visual_audit` with drops/flags pauses before `backfill_quota`;
    overrides immediately update step `result_json` counts, govern whether backfill skips or
    replaces images, lock once backfill completes/skips (409), and clear pause metadata on
    resume or cancel."""
    async def body(w: _PlanWorld):
        # Case 1: 1 drop -> pauses for review -> override drop to keep -> Plan Card counts update
        # immediately -> resume skips backfill carrying forward parent quota set -> overrides locked!
        fake_llm.replies += [
            Reply(text=json.dumps({"verdict": "drop", "reason": "Artifact"})),
            Reply(text=json.dumps({"verdict": "keep", "reason": "Clean"})),
            Reply(text="Review 1 drop before backfill."),
            Reply(text="Completed with backfill skipped."),
        ]
        pid1 = await w.plan(
            ("solve_quota", {"target_total": 2, "no_dedupe": True, "diversity_weight": 0.0}),
            ("visual_audit", {"audit_goal": "Clean", "from_step": 0, "batch_mode": "1x1"}),
            ("backfill_quota", {"from_step": 0, "audit_step": 1}),
        )
        r1 = await w.post(pid1, "approve")
        assert r1.status_code == 200, r1.text
        await wait_for_job(w.env, r1.json()["steps"][1]["job_id"], timeout=30)
        p1 = await _wait_for_plan_status(w.env, w.chat, pid1, {"paused"})
        await analyst_plan_service.drain_wakeups()

        audit_id1 = p1["steps"][1]["result_json"]["audit_run_id"]
        assert p1["summary_json"]["audit_review_run_id"] == audit_id1
        assert p1["steps"][1]["result_json"]["drop_count"] == 1
        assert p1["steps"][2]["status"] == "pending"

        aud1 = (await w.env.client.get(f"{API}/datasets/{w.ds}/visual-audits/{audit_id1}")).json()
        assert aud1["overrides_locked"] is False
        dropped_id = next(r["image_id"] for r in aud1["results"] if r["effective_verdict"] == "drop")

        ov1 = await w.env.client.post(
            f"{API}/datasets/{w.ds}/visual-audits/{audit_id1}/override",
            json={"image_id": dropped_id, "verdict": "keep"},
        )
        assert ov1.status_code == 200
        assert ov1.json()["drop_count"] == 0 and ov1.json()["keep_count"] == 2

        # Plan Card step result_json updated in the same transaction!
        p1_synced = await w.get(pid1)
        assert p1_synced["steps"][1]["result_json"]["drop_count"] == 0
        assert p1_synced["steps"][1]["result_json"]["keep_count"] == 2

        # Resume -> backfill sees 0 drops -> skipped carrying forward parent set_id!
        assert (await w.post(pid1, "resume")).status_code == 200
        await _wait_for_plan_status(w.env, w.chat, pid1, {"completed"})
        await analyst_plan_service.drain_wakeups()
        p1_done = await w.get(pid1)
        assert p1_done["steps"][2]["status"] == "skipped"
        assert p1_done["steps"][2]["result_json"]["set_id"] == p1_done["steps"][0]["result_json"]["set_id"]
        assert "audit_review_run_id" not in (p1_done.get("summary_json") or {})

        # Locked after skipped backfill too!
        aud1_after = (await w.env.client.get(f"{API}/datasets/{w.ds}/visual-audits/{audit_id1}")).json()
        assert aud1_after["overrides_locked"] is True
        ov_locked = await w.env.client.post(
            f"{API}/datasets/{w.ds}/visual-audits/{audit_id1}/override",
            json={"image_id": dropped_id, "verdict": "drop"},
        )
        assert ov_locked.status_code == 409

        # Case 2: flag_retag (0 drops) -> still pauses for review -> override flag_retag to drop
        # -> resume replaces that image in backfill child set!
        fake_llm.replies += [
            Reply(text=json.dumps({"verdict": "flag_retag", "reason": "Borderline"})),
            Reply(text=json.dumps({"verdict": "keep", "reason": "Sharp"})),
            Reply(text="Review 1 flagged image."),
            Reply(text="Backfilled flagged image."),
        ]
        pid2 = await w.plan(
            ("solve_quota", {"target_total": 2, "no_dedupe": True, "diversity_weight": 0.0}),
            ("visual_audit", {"audit_goal": "Clean", "from_step": 0, "batch_mode": "1x1"}),
            ("backfill_quota", {"from_step": 0, "audit_step": 1}),
        )
        r2 = await w.post(pid2, "approve")
        await wait_for_job(w.env, r2.json()["steps"][1]["job_id"], timeout=30)
        p2 = await _wait_for_plan_status(w.env, w.chat, pid2, {"paused"})
        await analyst_plan_service.drain_wakeups()
        audit_id2 = p2["steps"][1]["result_json"]["audit_run_id"]
        aud2 = (await w.env.client.get(f"{API}/datasets/{w.ds}/visual-audits/{audit_id2}")).json()
        flagged_id = next(r["image_id"] for r in aud2["results"] if r["effective_verdict"] == "flag_retag")

        ov2 = await w.env.client.post(
            f"{API}/datasets/{w.ds}/visual-audits/{audit_id2}/override",
            json={"image_id": flagged_id, "verdict": "drop"},
        )
        assert ov2.status_code == 200
        assert (await w.get(pid2))["steps"][1]["result_json"]["drop_count"] == 1

        assert (await w.post(pid2, "resume")).status_code == 200
        await _wait_for_plan_status(w.env, w.chat, pid2, {"completed"})
        await analyst_plan_service.drain_wakeups()
        p2_done = await w.get(pid2)
        assert p2_done["steps"][2]["status"] == "done"
        assert p2_done["steps"][2]["result_json"]["dropped_count"] == 1
        child_set_id = p2_done["steps"][2]["result_json"]["set_id"]
        async with w.env.Session() as db:
            kept_ids = list(
                (
                    await db.execute(
                        select(ChatImageSetMember.image_id).where(
                            ChatImageSetMember.set_id == child_set_id,
                            ChatImageSetMember.part == "keep",
                        )
                    )
                ).scalars().all()
            )
        assert flagged_id not in kept_ids and len(kept_ids) == 2

        # Case 3: cancelling from audit_review clears audit_review_run_id.
        fake_llm.replies += [
            Reply(text=json.dumps({"verdict": "drop", "reason": "Bad"})),
            Reply(text=json.dumps({"verdict": "keep", "reason": "Ok"})),
            Reply(text="Review before cancel."),
        ]
        pid3 = await w.plan(
            ("solve_quota", {"target_total": 2, "no_dedupe": True, "diversity_weight": 0.0}),
            ("visual_audit", {"audit_goal": "Clean", "from_step": 0, "batch_mode": "1x1"}),
            ("backfill_quota", {"from_step": 0, "audit_step": 1}),
        )
        r3 = await w.post(pid3, "approve")
        await wait_for_job(w.env, r3.json()["steps"][1]["job_id"], timeout=30)
        await _wait_for_plan_status(w.env, w.chat, pid3, {"paused"})
        await analyst_plan_service.drain_wakeups()
        c3 = await w.post(pid3, "cancel")
        assert c3.status_code == 200
        assert "audit_review_run_id" not in (c3.json().get("summary_json") or {})

    _run_plan_scenario(tmp_path, body)


def test_decision_d_pause_lets_step_finish_holds_busy_and_resume_reattaches(fake_llm, tmp_path):
    """Pause while a job runs cooperatively cancels the active job, retains `dataset_busy`
    until the in-flight batch settles (blocking a second plan and refusing Resume with 409
    while stopping), releases `dataset_busy` once paused, and resumes cleanly from saved
    progress without skipping step 0; Cancel still stops immediately."""
    async def body(w: _PlanWorld):
        # 1. Pause while step 0 (tag_attributes) is deterministically held mid-batch.
        entered1, release1 = asyncio.Event(), asyncio.Event()
        fake_llm.replies += [
            Reply(text=json.dumps({"mood": "bright"}), on_enter=entered1, gate=release1),
            *_mood_replies(7),
            Reply(text="Done after resume."),
        ]
        pid1 = await w.plan(("tag_attributes", _TAG_MOOD), ("make_set", {"take": 2}))
        pid2 = await w.plan(("make_set", {"take": 1}))

        app1 = await w.post(pid1, "approve")
        assert app1.status_code == 200, app1.text
        job1 = app1.json()["steps"][0]["job_id"]

        try:
            await asyncio.wait_for(entered1.wait(), timeout=10.0)

            # Pause while step 0 is running -> requests cancel, keeps dataset_busy & blocks pid2!
            p_resp = await w.post(pid1, "pause")
            assert p_resp.status_code == 200
            assert p_resp.json()["status"] == "paused"
            assert "current batch" in (p_resp.json()["pause_reason"] or "").lower()
            assert dataset_busy.has_plan_busy(w.ds, pid1)

            r_other = await w.post(pid2, "approve")
            assert r_other.status_code == 409
        finally:
            release1.set()

        # Wait for step 0's job (and post-terminal hook) to settle -> stays paused,
        # does NOT run step 1 (`make_set`), and NOW releases dataset_busy.
        j1_final = await wait_for_job(w.env, job1, timeout=30)
        assert j1_final["status"] in ("cancelled", "completed")
        p_settled = await w.get(pid1)
        assert p_settled["status"] == "paused"
        assert p_settled["steps"][0]["status"] in ("cancelled", "done")
        assert p_settled["steps"][1]["status"] == "pending"
        assert "paused by user" in (p_settled["pause_reason"] or "").lower()
        assert not dataset_busy.has_plan_busy(w.ds, pid1)

        # Resume picks up any remaining images in step 0, then runs step 1 and completes.
        res1 = await w.post(pid1, "resume")
        assert res1.status_code == 200, res1.text
        await _wait_for_plan_status(w.env, w.chat, pid1, {"completed"}, timeout=30)
        await analyst_plan_service.drain_wakeups()
        p_done = await w.get(pid1)
        assert p_done["status"] == "completed"
        assert [s["status"] for s in p_done["steps"]] == ["done", "done"]

        # 2. Resume while a paused job is still stopping its in-flight batch returns 409,
        # and once settled Resume completes the plan cleanly.
        entered3, release3 = asyncio.Event(), asyncio.Event()
        fake_llm.replies.clear()
        fake_llm.replies += [
            Reply(text=json.dumps({"mood": "bright"}), on_enter=entered3, gate=release3),
            *_mood_replies(7),
            Reply(text="Resumed cleanly."),
        ]
        pid3 = await w.plan(
            ("tag_attributes", {**_TAG_MOOD, "overwrite_fresh": True}),
            ("make_set", {"take": 1}),
        )
        app3 = await w.post(pid3, "approve")
        job3 = app3.json()["steps"][0]["job_id"]
        try:
            await asyncio.wait_for(entered3.wait(), timeout=10.0)
            p3 = await w.post(pid3, "pause")
            assert p3.status_code == 200
            assert "current batch" in (p3.json()["pause_reason"] or "").lower()
            r_early = await w.post(pid3, "resume")
            assert r_early.status_code == 409, r_early.text
            assert "stopping the current batch" in r_early.text.lower()
        finally:
            release3.set()
        await wait_for_job(w.env, job3, timeout=30)
        fake_llm.replies.clear()
        fake_llm.replies += _mood_replies(8) + [Reply(text="Resumed cleanly.")]
        res3 = await w.post(pid3, "resume")
        assert res3.status_code == 200, res3.text
        await _wait_for_plan_status(w.env, w.chat, pid3, {"completed"}, timeout=30)
        await analyst_plan_service.drain_wakeups()
        assert (await w.get(pid3))["status"] == "completed"

        # 3. Cancel stops the running job immediately and releases busy.
        entered4, release4 = asyncio.Event(), asyncio.Event()
        fake_llm.replies.clear()
        fake_llm.replies += [
            Reply(text=json.dumps({"mood": "bright"}), on_enter=entered4, gate=release4),
            *_mood_replies(3),
        ]
        pid4 = await w.plan(
            ("tag_attributes", {**_TAG_MOOD, "overwrite_fresh": True}),
            ("make_set", {"take": 1}),
        )
        app4 = await w.post(pid4, "approve")
        job4 = app4.json()["steps"][0]["job_id"]
        try:
            await asyncio.wait_for(entered4.wait(), timeout=10.0)
            c4 = await w.post(pid4, "cancel")
            assert c4.status_code == 200
            assert c4.json()["status"] == "cancelled"
            assert not dataset_busy.has_plan_busy(w.ds, pid4)
        finally:
            release4.set()
        j4_final = await wait_for_job(w.env, job4, timeout=30)
        assert j4_final["status"] in ("cancelled", "completed")

    _run_plan_scenario(tmp_path, body, axis=True)


def test_finding_7_skip_failed_step_excludes_skipped_step_from_drift(fake_llm, tmp_path, monkeypatch):
    """Finding 7: `resume_plan(..., skip_failed_step=True)` excludes the failed step being
    skipped from `compute_plan_drift` so turning off Tier 1 in Settings does not block skipping
    a failed Tier 1 step when only Tier 0 steps remain."""
    async def boom(*_a, **_k):
        raise RuntimeError("transient edit failure")

    async def body(w: _PlanWorld):
        monkeypatch.setattr(analyst_actions, "execute_plan_tier1_action", boom)
        fake_llm.replies += [Reply(text="Step 0 failed."), Reply(text="Skipped and finished.")]
        pid = await w.plan(
            ("apply_action", _LABEL_ALL),
            ("make_set", {"take": 2}),
        )
        assert (await w.post(pid, "approve", allow_tier1=True)).status_code == 200
        await _wait_for_plan_status(w.env, w.chat, pid, {"paused_error"})
        await analyst_plan_service.drain_wakeups()

        # Turn Tier 1 OFF in Settings while the plan is in `paused_error`.
        await w.settings(analyst_plan_allow_tier1=False)

        # Retrying the failed Tier 1 step is still blocked by drift (409).
        r_retry = await w.post(pid, "resume", skip_failed_step=False)
        assert r_retry.status_code == 409 and "drift" in r_retry.text.lower()

        # Skipping the failed Tier 1 step succeeds because no remaining step is Tier 1!
        r_skip = await w.post(pid, "resume", skip_failed_step=True)
        assert r_skip.status_code == 200, r_skip.text
        await _wait_for_plan_status(w.env, w.chat, pid, {"completed"})
        await analyst_plan_service.drain_wakeups()
        done = await w.get(pid)
        assert done["status"] == "completed"
        assert [s["status"] for s in done["steps"]] == ["skipped", "done"]

    _run_plan_scenario(tmp_path, body, vision=False)


def test_finding_8_server_authored_step_details_on_plan_and_chat(fake_llm, tmp_path):
    """Finding 8: `details` on serialized steps (both `/plans/{id}` and `/chats/{id}`) reflects
    exact `params_json` (action, arg, arg2, scope, audit goal, quota constraints) rather than
    the model's free-text `title`."""
    async def body(w: _PlanWorld):
        pid = await w.plan(
            ("make_set", {"take": 3, "random": True}),
            (
                "solve_quota",
                {
                    "target_total": 2,
                    "constraints": [{"axis": "mood", "value": "bright", "min_count": 1, "max_percent": 75}],
                    "balance_axes": ["mood"],
                    "from_step": 0,
                },
            ),
            ("visual_audit", {"audit_goal": "Drop blurry watermarks", "from_step": 1, "batch_mode": "1x1"}),
            ("apply_action", {"action": "replace_text", "arg": "cat", "arg2": "dog", "scope": "all"}),
            ("apply_action", {"action": "set_threshold", "arg": "blur_threshold", "arg2": "120"}),
        )
        p_plan = await w.get(pid)
        chat_detail = (await w.env.client.get(f"{API}/chats/{w.chat}")).json()
        p_chat = next(p for m in chat_detail["messages"] for p in (m.get("plans") or []) if p["id"] == pid)

        for src in (p_plan, p_chat):
            d0 = "\n".join(src["steps"][0]["details"])
            assert "take 3" in d0 and "random order" in d0
            d1 = "\n".join(src["steps"][1]["details"])
            assert "2 images" in d1 and "mood=bright" in d1 and ">= 1" in d1 and "<= 75%" in d1 and "Step 1" in d1
            d2 = "\n".join(src["steps"][2]["details"])
            assert "Drop blurry watermarks" in d2 and "Step 2" in d2 and "1x1" in d2
            d3 = "\n".join(src["steps"][3]["details"])
            assert "replace_text" in d3 and '"cat"' in d3 and '"dog"' in d3 and "entire dataset" in d3
            d4 = "\n".join(src["steps"][4]["details"])
            assert "set_threshold" in d4 and "blur_threshold" in d4 and "120" in d4

    _run_plan_scenario(tmp_path, body, vision=False, axis=True)


def test_finding_12_daily_billed_budget_resume_checks_upfront_and_preserves_plan_cap(fake_llm, tmp_path):
    """Finding 12: when paused on the daily billed cap, resuming while the daily cap is still
    exhausted returns 409 naming `Settings -> Analyst`; once raised, plain resume `{}` succeeds
    and preserves `plan.max_tokens_budget`."""
    async def body(w: _PlanWorld):
        await _enable_vision_provider(w.env, w.prov, "fake-vision", billed=True)
        await w.settings(analyst_daily_budget_tokens=1000)

        pid = await w.plan(("tag_attributes", _TAG_MOOD))
        # First call burns 1,200 tokens -> exceeds daily cap (1,000) while staying well under plan cap (50,000).
        fake_llm.replies += [
            Reply(text=json.dumps({"mood": "bright"}), prompt_tokens=1000, completion_tokens=200),
            Reply(text=json.dumps({"mood": "dark"}), prompt_tokens=100, completion_tokens=20),
            Reply(text=json.dumps({"mood": "bright"}), prompt_tokens=100, completion_tokens=20),
            Reply(text=json.dumps({"mood": "dark"}), prompt_tokens=100, completion_tokens=20),
            Reply(text="Finished after raising daily cap."),
        ]
        r = await w.post(pid, "approve", max_tokens_budget=50_000)
        assert r.status_code == 200, r.text
        await wait_for_job(w.env, r.json()["steps"][0]["job_id"], timeout=30)
        pb = await _wait_for_plan_status(w.env, w.chat, pid, {"paused_budget"})
        assert pb["status"] == "paused_budget"
        assert pb["tokens_used"] < pb["max_tokens_budget"]

        # Resuming while daily cap is still exhausted fails upfront with 409 naming Settings -> Analyst.
        r_still_blocked = await w.post(pid, "resume")
        assert r_still_blocked.status_code == 409
        assert "Settings -> Analyst" in r_still_blocked.text

        # Raise daily cap in Settings -> plain resume `{}` succeeds and preserves plan's own cap!
        await w.settings(analyst_daily_budget_tokens=100_000)
        r_ok = await w.post(pid, "resume")
        assert r_ok.status_code == 200, r_ok.text
        assert r_ok.json()["max_tokens_budget"] == 50_000
        await wait_for_job(w.env, r_ok.json()["steps"][0]["job_id"], timeout=30)
        await _wait_for_plan_status(w.env, w.chat, pid, {"completed"})
        await analyst_plan_service.drain_wakeups()
        done = await w.get(pid)
        assert done["status"] == "completed"
        assert done["max_tokens_budget"] == 50_000

    _run_plan_scenario(tmp_path, body, axis=True)


def test_dry_run_estimates_honor_filter_number_and_make_set_filters(tmp_path):
    """Dry-run image/token estimates and calibration warnings must reflect `filter_number`
    and filtered `make_set` steps rather than defaulting to whole-dataset `total_images`."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, prov, chat_id = await _setup(env, probe=False, captions=False, privacy=ALL_ON)
            await _enable_vision_provider(env, prov, "fake-vision", billed=True)

            # `_setup(..., captions=False)` creates 2 uncaptioned images; add 68 more so
            # the dataset has 70 total (> CALIBRATION_AUTO_THRESHOLD=60): 10 captioned, 60 uncaptioned.
            async with env.Session() as db:
                for i in range(68):
                    db.add(Image(
                        dataset_id=ds["id"],
                        filename=f"f_{i:03d}.png",
                        file_path=f"/fake/f_{i:03d}.png",
                        subfolder="sub_a" if i < 65 else "sub_b",
                        width=512,
                        height=512,
                        caption_text=f"caption {i}" if i < 10 else "",
                        clip_embedding=_vec(i + 1),
                    ))
                await db.commit()

                await attribute_service.create_axis(
                    db,
                    ds["id"],
                    key="mood",
                    display_name="Mood",
                    kind="single",
                    allowed_values=[{"key": "bright"}, {"key": "dark"}],
                )
                f_captioned = await analyst_refs.number_filter(db, chat_id, {"captioned": True})
                f_uncaptioned = await analyst_refs.number_filter(db, chat_id, {"captioned": False})
                f_sub_a = await analyst_refs.number_filter(db, chat_id, {"subfolder": "sub_a"})
                f_empty = await analyst_refs.number_filter(db, chat_id, {"search": "no_match_xyz"})
                await db.commit()

                ds_row = await db.get(Dataset, ds["id"])
                chat_row = await db.get(Chat, chat_id)
                prov_row = await db.get(OpenAIProvider, prov["id"])
                assert ds_row is not None and chat_row is not None and prov_row is not None

                # 1. `tag_attributes` scoped to 10 captioned images via `filter_number`:
                #    estimates 10 images (not 70) and does NOT trigger >60 calibration warning.
                res_filtered = await analyst_plan_service.validate_and_dry_run_plan(
                    db,
                    ds_row,
                    chat_row,
                    {
                        "title": "Tag captioned only",
                        "goal": "Tag only captioned images",
                        "steps": [
                            {
                                "kind": "tag_attributes",
                                "title": "Tag mood on captioned",
                                "params": {"axes": ["mood"], "filter_number": f_captioned},
                            },
                            {
                                "kind": "visual_audit",
                                "title": "Audit captioned",
                                "params": {
                                    "audit_goal": "Check quality",
                                    "filter_number": f_captioned,
                                    "batch_mode": "1x1",
                                },
                            },
                        ],
                    },
                    ALL_ON,
                )
                assert res_filtered.error is None and res_filtered.draft is not None
                st_tag = res_filtered.draft["steps"][0]
                st_aud = res_filtered.draft["steps"][1]
                assert st_tag["estimate"]["images"] == 10
                assert st_aud["estimate"]["images"] == 10
                expected_tag_toks = analyst_plan_service._estimate_vision_step_tokens(
                    prov_row, "fake-vision", 10, n_axes=1, task="attributes", batch_mode="auto"
                )
                expected_aud_toks = analyst_plan_service._estimate_vision_step_tokens(
                    prov_row, "fake-vision", 10, n_axes=1, task="visual_audit", batch_mode="1x1"
                )
                assert st_tag["estimate"]["tokens"] == expected_tag_toks
                assert st_aud["estimate"]["tokens"] == expected_aud_toks
                assert res_filtered.draft["estimated_tokens"] == expected_tag_toks + expected_aud_toks
                assert not any("calibration first" in w for w in res_filtered.warnings)

                # Compare against unscoped plan (70 images) — must warn about calibration and estimate 70.
                res_all = await analyst_plan_service.validate_and_dry_run_plan(
                    db,
                    ds_row,
                    chat_row,
                    {
                        "title": "Tag all",
                        "goal": "Tag whole dataset",
                        "steps": [
                            {"kind": "tag_attributes", "title": "Tag mood all", "params": {"axes": ["mood"]}},
                        ],
                    },
                    ALL_ON,
                )
                assert res_all.error is None and res_all.draft is not None
                assert res_all.draft["steps"][0]["estimate"]["images"] == 70
                assert any("targets ~70 images" in w for w in res_all.warnings)

                # Filtered >60 subset (65 of 70): calibration warning quotes 65, not 70.
                res_65 = await analyst_plan_service.validate_and_dry_run_plan(
                    db,
                    ds_row,
                    chat_row,
                    {
                        "title": "Tag sub_a",
                        "goal": "Tag subfolder A",
                        "steps": [
                            {
                                "kind": "tag_attributes",
                                "title": "Tag mood sub_a",
                                "params": {"axes": ["mood"], "filter_number": f_sub_a},
                            },
                        ],
                    },
                    ALL_ON,
                )
                assert res_65.error is None and res_65.draft is not None
                assert res_65.draft["steps"][0]["estimate"]["images"] == 65
                assert any("targets ~65 images" in w for w in res_65.warnings)

                # 2. `make_set` with `all_of` / `none_of` / `take_percent` propagates filtered
                #    counts to downstream `tag_attributes(from_step=...)`, and empty filters
                #    estimate 0 on `solve_quota` / `apply_action`.
                res_chain = await analyst_plan_service.validate_and_dry_run_plan(
                    db,
                    ds_row,
                    chat_row,
                    {
                        "title": "Filtered set chain",
                        "goal": "Chain make_set filters into tagger and quota",
                        "steps": [
                            {
                                "kind": "make_set",
                                "title": "Captioned only",
                                "params": {"all_of": [f_captioned]},
                            },
                            {
                                "kind": "tag_attributes",
                                "title": "Tag set",
                                "params": {"axes": ["mood"], "from_step": 0},
                            },
                            {
                                "kind": "make_set",
                                "title": "Half of uncaptioned",
                                "params": {"none_of": [f_captioned], "take_percent": 50.0},
                            },
                            {
                                "kind": "make_set",
                                "title": "Per-folder slice preserves pool bound",
                                "params": {"all_of": [f_uncaptioned], "take": 2, "per": "folder"},
                            },
                            {
                                "kind": "solve_quota",
                                "title": "Empty quota",
                                "params": {
                                    "target_total": 25,
                                    "filter_number": f_empty,
                                    "no_dedupe": True,
                                    "diversity_weight": 0.0,
                                },
                            },
                            {
                                "kind": "apply_action",
                                "title": "Label captioned",
                                "params": {
                                    "action": "add_label",
                                    "arg": "captioned-ok",
                                    "filter_number": f_captioned,
                                },
                            },
                        ],
                    },
                    ALL_ON,
                )
                assert res_chain.error is None and res_chain.draft is not None
                est_counts = [s["estimate"]["images"] for s in res_chain.draft["steps"]]
                assert est_counts == [10, 10, 30, 60, 0, 10]
                assert res_chain.draft["steps"][1]["estimate"]["tokens"] == expected_tag_toks
                assert not any("calibration first" in w for w in res_chain.warnings)

    run(scenario())
