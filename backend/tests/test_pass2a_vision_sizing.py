"""Regression tests for Pass 2A Slice B (Decision 28: 1.1, N1, N2).

Covers:
- 1.1: `caption_check.image_side()` following `provider.max_image_px` directly without
  clamping to `768`, `is_measured()` passing `side >= 768`, and end-to-end `caption_check`
  and `look_for` runs sending full `max_image_px`.
- N1: Attribute Tagger honest `1x1` sizing (plus `1x1` per-cell fallback and 1-image tail
  batches), multi-image default clamping, per-run `image_px` override persistence across
  estimate / start / run_out / resume-estimate / resume.
- N2: Visual Audit honest `1x1` sizing (plus `1x1` per-cell fallback), per-run `image_px`
  override persistence across estimate / start / resume / `VisualAuditRunOut.sent_image_px`,
  and `analyst_plan_service._estimate_vision_step_tokens` + plan param/description wiring.
"""
from __future__ import annotations

import base64
import io
import json
from types import SimpleNamespace

import pytest
from PIL import Image as PILImage
from pydantic import ValidationError

from backend.ml import openai_compat_captioner
from backend.models import (
    AnalystPlan,
    AnalystPlanStep,
    BackgroundJob,
    ChatImageSet,
    ChatImageSetMember,
    Image,
    OpenAIProvider,
    VisualAuditRun,
)
from backend.services import (
    analyst_plan_service,
    attribute_tagger,
    caption_check,
    vision_batching,
    visual_audit_service,
)
from backend.tests.conftest import API, api_env, png_bytes, run, upload_image, wait_for_job
from backend.tests.fake_llm import Reply

MODEL = "fake-vision"


def _sent_image_size(req: dict, part_index: int = 0) -> tuple[int, int]:
    parts = req["messages"][1]["content"]
    img_parts = [p for p in parts if isinstance(p, dict) and p.get("type") == "image_url"]
    url = img_parts[part_index]["image_url"]["url"]
    raw = base64.b64decode(url.split(",", 1)[1])
    with PILImage.open(io.BytesIO(raw)) as im:
        return im.size


# ── 1.1: Caption check & Look for honest image_side + is_measured ──────────────


def test_image_side_follows_provider_max_image_px_without_768_clamp():
    assert caption_check.image_side(SimpleNamespace(max_image_px=2048)) == 2048
    assert caption_check.image_side(SimpleNamespace(max_image_px=1024)) == 1024
    assert caption_check.image_side(SimpleNamespace(max_image_px=768)) == 768
    assert caption_check.image_side(SimpleNamespace(max_image_px=512)) == 512
    assert caption_check.image_side(SimpleNamespace(max_image_px=256)) == 256
    # Missing / invalid / non-positive falls back to MEASURED_SIDE (768).
    assert caption_check.image_side(SimpleNamespace(max_image_px=None)) == 768
    assert caption_check.image_side(SimpleNamespace(max_image_px=0)) == 768
    assert caption_check.image_side(SimpleNamespace(max_image_px=-50)) == 768
    assert caption_check.image_side(SimpleNamespace(max_image_px="bad")) == 768


def test_is_measured_passes_for_side_ge_768_and_fails_below():
    assert caption_check.is_measured("gemma-4-31b-it", "off", 768) is True
    assert caption_check.is_measured("gemma-4-31b-it", "off", 1024) is True
    assert caption_check.is_measured("gemma-4-31b-it", "off", 2048) is True
    assert caption_check.is_measured("gemma-4-31b-it", "off", 767) is False
    assert caption_check.is_measured("gemma-4-31b-it", "off", 512) is False
    assert caption_check.is_measured("gemma-4-31b-it", "on", 1024) is False


