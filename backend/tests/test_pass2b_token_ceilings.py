"""Pass 2B Slice A regression tests: hard `provider.max_tokens` ceiling and ComfyUI
`LlmUsage` + daily billed token budget enforcement (Decision 28: 1.2, N10, N11, N12).
"""
from __future__ import annotations

import json
from types import SimpleNamespace

from sqlalchemy import select

from backend.ml import openai_compat_captioner, prompt_generator
from backend.models import BackgroundJob, Chat, Image, LlmUsage, OpenAIProvider
from backend.services import chat_runner, visual_audit_service, yes_no_image
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image, wait_for_job
from backend.tests.fake_llm import Reply

MODEL = "fake-vision"

WORKFLOW = {
    "6": {"class_type": "CLIPTextEncode", "inputs": {"text": "template prompt"}},
    "9": {"class_type": "SaveImage", "inputs": {}},
}

OUTLINE_DRAFT = {
    "axes": [{"name": "character", "entities": [
        {"id": "k", "label": "Iron Knight", "descriptor": "an iron knight"},
    ]}],
    "variations": [{"name": "camera", "pieces": ["low angle"]}],
    "scenarios": [{"name": "solo", "combine": [{"axis": "character", "take": 1}], "mode": "full",
                   "count": 2, "path": "{character}", "template": "{character}, {camera}"}],
}

REWRITE_SPEC = {
    "axes": {"character": [
        {"id": "k", "label": "Iron Knight", "descriptor": "an iron knight"},
        {"id": "w", "label": "Salt Witch", "descriptor": "a salt witch"},
    ]},
    "variations": {"camera": ["low angle", "wide shot"]},
    "scenarios": [{
        "name": "prose", "combine": ["character"], "count": 2, "path": "prose/{character}",
        "template": "{character}, {camera}", "rewrite": True,
    }],
}


def _chat_reqs(fake) -> list[dict]:
    return [r["json"] for r in fake.requests if r["path"].endswith("/chat/completions")]


async def _create_provider(
    env,
    *,
    name: str = "p",
    billed: bool = False,
    max_tokens: int = 2048,
    send_images: bool = True,
    thinking: str = "off",
    recommended_batch_mode: str = "1x1",
) -> str:
    r = await env.client.post(f"{API}/providers/", json={
        "name": name,
        "base_url": "http://localhost:9/v1",
        "api_key": "sk-test",
        "default_model": MODEL,
        "max_tokens": max_tokens,
        "send_images": send_images,
        "billed": billed,
    })
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    async with env.Session() as db:
        row = await db.get(OpenAIProvider, pid)
        row.logprobs_probe = {
            MODEL: {
                "ok": True,
                "checked_at": "2026-12-29T00:00:00+00:00",
                "detail": "test",
                "thinking": thinking,
            }
        }
        row.vision_probe = {
            MODEL: {
                "ok": True,
                "checked_at": "2026-12-29T00:00:00+00:00",
                "detail": "test",
                "image_tokens_512": 260,
                "image_tokens": 520,
                "max_image_px": 1024,
                "vision_regime": "low_ceiling" if recommended_batch_mode == "1x1" else "area_scaled",
                "recommended_batch_mode": recommended_batch_mode,
            }
        }
        await db.commit()
    return pid


async def _create_comfy_plan(env, ds_id: str, name: str = "plan-1") -> str:
    r = await env.client.post(f"{API}/comfy/plans", json={
        "dataset_id": ds_id,
        "name": name,
        "workflow_json": WORKFLOW,
        "pinned_params": [{"node_id": "6", "input": "text", "alias": "prompt", "is_prompt": True}],
        "output_node_ids": ["9"],
    })
    assert r.status_code == 200, r.text
    return r.json()["id"]


# ── 1.2: ImageAsker & caption_check hard ceiling ─────────────────────────────


