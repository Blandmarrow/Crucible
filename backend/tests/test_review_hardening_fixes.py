"""Regression tests for Pre-M14 Settings & Pipeline Hardening branch review fixes
(Findings #1–#6, #10, #12, #13, #16, and swept-job `image_px` resume)."""
import json
from types import SimpleNamespace

from PIL import Image as PilImage
from sqlalchemy import delete, select

from backend.models import BackgroundJob, ComfyRow, Image, OpenAIProvider
from backend.models.analyst_plan import VisualAuditRun
from backend.services import (
    analyst_context,
    analyst_images,
    analyst_plan_service,
    attribute_tagger,
    caption_check,
    visual_audit_service,
)
from backend.services.export_service import _write_image
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image, wait_for_job
from backend.tests.fake_llm import Reply
from backend.tests.test_pass2b_token_ceilings import (
    MODEL,
    _chat_reqs,
    _create_comfy_plan,
    _create_provider,
)
from backend.tests.test_run_loop import GOOD, _loop, _loop_plan, _spec, _seeded_workflow
from backend.tests.test_run_paid_calls import (
    CAPTION,
    GOLD,
    RUN_STAGES,
    _caption_jobs,
    _captioned_by,
    _provider,
)
from backend.tests.test_run_stepping import _start, wait_for_run
from backend.tests.test_run_dry_run import _dry


# ── Finding #1: Caption budget stop fails run stage and records not_sent ─────


def test_caption_budget_stop_fails_run_stage_and_resume_finishes_rest(tmp_path, monkeypatch):
    async def go():
        async with api_env(tmp_path) as env:
            _f, ds, plan_id = await _loop_plan(env, monkeypatch, _spec(GOOD, GOLD, count=2))
            model = await _provider(env, billed=True)
            pid = model.split(":")[1]
            await env.client.patch(
                f"{API}/settings/thresholds",
                json={"analyst_daily_budget_tokens": 1000},
            )
            import backend.ml.openai_compat_captioner as mod
            from backend.services.chat_runner import record_llm_usage

            calls = 0

            async def fake(image_path, **kw):
                nonlocal calls
                calls += 1
                await record_llm_usage(
                    provider_id=pid,
                    tokens_in=1000,
                    tokens_out=200,
                    billed=True,
                    source="batch_job",
                    job_id=kw["job_id"],
                )
                return CAPTION

            monkeypatch.setattr(mod, "caption_image", fake)
            out_dir = tmp_path / "out"
            code, body = await _start(
                env,
                ds["id"],
                plan_id,
                RUN_STAGES + ["export"],
                caption={"model": model},
                export={"output_dir": str(out_dir), "format": "kohya"},
            )
            assert code == 200
            out = await wait_for_run(env, body["id"], timeout=60)
            # Caption stage must fail instead of proceeding to export uncaptioned images.
            assert out["status"] == "failed"
            stages = {s["key"]: s for s in out["stages"]}
            assert stages["caption"]["status"] == "failed"
            assert "1 image captioned" in (stages["caption"]["summary"] or "")
            assert "not sent" in (stages["caption"]["summary"] or "")
            assert stages["export"]["status"] == "pending"
            assert not out_dir.exists()

            job = (await _caption_jobs(env))[-1]
            assert job.result_data["budget_stopped"] is True
            assert job.result_data["not_sent"] == 3
            assert len(await _captioned_by(env, ds["id"], model)) == 1
            assert calls == 1

            # Raising the budget and resuming captions only the remaining 3 images, then exports.
            await env.client.patch(
                f"{API}/settings/thresholds",
                json={"analyst_daily_budget_tokens": 100_000},
            )
            r_res = await env.client.post(f"{API}/runs/{body['id']}/resume")
            assert r_res.status_code == 200
            out2 = await wait_for_run(env, body["id"], timeout=60)
            assert out2["status"] == "completed"
            assert len(await _captioned_by(env, ds["id"], model)) == 4
            assert calls == 4

    run(go())


