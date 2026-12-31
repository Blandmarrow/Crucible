"""Tests for `backend/services/model_probes.py`: `POST /providers/{id}/probe-all`,
in-flight coalescing, and check-on-first-use across jobs, analyst plans, and Analyst Chat.
"""
from __future__ import annotations

import asyncio

from sqlalchemy import select

from backend.models import Image, OpenAIProvider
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
            release.set()
            assert job["status"] == "cancelled"
            async with env.Session() as db:
                tag_run = await db.get(AttributeTagRun, run_id)
                assert tag_run is not None and tag_run.status == "cancelled"

    run(scenario())
