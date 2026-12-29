"""Regression tests for Pass 3 Slice B (N7, N8, N9, N21, N22 backend)."""
from __future__ import annotations

import ast
import base64
import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image as PILImage
from sqlalchemy import select

from backend.config import Settings, settings
from backend.ml import ollama_captioner, prompt_generator, upscaler
from backend.models import (
    AnalystPlan,
    AnalystPlanStep,
    BackgroundJob,
    Chat,
    Image,
    OpenAIProvider,
    VisualAuditRun,
)
from backend.models.detection import Detection
from backend.services import (
    analyst_context as ac,
    analyst_plan_service,
    analyst_tools,
    chat_runner,
    threshold_service,
    vision_batching as vb,
    visual_audit_service,
)
from backend.tests.conftest import API, api_env, needs_torch, png_bytes, run, upload_image, wait_for_job
from backend.tests.fake_llm import Reply
from backend.tests.test_inpaint_http import _fake_inpaint, _install_fake


def _make_png(path: Path, color=(120, 180, 210), size=(64, 64)) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    im = PILImage.new("RGB", size, color)
    im.save(path, format="PNG")
    im.close()
    return str(path)


def _extract_image_urls(request_entry: dict) -> list[str]:
    body = request_entry.get("json") if "json" in request_entry else request_entry
    urls: list[str] = []
    for msg in (body or {}).get("messages") or []:
        content = msg.get("content")
        if isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") == "image_url":
                    url = (part.get("image_url") or {}).get("url")
                    if isinstance(url, str):
                        urls.append(url)
    return urls


async def _seed_vision_provider(
    env,
    *,
    recommended_batch_mode: str = "1x1",
    billed: bool = False,
) -> OpenAIProvider:
    async with env.Session() as db:
        prov = OpenAIProvider(
            name="Pass3 Vision",
            base_url="http://fake-llm.local/v1",
            api_key="sk-test",
            default_model="fake-vision",
            send_images=True,
            billed=billed,
            max_concurrent=2,
            max_image_px=1024,
            vision_probe={
                "fake-vision": {
                    "ok": True,
                    "image_tokens_512": 260,
                    "image_tokens": 1040,
                    "measured_px": 1024,
                    "vision_regime": "area_scaled" if recommended_batch_mode == "multi_part" else "low_ceiling",
                    "recommended_batch_mode": recommended_batch_mode,
                }
            },
        )
        db.add(prov)
        await db.commit()
        await db.refresh(prov)
        return prov


async def _seed_images(env, ds_id: str, count: int = 2) -> list[str]:
    ds_dir = env.datasets_dir / "p3-ds" / "images"
    ids: list[str] = []
    async with env.Session() as db:
        for i in range(count):
            p = ds_dir / f"img_{i}.png"
            _make_png(p, color=(30 + i * 70, 120, 200))
            img = Image(
                dataset_id=ds_id,
                filename=f"img_{i}.png",
                file_path=str(p),
                width=64,
                height=64,
            )
            db.add(img)
            await db.flush()
            ids.append(img.id)
        await db.commit()
    return ids


# ── N7: Visual Audit lossless PNG default + JPEG toggle ────────────────────────


def test_encode_multi_part_urls_lossless_png_vs_jpeg(tmp_path: Path):
    p = Path(_make_png(tmp_path / "sample.png", color=(12, 234, 56), size=(120, 80)))
    jpeg_urls = vb.encode_multi_part_urls([str(p)], max_px=512)
    assert len(jpeg_urls) == 1
    assert jpeg_urls[0].startswith("data:image/jpeg;base64,")

    png_urls = vb.encode_multi_part_urls([str(p)], max_px=512, lossless=True)
    assert len(png_urls) == 1
    assert png_urls[0].startswith("data:image/png;base64,")

    raw = base64.b64decode(png_urls[0].split(",", 1)[1])
    with PILImage.open(io.BytesIO(raw)) as decoded:
        assert decoded.format == "PNG"
        assert decoded.size == (120, 80)
        assert decoded.getpixel((10, 10)) == (12, 234, 56)

    # Extreme aspect ratio downscale in lossless mode never collapses a dimension to 0.
    strip_p = Path(_make_png(tmp_path / "strip.png", color=(200, 10, 10), size=(5000, 2)))
    strip_urls = vb.encode_multi_part_urls([str(strip_p)], max_px=512, lossless=True)
    strip_raw = base64.b64decode(strip_urls[0].split(",", 1)[1])
    with PILImage.open(io.BytesIO(strip_raw)) as decoded:
        assert decoded.format == "PNG"
        assert decoded.width <= 512 and decoded.height >= 1