def test_analyst_context_reports_budget_stopped_caption_job():
    action = SimpleNamespace(
        action="caption",
        arg=None,
        arg2=None,
        scope_kind="all",
        scope_refs={},
        status="done",
        count_at_proposal=4,
        result={"caption_job_id": "j-budget", "images": 4},
        error=None,
    )
    jobs = {
        "j-budget": (
            "completed",
            {"budget_stopped": True, "not_sent": 3, "failed_count": 0},
        )
    }
    line, _used, _exposed = analyst_context._format_past_action(
        action, {"numbers": True}, jobs
    )
    assert "stopped at daily budget (3 not sent)" in line
    assert "job completed" not in line


# ── Finding #2: Run preflight catches Send images off and exhausted budget ───


def test_run_preflight_blocks_send_images_off_and_daily_budget(tmp_path, monkeypatch):
    async def go():
        async with api_env(tmp_path) as env:
            _f, ds, plan_id = await _loop_plan(
                env, monkeypatch, _spec(GOOD, count=1), workflow=_seeded_workflow()
            )
            # Remote provider defaults to send_images=False.
            r = await env.client.post(
                f"{API}/providers/",
                json={
                    "name": "cloud-off",
                    "base_url": "https://api.example.com/v1",
                    "default_model": "vl",
                },
            )
            pid = r.json()["id"]
            model = f"openai_compat:{pid}:vl"
            kw = dict(caption={"model": model}, loop=_loop(max_images=1, max_paid_calls=1))

            code, rep = await _dry(env, ds["id"], plan_id, ["prompts", "generate", "caption"], **kw)
            assert code == 200
            assert rep["ok"] is False
            assert any(c["key"] == "caption_send_images" and c["level"] == "error" for c in rep["checks"])

            start_code, start_body = await _start(env, ds["id"], plan_id, ["prompts", "generate", "caption"], **kw)
            assert start_code == 409
            assert "Send images" in start_body["detail"]

            # Turn Send images on, but exhaust daily billed token budget first.
            await env.client.patch(f"{API}/providers/{pid}", json={"send_images": True})
            r_thr = await env.client.patch(
                f"{API}/settings/thresholds",
                json={"analyst_daily_budget_tokens": 1000},
            )
            assert r_thr.status_code == 200
            from backend.services.chat_runner import record_llm_usage

            await record_llm_usage(
                provider_id=pid, tokens_in=800, tokens_out=400, billed=True, source="batch_job"
            )
            code2, rep2 = await _dry(env, ds["id"], plan_id, ["prompts", "generate", "caption"], **kw)
            assert code2 == 200
            assert rep2["ok"] is False
            assert any(c["key"] == "caption_daily_budget" and c["level"] == "error" for c in rep2["checks"])

            start_code2, start_body2 = await _start(env, ds["id"], plan_id, ["prompts", "generate", "caption"], **kw)
            assert start_code2 == 409
            assert "Daily billed token budget" in start_body2["detail"]

    run(go())


# ── Finding #3: Truncated ComfyUI JSON replies never save syntax junk ────────


def test_truncated_prompt_json_salvages_complete_strings_only(fake_llm, tmp_path):
    async def go():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("trunc-prompts")
            plan = await _create_comfy_plan(env, ds["id"])
            pid = await _create_provider(env, max_tokens=300)

            # Case 1: one complete prompt + one truncated string inside JSON object.
            fake_llm.replies.append(
                Reply(
                    text='{\n  "prompts": [\n    "A knight on a hill, dawn light",\n    "A witch in a swamp, moonli',
                    finish_reason="length",
                )
            )
            r = await env.client.post(
                f"{API}/comfy/plans/{plan}/generate-prompts",
                json={"provider_id": pid, "instruction": "x", "batch_size": 4, "target_count": 1},
            )
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "completed"
            async with env.Session() as db:
                rows = [
                    x.values
                    for x in (await db.execute(select(ComfyRow).order_by(ComfyRow.sort_order))).scalars()
                ]
            assert rows == [{"prompt": "A knight on a hill, dawn light"}]

            # Case 2: cut off before any complete prompt string -> fails with max-tokens advice.
            fake_llm.replies.append(
                Reply(
                    text='{\n  "prompts": [\n    "A knight on a hill, still cut off',
                    finish_reason="length",
                )
            )
            r2 = await env.client.post(
                f"{API}/comfy/plans/{plan}/generate-prompts",
                json={"provider_id": pid, "instruction": "y", "batch_size": 4, "target_count": 2},
            )
            job2 = await wait_for_job(env, r2.json()["job_id"])
            assert job2["status"] == "failed"
            assert "max tokens" in (job2["error_msg"] or "").lower()

    run(go())