def test_caption_check_and_look_for_send_above_768_px(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            r = await env.client.post(
                f"{API}/providers/",
                json={
                    "name": "HiRes",
                    "base_url": "http://localhost:9/v1",
                    "api_key": "sk-test",
                    "default_model": "gemma-4-31b-it",
                    "send_images": True,
                    "max_image_px": 1536,
                },
            )
            assert r.status_code == 201, r.text
            pid = r.json()["id"]
            async with env.Session() as db:
                row = await db.get(OpenAIProvider, pid)
                row.logprobs_probe = {
                    "gemma-4-31b-it": {
                        "ok": True,
                        "checked_at": "2026-12-29T00:00:00+00:00",
                        "detail": "ok",
                        "thinking": "off",
                    }
                }
                row.vision_probe = {
                    "gemma-4-31b-it": {
                        "ok": True,
                        "checked_at": "2026-12-29T00:00:00+00:00",
                        "detail": "ok",
                    }
                }
                await db.commit()

            opts = (await env.client.get(f"{API}/captioning/check/options")).json()
            prov_opt = opts["providers"][0]
            assert prov_opt["side"] == 1536
            assert prov_opt["models"][0]["measured"] is True

            ds = await env.create_dataset("hires-check")
            img = await upload_image(
                env, ds["id"], "wide.png", png_bytes((100, 120, 140), size=(2000, 1000))
            )
            async with env.Session() as db:
                (await db.get(Image, img["id"])).caption_text = "a wide scene"
                await db.commit()

            # Caption check sends 1536x768 (not clamped to 768x384).
            start_cc = await env.client.post(
                f"{API}/captioning/check",
                json={"dataset_id": ds["id"], "provider_id": pid, "model": "gemma-4-31b-it"},
            )
            assert start_cc.status_code == 200, start_cc.text
            job_cc = await wait_for_job(env, start_cc.json()["job_id"])
            assert job_cc["status"] == "completed"
            cc_reqs = [q["json"] for q in fake_llm.requests if q["path"].endswith("/chat/completions")]
            assert _sent_image_size(cc_reqs[0]) == (1536, 768)
            async with env.Session() as db:
                img_row = await db.get(Image, img["id"])
                assert img_row.caption_match_model == "gemma-4-31b-it · thinking off · 1536px"

            # Look for also sends 1536x768 and records 1536px in config.
            start_lf = await env.client.post(
                f"{API}/look-for/runs",
                json={
                    "dataset_id": ds["id"],
                    "provider_id": pid,
                    "model": "gemma-4-31b-it",
                    "phrase": "a wide scene",
                    "trial_size": 0,
                },
            )
            assert start_lf.status_code == 200, start_lf.text
            lf_body = start_lf.json()
            job_lf = await wait_for_job(env, lf_body["job_id"])
            assert job_lf["status"] == "completed"
            lf_reqs = [q["json"] for q in fake_llm.requests if q["path"].endswith("/chat/completions")]
            assert _sent_image_size(lf_reqs[-1]) == (1536, 768)
            run_lf = (await env.client.get(f"{API}/look-for/runs/{lf_body['run_id']}")).json()
            assert run_lf["config"] == "gemma-4-31b-it · thinking off · 1536px"

    run(scenario())


# ── N1: Attribute Tagger honest 1x1 sizing, fallback, tail & image_px override ─


def test_attribute_tagger_resolve_image_sizing():
    p1536 = SimpleNamespace(max_image_px=1536)
    assert attribute_tagger.resolve_image_sizing(p1536, "1x1") == (1536, 512, 1024, 1536)
    assert attribute_tagger.resolve_image_sizing(p1536, "multi_part") == (1536, 512, 1024, 512)
    assert attribute_tagger.resolve_image_sizing(p1536, "sheet_2x2") == (1536, 512, 1024, 1024)
    # Override respected and clamped to provider max_image_px.
    assert attribute_tagger.resolve_image_sizing(p1536, "multi_part", 768) == (768, 768, 768, 768)
    assert attribute_tagger.resolve_image_sizing(p1536, "1x1", 2048) == (1536, 1536, 1536, 1536)
    # Small provider max_image_px clamps all modes.
    p384 = SimpleNamespace(max_image_px=384)
    assert attribute_tagger.resolve_image_sizing(p384, "1x1") == (384, 384, 384, 384)
    assert attribute_tagger.resolve_image_sizing(p384, "multi_part") == (384, 384, 384, 384)
    assert attribute_tagger.resolve_image_sizing(p384, "sheet_2x2") == (384, 384, 384, 384)


async def _seed_tagger_env(env, *, max_image_px: int = 1536, count: int = 3):
    r = await env.client.post(
        f"{API}/providers/",
        json={
            "name": "TagProv",
            "base_url": "http://localhost:9/v1",
            "api_key": "sk-test",
            "default_model": MODEL,
            "send_images": True,
            "max_image_px": max_image_px,
            "max_concurrent": 1,
        },
    )
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    async with env.Session() as db:
        row = await db.get(OpenAIProvider, pid)
        row.vision_probe = {
            MODEL: {
                "ok": True,
                "checked_at": "2026-12-29T00:00:00+00:00",
                "detail": "ok",
                "image_tokens_512": 258,
                "image_tokens": 1026,
                "max_image_px": max_image_px,
                "vision_regime": "area_scaled",
                "recommended_batch_mode": "multi_part",
            }
        }
        await db.commit()

    ds = await env.create_dataset("tag-sizing")
    ax_res = await env.client.post(
        f"{API}/datasets/{ds['id']}/attributes/axes",
        json={
            "key": "shot",
            "display_name": "Shot",
            "kind": "single",
            "allowed_values": [
                {"key": "wide", "label": "Wide", "desc": ""},
                {"key": "close", "label": "Close", "desc": ""},
            ],
        },
    )
    assert ax_res.status_code == 201, ax_res.text
    ids = []
    for i in range(count):
        im = await upload_image(
            env, ds["id"], f"t{i}.png", png_bytes((30 + i * 20, 80, 120), size=(2000, 1000))
        )
        ids.append(im["id"])
    return ds["id"], pid, ax_res.json()["id"], ids


def test_attribute_tagger_1x1_and_fallback_and_tail_use_provider_max_px(fake_llm, tmp_path, monkeypatch):
    recorded_px: list[int] = []
    real_encode = openai_compat_captioner.encode_data_url

    def spy_encode(path: str, max_px: int = 1024) -> str:
        recorded_px.append(max_px)
        return real_encode(path, max_px)

    monkeypatch.setattr(openai_compat_captioner, "encode_data_url", spy_encode)
    monkeypatch.setattr(vision_batching, "encode_data_url", spy_encode)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds_id, pid, ax_id, _ids = await _seed_tagger_env(env, max_image_px=1536, count=5)

            # 1) Estimate in 1x1 exposes single_px=1536, effective_image_px=1536.
            est_1x1 = await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/tag-runs/estimate",
                json={
                    "provider_id": pid,
                    "model": MODEL,
                    "axis_ids": [ax_id],
                    "mode": "full",
                    "batch_mode": "1x1",
                },
            )
            assert est_1x1.status_code == 200, est_1x1.text
            eb = est_1x1.json()
            assert (eb["single_px"], eb["cell_px"], eb["sheet_px"], eb["effective_image_px"]) == (
                1536, 512, 1024, 1536
            )

            # 2) Multi-part run on 5 images: batch 1 (4 imgs) fails parse -> 1x1 fallback at 1536;
            #    batch 2 (1-image tail) runs as 1x1 at 1536.
            fake_llm.replies.extend([
                Reply(text="not json"),  # batch 1 prompt-only fails
                Reply(text="still not json"),  # batch 1 json_schema retry fails
                Reply(text=json.dumps({"shot": "wide"})),  # fallback cell 1
                Reply(text=json.dumps({"shot": "wide"})),  # fallback cell 2
                Reply(text=json.dumps({"shot": "wide"})),  # fallback cell 3
                Reply(text=json.dumps({"shot": "wide"})),  # fallback cell 4
                Reply(text=json.dumps({"shot": "close"})),  # 1-image tail batch
            ])
            start_r = await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/tag-runs",
                json={
                    "provider_id": pid,
                    "model": MODEL,
                    "axis_ids": [ax_id],
                    "mode": "full",
                    "batch_mode": "multi_part",
                },
            )
            assert start_r.status_code == 200, start_r.text
            job = await wait_for_job(env, start_r.json()["job_id"])
            assert job["status"] == "completed", job
            # 4 multi-part cells at 512, then 4 fallbacks at 1536, then 1 tail at 1536.
            assert recorded_px[:4] == [512, 512, 512, 512]
            assert recorded_px[4:] == [1536, 1536, 1536, 1536, 1536]

    run(scenario())