def test_image_asker_clamps_cap_and_retry_cap_and_skips_duplicate_retry(monkeypatch):
    from backend.services import yes_no_call

    sent_caps: list[int] = []

    async def fake_ask(cfg, model, url, text, extra, cap, **kwargs):
        sent_caps.append(cap)
        return SimpleNamespace(
            message=SimpleNamespace(content="ye", reasoning_content=None),
            finish_reason="length",
            logprobs=None,
        )

    monkeypatch.setattr(yes_no_call, "ask", fake_ask)

    async def scenario():
        # Case A: thinking=True, ceiling 2048 (< CAP_THINKING 4096) -> no duplicate retry!
        cfg = SimpleNamespace(max_tokens=2048)
        asker = yes_no_image.ImageAsker(cfg, MODEL, client=None, stop=lambda: False, thinking=True)
        assert asker.ceiling == 2048
        assert asker.cap == 2048
        assert asker.retry_cap == 2048
        ans = await asker.answer("data:image/jpeg;base64,AA==", "a cat")
        assert ans.reading is None and ans.tally == "cut_off"
        assert "Max tokens" in ans.reason
        assert sent_caps == [2048]
        assert asker.calls == 1

        # Case B: thinking=False, ceiling 16 (CAP_OFF=8 < 16 < 32) -> retries once at 16
        sent_caps.clear()
        cfg2 = SimpleNamespace(max_tokens=16)
        asker2 = yes_no_image.ImageAsker(cfg2, MODEL, client=None, stop=lambda: False, thinking=False)
        assert asker2.cap == 8 and asker2.retry_cap == 16
        ans2 = await asker2.answer("data:image/jpeg;base64,AA==", "a cat")
        assert ans2.reading is None and ans2.tally == "cut_off"
        assert "16 tokens" in ans2.reason
        assert sent_caps == [8, 16]
        assert asker2.calls == 2

        # Case C: thinking=False, ceiling 4 (< CAP_OFF=8) -> clamped to 4, no duplicate retry!
        sent_caps.clear()
        cfg3 = SimpleNamespace(max_tokens=4)
        asker3 = yes_no_image.ImageAsker(cfg3, MODEL, client=None, stop=lambda: False, thinking=False)
        assert asker3.cap == 4 and asker3.retry_cap == 4
        ans3 = await asker3.answer("data:image/jpeg;base64,AA==", "a cat")
        assert ans3.reading is None and ans3.tally == "cut_off"
        assert sent_caps == [4]

    run(scenario())