# ── Finding #4: 16-bit greyscale export scales cleanly to 8-bit JPEG ─────────


def test_i16_greyscale_exports_to_jpeg_without_clipping_to_white(tmp_path):
    im = PilImage.new("I;16", (64, 64))
    im.putdata([(x * 1000) % 65536 for x in range(64 * 64)])
    src = tmp_path / "depth.png"
    dst = tmp_path / "depth.jpg"
    im.save(src)
    im.close()

    _write_image(src, dst, "jpeg", 95, None)
    with PilImage.open(dst) as out:
        assert out.mode == "L"
        import numpy as np

        pixels = np.asarray(out, dtype=np.uint8).ravel()
        mean = float(pixels.mean())
        # Uniform 0..65535 ramp scaled by >> 8 has mean ~127, not ~254.4!
        assert 100.0 <= mean <= 155.0
        assert int(pixels.min()) < 20
        assert int(pixels.max()) > 235


# ── Finding #5: capped_by_probe refuses vision jobs while failed_px matches ──


def test_capped_vision_probe_blocks_all_vision_jobs_until_max_px_lowered(fake_llm, tmp_path):
    async def go():
        async with api_env(tmp_path) as env:
            pid = await _create_provider(env)
            async with env.Session() as db:
                p = await db.get(OpenAIProvider, pid)
                p.max_image_px = 4096
                p.vision_probe = {
                    MODEL: {
                        "ok": True,
                        "checked_at": "2026-12-29T00:00:00+00:00",
                        "detail": "Passed at 256 px",
                        "probe_px": 256,
                        "capped_by_probe": True,
                        "failed_px": 4096,
                    }
                }
                await db.commit()
                await db.refresh(p)

                err_cc = caption_check.eligibility_error(p, MODEL)
                err_at = attribute_tagger.eligibility_error(p, MODEL)
                gate = analyst_images.image_gate(p, MODEL, {"images": True})
                assert err_cc is not None and "lower max image size" in err_cc.lower()
                assert err_at is not None and "lower max image size" in err_at.lower()
                assert gate == "capped_by_probe"

                # Options endpoints mark the capped model as not ready.
                cc_opts = await caption_check.check_options(db)
                prov_cc = next(pr for pr in cc_opts.providers if pr.id == pid)
                assert next(m for m in prov_cc.models if m.model == MODEL).vision_ok is False

                at_opts = await attribute_tagger.tag_options(db)
                prov_at = next(pr for pr in at_opts["providers"] if pr["id"] == pid)
                assert next(m for m in prov_at["models"] if m["model"] == MODEL)["ok"] is False

                # If max_image_px no longer matches failed_px (e.g. lowered to 1024),
                # the stale failed_px=4096 cap no longer blocks.
                p.max_image_px = 1024
                assert caption_check.eligibility_error(p, MODEL) is None
                assert attribute_tagger.eligibility_error(p, MODEL) is None
                assert analyst_images.image_gate(p, MODEL, {"images": True}) is None

    run(go())


# ── Finding #6: Low max_tokens stops immediately at ceiling with clear error ─


def test_visual_audit_multipart_low_ceiling_stops_without_wasted_calls(fake_llm, tmp_path):
    async def go():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("va-low-cap")
            ids = [
                (await upload_image(env, ds["id"], f"{i}.png", png_bytes((200, 40 * i, 40))))["id"]
                for i in range(4)
            ]
            pid = await _create_provider(
                env, name="m100", max_tokens=100, recommended_batch_mode="multi_part"
            )
            fake_llm.replies.extend(
                [Reply(text='{"A1": {"verdict": "keep", "reason": "a long reaso', finish_reason="length")] * 10
            )
            async with env.Session() as db:
                st = await visual_audit_service.start_run(
                    db, ds["id"], provider_id=pid, model=MODEL, audit_goal="g", image_ids=ids
                )
            job = await wait_for_job(env, st["job_id"])
            # 1 call at 100 (no wasted json_schema retry and no 4x 1x1 fallback calls).
            assert [q["max_tokens"] for q in _chat_reqs(fake_llm)] == [100]
            assert job["status"] == "failed"
            assert all("100-token limit" in f["error"] for f in job["result_data"]["failed"])

    run(go())