def test_attribute_tagger_image_px_override_persists_across_resume(fake_llm, tmp_path, monkeypatch):
    recorded_px: list[int] = []
    real_encode = openai_compat_captioner.encode_data_url

    def spy_encode(path: str, max_px: int = 1024) -> str:
        recorded_px.append(max_px)
        return real_encode(path, max_px)

    monkeypatch.setattr(openai_compat_captioner, "encode_data_url", spy_encode)
    monkeypatch.setattr(vision_batching, "encode_data_url", spy_encode)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds_id, pid, ax_id, _ids = await _seed_tagger_env(env, max_image_px=1536, count=3)

            # Reject image_px < 128.
            bad = await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/tag-runs/estimate",
                json={"provider_id": pid, "model": MODEL, "image_px": 64},
            )
            assert bad.status_code == 422

            # Calibration run of 1 image with image_px=768.
            fake_llm.replies.append(Reply(text=json.dumps({"shot": "wide"})))
            start_r = await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/tag-runs",
                json={
                    "provider_id": pid,
                    "model": MODEL,
                    "axis_ids": [ax_id],
                    "mode": "calibration",
                    "calibration_size": 1,
                    "batch_mode": "1x1",
                    "image_px": 768,
                },
            )
            assert start_r.status_code == 200, start_r.text
            run_id = start_r.json()["run_id"]
            job1 = await wait_for_job(env, start_r.json()["job_id"])
            assert job1["status"] == "completed"
            assert recorded_px == [768]

            # BackgroundJob.config persisted image_px and AttributeTagRunOut exposes it.
            async with env.Session() as db:
                jrow = await db.get(BackgroundJob, start_r.json()["job_id"])
                assert jrow.config.get("image_px") == 768
            run_out = (await env.client.get(f"{API}/datasets/{ds_id}/attributes/tag-runs/{run_id}")).json()
            assert run_out["image_px"] == 768

            # Resume-estimate inherits image_px=768 when omitted.
            res_est = (
                await env.client.post(
                    f"{API}/datasets/{ds_id}/attributes/tag-runs/{run_id}/resume-estimate",
                    json={},
                )
            ).json()
            assert res_est["image_px"] == 768
            assert res_est["effective_image_px"] == 768

            # Promoting/resuming without passing image_px reuses 768 for remaining 2 images.
            recorded_px.clear()
            fake_llm.replies.extend([
                Reply(text=json.dumps({"shot": "wide"})),
                Reply(text=json.dumps({"shot": "close"})),
            ])
            res_start = await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/tag-runs/{run_id}/resume",
                json={},
            )
            assert res_start.status_code == 200, res_start.text
            job2 = await wait_for_job(env, res_start.json()["job_id"])
            assert job2["status"] == "completed"
            assert recorded_px == [768, 768]

    run(scenario())


