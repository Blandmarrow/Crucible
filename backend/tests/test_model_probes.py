"""Tests for `backend/services/model_probes.py`: `POST /providers/{id}/probe-all`,
in-flight coalescing, and check-on-first-use across jobs, analyst plans, and Analyst Chat.
"""
from __future__ import annotations

import asyncio
import json

from sqlalchemy import func, select

from backend.models import ChatMessage, Image, LlmUsage, OpenAIProvider, VisualAuditRun
from backend.schemas.chat import PRIVACY_CATEGORIES
from backend.services import model_probes, visual_audit_service
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image, wait_for_job
from backend.tests.fake_llm import Reply
from backend.tests.test_chat_send import SECRET, _events

ALL_ON = {c: True for c in PRIVACY_CATEGORIES}


async def _create_provider(
    env,
    *,
    name: str = "prov",
    base_url: str = "http://localhost:9/v1",
    default_model: str = "fake-vision",
    max_concurrent: int = 1,
    max_image_px: int = 512,
    billed: bool | None = None,
    send_images: bool | None = None,
) -> dict:
    body: dict = {
        "name": name,
        "base_url": base_url,
        "api_key": SECRET,
        "default_model": default_model,
        "max_concurrent": max_concurrent,
        "max_image_px": max_image_px,
    }
    if billed is not None:
        body["billed"] = billed
    if send_images is not None:
        body["send_images"] = send_images
    r = await env.client.post(f"{API}/providers/", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def test_probe_all_runs_applicable_caches_and_supports_force_and_stale_px(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            # send_images=False -> only tools runs.
            p_text = await _create_provider(env, name="text-only", send_images=False)
            r = await env.client.post(f"{API}/providers/{p_text['id']}/probe-all", json={})
            assert r.status_code == 200, r.text
            out = r.json()
            assert out["tools"]["status"] == "passed"
            assert out["vision"] is None and out["logprobs"] is None

            # send_images=True -> vision, logprobs, and tools all run and pass.
            p_vis = await _create_provider(env, name="local-vis", max_image_px=512)
            r = await env.client.post(f"{API}/providers/{p_vis['id']}/probe-all", json={})
            assert r.status_code == 200, r.text
            out = r.json()
            assert out["tools"]["status"] == "passed"
            assert out["vision"]["status"] == "passed"
            assert out["logprobs"]["status"] == "passed"
            assert out["provider"]["tools_probe"]["fake-vision"]["ok"] is True
            assert out["provider"]["vision_probe"]["fake-vision"]["ok"] is True
            assert out["provider"]["logprobs_probe"]["fake-vision"]["ok"] is True

            # Calling probe-all again without force returns cached outcomes with 0 LLM calls.
            before = len(fake_llm.requests)
            r2 = await env.client.post(f"{API}/providers/{p_vis['id']}/probe-all", json={})
            assert r2.status_code == 200
            out2 = r2.json()
            assert (out2["tools"]["status"], out2["vision"]["status"], out2["logprobs"]["status"]) == (
                "cached", "cached", "cached",
            )
            assert len(fake_llm.requests) == before

            # Changing max_image_px makes a measured vision verdict stale -> probe-all re-measures vision only.
            async with env.Session() as db:
                row = await db.get(OpenAIProvider, p_vis["id"])
                assert row is not None
                vp = dict(row.vision_probe or {})
                vp["fake-vision"] = {**vp["fake-vision"], "image_tokens": 200, "max_image_px": 512}
                row.vision_probe = vp
                await db.commit()
            await env.client.patch(f"{API}/providers/{p_vis['id']}", json={"max_image_px": 1024})
            r3 = await env.client.post(f"{API}/providers/{p_vis['id']}/probe-all", json={})
            assert r3.status_code == 200
            out3 = r3.json()
            assert out3["tools"]["status"] == "cached"
            assert out3["logprobs"]["status"] == "cached"
            assert out3["vision"]["status"] == "passed"

            # force=True re-runs all three.
            r4 = await env.client.post(f"{API}/providers/{p_vis['id']}/probe-all", json={"force": True})
            assert r4.status_code == 200
            out4 = r4.json()
            assert (out4["tools"]["status"], out4["vision"]["status"], out4["logprobs"]["status"]) == (
                "passed", "passed", "passed",
            )

    run(scenario())


def test_probe_all_sequential_short_circuit_and_parallel_and_partial_502(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            # Sequential (max_concurrent=1): vision failure skips logprobs, still runs tools.
            p_seq = await _create_provider(env, name="seq", max_concurrent=1)
            fake_llm.replies.append(Reply(text="purple banana"))  # fails vision
            r = await env.client.post(f"{API}/providers/{p_seq['id']}/probe-all", json={})
            assert r.status_code == 200, r.text
            out = r.json()
            assert out["vision"]["status"] == "failed"
            assert out["logprobs"]["status"] == "skipped"
            assert out["tools"]["status"] == "passed"
            assert out["provider"]["vision_probe"]["fake-vision"]["ok"] is False
            assert "fake-vision" not in out["provider"]["logprobs_probe"]

            # Parallel (max_concurrent=3): all three succeed and persist without losing writes.
            p_par = await _create_provider(env, name="par", max_concurrent=3)
            r_par = await env.client.post(f"{API}/providers/{p_par['id']}/probe-all", json={})
            assert r_par.status_code == 200, r_par.text
            out_par = r_par.json()
            assert (out_par["tools"]["status"], out_par["vision"]["status"], out_par["logprobs"]["status"]) == (
                "passed", "passed", "passed",
            )

            # Partial inconclusive (500 -> 502 on vision) preserves passing logprobs and tools.
            p_part = await _create_provider(env, name="partial", max_concurrent=1)
            fake_llm.replies.append(Reply(status=500, error={"error": {"message": "transient"}}))
            r_part = await env.client.post(f"{API}/providers/{p_part['id']}/probe-all", json={})
            assert r_part.status_code == 200, r_part.text
            out_part = r_part.json()
            assert out_part["vision"]["status"] == "inconclusive" and out_part["vision"]["error"]
            assert out_part["logprobs"]["status"] == "passed"
            assert out_part["tools"]["status"] == "passed"

    run(scenario())


def test_probe_all_billed_budget_guard_and_coalescing(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            await env.client.patch(f"{API}/settings/thresholds", json={"analyst_daily_budget_tokens": 1000})
            paid = await _create_provider(env, name="paid", billed=True, send_images=True)
            before = len(fake_llm.requests)
            r = await env.client.post(f"{API}/providers/{paid['id']}/probe-all", json={})
            assert r.status_code == 409 and "daily budget" in r.json()["detail"]
            assert len(fake_llm.requests) == before

            # Coalescing: two concurrent _run_single_probe calls share one probe execution.
            free = await _create_provider(env, name="coalesce")
            start_n = len(fake_llm.requests)
            res_a, res_b = await asyncio.gather(
                model_probes._run_single_probe(free["id"], "fake-vision", "tools"),
                model_probes._run_single_probe(free["id"], "fake-vision", "tools"),
            )
            assert res_a.ok is True and res_b.ok is True
            # Exactly 2 LLM calls (one tool round-trip), not 4.
            assert len(fake_llm.requests) - start_n == 2

    run(scenario())


def test_jobs_auto_probe_on_first_use_and_fail_cleanly(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("auto-jobs")
            img = await upload_image(env, ds["id"], name="a.png", data=png_bytes((220, 20, 20)))
            await env.client.put(f"{API}/captions/image/{img['id']}", json={"caption_text": "a red square"})

            # 1) Caption check on a fresh unchecked provider auto-probes vision + logprobs and succeeds.
            p1 = await _create_provider(env, name="cc-fresh")
            r = await env.client.post(f"{API}/captioning/check", json={
                "dataset_id": ds["id"], "provider_id": p1["id"], "model": "fake-vision",
            })
            assert r.status_code == 200, r.text
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "completed", job
            provs = (await env.client.get(f"{API}/providers/")).json()
            p1_after = next(x for x in provs if x["id"] == p1["id"])
            assert p1_after["vision_probe"]["fake-vision"]["ok"] is True
            assert p1_after["logprobs_probe"]["fake-vision"]["ok"] is True

            # 2) Look-for on a fresh provider whose vision check FAILS stores ok=False and fails cleanly
            # without sending any dataset image; a subsequent start gets immediate 409.
            p2 = await _create_provider(env, name="lf-fail")
            fake_llm.replies.append(Reply(text="purple banana"))  # fails Step-0 vision probe
            r_lf = await env.client.post(f"{API}/look-for/runs", json={
                "dataset_id": ds["id"], "provider_id": p2["id"], "model": "fake-vision", "phrase": "red",
            })
            assert r_lf.status_code == 200, r_lf.text
            lf_job = await wait_for_job(env, r_lf.json()["job_id"])
            assert lf_job["status"] == "failed" and "vision check" in (lf_job.get("error_msg") or "").lower()
            r_lf2 = await env.client.post(f"{API}/look-for/runs", json={
                "dataset_id": ds["id"], "provider_id": p2["id"], "model": "fake-vision", "phrase": "red",
            })
            assert r_lf2.status_code == 409 and "failed" in r_lf2.json()["detail"].lower()

            # 3) Visual audit on a fresh unchecked provider accepts start (preserving batch_mode='auto'),
            # auto-probes vision at Step 0, resolves batch_mode, and completes.
            p3 = await _create_provider(env, name="va-fresh")
            async with env.Session() as db:
                va_res = await visual_audit_service.start_run(
                    db, ds["id"], provider_id=p3["id"], model="fake-vision",
                    audit_goal="Keep clean images", image_ids=[img["id"]], batch_mode="auto",
                )
            assert va_res["job_id"] is not None
            va_job = await wait_for_job(env, va_res["job_id"])
            assert va_job["status"] == "completed", va_job
            async with env.Session() as db:
                p3_row = await db.get(OpenAIProvider, p3["id"])
                assert p3_row is not None and p3_row.vision_probe["fake-vision"]["ok"] is True

    run(scenario())


def test_chat_auto_probes_tools_and_vision_respecting_privacy_and_failures(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("auto-chat")
            img = await upload_image(env, ds["id"], name="red.png", data=png_bytes((220, 20, 20)))

            # 1) Local fresh provider (send_images=True, Images privacy=True):
            # first message with an attached image auto-probes BOTH tools and vision,
            # emits status updates via waiting_for_slot, and sends the image + tools on turn 1.
            p_local = await _create_provider(env, name="chat-local")
            chat_id = (await env.client.post(
                f"{API}/datasets/{ds['id']}/chats", json={"provider_id": p_local["id"]},
            )).json()["id"]
            r = await env.client.post(
                f"{API}/chats/{chat_id}/messages",
                json={"content": "What do you see?", "image_ids": [img["id"]]},
            )
            assert r.status_code == 200, r.text
            events = _events(r.text)
            assert events[-1][0] == "done" and events[-1][1]["status"] == "complete"
            waits = [d["reason"] for e, d in events if e == "waiting_for_slot" and d.get("reason")]
            assert any("Checking tool support" in w for w in waits)
            assert any("Checking vision support" in w for w in waits)
            # Both probes stored and turn 1 carried the image + tools.
            async with env.Session() as db:
                row = await db.get(OpenAIProvider, p_local["id"])
                assert row.tools_probe["fake-vision"]["ok"] is True
                assert row.vision_probe["fake-vision"]["ok"] is True
            detail = (await env.client.get(f"{API}/chats/{chat_id}")).json()
            manifest = detail["messages"][-1]["context_manifest"]
            assert manifest["tools_offered"]
            assert manifest["images_sent"] == [1]

            # 2) Billed provider with default privacy (Images=False, send_images=False):
            # auto-probes tools ONLY — never runs vision_probe.
            p_billed = await _create_provider(
                env, name="chat-billed", base_url="https://api.example.com/v1", billed=True,
            )
            chat_b = (await env.client.post(
                f"{API}/datasets/{ds['id']}/chats", json={"provider_id": p_billed["id"]},
            )).json()["id"]
            r_b = await env.client.post(f"{API}/chats/{chat_b}/messages", json={"content": "Hi"})
            assert r_b.status_code == 200, r_b.text
            assert _events(r_b.text)[-1][1]["status"] == "complete"
            async with env.Session() as db:
                row_b = await db.get(OpenAIProvider, p_billed["id"])
                assert row_b.tools_probe["fake-vision"]["ok"] is True
                assert not row_b.vision_probe

            # 3) Inconclusive tool probe (500) degrades cleanly: stores nothing and still answers chat.
            p_err = await _create_provider(env, name="chat-500", send_images=False)
            chat_e = (await env.client.post(
                f"{API}/datasets/{ds['id']}/chats", json={"provider_id": p_err["id"]},
            )).json()["id"]
            fake_llm.replies.append(Reply(status=500, error={"error": {"message": "blip"}}))
            r_e = await env.client.post(f"{API}/chats/{chat_e}/messages", json={"content": "Hello"})
            assert r_e.status_code == 200, r_e.text
            assert _events(r_e.text)[-1][1]["status"] == "complete"
            async with env.Session() as db:
                row_e = await db.get(OpenAIProvider, p_err["id"])
                assert not row_e.tools_probe

            # 4) Verify dataset images were untouched by probes.
            async with env.Session() as db:
                assert len((await db.execute(select(Image).where(Image.dataset_id == ds["id"]))).scalars().all()) == 1

    run(scenario())


def test_chat_auto_probe_preserves_attached_filter_and_enforces_post_probe_budget(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("auto-filter-budget")
            await upload_image(env, ds["id"], name="a.png", data=png_bytes((220, 20, 20)))

            # 1) Attached gallery filter is formatted as a live filter (not "earlier") on
            # an auto-probed turn because deferred build_context excludes the placeholder reply.
            p_local = await _create_provider(env, name="flt-local", send_images=False)
            chat_id = (await env.client.post(
                f"{API}/datasets/{ds['id']}/chats", json={"provider_id": p_local["id"]},
            )).json()["id"]
            r = await env.client.post(
                f"{API}/chats/{chat_id}/messages",
                json={"content": "Inspect filter", "filter_spec": {"captioned": False}},
            )
            assert r.status_code == 200, r.text
            assert _events(r.text)[-1][1]["status"] == "complete"
            chat_reqs = [
                q["json"] for q in fake_llm.requests
                if q["path"].endswith("/chat/completions")
                and (q["json"].get("messages") or [{}])[0].get("role") == "system"
            ]
            last_user = str(chat_reqs[-1]["messages"][-1]["content"])
            assert "Attached filter: [[filter:1]]" in last_user
            assert "Attached filter earlier" not in last_user

            # 2) Billed chat auto-probe enforces post-probe budget check when newly unlocked
            # tools push round-0 over the chat/daily token budget (preview without tools is
            # ~4,030 tokens; with tools unlocked it exceeds 4,500).
            await env.client.patch(f"{API}/settings/thresholds", json={
                "analyst_chat_budget_tokens": 4_500, "analyst_daily_budget_tokens": 100_000,
            })
            p_paid = await _create_provider(
                env, name="tight-paid", base_url="https://api.example.com/v1",
                billed=True, send_images=False,
            )
            chat_b = (await env.client.post(
                f"{API}/datasets/{ds['id']}/chats", json={"provider_id": p_paid["id"]},
            )).json()["id"]
            r_b = await env.client.post(f"{API}/chats/{chat_b}/messages", json={"content": "Hi"})
            assert r_b.status_code == 200, r_b.text
            final_b = _events(r_b.text)[-1][1]
            assert final_b["status"] == "error" and final_b["error_kind"] == "budget"

    run(scenario())


def test_job_step0_cancel_transitions_attribute_tag_run_cleanly(fake_llm, tmp_path):
    from backend.models.attributes import AttributeTagRun

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("cancel-step0")
            await upload_image(env, ds["id"], name="a.png", data=png_bytes((220, 20, 20)))
            ax = await env.client.post(f"{API}/datasets/{ds['id']}/attributes/axes", json={
                "key": "mood", "display_name": "Mood", "kind": "single",
                "allowed_values": [{"key": "bright", "label": "Bright", "desc": "Bright"}],
            })
            assert ax.status_code == 201, ax.text
            prov = await _create_provider(env, name="slow-vis")
            entered, release = asyncio.Event(), asyncio.Event()
            fake_llm.replies.append(Reply(text="red circle", chunk_size=3, on_enter=entered, gate=release))
            r = await env.client.post(f"{API}/datasets/{ds['id']}/attributes/tag-runs", json={
                "provider_id": prov["id"], "model": "fake-vision", "mode": "full",
            })
            assert r.status_code == 200, r.text
            job_id, run_id = r.json()["job_id"], r.json()["run_id"]
            await asyncio.wait_for(entered.wait(), timeout=5.0)
            c = await env.client.delete(f"{API}/jobs/{job_id}")
            assert c.status_code == 204
            job = await wait_for_job(env, job_id)
            assert fake_llm.endings == ["client_gone"]
            release.set()
            assert job["status"] == "cancelled"
            async with env.Session() as db:
                tag_run = await db.get(AttributeTagRun, run_id)
                assert tag_run is not None and tag_run.status == "cancelled"

    run(scenario())


def test_chat_inconclusive_holdoff_stops_repeat_probes_and_clears_on_edit_or_manual(fake_llm, tmp_path):
    """Finding 3: inconclusive (502) chat auto-probes hold off on subsequent turns until
    the provider is edited or a manual check / Check all runs."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("holdoff-chat")
            p = await _create_provider(env, name="think", billed=True, send_images=True)
            cid = (await env.client.post(
                f"{API}/datasets/{ds['id']}/chats", json={"provider_id": p["id"]},
            )).json()["id"]
            await env.client.patch(f"{API}/chats/{cid}", json={"privacy": ALL_ON})

            # Turn 1: both tools and vision probes cut off at Max tokens (502 -> inconclusive).
            fake_llm.replies.extend([
                Reply(text="", finish_reason="length", completion_tokens=4096, prompt_tokens=100),
                Reply(text="", finish_reason="length", completion_tokens=4096, prompt_tokens=100),
            ])
            r0 = await env.client.post(f"{API}/chats/{cid}/messages", json={"content": "hi 0"})
            assert r0.status_code == 200, r0.text
            ev0 = _events(r0.text)
            assert ev0[-1][1]["status"] == "complete"
            waits0 = [d["reason"] for e, d in ev0 if e == "waiting_for_slot" and d.get("reason")]
            assert any("Checking tool support" in w for w in waits0)
            assert any("Checking vision support" in w for w in waits0)
            async with env.Session() as db:
                probe_tokens_after_t0 = await db.scalar(
                    select(func.sum(LlmUsage.tokens_in + LlmUsage.tokens_out)).where(LlmUsage.chat_id.is_(None))
                )
            assert probe_tokens_after_t0 and probe_tokens_after_t0 > 0

            # Turns 2 and 3: held off — fast direct path, zero probe requests, zero extra probe billing.
            for turn in (1, 2):
                before = len(fake_llm.requests)
                r = await env.client.post(f"{API}/chats/{cid}/messages", json={"content": f"hi {turn}"})
                assert r.status_code == 200, r.text
                ev = _events(r.text)
                assert ev[-1][1]["status"] == "complete"
                waits = [d["reason"] for e, d in ev if e == "waiting_for_slot" and d.get("reason")]
                assert not any("Checking" in w for w in waits)
                # Only the single chat completion ran (no tool or vision probe).
                assert len(fake_llm.requests) - before == 1
                async with env.Session() as db:
                    probe_tokens_now = await db.scalar(
                        select(func.sum(LlmUsage.tokens_in + LlmUsage.tokens_out)).where(LlmUsage.chat_id.is_(None))
                    )
                assert probe_tokens_now == probe_tokens_after_t0

            # Editing the provider clears hold-off so the next chat turn probes and succeeds.
            patch = await env.client.patch(f"{API}/providers/{p['id']}", json={"max_tokens": 4096})
            assert patch.status_code == 200, patch.text
            r3 = await env.client.post(f"{API}/chats/{cid}/messages", json={"content": "hi after edit"})
            assert r3.status_code == 200, r3.text
            ev3 = _events(r3.text)
            assert ev3[-1][1]["status"] == "complete"
            async with env.Session() as db:
                row = await db.get(OpenAIProvider, p["id"])
                assert row.tools_probe["fake-vision"]["ok"] is True
                assert row.vision_probe["fake-vision"]["ok"] is True

            # Manual /probe-tools and /probe-all always ignore hold-off.
            p2 = await _create_provider(env, name="manual-bypass", send_images=False)
            c2 = (await env.client.post(
                f"{API}/datasets/{ds['id']}/chats", json={"provider_id": p2["id"]},
            )).json()["id"]
            fake_llm.replies.append(Reply(text="", finish_reason="length"))
            await env.client.post(f"{API}/chats/{c2}/messages", json={"content": "hold me off"})
            assert model_probes.is_chat_probe_held_off(p2["id"], "fake-vision", "tools")
            rm = await env.client.post(f"{API}/providers/{p2['id']}/probe-tools", json={})
            assert rm.status_code == 200 and rm.json()["ok"] is True
            assert not model_probes.is_chat_probe_held_off(p2["id"], "fake-vision", "tools")

            p3 = await _create_provider(env, name="checkall-bypass", send_images=False)
            c3 = (await env.client.post(
                f"{API}/datasets/{ds['id']}/chats", json={"provider_id": p3["id"]},
            )).json()["id"]
            fake_llm.replies.append(Reply(text="", finish_reason="length"))
            await env.client.post(f"{API}/chats/{c3}/messages", json={"content": "hold me off too"})
            assert model_probes.is_chat_probe_held_off(p3["id"], "fake-vision", "tools")
            ra = await env.client.post(f"{API}/providers/{p3['id']}/probe-all", json={})
            assert ra.status_code == 200 and ra.json()["tools"]["status"] == "passed"
            assert not model_probes.is_chat_probe_held_off(p3["id"], "fake-vision", "tools")

    run(scenario())


def test_stop_cancels_inflight_probe_and_partial_waiter_cancel_keeps_other_alive(fake_llm, tmp_path):
    """Finding 4: Stop cancels the underlying LLM call when the last waiter leaves,
    while cancelling 1 of 2 coalesced waiters keeps the probe alive for the other."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("stop-probe")
            p = await _create_provider(env, name="slow-chat", send_images=False)
            cid = (await env.client.post(
                f"{API}/datasets/{ds['id']}/chats", json={"provider_id": p["id"]},
            )).json()["id"]
            entered, gate = asyncio.Event(), asyncio.Event()
            fake_llm.replies.append(Reply(text="thinking for ages", on_enter=entered, gate=gate))
            send_task = asyncio.create_task(
                env.client.post(f"{API}/chats/{cid}/messages", json={"content": "hi"})
            )
            await asyncio.wait_for(entered.wait(), timeout=5.0)
            async with env.Session() as db:
                mid = await db.scalar(select(ChatMessage.id).where(ChatMessage.role == "assistant"))
            stop_resp = await env.client.post(f"{API}/chats/{cid}/messages/{mid}/cancel")
            assert stop_resp.status_code == 200, stop_resp.text
            await send_task
            assert fake_llm.endings == ["client_gone"]

            # Next message starts fresh and completes without waiting on the stopped probe's gate.
            send2 = asyncio.create_task(
                env.client.post(f"{API}/chats/{cid}/messages", json={"content": "again"})
            )
            done, _ = await asyncio.wait({send2}, timeout=5.0)
            assert done, "Second message hung on the stopped probe"
            assert _events(send2.result().text)[-1][1]["status"] == "complete"
            gate.set()

            # 2 concurrent waiters: cancelling waiter 1 does NOT cancel the probe for waiter 2.
            p2 = await _create_provider(env, name="two-waiters", send_images=False)
            ent2, gate2 = asyncio.Event(), asyncio.Event()
            fake_llm.replies.append(Reply(text="red", on_enter=ent2, gate=gate2))
            w1 = asyncio.create_task(model_probes._run_single_probe(p2["id"], "fake-vision", "tools"))
            await asyncio.wait_for(ent2.wait(), timeout=5.0)
            w2 = asyncio.create_task(model_probes._run_single_probe(p2["id"], "fake-vision", "tools"))
            await asyncio.sleep(0.02)
            w1.cancel()
            try:
                await w1
            except asyncio.CancelledError:
                pass
            gate2.set()
            res2 = await asyncio.wait_for(w2, timeout=5.0)
            assert res2.ok is False  # Reply(text="red") answered in text instead of calling tool

    run(scenario())


def test_step0_inconclusive_settles_paused_error_and_resumes_same_plan_audit(fake_llm, tmp_path):
    """Finding 5: Step-0 inconclusive (502) settles as paused_error (not failed) so a
    paused plan's visual audit resumes the existing run without re-auditing earlier images,
    and AttributeTagRun distinguishes inconclusive (paused_error) from real failure (failed)."""
    from backend.models.attributes import AttributeTagRun
    from backend.tests.test_analyst_plans import _run_plan_scenario, _wait_for_plan_status

    def _keep_reply():
        return Reply(
            text=json.dumps({"verdict": "keep", "reason": "ok"}),
            prompt_tokens=150, completion_tokens=50,
        )

    async def body(w):
        fake_llm.replies.extend([_keep_reply(), _keep_reply()])
        pid = await w.plan(
            ("make_set", {"take": 4}),
            ("visual_audit", {"audit_goal": "Keep clean images", "batch_mode": "1x1", "from_step": 0}),
        )
        r = await w.post(pid, "approve", max_tokens_budget=350)
        assert r.status_code == 200, r.text
        p = await _wait_for_plan_status(w.env, w.chat, pid, {"paused_budget", "paused_error", "completed"})
        assert p["status"] == "paused_budget"

        async def _runs():
            async with w.env.Session() as db:
                return list(
                    (await db.execute(select(VisualAuditRun).order_by(VisualAuditRun.created_at))).scalars().all()
                )

        runs_paused = await _runs()
        assert len(runs_paused) == 1
        first_run_id = runs_paused[0].id
        assert runs_paused[0].status == "paused_budget" and runs_paused[0].audited_images == 2

        # Toggle billed -> clears stored verdicts; first resume hits 500 during Step-0 vision probe.
        await w.env.client.patch(f"{API}/providers/{w.prov}", json={"billed": True})
        await w.env.client.patch(f"{API}/chats/{w.chat}", json={"privacy": ALL_ON})
        fake_llm.replies.append(Reply(status=500, error={"error": {"message": "blip"}}))
        r1 = await w.post(pid, "resume", max_tokens_budget=100_000)
        assert r1.status_code == 200, r1.text
        p1 = await _wait_for_plan_status(w.env, w.chat, pid, {"paused_error", "completed"})
        assert p1["status"] == "paused_error"
        runs_after_blip = await _runs()
        assert len(runs_after_blip) == 1
        assert runs_after_blip[0].id == first_run_id
        assert runs_after_blip[0].status == "paused_error"
        assert runs_after_blip[0].audited_images == 2

        # Second resume succeeds and resumes the SAME VisualAuditRun (only 2 remaining images audited).
        fake_llm.replies.clear()
        r2 = await w.post(pid, "resume")
        assert r2.status_code == 200, r2.text
        p2 = await _wait_for_plan_status(w.env, w.chat, pid, {"paused_error", "completed"})
        assert p2["status"] == "completed"
        runs_final = await _runs()
        assert len(runs_final) == 1
        assert runs_final[0].id == first_run_id
        assert runs_final[0].status == "completed" and runs_final[0].audited_images == 4

    _run_plan_scenario(tmp_path, body)

    # AttributeTagRun: Step-0 500 -> paused_error; real vision failure -> failed.
    async def tag_scenario():
        async with api_env(tmp_path / "attr") as env:
            ds = await env.create_dataset("attr-step0-status")
            await upload_image(env, ds["id"], name="a.png", data=png_bytes((220, 20, 20)))
            ax = await env.client.post(f"{API}/datasets/{ds['id']}/attributes/axes", json={
                "key": "mood", "display_name": "Mood", "kind": "single",
                "allowed_values": [{"key": "bright", "label": "Bright", "desc": "Bright"}],
            })
            assert ax.status_code == 201, ax.text

            p_blip = await _create_provider(env, name="attr-500")
            fake_llm.replies.append(Reply(status=500, error={"error": {"message": "temporary"}}))
            r_blip = await env.client.post(f"{API}/datasets/{ds['id']}/attributes/tag-runs", json={
                "provider_id": p_blip["id"], "model": "fake-vision", "mode": "full",
            })
            assert r_blip.status_code == 200, r_blip.text
            j_blip = await wait_for_job(env, r_blip.json()["job_id"])
            assert j_blip["status"] == "failed"
            async with env.Session() as db:
                tr_blip = await db.get(AttributeTagRun, r_blip.json()["run_id"])
                assert tr_blip is not None and tr_blip.status == "paused_error"

            p_fail = await _create_provider(env, name="attr-fail")
            fake_llm.replies.append(Reply(text="purple banana"))
            r_fail = await env.client.post(f"{API}/datasets/{ds['id']}/attributes/tag-runs", json={
                "provider_id": p_fail["id"], "model": "fake-vision", "mode": "full",
            })
            assert r_fail.status_code == 200, r_fail.text
            j_fail = await wait_for_job(env, r_fail.json()["job_id"])
            assert j_fail["status"] == "failed"
            async with env.Session() as db:
                tr_fail = await db.get(AttributeTagRun, r_fail.json()["run_id"])
                assert tr_fail is not None and tr_fail.status == "failed"

    run(tag_scenario())


def test_manual_probe_coalesces_with_job_step0_without_409(fake_llm, tmp_path):
    """Finding 7: a background job starting while a manual POST /probe-vision is in flight
    coalesces onto the running check instead of failing with HTTP 409."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("manual-coalesce")
            img = await upload_image(env, ds["id"], name="a.png", data=png_bytes((220, 20, 20)))
            await env.client.put(f"{API}/captions/image/{img['id']}", json={"caption_text": "a red square"})
            p = await _create_provider(env, name="coalesce-manual")

            entered, gate = asyncio.Event(), asyncio.Event()
            # Manual vision probe blocks on `gate`; fake_llm's auto-reply handles the rest after.
            from backend.services import vision_probe
            orig_pick = vision_probe._pick
            vision_probe._pick = lambda: ("red", "circle")
            try:
                fake_llm.replies.append(Reply(text="red circle", on_enter=entered, gate=gate))
                manual = asyncio.create_task(
                    env.client.post(f"{API}/providers/{p['id']}/probe-vision", json={})
                )
                await asyncio.wait_for(entered.wait(), timeout=5.0)

                r = await env.client.post(f"{API}/captioning/check", json={
                    "dataset_id": ds["id"], "provider_id": p["id"], "model": "fake-vision",
                })
                assert r.status_code == 200, r.text
                await asyncio.sleep(0.05)
                gate.set()
                manual_resp = await manual
                assert manual_resp.status_code == 200 and manual_resp.json()["ok"] is True
                job = await wait_for_job(env, r.json()["job_id"])
                assert job["status"] == "completed", job
                # Exactly 1 vision probe call ran (shared between manual route and job Step 0).
                vision_reqs = [
                    q for q in fake_llm.requests
                    if q["path"].endswith("/chat/completions")
                    and "What colour is the shape" in str(q["json"].get("messages"))
                ]
                assert len(vision_reqs) == 1
            finally:
                vision_probe._pick = orig_pick

    run(scenario())


def test_probe_all_skips_logprobs_on_repeat_clicks_after_stored_vision_fail(fake_llm, tmp_path):
    """Finding 8: Check all skips logprobs on repeat clicks after a stored vision failure,
    regardless of max_concurrent, making zero LLM calls on the second click."""
    async def scenario():
        async with api_env(tmp_path) as env:
            for mc in (1, 2):
                p = await _create_provider(env, name=f"vis-fail-mc{mc}", max_concurrent=mc)
                if mc == 1:
                    fake_llm.replies.append(Reply(text="purple banana"))  # fails vision
                    r1 = await env.client.post(f"{API}/providers/{p['id']}/probe-all", json={})
                    assert r1.status_code == 200, r1.text
                    out1 = r1.json()
                    assert out1["vision"]["status"] == "failed"
                    assert out1["logprobs"]["status"] == "skipped"
                    assert out1["tools"]["status"] == "passed"
                else:
                    # Seed stored vision failure + passing tools for max_concurrent=2.
                    async with env.Session() as db:
                        row = await db.get(OpenAIProvider, p["id"])
                        row.vision_probe = {
                            "fake-vision": {"ok": False, "checked_at": "2026-01-01T00:00:00+00:00", "detail": "wrong"}
                        }
                        row.tools_probe = {
                            "fake-vision": {"ok": True, "checked_at": "2026-01-01T00:00:00+00:00", "detail": "ok"}
                        }
                        await db.commit()

                before = len(fake_llm.requests)
                r2 = await env.client.post(f"{API}/providers/{p['id']}/probe-all", json={})
                assert r2.status_code == 200, r2.text
                out2 = r2.json()
                assert out2["vision"]["status"] == "cached" and out2["vision"]["verdict"]["ok"] is False
                assert out2["logprobs"]["status"] == "skipped"
                assert out2["tools"]["status"] == "cached"
                assert len(fake_llm.requests) == before

    run(scenario())


# --- Finding 4: bad API key 400 control check & api_key edit clears probes --------------


def test_bad_api_key_400_does_not_store_fail_and_key_edit_clears_verdicts(fake_llm, tmp_path):
    """Finding 4: an automatic probe 400 whose plain control call also fails (e.g. bad key)
    is inconclusive (not stored as ok=False, not held off); a genuine capability 400 whose
    plain control passes still stores ok=False; editing api_key clears stored verdicts while
    keeping Chat.privacy intact."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("bad-key")
            img = await upload_image(env, ds["id"], name="a.png", data=png_bytes((220, 20, 20)))
            p = await _create_provider(env, name="gemini-like", max_image_px=512)
            cid = (await env.client.post(
                f"{API}/datasets/{ds['id']}/chats", json={"provider_id": p["id"]},
            )).json()["id"]
            await env.client.patch(f"{API}/chats/{cid}", json={"privacy": ALL_ON})

            # 1) Bad key returns HTTP 400 for everything (tools + control, vision 512 + 256 + control, chat).
            bad_key = Reply(status=400, error={"error": {"message": "API key not valid"}})
            fake_llm.replies.extend([bad_key] * 6)
            r = await env.client.post(f"{API}/chats/{cid}/messages", json={"content": "hi"})
            assert r.status_code == 200, r.text
            async with env.Session() as db:
                row = await db.get(OpenAIProvider, p["id"])
                assert not row.tools_probe
                assert not row.vision_probe
            assert not model_probes.is_chat_probe_held_off(p["id"], "fake-vision", "tools")
            assert not model_probes.is_chat_probe_held_off(p["id"], "fake-vision", "vision")

            # 2) Fix the key (remaining replies empty -> fake_llm succeeds) -> next message probes & passes!
            fake_llm.replies.clear()
            r_ok = await env.client.post(f"{API}/chats/{cid}/messages", json={"content": "hi again"})
            assert r_ok.status_code == 200, r_ok.text
            assert _events(r_ok.text)[-1][1]["status"] == "complete"
            async with env.Session() as db:
                row = await db.get(OpenAIProvider, p["id"])
                assert row.tools_probe["fake-vision"]["ok"] is True
                assert row.vision_probe["fake-vision"]["ok"] is True

            # 3) Editing api_key clears all three probe columns while preserving Chat.privacy.
            async with env.Session() as db:
                row = await db.get(OpenAIProvider, p["id"])
                row.logprobs_probe = {
                    "fake-vision": {"ok": True, "checked_at": "2026-01-01T00:00:00+00:00", "detail": "ok", "thinking": "off"}
                }
                await db.commit()
            patch = await env.client.patch(f"{API}/providers/{p['id']}", json={"api_key": "new-key-9999"})
            assert patch.status_code == 200, patch.text
            body = patch.json()
            assert body["tools_probe"] == {} and body["vision_probe"] == {} and body["logprobs_probe"] == {}
            chat_after = (await env.client.get(f"{API}/chats/{cid}")).json()
            assert chat_after["privacy"] == ALL_ON

            # 4) Genuine tool 400 (tools rejected, plain control succeeds) DOES store ok=False.
            p_gen = await _create_provider(env, name="no-tools-400", send_images=False)
            c_gen = (await env.client.post(
                f"{API}/datasets/{ds['id']}/chats", json={"provider_id": p_gen["id"]},
            )).json()["id"]
            fake_llm.replies.extend([
                Reply(status=400, error={"error": {"message": "tools are not supported by this model"}}),
                Reply(text="OK"),  # plain control succeeds
            ])
            r_gen = await env.client.post(f"{API}/chats/{c_gen}/messages", json={"content": "hi"})
            assert r_gen.status_code == 200, r_gen.text
            async with env.Session() as db:
                row_gen = await db.get(OpenAIProvider, p_gen["id"])
                assert row_gen.tools_probe["fake-vision"]["ok"] is False

            # 5) Automatic job logprobs 400 with failing control -> inconclusive, stores nothing.
            await env.client.put(f"{API}/captions/image/{img['id']}", json={"caption_text": "a red square"})
            p_lp = await _create_provider(env, name="lp-badkey", max_image_px=256)
            async with env.Session() as db:
                row_lp = await db.get(OpenAIProvider, p_lp["id"])
                row_lp.vision_probe = {
                    "fake-vision": {"ok": True, "checked_at": "2026-01-01T00:00:00+00:00", "detail": "ok"}
                }
                await db.commit()
            # THINKING_OFF 400, plain logprobs 400, plain control 400.
            fake_llm.replies.extend([bad_key, bad_key, bad_key])
            r_cc = await env.client.post(f"{API}/captioning/check", json={
                "dataset_id": ds["id"], "provider_id": p_lp["id"], "model": "fake-vision",
            })
            assert r_cc.status_code == 200, r_cc.text
            j_cc = await wait_for_job(env, r_cc.json()["job_id"])
            assert j_cc["status"] == "failed" and "could not finish" in (j_cc.get("error_msg") or "").lower()
            async with env.Session() as db:
                row_lp = await db.get(OpenAIProvider, p_lp["id"])
                assert not row_lp.logprobs_probe

    run(scenario())


# --- Finding 5 (Decision C): hold-off only on model-side inconclusive + post-slot timer -


def test_transient_probe_errors_do_not_hold_off_and_preview_exposes_holdoff(fake_llm, tmp_path):
    """Finding 5: 500/429/transient errors never set hold-off, so the next message probes
    again; cut-off (length) sets hold-off and exposes it on `preview-context`."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("holdoff-transient")
            p = await _create_provider(env, name="flaky", send_images=True)
            cid = (await env.client.post(
                f"{API}/datasets/{ds['id']}/chats", json={"provider_id": p["id"]},
            )).json()["id"]

            # Turn 1: 500 on tools probe, 429 on vision probe -> neither holds off.
            fake_llm.replies.extend([
                Reply(status=500, error={"error": {"message": "server down"}}),
                Reply(status=429, error={"error": {"message": "rate limited"}}),
            ])
            r1 = await env.client.post(f"{API}/chats/{cid}/messages", json={"content": "hi 1"})
            assert r1.status_code == 200, r1.text
            assert _events(r1.text)[-1][1]["status"] == "complete"
            assert not model_probes.is_chat_probe_held_off(p["id"], "fake-vision", "tools")
            assert not model_probes.is_chat_probe_held_off(p["id"], "fake-vision", "vision")
            prev1 = (await env.client.post(f"{API}/chats/{cid}/preview-context", json={})).json()
            assert prev1["tools_probe_held_off"] is False and prev1["vision_probe_held_off"] is False

            # Turn 2: server is back -> probes run automatically and pass!
            r2 = await env.client.post(f"{API}/chats/{cid}/messages", json={"content": "hi 2"})
            assert r2.status_code == 200, r2.text
            assert _events(r2.text)[-1][1]["status"] == "complete"
            async with env.Session() as db:
                row = await db.get(OpenAIProvider, p["id"])
                assert row.tools_probe["fake-vision"]["ok"] is True
                assert row.vision_probe["fake-vision"]["ok"] is True

            # Cut-off (length) sets hold-off and preview-context exposes both flags.
            p2 = await _create_provider(env, name="cutoff", send_images=True)
            c2 = (await env.client.post(
                f"{API}/datasets/{ds['id']}/chats", json={"provider_id": p2["id"]},
            )).json()["id"]
            fake_llm.replies.extend([
                Reply(text="", finish_reason="length"),
                Reply(text="", finish_reason="length"),
            ])
            r3 = await env.client.post(f"{API}/chats/{c2}/messages", json={"content": "hi 3"})
            assert r3.status_code == 200, r3.text
            prev2 = (await env.client.post(f"{API}/chats/{c2}/preview-context", json={})).json()
            assert prev2["tools_probe_held_off"] is True and prev2["vision_probe_held_off"] is True

    run(scenario())


def test_slot_wait_does_not_eat_probe_total_timeout(fake_llm, tmp_path, monkeypatch):
    """Finding 5 (Trigger B): waiting for a busy 1-slot server happens before PROBE_TOTAL_S
    starts, so a short probe deadline never times out while queued behind another request."""
    from backend.services import llm_limiter, tool_probe

    monkeypatch.setattr(tool_probe, "PROBE_TOTAL_S", 0.25)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("slot-wait")
            p = await _create_provider(env, name="one-slot", max_concurrent=1, send_images=False)
            cid = (await env.client.post(
                f"{API}/datasets/{ds['id']}/chats", json={"provider_id": p["id"]},
            )).json()["id"]

            holder_ready = asyncio.Event()
            release_holder = asyncio.Event()

            async def hold_slot():
                async with llm_limiter.slot(p["id"], 1, base_url=p["base_url"]):
                    holder_ready.set()
                    await release_holder.wait()

            holder = asyncio.create_task(hold_slot())
            await asyncio.wait_for(holder_ready.wait(), timeout=2.0)

            send_task = asyncio.create_task(
                env.client.post(f"{API}/chats/{cid}/messages", json={"content": "queued"})
            )
            # Hold the slot longer than PROBE_TOTAL_S (0.25s).
            await asyncio.sleep(0.4)
            release_holder.set()
            await holder

            resp = await asyncio.wait_for(send_task, timeout=5.0)
            assert resp.status_code == 200, resp.text
            assert _events(resp.text)[-1][1]["status"] == "complete"
            assert not model_probes.is_chat_probe_held_off(p["id"], "fake-vision", "tools")
            async with env.Session() as db:
                row = await db.get(OpenAIProvider, p["id"])
                assert row.tools_probe["fake-vision"]["ok"] is True

    run(scenario())
