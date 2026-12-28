"""Tests for M13 Phase 4 PR 2: `propose_plan`, Plan-and-Run executor, calibration
extrapolation, Tier 1 double opt-in + Undo + snapshot, drift guards, budgets, and async wakeups."""
from __future__ import annotations

import asyncio
import json

import numpy as np
from sqlalchemy import select

from backend.models import (
    AnalystPlan,
    Chat,
    ChatActionChange,
    ChatMessage,
    Image,
    ImageLabel,
    LlmUsage,
    OpenAIProvider,
)
from backend.schemas.chat import PRIVACY_CATEGORIES
from backend.services import (
    analyst_context,
    analyst_plan_service,
    analyst_tools,
    chat_runner,
    dataset_busy,
)
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image, wait_for_job
from backend.tests.fake_llm import Reply, ToolCall
from backend.tests.test_chat_send import _send
from backend.tests.test_chat_tools import _setup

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
        await asyncio.sleep(0.05)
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


def test_propose_plan_validation_vram_clip_privacy_and_tier_rules(tmp_path):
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


def test_commit_bound_draft_staging_and_tool_digest(fake_llm, tmp_path):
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


def test_full_tier0_chain_audit_backfill_and_kv_cache_wakeup(fake_llm, tmp_path):
    """End-to-end Tier 0 plan: ensure_scores (skipped since already scored) -> create_axes ->
    tag_attributes (<=60 runs full) -> solve_quota -> visual_audit -> backfill_quota (immutable
    child set) -> async completion wakeup preserving exact system prompt & tool specs."""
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
            #    - 1 async completion wakeup reply
            for i in range(6):
                val = "character" if i < 4 else "scenery"
                fake_llm.replies.append(Reply(text=json.dumps({"category": val})))
            fake_llm.replies += [
                Reply(text=json.dumps({"verdict": "drop", "reason": "Blurry edges"})),
                Reply(text=json.dumps({"verdict": "keep", "reason": "Sharp and clean"})),
                Reply(text=json.dumps({"verdict": "keep", "reason": "Good framing"})),
                Reply(text="All steps finished! Here is your final backfilled set."),
            ]

            app_r = await env.client.post(f"{API}/chats/{chat_id}/plans/{plan_id}/approve", json={})
            assert app_r.status_code == 200, app_r.text
            assert app_r.json()["status"] == "running"

            # Wait for tag_attributes job, then visual_audit job, then async wakeup.
            step2_job = app_r.json()["steps"][2]["job_id"]
            assert app_r.json()["steps"][0]["status"] == "skipped"  # already scored!
            assert app_r.json()["steps"][1]["status"] == "done"     # create_axes
            assert step2_job is not None
            await wait_for_job(env, step2_job, timeout=30)

            # Wait briefly for visual_audit job to be enqueued and complete.
            audit_job = None
            for _ in range(50):
                p_now = (await env.client.get(f"{API}/chats/{chat_id}/plans/{plan_id}")).json()
                audit_job = p_now["steps"][4]["job_id"]
                if audit_job:
                    break
                await asyncio.sleep(0.05)
            assert audit_job is not None
            await wait_for_job(env, audit_job, timeout=30)
            await _wait_for_plan_status(env, chat_id, plan_id, {"completed", "waking"})
            await analyst_plan_service.drain_wakeups()

            final_plan = (await env.client.get(f"{API}/chats/{chat_id}/plans/{plan_id}")).json()
            assert final_plan["status"] == "completed", final_plan
            assert not dataset_busy.has_plan_busy(ds["id"], plan_id)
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

            # Visual audit REST inspection + verdict override.
            audit_run_id = final_plan["steps"][4]["result_json"]["audit_run_id"]
            aud_get = await env.client.get(f"{API}/datasets/{ds['id']}/visual-audits/{audit_run_id}")
            assert aud_get.status_code == 200
            aud_data = aud_get.json()
            assert aud_data["drop_count"] == 1 and aud_data["keep_count"] == 2
            dropped_item = next(r for r in aud_data["results"] if r["effective_verdict"] == "drop")
            ov = await env.client.post(
                f"{API}/datasets/{ds['id']}/visual-audits/{audit_run_id}/override",
                json={"image_id": dropped_item["image_id"], "verdict": "keep"},
            )
            assert ov.status_code == 200
            assert ov.json()["drop_count"] == 0 and ov.json()["keep_count"] == 3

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


def test_zero_drop_audit_skips_backfill_and_wakeup_handles_active_chat(fake_llm, tmp_path):
    """When visual_audit drops 0 images, the following backfill_quota step is automatically
    skipped; and a wakeup running when an interactive turn is active never collides on seq."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds, prov, chat_id = await _setup(env, privacy=ALL_ON)
            await _enable_vision_provider(env, prov, "fake-vision")
            await _seed_clip_and_scores(env, ds["id"], 4)

            async with env.Session() as db:
                from backend.services import attribute_service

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

            # Test wakeup concurrency safety when `_starting[chat_id]` is held briefly.
            prev_wait = chat_runner.WAKEUP_WAIT_S
            chat_runner.WAKEUP_WAIT_S = 0.2
            marker = chat_runner._Starting(dataset_id=ds["id"])
            chat_runner._starting[chat_id] = marker
            try:
                async with env.Session() as db:
                    p = await db.get(AnalystPlan, plan_id)
                    p.status = "waking"
                    await db.commit()
                await chat_runner.run_plan_wakeup(
                    plan_id, reason="shortfall", summary_lines=["Shortfall notice"], next_status="running"
                )
                # Deferred cleanly to `paused` without colliding on chat_messages.seq!
                async with env.Session() as db:
                    p2 = await db.get(AnalystPlan, plan_id)
                    assert p2 is not None and p2.status == "paused"
            finally:
                chat_runner._starting.pop(chat_id, None)
                marker.done.set()
                chat_runner.WAKEUP_WAIT_S = prev_wait

    run(scenario())