# ── N2: Visual Audit honest 1x1 sizing, override, sent_image_px & plan pricing ─


def test_visual_audit_resolve_sizing_has_no_1024_clamp():
    p1536 = SimpleNamespace(max_image_px=1536)
    assert visual_audit_service.resolve_audit_sizing(p1536, "1x1") == (1536, 512, 1536)
    assert visual_audit_service.resolve_audit_sizing(p1536, "multi_part") == (1536, 512, 512)
    assert visual_audit_service.resolve_audit_sizing(p1536, "multi_part", 768) == (768, 768, 768)
    assert visual_audit_service.resolve_audit_sizing(p1536, "1x1", 2048) == (1536, 1536, 1536)
    p384 = SimpleNamespace(max_image_px=384)
    assert visual_audit_service.resolve_audit_sizing(p384, "multi_part") == (384, 384, 384)


def test_visual_audit_1x1_fallback_override_and_sent_image_px(fake_llm, tmp_path, monkeypatch):
    recorded: list[tuple[int, bool]] = []
    real_encode = vision_batching.encode_multi_part_urls

    def spy_encode(
        paths,
        *,
        max_px: int = vision_batching.DEFAULT_CELL_PX,
        lossless: bool = False,
    ) -> list[str]:
        for _ in paths:
            recorded.append((max_px, lossless))
        return real_encode(paths, max_px=max_px, lossless=lossless)

    monkeypatch.setattr(vision_batching, "encode_multi_part_urls", spy_encode)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds_id, pid, _ax_id, ids = await _seed_tagger_env(env, max_image_px=1536, count=2)

            # 1) 1x1 visual audit sends lossless PNG at 1536 (no 1024 clamp) and exposes sent_image_px=1536.
            fake_llm.replies.extend([
                Reply(text=json.dumps({"verdict": "keep", "reason": "sharp"})),
                Reply(text=json.dumps({"verdict": "keep", "reason": "sharp"})),
            ])
            async with env.Session() as db:
                res_1x1 = await visual_audit_service.start_run(
                    db,
                    ds_id,
                    provider_id=pid,
                    model=MODEL,
                    audit_goal="Check sharpness",
                    image_ids=ids,
                    batch_mode="1x1",
                )
            job1 = await wait_for_job(env, res_1x1["job_id"])
            assert job1["status"] == "completed", job1
            assert recorded == [(1536, True), (1536, True)]
            audit_out = (
                await env.client.get(f"{API}/datasets/{ds_id}/visual-audits/{res_1x1['run_id']}")
            ).json()
            assert audit_out["sent_image_px"] == 1536
            assert audit_out["image_px"] is None

            # 2) multi_part visual audit with fallback: batch sends lossless PNG at 512, fallback sends at 1536.
            recorded.clear()
            fake_llm.replies.extend([
                Reply(text="bad json"),
                Reply(text="still bad json"),
                Reply(text=json.dumps({"verdict": "keep", "reason": "ok"})),
                Reply(text=json.dumps({"verdict": "drop", "reason": "blur"})),
            ])
            async with env.Session() as db:
                res_mp = await visual_audit_service.start_run(
                    db,
                    ds_id,
                    provider_id=pid,
                    model=MODEL,
                    audit_goal="Check blur",
                    image_ids=ids,
                    batch_mode="multi_part",
                )
            job2 = await wait_for_job(env, res_mp["job_id"])
            assert job2["status"] == "completed", job2
            assert recorded == [(512, True), (512, True), (1536, True), (1536, True)]
            mp_out = (
                await env.client.get(f"{API}/datasets/{ds_id}/visual-audits/{res_mp['run_id']}")
            ).json()
            assert mp_out["sent_image_px"] == 512

            # 3) image_px override persists across pause & resume_run (still lossless PNG).
            recorded.clear()
            fake_llm.replies.append(Reply(text=json.dumps({"verdict": "keep", "reason": "ok"})))
            async with env.Session() as db:
                img_set = ChatImageSet(
                    dataset_id=ds_id,
                    kind="quota_set",
                    recipe={},
                    privacy_categories=["numbers"],
                    member_count=len(ids),
                )
                db.add(img_set)
                await db.flush()
                for rank, iid in enumerate(ids):
                    db.add(ChatImageSetMember(set_id=img_set.id, image_id=iid, part="keep", rank=rank))
                await db.commit()

                res_ov = await visual_audit_service.start_run(
                    db,
                    ds_id,
                    provider_id=pid,
                    model=MODEL,
                    audit_goal="Check with override",
                    source_set_id=img_set.id,
                    batch_mode="1x1",
                    image_px=768,
                    max_tokens_budget=1,  # pauses after first image
                )
            job3 = await wait_for_job(env, res_ov["job_id"])
            assert job3["status"] == "completed", job3
            assert recorded == [(768, True)]

            recorded.clear()
            fake_llm.replies.append(Reply(text=json.dumps({"verdict": "keep", "reason": "ok"})))
            async with env.Session() as db:
                run_row = await db.get(VisualAuditRun, res_ov["run_id"])
                assert run_row.status == "paused_budget"
                res_resumed = await visual_audit_service.resume_run(
                    db, run_row, clear_tokens_budget=True
                )
            job4 = await wait_for_job(env, res_resumed["job_id"])
            assert job4["status"] == "completed", job4
            assert recorded == [(768, True)]
            ov_out = (
                await env.client.get(f"{API}/datasets/{ds_id}/visual-audits/{res_ov['run_id']}")
            ).json()
            assert ov_out["image_px"] == 768
            assert ov_out["sent_image_px"] == 768

    run(scenario())


