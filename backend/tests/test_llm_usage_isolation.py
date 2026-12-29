"""Unified `LlmUsage` ledger isolation & batch-job billing tests (M13 Phase 3 PR 2).

Verifies:
- `chat_runner.billed_used(db, chat_id=...)` sums ONLY `LlmUsage.source == "chat"` rows so
  batch jobs (`source="batch_job"`) and future plan jobs (`source="plan_job"`) never eat
  into an interactive chat's `analyst_chat_budget_tokens`.
- `chat_runner.billed_used(db)` (daily budget) sums ALL billed rows across every source.
- `look_for` and `attribute_tag` jobs record `LlmUsage` rows with `source="batch_job"`
  and `job_id`.
"""
from __future__ import annotations

import io

from PIL import Image as PilImage
from sqlalchemy import select

from backend.models import Chat, Dataset, LlmUsage, OpenAIProvider
from backend.services import chat_runner
from backend.tests.conftest import API, api_env, run, upload_image, wait_for_job
from backend.tests.fake_llm import Reply


def _png_bytes(color=(200, 30, 30)) -> bytes:
    im = PilImage.new("RGB", (64, 64), color)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    im.close()
    return buf.getvalue()


def test_billed_used_isolates_chat_from_batch_and_sums_daily(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            async with env.Session() as db:
                ds = Dataset(name="usage-ds", folder_path=str(tmp_path / "ds"))
                db.add(ds)
                prov = OpenAIProvider(
                    name="remote-billed",
                    base_url="https://api.example.com/v1",
                    default_model="m1",
                    billed=True,
                )
                db.add(prov)
                await db.flush()
                chat = Chat(dataset_id=ds.id, title="c1", provider_id=prov.id, model="m1")
                db.add(chat)
                await db.commit()
                chat_id = chat.id
                prov_id = prov.id

            # Record one interactive chat call, one batch_job call, one plan_job call, and one unbilled call.
            await chat_runner.record_llm_usage(
                provider_id=prov_id, tokens_in=100, tokens_out=50, billed=True,
                source="chat", chat_id=chat_id,
            )
            await chat_runner.record_llm_usage(
                provider_id=prov_id, tokens_in=5000, tokens_out=1000, billed=True,
                source="batch_job", chat_id=chat_id,
            )
            await chat_runner.record_llm_usage(
                provider_id=prov_id, tokens_in=2000, tokens_out=500, billed=True,
                source="plan_job", chat_id=chat_id,
            )
            await chat_runner.record_llm_usage(
                provider_id=prov_id, tokens_in=9999, tokens_out=9999, billed=False,
                source="chat", chat_id=chat_id,
            )

            async with env.Session() as db:
                # Chat budget sees ONLY `source == "chat"` billed rows (150), never batch/plan jobs.
                assert await chat_runner.billed_used(db, chat_id=chat_id) == 150
                # Daily budget sums ALL billed rows across all sources (150 + 6000 + 2500 = 8650).
                assert await chat_runner.billed_used(db) == 8650

    run(scenario())


def test_look_for_writes_batch_job_llm_usage(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            p = (await env.client.post(f"{API}/providers/", json={
                "name": "lf-prov",
                "base_url": "http://localhost:9/v1",
                "default_model": "fake-vision",
                "billed": True,
                "send_images": True,
            })).json()
            # Pass logprobs and vision probes for look-for eligibility.
            probe_r = await env.client.post(f"{API}/providers/{p['id']}/probe-logprobs", json={})
            assert probe_r.status_code == 200 and probe_r.json()["ok"] is True
            vprobe_r = await env.client.post(f"{API}/providers/{p['id']}/probe-vision", json={})
            assert vprobe_r.status_code == 200 and vprobe_r.json()["ok"] is True

            ds = (await env.client.post(f"{API}/datasets/", json={"name": "lf-ds"})).json()
            for i in range(2):
                await upload_image(env, ds["id"], f"img{i}.png", data=_png_bytes())

            r = await env.client.post(f"{API}/look-for/runs", json={
                "dataset_id": ds["id"],
                "phrase": "red",
                "provider_id": p["id"],
                "model": "fake-vision",
                "trial_size": 0,
            })
            assert r.status_code == 200, r.text
            job_id = r.json()["job_id"]
            job = await wait_for_job(env, job_id)
            assert job["status"] == "completed", job

            async with env.Session() as db:
                batch_rows = list((await db.execute(
                    select(LlmUsage).where(LlmUsage.source == "batch_job", LlmUsage.job_id == job_id)
                )).scalars().all())
            assert len(batch_rows) == 2
            assert all(u.billed is True and u.chat_id is None and u.tokens_in > 0 for u in batch_rows)

    run(scenario())


def test_attribute_tag_job_usage_does_not_block_chat_budget(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            p = (await env.client.post(f"{API}/providers/", json={
                "name": "tag-billed",
                "base_url": "http://localhost:9/v1",
                "default_model": "fake-vision",
                "billed": True,
                "send_images": True,
                "max_tokens": 256,
            })).json()
            # Pass vision probe (no logprobs probe needed for attribute tagging!).
            vp = await env.client.post(f"{API}/providers/{p['id']}/probe-vision", json={})
            assert vp.status_code == 200 and vp.json()["ok"] is True

            ds = (await env.client.post(f"{API}/datasets/", json={"name": "tag-usage-ds"})).json()
            for i in range(2):
                await upload_image(env, ds["id"], f"i{i}.png", data=_png_bytes())

            ax = (await env.client.post(f"{API}/datasets/{ds['id']}/attributes/axes", json={
                "key": "subject",
                "display_name": "Subject",
                "kind": "single",
                "allowed_values": [{"key": "character"}, {"key": "scenery"}],
            })).json()
            assert ax["key"] == "subject"

            # Set tight chat budget (1000) but generous daily budget (500_000).
            await env.client.patch(f"{API}/settings/thresholds", json={
                "analyst_chat_budget_tokens": 1000,
                "analyst_daily_budget_tokens": 500_000,
            })

            fake_llm.replies.extend([
                Reply(text='{"subject": "character"}', prompt_tokens=2000, completion_tokens=20),
                Reply(text='{"subject": "scenery"}', prompt_tokens=2000, completion_tokens=20),
            ])
            start = await env.client.post(f"{API}/datasets/{ds['id']}/attributes/tag-runs", json={
                "provider_id": p["id"],
                "model": "fake-vision",
                "mode": "full",
                "batch_mode": "1x1",
            })
            assert start.status_code == 200, start.text
            job_id = start.json()["job_id"]
            job = await wait_for_job(env, job_id)
            assert job["status"] == "completed", job

            async with env.Session() as db:
                chat = Chat(dataset_id=ds["id"], title="t", provider_id=p["id"], model="fake-vision")
                db.add(chat)
                await db.commit()
                # Tagging used 4,040 billed tokens under source="batch_job":
                # chat budget stays 0, daily budget sees >= 4,040.
                assert await chat_runner.billed_used(db, chat_id=chat.id) == 0
                assert await chat_runner.billed_used(db) >= 4040
                batch_rows = list((await db.execute(
                    select(LlmUsage).where(LlmUsage.source == "batch_job", LlmUsage.job_id == job_id)
                )).scalars().all())
                assert len(batch_rows) == 2

    run(scenario())


def test_yes_no_call_usage_counts_hidden_thinking_tokens(tmp_path):
    """Finding 7: `yes_no_call._record_usage` uses `chat_stream.usage_tokens` so hidden
    reasoning tokens counted in `total_tokens` (outside `completion_tokens`) are billed."""
    from types import SimpleNamespace
    from backend.services import yes_no_call

    async def scenario():
        async with api_env(tmp_path) as env:
            usage = SimpleNamespace(prompt_tokens=16, completion_tokens=57, total_tokens=833)
            await yes_no_call._record_usage(
                SimpleNamespace(id=None, billed=True),
                SimpleNamespace(usage=usage),
                1,
                source="batch_job",
            )
            async with env.Session() as db:
                row = (await db.execute(select(LlmUsage))).scalars().one()
                assert row.tokens_in == 16
                assert row.tokens_out == 817
                assert row.estimated is False

    run(scenario())