def test_visual_audit_defaults_to_lossless_png_and_supports_jpeg_toggle_and_resume(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("p3-ds")
            ds_id = ds["id"]
            prov = await _seed_vision_provider(env, recommended_batch_mode="1x1", billed=True)
            img_ids = await _seed_images(env, ds_id, count=2)

            # 1) Default run: lossless PNG (`lossless_images=True`).
            fake_llm.replies += [
                Reply(text=json.dumps({"verdict": "keep", "reason": "Sharp"}), prompt_tokens=100, completion_tokens=20),
                Reply(text=json.dumps({"verdict": "keep", "reason": "Clean"}), prompt_tokens=100, completion_tokens=20),
            ]
            async with env.Session() as db:
                started = await visual_audit_service.start_run(
                    db,
                    ds_id,
                    provider_id=prov.id,
                    model="fake-vision",
                    audit_goal="Check compression artifacts",
                    image_ids=img_ids,
                )
            await wait_for_job(env, started["job_id"])

            png_urls = [u for req in fake_llm.requests for u in _extract_image_urls(req)]
            assert len(png_urls) == 2
            assert all(u.startswith("data:image/png;base64,") for u in png_urls)

            # Persisted on BackgroundJob.config and exposed on VisualAuditRunOut.
            async with env.Session() as db:
                job = await db.get(BackgroundJob, started["job_id"])
                assert job is not None
                assert (job.config or {}).get("lossless_images") is True
                assert (job.result_data or {}).get("lossless_images") is True

            r = await env.client.get(f"{API}/datasets/{ds_id}/visual-audits/{started['run_id']}")
            assert r.status_code == 200, r.text
            assert r.json()["lossless_images"] is True

            # 2) Opt-in lower-quality JPEG (`lossless_images=False`) with budget pause + resume.
            fake_llm.requests.clear()
            fake_llm.replies += [
                Reply(text=json.dumps({"verdict": "keep", "reason": "ok"}), prompt_tokens=200, completion_tokens=20),
            ]
            async with env.Session() as db:
                started_jpg = await visual_audit_service.start_run(
                    db,
                    ds_id,
                    provider_id=prov.id,
                    model="fake-vision",
                    audit_goal="Fast JPEG check",
                    image_ids=img_ids,
                    lossless_images=False,
                    max_tokens_budget=150,
                )
            await wait_for_job(env, started_jpg["job_id"])

            jpg_urls_1 = [u for req in fake_llm.requests for u in _extract_image_urls(req)]
            assert len(jpg_urls_1) == 1
            assert jpg_urls_1[0].startswith("data:image/jpeg;base64,")

            r_paused = await env.client.get(f"{API}/datasets/{ds_id}/visual-audits/{started_jpg['run_id']}")
            assert r_paused.status_code == 200, r_paused.text
            assert r_paused.json()["status"] == "paused_budget"
            assert r_paused.json()["lossless_images"] is False

            # Resume without overriding lossless_images -> preserves False (JPEG).
            fake_llm.requests.clear()
            fake_llm.replies += [
                Reply(text=json.dumps({"verdict": "keep", "reason": "ok 2"}), prompt_tokens=100, completion_tokens=20),
            ]
            async with env.Session() as db:
                run_row = await db.get(VisualAuditRun, started_jpg["run_id"])
                assert run_row is not None
                resumed = await visual_audit_service.resume_run(
                    db, run_row, clear_tokens_budget=True
                )
            await wait_for_job(env, resumed["job_id"])

            jpg_urls_2 = [u for req in fake_llm.requests for u in _extract_image_urls(req)]
            assert len(jpg_urls_2) == 1
            assert jpg_urls_2[0].startswith("data:image/jpeg;base64,")

            r_done = await env.client.get(f"{API}/datasets/{ds_id}/visual-audits/{started_jpg['run_id']}")
            assert r_done.status_code == 200, r_done.text
            assert r_done.json()["status"] == "completed"
            assert r_done.json()["lossless_images"] is False

    run(scenario())


def test_plan_visual_audit_describe_and_approve_jpeg_toggle(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("p3-ds")
            ds_id = ds["id"]
            prov = await _seed_vision_provider(env, recommended_batch_mode="multi_part", billed=False)
            _img_ids = await _seed_images(env, ds_id, count=2)

            async with env.Session() as db:
                chat = Chat(dataset_id=ds_id, title="plan chat", provider_id=prov.id, model="fake-vision")
                db.add(chat)
                await db.flush()
                plan = AnalystPlan(
                    chat_id=chat.id,
                    dataset_id=ds_id,
                    title="Audit encoding toggle plan",
                    goal="Verify encoding toggle",
                    status="draft",
                    provider_id=prov.id,
                    model="fake-vision",
                    privacy_snapshot={"numbers": True, "images": True},
                    axes_rubric_hashes={},
                )
                db.add(plan)
                await db.flush()
                s0 = AnalystPlanStep(
                    plan_id=plan.id,
                    step_index=0,
                    kind="make_set",
                    tier=0,
                    title="Pick all",
                    params_json={"take": 2},
                )
                s1 = AnalystPlanStep(
                    plan_id=plan.id,
                    step_index=1,
                    kind="visual_audit",
                    tier=0,
                    title="Audit images",
                    params_json={"audit_goal": "Check quality", "from_step": 0},
                )
                db.add_all([s0, s1])
                await db.commit()
                chat_id, plan_id = chat.id, plan.id

            # Draft description defaults to PNG (lossless).
            r_draft = await env.client.get(f"{API}/chats/{chat_id}/plans/{plan_id}")
            assert r_draft.status_code == 200, r_draft.text
            step1_details = r_draft.json()["steps"][1]["details"]
            assert any("PNG (lossless)" in line for line in step1_details), step1_details

            # Approve with visual_audit_lossless_images=False -> sends JPEG q=90.
            fake_llm.replies += [
                Reply(
                    text=json.dumps({
                        "A1": {"verdict": "keep", "reason": "ok"},
                        "A2": {"verdict": "keep", "reason": "ok"},
                    }),
                    prompt_tokens=300,
                    completion_tokens=40,
                ),
                Reply(text="Audit complete.", prompt_tokens=100, completion_tokens=15),
            ]
            r_app = await env.client.post(
                f"{API}/chats/{chat_id}/plans/{plan_id}/approve",
                json={"visual_audit_lossless_images": False},
            )
            assert r_app.status_code == 200, r_app.text
            step1_after = r_app.json()["steps"][1]
            assert step1_after["params_json"]["lossless_images"] is False
            assert any("JPEG (q=90)" in line for line in step1_after["details"])

            # Wait for the audit job and wakeup to finish.
            async with env.Session() as db:
                jobs = list(
                    (await db.execute(select(BackgroundJob).where(BackgroundJob.job_type == "visual_audit")))
                    .scalars()
                    .all()
                )
            assert len(jobs) == 1
            await wait_for_job(env, jobs[0].id)
            await analyst_plan_service.drain_wakeups()

            audit_urls = _extract_image_urls(fake_llm.requests[0])
            assert len(audit_urls) == 2
            assert all(u.startswith("data:image/jpeg;base64,") for u in audit_urls)

    run(scenario())


# ── N8: LaMa inpainting oom_downscaled propagation ─────────────────────────────


def test_inpaint_router_propagates_oom_downscaled_count(tmp_path, monkeypatch):
    call_idx = {"n": 0}

    def _fake_inpaint_with_oom(src, dest, mask_png_bytes, replace):
        out = _fake_inpaint(src, dest, mask_png_bytes, replace)
        call_idx["n"] += 1
        out["oom_downscaled"] = call_idx["n"] == 1
        return out

    _install_fake(monkeypatch, _fake_inpaint_with_oom)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("inpaint-oom-ds")
            ds_id = ds["id"]
            id1 = (await upload_image(env, ds_id, "a.png", png_bytes((10, 120, 200))))["id"]
            id2 = (await upload_image(env, ds_id, "b.png", png_bytes((200, 90, 40))))["id"]

            async with env.Session() as db:
                for iid in (id1, id2):
                    db.add(Detection(
                        image_id=iid,
                        label="watermark",
                        bbox=[0.25, 0.25, 0.75, 0.75],
                        score=0.95,
                        model="test",
                        task="grounding",
                    ))
                await db.commit()

            r = await env.client.post(
                f"{API}/inpaint/run",
                json={"dataset_id": ds_id, "image_ids": [id1, id2], "replace": True},
            )
            assert r.status_code == 200, r.text
            job_id = r.json()["job_id"]
            await wait_for_job(env, job_id)

            jr = await env.client.get(f"{API}/jobs/{job_id}")
            assert jr.status_code == 200, jr.text
            result_data = jr.json()["result_data"]
            assert result_data["inpainted"] == 2
            assert result_data["oom_downscaled"] == 1

    run(scenario())


@needs_torch
def test_lama_inpaint_image_sync_sets_oom_downscaled_on_retry(tmp_path, monkeypatch):
    import torch
    from backend.ml import device as _device, lama_inpainter
    from backend.ml.model_manager import ModelEntry, model_manager

    src = Path(_make_png(tmp_path / "wm.png", color=(100, 100, 100), size=(256, 256)))
    mask_im = PILImage.new("L", (256, 256), 0)
    for y in range(64, 192):
        for x in range(64, 192):
            mask_im.putpixel((x, y), 255)
    mbuf = io.BytesIO()
    mask_im.save(mbuf, format="PNG")
    mask_im.close()
    mask_bytes = mbuf.getvalue()

    attempts = {"n": 0}

    class _FakeLama:
        def __call__(self, rgb_t, mask_t):
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise RuntimeError("CUDA out of memory")
            return torch.zeros_like(rgb_t)

    monkeypatch.setattr(_device, "get_device", lambda: "cpu")
    monkeypatch.setattr(_device, "empty_cache", lambda: None)
    monkeypatch.setattr(_device, "is_oom_error", lambda exc: "out of memory" in str(exc).lower())

    entry = ModelEntry(_FakeLama(), None, vram_mb=0)
    with model_manager._sync_lock:
        prev = model_manager._registry.get("lama")
        model_manager._registry["lama"] = entry
    try:
        info = lama_inpainter.inpaint_image_sync(str(src), None, mask_bytes, replace=True)
    finally:
        with model_manager._sync_lock:
            if prev is None:
                model_manager._registry.pop("lama", None)
            else:
                model_manager._registry["lama"] = prev

    assert attempts["n"] == 2
    assert info["oom_downscaled"] is True


# ── N9: Extreme-aspect dimension floors ────────────────────────────────────────


def test_dimension_floors_ollama_and_upscaler(tmp_path: Path):
    wide = _make_png(tmp_path / "wide.png", color=(80, 140, 200), size=(5000, 2))
    tall = _make_png(tmp_path / "tall.png", color=(80, 140, 200), size=(2, 5000))

    for p, exp_w, exp_h in ((wide, 512, 1), (tall, 1, 512)):
        b64 = ollama_captioner._resize_for_ollama(p, max_px=512)
        with PILImage.open(io.BytesIO(base64.b64decode(b64))) as out:
            assert out.size == (exp_w, exp_h)

    wide_im = PILImage.new("RGB", (5000, 1), (20, 40, 60))
    tall_im = PILImage.new("RGB", (1, 5000), (20, 40, 60))
    try:
        r1 = upscaler._resize_to_target(wide_im, 512, 512)
        r2 = upscaler._resize_to_target(wide_im, 512, None)
        r3 = upscaler._resize_to_target(tall_im, None, 512)
        r4 = upscaler._resize_to_target(tall_im, 512, 512)
        for im in (r1, r2, r3, r4):
            assert im.width >= 1 and im.height >= 1
            im.close()
    finally:
        wide_im.close()
        tall_im.close()


# ── N21: Dead .env config cleanup ──────────────────────────────────────────────


def test_dead_env_config_keys_and_helper_removed():
    assert "thumbnail_size" not in Settings.model_fields
    assert "watermark_threshold" not in Settings.model_fields
    assert not hasattr(settings, "thumbnail_size")
    assert not hasattr(settings, "watermark_threshold")

    # AST check keeps this CI-safe without requiring torch to import aesthetic_scorer.
    repo_root = Path(__file__).resolve().parents[2]
    aes_tree = ast.parse((repo_root / "backend" / "ml" / "aesthetic_scorer.py").read_text(encoding="utf-8"))
    fn_names = {n.name for n in ast.walk(aes_tree) if isinstance(n, ast.FunctionDef)}
    assert "_watermark_threshold" not in fn_names

    delta_src = (repo_root / "backend" / "scripts" / "clip_build_delta.py").read_text(encoding="utf-8")
    assert "settings.watermark_threshold" not in delta_src
    assert 'threshold_service.DEFAULTS["watermark_threshold"]' in delta_src
    assert threshold_service.DEFAULTS["watermark_threshold"] == pytest.approx(0.6)


# ── N22: Backend minor mismatches ──────────────────────────────────────────────


def test_view_images_in_wakeup_returns_accurate_message_and_prompt_notes_it():
    prompt = chat_runner._build_wakeup_prompt("completed", ["Step 1 done."])
    assert "view_images" in prompt

    ctx = analyst_tools.ToolCtx(
        chat_id="c1",
        privacy={"numbers": True, "images": True},
        images_left=0,
        max_images_per_reply=8,
        in_wakeup=True,
    )
    args = analyst_tools.ViewImagesArgs.model_validate({"limit": 2}, context={"max_images": 8})
    outcome = run(analyst_tools._view_images(None, SimpleNamespace(id="d1"), args, ctx))  # type: ignore[arg-type]
    assert outcome.error is not None
    assert "Image viewing is not available during automatic plan wakeups" in outcome.error
    assert "already been shown" not in outcome.error


def test_size_budgets_respects_local_cap_below_default_when_window_unknown():
    # Default local_cap >= 24_000 stays "default".
    s_default = ac.size_budgets(
        None,
        fixed_chars=10_000,
        max_tokens=4096,
        tools_offered=True,
        billed=False,
        billed_cap=24_000,
        local_cap=96_000,
    )
    assert (s_default.history_chars, s_default.tool_turn_chars, s_default.tool_result_chars, s_default.source) == (
        24_000,
        24_000,
        6_000,
        "default",
    )

    # local_cap < 24_000 clamps history & tool budgets and reports "local ceiling".
    s_clamped = ac.size_budgets(
        None,
        fixed_chars=10_000,
        max_tokens=4096,
        tools_offered=True,
        billed=False,
        billed_cap=24_000,
        local_cap=12_000,
    )
    assert (s_clamped.history_chars, s_clamped.tool_turn_chars, s_clamped.tool_result_chars, s_clamped.source) == (
        12_000,
        12_000,
        3_000,
        "local ceiling",
    )

    # Very small local_cap floors tool turn and result at minimums.
    s_floor = ac.size_budgets(
        0,
        fixed_chars=0,
        max_tokens=1000,
        tools_offered=True,
        billed=False,
        billed_cap=24_000,
        local_cap=4_000,
    )
    assert (s_floor.history_chars, s_floor.tool_turn_chars, s_floor.tool_result_chars, s_floor.source) == (
        4_000,
        ac.TOOL_TURN_MIN_CHARS,
        ac.TOOL_RESULT_MIN_CHARS,
        "local ceiling",
    )

    # Without tools, tool turn/result stay at defaults while history is clamped.
    s_no_tools = ac.size_budgets(
        None,
        fixed_chars=0,
        max_tokens=1000,
        tools_offered=False,
        billed=False,
        billed_cap=24_000,
        local_cap=10_000,
    )
    assert (s_no_tools.history_chars, s_no_tools.tool_turn_chars, s_no_tools.tool_result_chars, s_no_tools.source) == (
        10_000,
        ac.TOOL_TURN_MAX_CHARS,
        ac.TOOL_RESULT_MAX_CHARS,
        "local ceiling",
    )


def test_prompt_generator_existing_cap_disclosure(fake_llm):
    assert prompt_generator._MAX_EXISTING_CONTEXT == 40

    # > 40 existing prompts: sends the 40 most recent and notes total count.
    existing_55 = [f"existing prompt {i}" for i in range(55)]
    fake_llm.replies.append(Reply(text=json.dumps({"prompts": ["brand new prompt"]})))
    res = run(
        prompt_generator.generate_prompts(
            base_url="http://fake-llm.local/v1",
            api_key="sk-test",
            model_name="fake-model",
            instruction="cyberpunk alley",
            batch_size=1,
            existing=existing_55,
        )
    )
    assert res.prompts == ["brand new prompt"]
    user_msg = fake_llm.requests[-1]["json"]["messages"][1]["content"]
    assert "Showing the 40 most recent of 55 existing prompts" in user_msg
    assert "- existing prompt 54" in user_msg
    assert "- existing prompt 15" in user_msg
    assert "- existing prompt 14" not in user_msg

    # <= 40 existing prompts: no truncation note.
    fake_llm.requests.clear()
    fake_llm.replies.append(Reply(text=json.dumps({"prompts": ["another prompt"]})))
    run(
        prompt_generator.generate_prompts(
            base_url="http://fake-llm.local/v1",
            api_key="sk-test",
            model_name="fake-model",
            instruction="forest dawn",
            batch_size=1,
            existing=existing_55[:10],
        )
    )
    user_msg_small = fake_llm.requests[-1]["json"]["messages"][1]["content"]
    assert "Showing the" not in user_msg_small
    assert "- existing prompt 0" in user_msg_small