def test_analyst_plan_estimate_vision_step_tokens_prices_1x1_honestly():
    prov = SimpleNamespace(
        max_image_px=1024,
        vision_probe={
            MODEL: {
                "ok": True,
                "image_tokens_512": 258,
                "image_tokens": 1026,
                "max_image_px": 1024,
                "vision_regime": "area_scaled",
                "recommended_batch_mode": "multi_part",
            }
        },
    )

    # Visual audit: 1x1 must price at 1026/img (single_px=1024), NOT 258/img!
    va_1x1 = analyst_plan_service._estimate_vision_step_tokens(
        prov, MODEL, 4, n_axes=1, task="visual_audit", batch_mode="1x1"
    )
    assert va_1x1 == 4 * 1026 + 4 * 48 + 4 * 240

    # Visual audit: multi_part prices 4-image batch at 258/img (cell_px=512).
    va_mp = analyst_plan_service._estimate_vision_step_tokens(
        prov, MODEL, 4, n_axes=1, task="visual_audit", batch_mode="multi_part"
    )
    assert va_mp == 4 * 258 + 4 * 48 + 1 * 240
    assert va_1x1 > va_mp

    # Visual audit: 1-image tail in multi_part prices the 5th image at single_px (1026).
    va_mp5 = analyst_plan_service._estimate_vision_step_tokens(
        prov, MODEL, 5, n_axes=1, task="visual_audit", batch_mode="multi_part"
    )
    assert va_mp5 == (4 * 258 + 1 * 1026) + 5 * 48 + 2 * 240

    # Attributes: 1x1 prices at single_px (1026), multi_part at cell_px (258), sheet_2x2 at sheet_px (1026).
    at_1x1 = analyst_plan_service._estimate_vision_step_tokens(
        prov, MODEL, 4, n_axes=2, task="attributes", batch_mode="1x1"
    )
    at_mp = analyst_plan_service._estimate_vision_step_tokens(
        prov, MODEL, 4, n_axes=2, task="attributes", batch_mode="multi_part"
    )
    at_sheet = analyst_plan_service._estimate_vision_step_tokens(
        prov, MODEL, 4, n_axes=2, task="attributes", batch_mode="sheet_2x2"
    )
    assert at_1x1 == 4 * 1026 + 4 * (180 + 2 * 45) + 4 * (20 + 2 * 12)
    assert at_mp == 4 * 258 + 1 * (180 + 2 * 45) + 4 * (20 + 2 * 12)
    assert at_sheet == 1 * 1026 + 1 * (180 + 2 * 45) + 4 * (20 + 2 * 12)

    # image_px override lowers 1x1 to 512 (258 tok) and clamps to prov.max_image_px.
    va_1x1_ov = analyst_plan_service._estimate_vision_step_tokens(
        prov, MODEL, 4, n_axes=1, task="visual_audit", batch_mode="1x1", image_px=512
    )
    assert va_1x1_ov == 4 * 258 + 4 * 48 + 4 * 240

    # Small prov.max_image_px clamps cell_px & sheet_px (no un-clamped 512/1024 lookup).
    small_prov = SimpleNamespace(
        max_image_px=256,
        vision_probe={
            MODEL: {
                "ok": True,
                "image_tokens_512": 258,
                "image_tokens": 120,
                "max_image_px": 256,
                "vision_regime": "low_ceiling",
                "recommended_batch_mode": "1x1",
            }
        },
    )
    at_small = analyst_plan_service._estimate_vision_step_tokens(
        small_prov, MODEL, 2, n_axes=1, task="attributes", batch_mode="1x1"
    )
    # Clamped to 256 (<= 512 -> tok_512=258 in _provider_image_tokens_at) without exceeding max_image_px.
    assert at_small > 0