def test_caption_check_respects_ceiling_and_reports_clamped_retry_cap(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("cc-ceiling")
            img = await upload_image(env, ds["id"], "a.png", png_bytes((200, 40, 40)))
            async with env.Session() as db:
                (await db.get(Image, img["id"])).caption_text = "a red square"
                await db.commit()

            # Low max_tokens=16 with thinking=off: asks at 8, retries at 16 (not 32), headline names 16.
            pid = await _create_provider(env, name="p-low", max_tokens=16, thinking="off")
            fake_llm.replies.extend([
                Reply(text="ye", finish_reason="length"),
                Reply(text="ye", finish_reason="length"),
            ])
            r = await env.client.post(f"{API}/captioning/check", json={
                "dataset_id": ds["id"], "provider_id": pid, "model": MODEL,
            })
            assert r.status_code == 200, r.text
            job = await wait_for_job(env, r.json()["job_id"])
            assert [req["max_tokens"] for req in _chat_reqs(fake_llm)] == [8, 16]
            assert job["result_data"]["cut_off"] == 1
            assert "16 tokens" in job["result_data"]["failure_summary"]

            # thinking=on with max_tokens=512 (< CAP_THINKING 4096): asks ONCE at 512, no duplicate retry.
            fake_llm.requests.clear()
            pid_think = await _create_provider(env, name="p-think", max_tokens=512, thinking="on")
            fake_llm.replies.append(Reply(text="thinking...", finish_reason="length"))
            r2 = await env.client.post(f"{API}/captioning/check", json={
                "dataset_id": ds["id"], "provider_id": pid_think, "model": MODEL,
            })
            assert r2.status_code == 200, r2.text
            job2 = await wait_for_job(env, r2.json()["job_id"])
            assert [req["max_tokens"] for req in _chat_reqs(fake_llm)] == [512]
            assert job2["result_data"]["calls"] == 1
            assert job2["result_data"]["cut_off"] == 1
            assert "512 tokens" in job2["result_data"]["failure_summary"]

    run(scenario())


# ── N11: Visual Audit hard ceiling & retry clamping ──────────────────────────


def test_visual_audit_clamps_initial_and_retry_caps_to_provider_max_tokens(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("va-ceiling")
            img = await upload_image(env, ds["id"], "v1.png", png_bytes((60, 120, 200)))

            # Case 1: max_tokens=64 (< MIN_COMPLETION_CAP 128).
            # Initial call is clamped to 64; length cutoff skips duplicate plain retry;
            # json_schema retry runs at 64 and length cutoff skips 16x retry too.
            pid_small = await _create_provider(env, name="va-64", max_tokens=64, recommended_batch_mode="1x1")
            fake_llm.replies.extend([
                Reply(text='{"verdict": "ke', finish_reason="length"),
                Reply(text='{"verdict": "ke', finish_reason="length"),
            ])
            async with env.Session() as db:
                started = await visual_audit_service.start_run(
                    db, ds["id"], provider_id=pid_small, model=MODEL,
                    audit_goal="sharp", image_ids=[img["id"]], batch_mode="1x1",
                )
            job = await wait_for_job(env, started["job_id"])
            assert job["status"] == "failed"  # all 1 image failed -> paused_error
            caps = [req["max_tokens"] for req in _chat_reqs(fake_llm)]
            assert caps == [64, 64]  # plain (no dup length retry) + json_schema (no dup length retry)

            # Case 2: max_tokens=200 (128 < 200 < 512).
            # Plain starts at 128 -> length retry clamped to 200 (returns invalid JSON) ->
            # json_schema runs at 200 -> length cutoff skips duplicate retry (stays 200, never 800/2048).
            fake_llm.requests.clear()
            pid_mid = await _create_provider(env, name="va-200", max_tokens=200, recommended_batch_mode="1x1")
            fake_llm.replies.extend([
                Reply(text='{"verdict": "ke', finish_reason="length"),
                Reply(text="not json at all", finish_reason="stop"),
                Reply(text='{"verdict": "ke', finish_reason="length"),
            ])
            async with env.Session() as db:
                started2 = await visual_audit_service.start_run(
                    db, ds["id"], provider_id=pid_mid, model=MODEL,
                    audit_goal="sharp", image_ids=[img["id"]], batch_mode="1x1",
                )
            await wait_for_job(env, started2["job_id"])
            caps2 = [req["max_tokens"] for req in _chat_reqs(fake_llm)]
            assert caps2 == [128, 200, 200]
            assert all(c <= 200 for c in caps2)

            # Unit guard: cfg.max_tokens <= 0 clamps ceiling to 1.
            caller_zero = visual_audit_service._AuditCaller(
                SimpleNamespace(id="x", max_tokens=0, max_concurrent=1, base_url="", api_key="", billed=False),
                MODEL, client=None, stop=lambda: False, job_id="j", plan_id=None,
            )
            assert caller_zero.ceiling == 1

    run(scenario())


# ── N12: Attribute Tagger low max_tokens (<256) & retry clamping ─────────────


def test_attribute_tagger_clamps_low_max_tokens_and_retries(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("at-ceiling")
            await upload_image(env, ds["id"], "a1.png", png_bytes((100, 150, 200)))
            await upload_image(env, ds["id"], "a2.png", png_bytes((200, 150, 100)))
            r_ax = await env.client.post(f"{API}/datasets/{ds['id']}/attributes/axes", json={
                "key": "subject",
                "display_name": "Subject",
                "kind": "single",
                "allowed_values": [{"key": "character"}, {"key": "scenery"}],
            })
            assert r_ax.status_code == 201, r_ax.text

            # Case 1: max_tokens=100 (< MIN_BATCH_OUTPUT_CAP=256) in multi_part + 1x1 fallback.
            # Neither batch_cap nor fb_cap may exceed 100, and length cutoff must not duplicate-retry.
            pid_100 = await _create_provider(
                env, name="at-100", max_tokens=100, recommended_batch_mode="multi_part"
            )
            fake_llm.replies.extend([
                # Batch plain: cut off at 100 (no dup length retry!)
                Reply(text='{"A1": {"subject": "char', finish_reason="length"),
                # Batch json_schema: only A1 returned -> A2 triggers 1x1 fallback
                Reply(text='{"A1": {"subject": "character"}}', finish_reason="stop"),
                # Fallback 1x1 for A2: cut off at 100 (no dup length retry!)
                Reply(text='{"subject": "sce', finish_reason="length"),
                # Fallback 1x1 json_schema for A2: succeeds
                Reply(text='{"subject": "scenery"}', finish_reason="stop"),
            ])
            start = await env.client.post(f"{API}/datasets/{ds['id']}/attributes/tag-runs", json={
                "provider_id": pid_100, "model": MODEL, "mode": "full", "batch_mode": "multi_part",
            })
            assert start.status_code == 200, start.text
            job = await wait_for_job(env, start.json()["job_id"])
            assert job["status"] == "completed", job
            assert job["result_data"]["tagged"] == 2
            caps = [req["max_tokens"] for req in _chat_reqs(fake_llm)]
            assert caps == [100, 100, 100, 100]

            # Case 2: max_tokens=400 (256 < 400 < 1024) in 1x1 mode:
            # Plain starts at 256 -> length retry clamps to 400 -> succeeds.
            fake_llm.requests.clear()
            pid_400 = await _create_provider(env, name="at-400", max_tokens=400, recommended_batch_mode="1x1")
            fake_llm.replies.extend([
                Reply(text='{"subject": "char', finish_reason="length"),
                Reply(text='{"subject": "character"}', finish_reason="stop"),
                Reply(text='{"subject": "scenery"}', finish_reason="stop"),
            ])
            start2 = await env.client.post(f"{API}/datasets/{ds['id']}/attributes/tag-runs", json={
                "provider_id": pid_400, "model": MODEL, "mode": "full", "batch_mode": "1x1",
                "overwrite_fresh": True,
            })
            assert start2.status_code == 200, start2.text
            job2 = await wait_for_job(env, start2.json()["job_id"])
            assert job2["status"] == "completed", job2
            caps2 = [req["max_tokens"] for req in _chat_reqs(fake_llm)]
            assert caps2 == [256, 400, 256]

    run(scenario())


# ── N10 ComfyUI: prompt_generator ceiling, client closing, LlmUsage & budgets ─


def test_prompt_generator_respects_low_max_tokens_and_closes_client(monkeypatch):
    closed = {"prompts": 0, "outline": 0, "rewrite": 0}
    seen_max_tokens: list[int] = []

    class _TrackingClient:
        def __init__(self, key: str, reply_text: str):
            self._key = key
            self._reply_text = reply_text
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

        async def _create(self, **kwargs):
            seen_max_tokens.append(kwargs["max_tokens"])
            return SimpleNamespace(
                choices=[SimpleNamespace(
                    message=SimpleNamespace(content=self._reply_text),
                    finish_reason="stop",
                )],
                usage=SimpleNamespace(prompt_tokens=20, completion_tokens=10, total_tokens=30),
            )

        async def close(self):
            closed[self._key] += 1

    async def scenario():
        # generate_prompts
        monkeypatch.setattr(
            openai_compat_captioner, "make_client",
            lambda *a, **kw: _TrackingClient("prompts", '{"prompts": ["sunset over hills"]}'),
        )
        out = await prompt_generator.generate_prompts(
            "http://localhost:9/v1", "k", MODEL, "hills", 1, max_tokens=512
        )
        assert out.prompts == ["sunset over hills"]
        assert closed["prompts"] == 1

        # generate_outline
        monkeypatch.setattr(
            openai_compat_captioner, "make_client",
            lambda *a, **kw: _TrackingClient("outline", json.dumps(OUTLINE_DRAFT)),
        )
        draft = await prompt_generator.generate_outline(
            "http://localhost:9/v1", "k", MODEL, "knights", max_tokens=768
        )
        assert "character" in draft["axes"]
        assert closed["outline"] == 1

        # RewriteSession
        monkeypatch.setattr(
            openai_compat_captioner, "make_client",
            lambda *a, **kw: _TrackingClient("rewrite", '{"prompts": ["An iron knight stands"]}'),
        )
        sess = prompt_generator.RewriteSession(
            base_url="http://localhost:9/v1", api_key="k", model_name=MODEL, max_tokens=384,
        )
        rewritten = await sess.rewrite(["iron knight"], [])
        await sess.close()
        assert rewritten == ["An iron knight stands"]
        assert closed["rewrite"] == 1

        assert seen_max_tokens == [512, 768, 384]

    run(scenario())


def test_comfy_generate_prompts_sync_records_usage_and_enforces_daily_budget(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("comfy-sync")
            pid = await _create_provider(env, name="billed-sync", billed=True, max_tokens=512)
            r_set = await env.client.patch(f"{API}/settings/thresholds", json={
                "analyst_daily_budget_tokens": 1000,
                "analyst_chat_budget_tokens": 1000,
            })
            assert r_set.status_code == 200, r_set.text

            fake_llm.replies.append(Reply(
                text='{"prompts": ["a misty forest", "a sunlit desert"]}',
                prompt_tokens=800,
                completion_tokens=300,
            ))
            r = await env.client.post(f"{API}/comfy/generate-prompts", json={
                "provider_id": pid,
                "instruction": "landscapes",
                "batch_size": 2,
            })
            assert r.status_code == 200, r.text
            assert len(r.json()["prompts"]) == 2
            assert _chat_reqs(fake_llm)[0]["max_tokens"] == 512

            # LlmUsage recorded as source="batch_job", chat_id=None, billed=True (isolated from chat budget).
            async with env.Session() as db:
                chat = Chat(dataset_id=ds["id"], title="c", provider_id=pid, model=MODEL)
                db.add(chat)
                await db.commit()
                rows = list((await db.execute(select(LlmUsage))).scalars().all())
                assert len(rows) == 1
                assert rows[0].source == "batch_job"
                assert rows[0].chat_id is None
                assert rows[0].job_id is None
                assert rows[0].billed is True
                assert rows[0].tokens_in == 800 and rows[0].tokens_out == 300
                assert await chat_runner.billed_used(db, chat_id=chat.id) == 0
                assert await chat_runner.billed_used(db) == 1100

            # Now daily used (1100) >= daily budget (1000) -> 409 pre-flight!
            r2 = await env.client.post(f"{API}/comfy/generate-prompts", json={
                "provider_id": pid,
                "instruction": "more landscapes",
                "batch_size": 2,
            })
            assert r2.status_code == 409, r2.text
            assert "budget" in r2.json()["detail"].lower()

            # Local (unbilled) provider is NOT blocked by daily billed budget.
            pid_local = await _create_provider(env, name="local-sync", billed=False, max_tokens=400)
            fake_llm.replies.append(Reply(text='{"prompts": ["local prompt"]}'))
            r3 = await env.client.post(f"{API}/comfy/generate-prompts", json={
                "provider_id": pid_local,
                "instruction": "local",
                "batch_size": 1,
            })
            assert r3.status_code == 200, r3.text

    run(scenario())


def test_comfy_prompts_job_records_usage_and_stops_mid_job_on_daily_budget(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("comfy-job")
            plan_id = await _create_comfy_plan(env, ds["id"])
            pid = await _create_provider(env, name="billed-job", billed=True, max_tokens=600)
            r_set = await env.client.patch(f"{API}/settings/thresholds", json={
                "analyst_daily_budget_tokens": 1000,
            })
            assert r_set.status_code == 200, r_set.text

            # Target 4 prompts at batch_size 2 -> batch 1 spends 1100 tokens (>= 1000 budget),
            # so job must stop cleanly after batch 1 without making batch 2!
            fake_llm.replies.extend([
                Reply(text='{"prompts": ["prompt one", "prompt two"]}', prompt_tokens=800, completion_tokens=300),
                Reply(text='{"prompts": ["prompt three", "prompt four"]}', prompt_tokens=800, completion_tokens=300),
            ])
            r = await env.client.post(f"{API}/comfy/plans/{plan_id}/generate-prompts", json={
                "provider_id": pid,
                "instruction": "scenes",
                "batch_size": 2,
                "target_count": 4,
            })
            assert r.status_code == 200, r.text
            job_id = r.json()["job_id"]
            job = await wait_for_job(env, job_id)
            assert job["status"] == "completed", job
            assert job["result_data"]["created"] == 2
            assert job["result_data"]["calls"] == 1
            assert job["result_data"]["stop_reason"] == "daily_budget"
            assert [req["max_tokens"] for req in _chat_reqs(fake_llm)] == [600]

            async with env.Session() as db:
                usage_rows = list((await db.execute(
                    select(LlmUsage).where(LlmUsage.source == "batch_job", LlmUsage.job_id == job_id)
                )).scalars().all())
                assert len(usage_rows) == 1
                assert usage_rows[0].billed is True and usage_rows[0].chat_id is None

            # Starting another job now returns 409 pre-flight.
            r2 = await env.client.post(f"{API}/comfy/plans/{plan_id}/generate-prompts", json={
                "provider_id": pid,
                "instruction": "more",
                "batch_size": 2,
                "target_count": 6,
            })
            assert r2.status_code == 409, r2.text

    run(scenario())


def test_comfy_outline_records_usage_respects_max_tokens_and_enforces_daily_budget(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("comfy-outline")
            plan_id = await _create_comfy_plan(env, ds["id"])
            pid = await _create_provider(env, name="billed-outline", billed=True, max_tokens=700)
            r_set = await env.client.patch(f"{API}/settings/thresholds", json={
                "analyst_daily_budget_tokens": 1000,
            })
            assert r_set.status_code == 200, r_set.text

            fake_llm.replies.append(Reply(
                text=json.dumps(OUTLINE_DRAFT),
                prompt_tokens=800,
                completion_tokens=300,
            ))
            r = await env.client.post(f"{API}/comfy/plans/{plan_id}/blueprint/outline", json={
                "provider_id": pid,
                "brief": "medieval knights",
            })
            assert r.status_code == 200, r.text
            job_id = r.json()["job_id"]
            job = await wait_for_job(env, job_id)
            assert job["status"] == "completed", job
            assert [req["max_tokens"] for req in _chat_reqs(fake_llm)] == [700]

            async with env.Session() as db:
                usage_rows = list((await db.execute(
                    select(LlmUsage).where(LlmUsage.source == "batch_job", LlmUsage.job_id == job_id)
                )).scalars().all())
                assert len(usage_rows) == 1
                assert usage_rows[0].tokens_in == 800 and usage_rows[0].tokens_out == 300
                assert usage_rows[0].billed is True and usage_rows[0].chat_id is None

            # Budget now exhausted (1100 >= 1000) -> 409 pre-flight!
            r2 = await env.client.post(f"{API}/comfy/plans/{plan_id}/blueprint/outline", json={
                "provider_id": pid,
                "brief": "more knights",
            })
            assert r2.status_code == 409, r2.text

    run(scenario())


def test_comfy_rewrite_records_usage_respects_max_tokens_and_stops_mid_job_on_daily_budget(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("comfy-rewrite")
            plan_id = await _create_comfy_plan(env, ds["id"])
            pid = await _create_provider(env, name="billed-rewrite", billed=True, max_tokens=450)
            r_set = await env.client.patch(f"{API}/settings/thresholds", json={
                "analyst_daily_budget_tokens": 1000,
            })
            assert r_set.status_code == 200, r_set.text

            pv = (await env.client.post(
                f"{API}/comfy/plans/{plan_id}/blueprint/preview",
                json={"spec": REWRITE_SPEC, "seed": 3},
            )).json()
            r_apply = await env.client.post(
                f"{API}/comfy/plans/{plan_id}/blueprint/apply",
                json={"spec": REWRITE_SPEC, "seed": 3, "confirm_total": pv["rows_to_add"]},
            )
            assert r_apply.status_code == 200, r_apply.text

            est = (await env.client.get(f"{API}/comfy/plans/{plan_id}/blueprint/rewrite")).json()
            assert est["leaves"] == 2 and est["rows"] == 4

            # Leaf 1 spends 1100 tokens (>= 1000 daily budget) -> job stops cleanly before Leaf 2!
            fake_llm.replies.extend([
                Reply(
                    text='{"prompts": ["Prose knight 1", "Prose knight 2"]}',
                    prompt_tokens=800,
                    completion_tokens=300,
                ),
                Reply(
                    text='{"prompts": ["Prose witch 1", "Prose witch 2"]}',
                    prompt_tokens=800,
                    completion_tokens=300,
                ),
            ])
            r_rw = await env.client.post(f"{API}/comfy/plans/{plan_id}/blueprint/rewrite", json={
                "provider_id": pid,
                "batch_size": 5,
                "confirm_budget": est["budget"],
            })
            assert r_rw.status_code == 200, r_rw.text
            job_id = r_rw.json()["job_id"]
            job = await wait_for_job(env, job_id)
            assert job["status"] == "completed", job
            rd = job["result_data"]
            assert rd["rewritten"] == 2
            assert rd["calls"] == 1
            assert rd["stop_reason"] == "daily_budget"
            assert [req["max_tokens"] for req in _chat_reqs(fake_llm)] == [450]

            async with env.Session() as db:
                usage_rows = list((await db.execute(
                    select(LlmUsage).where(LlmUsage.source == "batch_job", LlmUsage.job_id == job_id)
                )).scalars().all())
                assert len(usage_rows) == 1
                assert usage_rows[0].billed is True and usage_rows[0].chat_id is None
                assert usage_rows[0].tokens_in == 800 and usage_rows[0].tokens_out == 300

            # Second rewrite request now returns 409 pre-flight!
            est2 = (await env.client.get(f"{API}/comfy/plans/{plan_id}/blueprint/rewrite")).json()
            assert est2["rows"] == 2
            r_rw2 = await env.client.post(f"{API}/comfy/plans/{plan_id}/blueprint/rewrite", json={
                "provider_id": pid,
                "batch_size": 5,
                "confirm_budget": est2["budget"],
            })
            assert r_rw2.status_code == 409, r_rw2.text

    run(scenario())


def test_prompt_generator_records_estimated_usage_when_server_omits_usage(tmp_path, monkeypatch):
    class _NoUsageClient:
        def __init__(self):
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

        async def _create(self, **kwargs):
            return SimpleNamespace(
                choices=[SimpleNamespace(
                    message=SimpleNamespace(content='{"prompts": ["estimated prompt"]}'),
                    finish_reason="stop",
                )],
                usage=None,
            )

        async def close(self):
            pass

    monkeypatch.setattr(openai_compat_captioner, "make_client", lambda *a, **kw: _NoUsageClient())

    async def scenario():
        async with api_env(tmp_path) as env:
            pid = await _create_provider(env, name="no-usage", billed=True, max_tokens=512)
            async with env.Session() as db:
                bg = BackgroundJob(job_type="comfy_prompts", status="running", total_items=1)
                db.add(bg)
                await db.commit()
                job_id = bg.id
            out = await prompt_generator.generate_prompts(
                "http://localhost:9/v1", "k", MODEL, "mountain vista", 1,
                max_tokens=512, provider_id=pid, billed=True, record_usage=True,
                usage_source="batch_job", job_id=job_id,
            )
            assert out.prompts == ["estimated prompt"]
            async with env.Session() as db:
                row = (await db.execute(
                    select(LlmUsage).where(LlmUsage.job_id == job_id)
                )).scalars().one()
                assert row.estimated is True
                assert row.source == "batch_job"
                assert row.chat_id is None
                assert row.tokens_in > 0 and row.tokens_out > 0

    run(scenario())