# ── Finding #10: Visual Audit retries once as JPEG when PNG is refused ───────


def test_visual_audit_retries_once_as_jpeg_on_png_413_rejection(fake_llm, tmp_path):
    async def go():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("va-png-fallback")
            img = await upload_image(env, ds["id"], "p1.png", png_bytes((90, 140, 210)))
            pid = await _create_provider(env, name="va-413", recommended_batch_mode="1x1")
            fake_llm.replies.extend([
                Reply(status=413, error={"error": {"message": "Request entity too large"}}),
                Reply(text=json.dumps({"verdict": "keep", "reason": "sharp and clean"})),
            ])
            async with env.Session() as db:
                st = await visual_audit_service.start_run(
                    db,
                    ds["id"],
                    provider_id=pid,
                    model=MODEL,
                    audit_goal="sharp",
                    image_ids=[img["id"]],
                    batch_mode="1x1",
                    lossless_images=True,
                )
            job = await wait_for_job(env, st["job_id"])
            assert job["status"] == "completed"
            assert job["result_data"]["audited"] == 1
            assert job["result_data"]["jpeg_fallback_count"] == 1

            reqs = _chat_reqs(fake_llm)
            assert len(reqs) == 2
            url1 = next(
                p["image_url"]["url"]
                for m in reqs[0]["messages"]
                if isinstance(m.get("content"), list)
                for p in m["content"]
                if isinstance(p, dict) and p.get("type") == "image_url"
            )
            url2 = next(
                p["image_url"]["url"]
                for m in reqs[1]["messages"]
                if isinstance(m.get("content"), list)
                for p in m["content"]
                if isinstance(p, dict) and p.get("type") == "image_url"
            )
            assert url1.startswith("data:image/png;base64,")
            assert url2.startswith("data:image/jpeg;base64,")

            detail = (await env.client.get(f"{API}/datasets/{ds['id']}/visual-audits/{st['run_id']}")).json()
            assert detail["jpeg_fallback_count"] == 1

    run(go())


# ── Finding #12: Legacy and swept visual audits return null badges ───────────


def test_legacy_and_swept_visual_audits_return_null_encoding_and_size(fake_llm, tmp_path):
    async def go():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("va-legacy")
            pid = await _create_provider(env)
            async with env.Session() as db:
                p = await db.get(OpenAIProvider, pid)
                p.max_image_px = 4096
                job = BackgroundJob(
                    job_type="visual_audit",
                    dataset_id=ds["id"],
                    status="completed",
                    config={"batch_mode": "1x1"},
                    result_data={"audited": 1},
                )
                db.add(job)
                await db.flush()
                r0 = VisualAuditRun(
                    dataset_id=ds["id"],
                    provider_id=pid,
                    model=MODEL,
                    audit_goal="g",
                    batch_mode="1x1",
                    status="completed",
                    last_job_id=job.id,
                )
                db.add(r0)
                await db.commit()
                rid = r0.id

            legacy = (await env.client.get(f"{API}/datasets/{ds['id']}/visual-audits/{rid}")).json()
            assert legacy["lossless_images"] is None
            assert legacy["sent_image_px"] is None

            img = await upload_image(env, ds["id"], "a.png", png_bytes((200, 40, 40)))
            fake_llm.replies.append(Reply(text=json.dumps({"verdict": "keep", "reason": "ok"})))
            async with env.Session() as db:
                st = await visual_audit_service.start_run(
                    db,
                    ds["id"],
                    provider_id=pid,
                    model=MODEL,
                    audit_goal="g",
                    image_ids=[img["id"]],
                    lossless_images=False,
                    image_px=256,
                )
            await wait_for_job(env, st["job_id"])
            url = f"{API}/datasets/{ds['id']}/visual-audits/{st['run_id']}"
            fresh = (await env.client.get(url)).json()
            assert fresh["lossless_images"] is False
            assert fresh["sent_image_px"] == 256

            async with env.Session() as db:
                r1 = await db.get(VisualAuditRun, st["run_id"])
                r1.last_job_id = None
                await db.execute(delete(BackgroundJob).where(BackgroundJob.id == st["job_id"]))
                await db.commit()
            swept = (await env.client.get(url)).json()
            assert swept["lossless_images"] is None
            assert swept["sent_image_px"] is None

    run(go())