def test_analyst_plan_params_and_describe_step_support_image_px():
    p_tag = analyst_plan_service._TagAttributesParams(batch_mode="1x1", image_px=768)
    assert p_tag.image_px == 768
    p_va = analyst_plan_service._VisualAuditParams(
        audit_goal="sharpness", from_step=0, batch_mode="multi_part", image_px=640
    )
    assert p_va.image_px == 640
    with pytest.raises(ValidationError):
        analyst_plan_service._TagAttributesParams(image_px=64)
    with pytest.raises(ValidationError):
        analyst_plan_service._VisualAuditParams(audit_goal="sharpness", from_step=0, image_px=64)

    plan = AnalystPlan(id="p1", chat_id="c1", dataset_id="d1", title="T", goal="G")
    step_tag = AnalystPlanStep(
        plan_id="p1", step_index=0, kind="tag_attributes", tier=0, title="Tag",
        params_json={"batch_mode": "1x1", "image_px": 768},
    )
    step_va = AnalystPlanStep(
        plan_id="p1", step_index=1, kind="visual_audit", tier=0, title="Audit",
        params_json={"audit_goal": "Check sharpness", "from_step": 0, "batch_mode": "multi_part", "image_px": 640},
    )
    assert "Image resolution: 768 px" in analyst_plan_service.describe_plan_step(plan, step_tag)
    assert "Image resolution: 640 px" in analyst_plan_service.describe_plan_step(plan, step_va)
