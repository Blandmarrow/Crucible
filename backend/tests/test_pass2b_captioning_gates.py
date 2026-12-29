"""Regression tests for Pass 2B Slice C (Decision 28):
- 1.4-switch: `Send images` pre-flight 409 + worker dequeue refusal in `/captioning/run`
  and `/captioning/pipeline`, plus `caption_setup.model_options` filtering & `providers_key`.
- 2.2: `strip_underscores` is prose-only (normalizes underscores in prose styles while
  preserving underscores in tag/booru/WD14 styles in both `/run` and `/pipeline`).
- N10: Batch captioning records `LlmUsage` (`source="batch_job"`, `job_id`, isolated from
  chat budgets, included in daily billed total) and enforces `analyst_daily_budget_tokens`
  (409 pre-flight and clean mid-job stop before dispatching new images).
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from PIL import Image as PilImage
from sqlalchemy import select

from backend.ml import openai_compat_captioner, wd14_tagger
from backend.ml.openai_compat_captioner import CaptionResult
from backend.models import BackgroundJob, Chat, Image, LlmUsage
from backend.services import analyst_images, caption_setup, chat_runner
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image, wait_for_job
from backend.tests.fake_llm import Reply
from backend.tests.test_chat_actions import _hold_worker


async def _create_provider(env, *, name: str, base_url: str, default_model: str = "fake-vision", **extra) -> dict:
    r = await env.client.post(
        f"{API}/providers/",
        json={
            "name": name,
            "base_url": base_url,
            "default_model": default_model,
            **extra,
        },
    )
    assert r.status_code == 201, r.text
    return r.json()


# ── 1.4-switch: Send images enforced in /run, /pipeline & caption_setup ───────


def test_send_images_preflight_409_in_run_and_pipeline(tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("send-images-preflight")
            await upload_image(env, ds["id"], "a.png", png_bytes())

            remote_off = await _create_provider(env, name="remote-off", base_url="https://api.example.com/v1")
            local_off = await _create_provider(
                env, name="local-off", base_url="http://127.0.0.1:1234/v1", send_images=False
            )
            local_on = await _create_provider(env, name="local-on", base_url="http://127.0.0.1:1235/v1")

            assert remote_off["sends_images"] is False
            assert local_off["sends_images"] is False
            assert local_on["sends_images"] is True

            # /run refuses remote-by-default and explicit-off local providers with 409.
            for p in (remote_off, local_off):
                r = await env.client.post(
                    f"{API}/captioning/run",
                    json={"dataset_id": ds["id"], "model": f"openai_compat:{p['id']}:fake-vision"},
                )
                assert r.status_code == 409, r.text
                assert "not set to receive images" in r.json()["detail"]
                assert "Settings → LLM Providers" in r.json()["detail"]

            # /pipeline refuses if step 1 OR step 2 selects a Send-images-off provider.
            for steps in (
                [
                    {"model": f"openai_compat:{remote_off['id']}:fake-vision"},
                    {"model": f"openai_compat:{local_on['id']}:fake-vision"},
                ],
                [
                    {"model": f"openai_compat:{local_on['id']}:fake-vision"},
                    {"model": f"openai_compat:{local_off['id']}:fake-vision"},
                ],
            ):
                r = await env.client.post(
                    f"{API}/captioning/pipeline",
                    json={"dataset_id": ds["id"], "steps": steps},
                )
                assert r.status_code == 409, r.text
                assert "not set to receive images" in r.json()["detail"]

            # Turning Send images ON lets remote provider run cleanly.
            patch = await env.client.patch(f"{API}/providers/{remote_off['id']}", json={"send_images": True})
            assert patch.status_code == 200 and patch.json()["sends_images"] is True

            async def _fake(image_path, **kwargs):
                return CaptionResult("remote ok")

            monkeypatch.setattr(openai_compat_captioner, "caption_image", _fake)
            r_ok = await env.client.post(
                f"{API}/captioning/run",
                json={"dataset_id": ds["id"], "model": f"openai_compat:{remote_off['id']}:fake-vision"},
            )
            assert r_ok.status_code == 200, r_ok.text
            job = await wait_for_job(env, r_ok.json()["job_id"])
            assert job["status"] == "completed", job

    run(scenario())


def test_send_images_worker_dequeue_refusal_in_run_and_pipeline(tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("send-images-dequeue")
            await upload_image(env, ds["id"], "a.png", png_bytes())

            prov = await _create_provider(env, name="flip-me", base_url="http://127.0.0.1:1234/v1", send_images=True)
            calls: list[str] = []

            async def _fake(image_path, **kwargs):
                calls.append(image_path)
                return CaptionResult("should not run")

            monkeypatch.setattr(openai_compat_captioner, "caption_image", _fake)

            # 1) /run: enqueue while send_images=True, flip off before worker dequeues.
            gate = await _hold_worker(env)
            r_run = await env.client.post(
                f"{API}/captioning/run",
                json={"dataset_id": ds["id"], "model": f"openai_compat:{prov['id']}:fake-vision"},
            )
            assert r_run.status_code == 200, r_run.text
            p_off = await env.client.patch(f"{API}/providers/{prov['id']}", json={"send_images": False})
            assert p_off.status_code == 200
            gate.set()

            job_run = await wait_for_job(env, r_run.json()["job_id"])
            assert job_run["status"] == "failed", job_run
            assert "not set to receive images" in (job_run["error_msg"] or "")
            assert calls == []

            # 2) /pipeline: re-enable to enqueue, flip off before worker dequeues.
            p_on = await env.client.patch(f"{API}/providers/{prov['id']}", json={"send_images": True})
            assert p_on.status_code == 200
            gate2 = await _hold_worker(env)
            r_pipe = await env.client.post(
                f"{API}/captioning/pipeline",
                json={
                    "dataset_id": ds["id"],
                    "steps": [
                        {"model": f"openai_compat:{prov['id']}:fake-vision"},
                        {"model": f"openai_compat:{prov['id']}:fake-vision"},
                    ],
                },
            )
            assert r_pipe.status_code == 200, r_pipe.text
            p_off2 = await env.client.patch(f"{API}/providers/{prov['id']}", json={"send_images": False})
            assert p_off2.status_code == 200
            gate2.set()

            job_pipe = await wait_for_job(env, r_pipe.json()["job_id"])
            assert job_pipe["status"] == "failed", job_pipe
            assert "not set to receive images" in (job_pipe["error_msg"] or "")
            assert calls == []

    run(scenario())


def test_caption_setup_model_options_filters_send_images_and_updates_providers_key(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            remote_off = await _create_provider(env, name="rem-off", base_url="https://api.example.com/v1")
            remote_on = await _create_provider(
                env, name="rem-on", base_url="https://api2.example.com/v1", send_images=True
            )
            local_on = await _create_provider(env, name="loc-on", base_url="http://127.0.0.1:1234/v1")

            async with env.Session() as db:
                opts1 = await caption_setup.model_options(db)
                key1 = caption_setup.providers_key(opts1)
            vals1 = {o.value for o in opts1}
            assert f"openai_compat:{remote_off['id']}:fake-vision" not in vals1
            assert f"openai_compat:{remote_on['id']}:fake-vision" in vals1
            assert f"openai_compat:{local_on['id']}:fake-vision" in vals1

            # Toggling Send images off on local_on drops it and changes providers_key.
            r = await env.client.patch(f"{API}/providers/{local_on['id']}", json={"send_images": False})
            assert r.status_code == 200
            async with env.Session() as db:
                opts2 = await caption_setup.model_options(db)
                key2 = caption_setup.providers_key(opts2)
            vals2 = {o.value for o in opts2}
            assert f"openai_compat:{local_on['id']}:fake-vision" not in vals2
            assert key2 != key1

    run(scenario())


# ── 2.2: strip_underscores is prose-only in /run & /pipeline ──────────────────


@pytest.mark.parametrize(
    ("style", "raw_caption", "existing", "delimiter_mode", "expected"),
    [
        # Prose styles normalize underscores.
        ("detailed", "A woman with long_hair and blue_eyes.", "", "overwrite", "A woman with long hair and blue eyes."),
        ("short", "long_hair girl in dark_forest.", "", "overwrite", "long hair girl in dark forest."),
        # Tag / booru styles preserve underscores in both new and merged existing tags.
        ("tags", "1girl, long_hair, blue_eyes", "", "overwrite", "1girl, long_hair, blue_eyes"),
        ("booru", "solo, blue_eyes, school_uniform", "1girl, long_hair", "append", "1girl, long_hair, solo, blue_eyes, school_uniform"),
        ("danbooru", "open_mouth, looking_at_viewer", "long_hair", "prepend", "open_mouth, looking_at_viewer, long_hair"),
    ],
)
def test_strip_underscores_prose_only_in_run(tmp_path, monkeypatch, style, raw_caption, existing, delimiter_mode, expected):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset(f"underscores-run-{style}")
            img = await upload_image(env, ds["id"], "a.png", png_bytes())
            if existing:
                await env.client.put(f"{API}/captions/image/{img['id']}", json={"caption_text": existing})

            prov = await _create_provider(env, name="p", base_url="http://127.0.0.1:1234/v1")

            async def _fake(image_path, **kwargs):
                return CaptionResult(raw_caption)

            monkeypatch.setattr(openai_compat_captioner, "caption_image", _fake)

            r = await env.client.post(
                f"{API}/captioning/run",
                json={
                    "dataset_id": ds["id"],
                    "model": f"openai_compat:{prov['id']}:fake-vision",
                    "style": style,
                    "overwrite": True,
                    "strip_underscores": True,
                    "append_tags": True,
                    "delimiter_mode": delimiter_mode,
                },
            )
            assert r.status_code == 200, r.text
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "completed", job
            async with env.Session() as db:
                assert (await db.get(Image, img["id"])).caption_text == expected

    run(scenario())


def test_strip_underscores_preserves_wd14_tags_in_run_and_pipeline(tmp_path, monkeypatch):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("underscores-wd14-pipe")
            img = await upload_image(env, ds["id"], "a.png", png_bytes())
            await env.client.put(f"{API}/captions/image/{img['id']}", json={"caption_text": "1girl, short_hair"})
            prov = await _create_provider(env, name="p", base_url="http://127.0.0.1:1234/v1")

            monkeypatch.setattr(wd14_tagger, "ensure_loaded", lambda *a, **kw: None)
            monkeypatch.setattr(wd14_tagger, "tag_image_sync", lambda *a, **kw: "long_hair, blue_eyes")

            # 1) WD14 in /run even with style="detailed" preserves underscores.
            r1 = await env.client.post(
                f"{API}/captioning/run",
                json={
                    "dataset_id": ds["id"],
                    "model": "wd14:swinv2",
                    "style": "detailed",
                    "overwrite": True,
                    "strip_underscores": True,
                    "append_tags": True,
                    "delimiter_mode": "append",
                },
            )
            assert r1.status_code == 200, r1.text
            assert (await wait_for_job(env, r1.json()["job_id"]))["status"] == "completed"
            async with env.Session() as db:
                assert (await db.get(Image, img["id"])).caption_text == "1girl, short_hair, long_hair, blue_eyes"

            # 2) /pipeline: step 1 prose normalizes underscores; step 2 booru tags preserve underscores
            #    while appending to step 1's prose.
            async def _fake(image_path, **kwargs):
                if kwargs.get("style") == "booru":
                    return CaptionResult("open_mouth, looking_at_viewer")
                return CaptionResult("A girl with long_hair in sunlit_room")

            monkeypatch.setattr(openai_compat_captioner, "caption_image", _fake)

            r2 = await env.client.post(
                f"{API}/captioning/pipeline",
                json={
                    "dataset_id": ds["id"],
                    "overwrite": True,
                    "steps": [
                        {
                            "model": f"openai_compat:{prov['id']}:fake-vision",
                            "style": "detailed",
                            "strip_underscores": True,
                            "delimiter_mode": "overwrite",
                        },
                        {
                            "model": f"openai_compat:{prov['id']}:fake-vision",
                            "style": "booru",
                            "strip_underscores": True,
                            "append_tags": True,
                            "delimiter_mode": "append",
                        },
                    ],
                },
            )
            assert r2.status_code == 200, r2.text
            assert (await wait_for_job(env, r2.json()["job_id"]))["status"] == "completed"
            async with env.Session() as db:
                cap = (await db.get(Image, img["id"])).caption_text
            assert cap == "A girl with long hair in sunlit room, open_mouth, looking_at_viewer"

    run(scenario())


# ── N10: Batch captioning LlmUsage recording & daily billed budget ────────────


def test_caption_image_records_usage_variants(tmp_path):
    img_path = tmp_path / "img.png"
    PilImage.new("RGB", (32, 32), (10, 20, 30)).save(img_path)

    class _StatusErr(Exception):
        def __init__(self, status_code: int):
            super().__init__(f"HTTP {status_code}")
            self.status_code = status_code

    class _StubClient:
        def __init__(self, outcome):
            self._outcome = outcome
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

        async def _create(self, **_kw):
            if isinstance(self._outcome, Exception):
                raise self._outcome
            return self._outcome

        async def close(self):
            pass

    async def scenario():
        async with api_env(tmp_path) as env:
            prov = await _create_provider(
                env, name="billed-p", base_url="https://api.example.com/v1", send_images=True
            )
            pid = prov["id"]
            async with env.Session() as db:
                for jid in ("job-1", "job-2", "job-500", "job-400", "job-429", "job-unbilled-500"):
                    db.add(BackgroundJob(id=jid, job_type="caption", total_items=1))
                await db.commit()

            # 1) Exact usage + cached tokens + hidden reasoning tokens (total > prompt + completion).
            resp_exact = SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="a red car"), finish_reason="stop")],
                usage=SimpleNamespace(
                    prompt_tokens=300,
                    completion_tokens=20,
                    total_tokens=420,
                    prompt_tokens_details=SimpleNamespace(cached_tokens=100),
                ),
            )
            res = await openai_compat_captioner.caption_image(
                str(img_path),
                base_url="https://api.example.com/v1",
                api_key="k",
                model_name="m",
                client=_StubClient(resp_exact),
                provider_id=pid,
                billed=True,
                record_usage=True,
                usage_source="batch_job",
                job_id="job-1",
            )
            assert res == CaptionResult("a red car")

            # 2) Missing usage -> falls back to IMAGE_TOKENS + prompt estimate.
            resp_no_usage = SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="hello world"), finish_reason="stop")],
                usage=None,
            )
            await openai_compat_captioner.caption_image(
                str(img_path),
                base_url="https://api.example.com/v1",
                api_key="k",
                model_name="m",
                custom_prompt="describe this",
                client=_StubClient(resp_no_usage),
                provider_id=pid,
                billed=True,
                record_usage=True,
                usage_source="batch_job",
                job_id="job-2",
            )

            # 3) Billed 500 error -> still records estimated usage.
            with pytest.raises(_StatusErr):
                await openai_compat_captioner.caption_image(
                    str(img_path),
                    base_url="https://api.example.com/v1",
                    api_key="k",
                    model_name="m",
                    custom_prompt="describe",
                    client=_StubClient(_StatusErr(500)),
                    provider_id=pid,
                    billed=True,
                    record_usage=True,
                    usage_source="batch_job",
                    job_id="job-500",
                )

            # 4) Billed 400/429 refusal -> does NOT record usage.
            for code in (400, 429):
                with pytest.raises(_StatusErr):
                    await openai_compat_captioner.caption_image(
                        str(img_path),
                        base_url="https://api.example.com/v1",
                        api_key="k",
                        model_name="m",
                        client=_StubClient(_StatusErr(code)),
                        provider_id=pid,
                        billed=True,
                        record_usage=True,
                        usage_source="batch_job",
                        job_id=f"job-{code}",
                    )

            # 5) Unbilled 500 error -> does NOT record usage.
            with pytest.raises(_StatusErr):
                await openai_compat_captioner.caption_image(
                    str(img_path),
                    base_url="http://127.0.0.1:1234/v1",
                    api_key="",
                    model_name="m",
                    client=_StubClient(_StatusErr(500)),
                    provider_id=pid,
                    billed=False,
                    record_usage=True,
                    usage_source="batch_job",
                    job_id="job-unbilled-500",
                )

            async with env.Session() as db:
                rows = list((await db.execute(select(LlmUsage).order_by(LlmUsage.id))).scalars().all())
            by_job = {r.job_id: r for r in rows}
            assert set(by_job) == {"job-1", "job-2", "job-500"}

            r1 = by_job["job-1"]
            assert (r1.tokens_in, r1.tokens_out, r1.tokens_cached) == (300, 120, 100)
            assert r1.estimated is False and r1.billed is True and r1.source == "batch_job"

            r2 = by_job["job-2"]
            assert r2.tokens_in == analyst_images.IMAGE_TOKENS + chat_runner.estimate_tokens(len("describe this"))
            assert r2.tokens_out >= 1 and r2.estimated is True and r2.source == "batch_job"

            r500 = by_job["job-500"]
            assert r500.tokens_in == analyst_images.IMAGE_TOKENS + chat_runner.estimate_tokens(len("describe"))
            assert r500.tokens_out == 1 and r500.estimated is True and r500.billed is True

    run(scenario())


def test_batch_captioning_records_usage_and_enforces_daily_budget(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("budget-ds")
            for n in ("a.png", "b.png", "c.png"):
                await upload_image(env, ds["id"], n, png_bytes())

            # Local URL with billed=True so fake_llm serves it as a billed provider.
            billed_prov = await _create_provider(
                env,
                name="billed-fake",
                base_url="http://localhost:9/v1",
                default_model="fake-vision",
                billed=True,
                send_images=True,
            )
            free_prov = await _create_provider(
                env,
                name="free-fake",
                base_url="http://localhost:9/v1",
                default_model="fake-vision",
                billed=False,
                send_images=True,
            )

            # Set daily budget to 1000 tokens (schema minimum). First image consumes 1200 tokens ->
            # job stops cleanly mid-job before dispatching images 2 and 3.
            p_budget = await env.client.patch(
                f"{API}/settings/thresholds",
                json={"analyst_daily_budget_tokens": 1000, "analyst_chat_budget_tokens": 1000},
            )
            assert p_budget.status_code == 200, p_budget.text
            fake_llm.replies.extend([
                Reply(text="first caption", prompt_tokens=1000, completion_tokens=200),
                Reply(text="second caption", prompt_tokens=1000, completion_tokens=200),
                Reply(text="third caption", prompt_tokens=1000, completion_tokens=200),
            ])
            fake_llm.requests.clear()

            r = await env.client.post(
                f"{API}/captioning/run",
                json={
                    "dataset_id": ds["id"],
                    "model": f"openai_compat:{billed_prov['id']}:fake-vision",
                    "overwrite": True,
                },
            )
            assert r.status_code == 200, r.text
            job_id = r.json()["job_id"]
            job = await wait_for_job(env, job_id)
            assert job["status"] == "completed", job
            assert job["done_items"] == 1
            assert len(fake_llm.requests) == 1
            assert job["result_data"]["budget_stopped"] is True
            assert "Daily billed token budget reached" in job["result_data"]["budget_message"]
            assert job["result_data"]["failed_count"] == 0

            # Usage recorded under source="batch_job" with job_id; isolated from chat budget,
            # counted in daily billed total.
            async with env.Session() as db:
                chat = Chat(dataset_id=ds["id"], title="c", provider_id=billed_prov["id"], model="fake-vision")
                db.add(chat)
                await db.commit()
                assert await chat_runner.billed_used(db, chat_id=chat.id) == 0
                assert await chat_runner.billed_used(db) == 1200
                usage_rows = list((await db.execute(
                    select(LlmUsage).where(LlmUsage.source == "batch_job", LlmUsage.job_id == job_id)
                )).scalars().all())
            assert len(usage_rows) == 1
            assert usage_rows[0].tokens_in == 1000 and usage_rows[0].tokens_out == 200

            # Pre-flight 409 on both /run and /pipeline now that daily budget (1000) is reached.
            r_run_409 = await env.client.post(
                f"{API}/captioning/run",
                json={"dataset_id": ds["id"], "model": f"openai_compat:{billed_prov['id']}:fake-vision"},
            )
            assert r_run_409.status_code == 409 and "Daily billed token budget reached" in r_run_409.text

            r_pipe_409 = await env.client.post(
                f"{API}/captioning/pipeline",
                json={
                    "dataset_id": ds["id"],
                    "steps": [
                        {"model": f"openai_compat:{free_prov['id']}:fake-vision"},
                        {"model": f"openai_compat:{billed_prov['id']}:fake-vision"},
                    ],
                },
            )
            assert r_pipe_409.status_code == 409 and "Daily billed token budget reached" in r_pipe_409.text

            # Unbilled local provider is NOT blocked by daily billed budget.
            fake_llm.replies.clear()
            fake_llm.requests.clear()
            r_free = await env.client.post(
                f"{API}/captioning/run",
                json={
                    "dataset_id": ds["id"],
                    "model": f"openai_compat:{free_prov['id']}:fake-vision",
                    "overwrite": True,
                },
            )
            assert r_free.status_code == 200, r_free.text
            free_job = await wait_for_job(env, r_free.json()["job_id"])
            assert free_job["status"] == "completed", free_job
            assert free_job["done_items"] == 3

            # Raise daily budget to 2000 (800 left) and verify /pipeline stops mid-job cleanly
            # after 1 billed image consumes 1000 tokens (total 2200 >= 2000).
            p_raise = await env.client.patch(f"{API}/settings/thresholds", json={"analyst_daily_budget_tokens": 2000})
            assert p_raise.status_code == 200, p_raise.text
            fake_llm.replies.clear()
            fake_llm.replies.extend([
                Reply(text="pipe step 1 img 1", prompt_tokens=800, completion_tokens=200),
                Reply(text="should not run", prompt_tokens=800, completion_tokens=200),
            ])
            fake_llm.requests.clear()

            r_pipe = await env.client.post(
                f"{API}/captioning/pipeline",
                json={
                    "dataset_id": ds["id"],
                    "overwrite": True,
                    "steps": [
                        {"model": f"openai_compat:{billed_prov['id']}:fake-vision"},
                        {"model": f"openai_compat:{billed_prov['id']}:fake-vision"},
                    ],
                },
            )
            assert r_pipe.status_code == 200, r_pipe.text
            pipe_job = await wait_for_job(env, r_pipe.json()["job_id"])
            assert pipe_job["status"] == "completed", pipe_job
            assert pipe_job["done_items"] == 1
            assert len(fake_llm.requests) == 1
            assert pipe_job["result_data"]["budget_stopped"] is True
            assert "Daily billed token budget reached" in pipe_job["result_data"]["budget_message"]

    run(scenario())