# ── Finding #13: Cut-off yes/no advises Max tokens only when ceiling hit ─────


def test_cutoff_yes_no_advises_max_tokens_only_when_ceiling_hit(fake_llm, tmp_path):
    async def go():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("cc-cutoff")
            img = await upload_image(env, ds["id"], "a.png", png_bytes((200, 40, 40)))
            async with env.Session() as db:
                (await db.get(Image, img["id"])).caption_text = "a red square"
                await db.commit()

            # Non-thinking retry stops at 32 tokens, far below max_tokens=2048 -> do NOT advise raising Max tokens.
            pid_high = await _create_provider(env, name="high", max_tokens=2048, thinking="off")
            fake_llm.replies.extend([Reply(text="ye", finish_reason="length")] * 2)
            r1 = await env.client.post(
                f"{API}/captioning/check",
                json={"dataset_id": ds["id"], "provider_id": pid_high, "model": MODEL},
            )
            job1 = await wait_for_job(env, r1.json()["job_id"])
            assert "Raise Max tokens" not in job1["result_data"]["failed"][0]["error"]
            assert "Raise Max tokens" not in job1["result_data"]["failure_summary"]

            # Thinking model clamped to provider max_tokens=512 -> DO advise raising Max tokens in both detail and headline.
            fake_llm.requests.clear()
            pid_low = await _create_provider(env, name="low", max_tokens=512, thinking="on")
            fake_llm.replies.extend([Reply(text="ye", finish_reason="length")])
            r2 = await env.client.post(
                f"{API}/captioning/check",
                json={"dataset_id": ds["id"], "provider_id": pid_low, "model": MODEL},
            )
            job2 = await wait_for_job(env, r2.json()["job_id"])
            assert "Raise Max tokens" in job2["result_data"]["failed"][0]["error"]
            assert "Raise Max tokens" in job2["result_data"]["failure_summary"]

    run(go())


# ── Finding #16 & Swept-job image_px resume ──────────────────────────────────


def test_describe_plan_step_prints_clamped_image_px():
    plan = SimpleNamespace(id="p1")
    prov = SimpleNamespace(max_image_px=512)
    step_va = SimpleNamespace(
        kind="visual_audit",
        params_json={"audit_goal": "check", "image_px": 2048, "lossless_images": True},
    )
    step_tag = SimpleNamespace(
        kind="tag_attributes",
        params_json={"axes": ["lighting"], "image_px": 2048},
    )
    lines_va = analyst_plan_service.describe_plan_step(plan, step_va, provider=prov)
    lines_tag = analyst_plan_service.describe_plan_step(plan, step_tag, provider=prov)
    assert any("512 px" in ln for ln in lines_va)
    assert any("512 px" in ln for ln in lines_tag)


def test_plan_resume_preserves_image_px_after_job_row_swept(fake_llm, tmp_path):
    async def go():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("swept-resume")
            img = await upload_image(env, ds["id"], "s1.png", png_bytes((120, 80, 40)))
            pid = await _create_provider(env, name="sr")

            async with env.Session() as db:
                # Create a paused visual audit whose last_job_id was swept.
                va_run = VisualAuditRun(
                    dataset_id=ds["id"],
                    provider_id=pid,
                    model=MODEL,
                    audit_goal="sharp",
                    batch_mode="1x1",
                    status="paused_error",
                    scope_image_ids=[img["id"]],
                    last_job_id=None,
                )
                db.add(va_run)
                await db.flush()
                plan = SimpleNamespace(id="plan-1", dataset_id=ds["id"], provider_id=pid, model=MODEL)
                step = SimpleNamespace(
                    id="step-1",
                    params_json={"audit_goal": "sharp", "image_px": 320, "lossless_images": True},
                    result_json={"audit_run_id": va_run.id},
                )
                fake_llm.replies.append(Reply(text=json.dumps({"verdict": "keep", "reason": "ok"})))
                status, _res, jid = await analyst_plan_service._exec_visual_audit(db, plan, step)
                assert status == "running" and jid is not None

            job = await wait_for_job(env, jid)
            assert job["status"] == "completed"
            assert job["config"]["image_px"] == 320
            assert job["result_data"]["sent_image_px"] == 320

    run(go())
