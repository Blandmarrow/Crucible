"""End-to-end and unit tests for the resumable multi-axis attribute batch tagger,
stratified calibration + disagreement matrix, routes, and `job_retry` handler
(M13 Phase 3 PR 2).
"""
from __future__ import annotations

import asyncio
import io
import json
import os

import numpy as np
from PIL import Image as PilImage
from sqlalchemy import select

from backend.models import BackgroundJob, Image, OpenAIProvider
from backend.models.attributes import AttributeTagResult, ImageAttribute
from backend.services import attribute_tagger
from backend.tests.conftest import API, api_env, run, upload_image, wait_for_job
from backend.tests.fake_llm import Reply
from backend.utils import OUT_OF_TREE_SEND_MSG, record_in_place


def _png_bytes(size=(128, 96), color=(120, 80, 160)) -> bytes:
    im = PilImage.new("RGB", size, color)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    im.close()
    return buf.getvalue()


async def _setup_dataset_and_provider(
    env,
    *,
    n_images: int = 4,
    billed: bool = False,
    vision_ok: bool | None = True,
    send_images: bool = True,
    recommended_mode: str = "1x1",
    vision_regime: str = "low_ceiling",
    max_concurrent: int = 1,
    tag: str = "default",
):
    prov_r = await env.client.post(f"{API}/providers/", json={
        "name": f"tag-prov-{tag}-{n_images}-{recommended_mode}",
        "base_url": "http://localhost:9/v1",
        "default_model": "fake-vision",
        "billed": billed,
        "send_images": send_images,
        "max_tokens": 512,
        "max_concurrent": max_concurrent,
    })
    assert prov_r.status_code == 201, prov_r.text
    prov = prov_r.json()
    if vision_ok is not None:
        async with env.Session() as db:
            row = await db.get(OpenAIProvider, prov["id"])
            row.vision_probe = {
                "fake-vision": {
                    "ok": vision_ok,
                    "checked_at": "2026-12-27T00:00:00+00:00",
                    "detail": "ok" if vision_ok else "failed",
                    "image_tokens": 1089 if vision_regime == "flat_cost" else 258,
                    "image_tokens_512": 1089 if vision_regime == "flat_cost" else 258,
                    "max_image_px": 1024,
                    "vision_regime": vision_regime,
                    "recommended_batch_mode": recommended_mode,
                }
            }
            await db.commit()

    ds_r = await env.client.post(f"{API}/datasets/", json={"name": f"ds-{tag}-{n_images}-{recommended_mode}"})
    assert ds_r.status_code in (200, 201), ds_r.text
    ds = ds_r.json()
    img_ids = []
    for i in range(n_images):
        im_row = await upload_image(
            env, ds["id"], f"img_{i:02d}.png", data=_png_bytes((160, 90), (20 * i + 10, 60, 120))
        )
        img_ids.append(im_row["id"])

    ax_subject = (await env.client.post(f"{API}/datasets/{ds['id']}/attributes/axes", json={
        "key": "subject_type",
        "display_name": "Subject type",
        "kind": "single",
        "allowed_values": [
            {"key": "character", "desc": "Person"},
            {"key": "scenery", "desc": "Landscape"},
            {"key": "other", "desc": "Other"},
        ],
    })).json()
    ax_tags = (await env.client.post(f"{API}/datasets/{ds['id']}/attributes/axes", json={
        "key": "scene_tags",
        "display_name": "Scene tags",
        "kind": "multi",
        "allowed_values": [
            {"key": "outdoors", "desc": "Outside"},
            {"key": "night", "desc": "Dark"},
        ],
    })).json()
    return ds["id"], prov["id"], img_ids, [ax_subject, ax_tags]


# ── Pure unit tests: stratified sampler & disagreement matrix ──────────────────


def test_stratified_calibration_sampler_cascade():
    # 1. CLIP farthest-point sampling (picks maximally spread vectors deterministically).
    rng = np.random.default_rng(42)
    clip_rows = []
    for i in range(20):
        v = np.zeros(768, dtype=np.float32)
        v[i % 4] = 1.0
        v += rng.normal(0, 0.01, size=768).astype(np.float32)
        v = (v / np.linalg.norm(v)).astype(np.float16)
        clip_rows.append({"id": f"c_{i:02d}", "clip_embedding": v.tobytes(), "width": 100, "height": 100})
    ids_a, strat_a = attribute_tagger.select_calibration_sample(clip_rows, 4, seed="seed-1")
    ids_b, strat_b = attribute_tagger.select_calibration_sample(clip_rows, 4, seed="seed-1")
    assert strat_a == "clip_fps" and strat_b == "clip_fps"
    assert ids_a == ids_b and len(ids_a) == 4
    # All 4 orthogonal clusters should be represented in 4 FPS picks.
    clusters = {int(iid.split("_")[1]) % 4 for iid in ids_a}
    assert clusters == {0, 1, 2, 3}

    # 2. Video timeline fallback when CLIP vectors are absent.
    vid_rows = [
        {"id": f"v1_{i:02d}", "source_video_id": "vid1", "source_timestamp_ms": i * 1000}
        for i in range(10)
    ] + [
        {"id": f"v2_{i:02d}", "source_video_id": "vid2", "source_timestamp_ms": i * 1000}
        for i in range(10)
    ]
    v_ids, v_strat = attribute_tagger.select_calibration_sample(vid_rows, 6, seed="seed-2")
    assert v_strat == "video_timeline" and len(v_ids) == 6
    assert sum(1 for x in v_ids if x.startswith("v1_")) == 3
    assert sum(1 for x in v_ids if x.startswith("v2_")) == 3

    # 3. Hash + aspect-bucket fallback when neither CLIP nor video lineage is present.
    plain_rows = (
        [{"id": f"L{i}", "width": 1920, "height": 1080, "subfolder": ""} for i in range(6)]
        + [{"id": f"P{i}", "width": 800, "height": 1200, "subfolder": ""} for i in range(6)]
    )
    h_ids, h_strat = attribute_tagger.select_calibration_sample(plain_rows, 4, seed="seed-3")
    assert h_strat == "hash_aspect" and len(h_ids) == 4
    assert sum(1 for x in h_ids if x.startswith("L")) == 2
    assert sum(1 for x in h_ids if x.startswith("P")) == 2


def test_disagreement_matrix_single_and_multi():
    axes_snap = [
        {"key": "subject", "kind": "single", "allowed_values": [{"key": "cat"}, {"key": "dog"}]},
        {"key": "tags", "kind": "multi", "allowed_values": [{"key": "outdoors"}, {"key": "night"}]},
    ]
    results = [
        {"predicted": {"subject": "cat", "tags": ["outdoors"]}, "human_corrected": {"subject": "cat", "tags": ["outdoors"]}},
        {"predicted": {"subject": "cat", "tags": ["outdoors"]}, "human_corrected": {"subject": "dog", "tags": ["outdoors", "night"]}},
        {"predicted": {"subject": "dog", "tags": []}, "human_corrected": None},  # unreviewed
    ]
    m = attribute_tagger.compute_disagreement_matrix(axes_snap, results)
    assert m["total_results"] == 3 and m["reviewed_count"] == 2
    assert m["per_axis"]["subject"]["agreement_rate"] == 0.5
    assert m["per_axis"]["subject"]["confusion"] == {"cat": {"cat": 1}, "dog": {"cat": 1}}
    assert m["per_axis"]["tags"]["agreement_rate"] == 0.5
    assert m["per_axis"]["tags"]["per_value"]["outdoors"] == {"tp": 2, "fp": 0, "fn": 0}
    assert m["per_axis"]["tags"]["per_value"]["night"] == {"tp": 0, "fp": 0, "fn": 1}


# ── Eligibility, options & estimator ───────────────────────────────────────────


def test_eligibility_uses_vision_probe_not_logprobs(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            # Provider with vision_ok=True and NO logprobs_probe -> allowed!
            ds_id, prov_ok, _, _ = await _setup_dataset_and_provider(env, n_images=1, vision_ok=True)
            opts = await env.client.get(f"{API}/datasets/{ds_id}/attributes/tag-options")
            assert opts.status_code == 200
            prov_item = next(p for p in opts.json()["providers"] if p["id"] == prov_ok)
            assert prov_item["models"][0]["ok"] is True
            assert prov_item["models"][0]["vision_regime"] == "low_ceiling"

            est = await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs/estimate", json={
                "provider_id": prov_ok, "model": "fake-vision", "mode": "full", "batch_mode": "auto",
            })
            assert est.status_code == 200, est.text
            assert est.json()["resolved_batch_mode"] == "1x1"
            assert est.json()["images_to_tag"] == 1

            # Provider with unchecked vision -> allowed with conservative 1x1 fallback estimate.
            _, prov_unchecked, _, _ = await _setup_dataset_and_provider(
                env, n_images=1, vision_ok=None, tag="unchecked"
            )
            r_un = await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs/estimate", json={
                "provider_id": prov_unchecked, "model": "fake-vision",
            })
            assert r_un.status_code == 200 and r_un.json()["needs_vision_probe"] is True

            # Provider with failed vision -> 409.
            _, prov_fail, _, _ = await _setup_dataset_and_provider(
                env, n_images=1, vision_ok=False, tag="failed"
            )
            r_fail = await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs/estimate", json={
                "provider_id": prov_fail, "model": "fake-vision",
            })
            assert r_fail.status_code == 409 and "failed" in r_fail.json()["detail"]

            # Provider with send_images=False -> 409.
            _, prov_off, _, _ = await _setup_dataset_and_provider(
                env, n_images=1, send_images=False, tag="off"
            )
            r_off = await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs/estimate", json={
                "provider_id": prov_off, "model": "fake-vision",
            })
            assert r_off.status_code == 409 and "Send images" in r_off.json()["detail"]

    run(scenario())


# ── End-to-end calibration -> click-to-correct -> promote to full ──────────────


def test_calibration_review_click_to_correct_and_promote_to_full(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds_id, prov_id, img_ids, axes = await _setup_dataset_and_provider(env, n_images=5)

            # Calibration run of size 2.
            fake_llm.replies.extend([
                Reply(text='{"subject_type": "character", "scene_tags": ["outdoors"]}'),
                Reply(text='{"subject_type": "scenery", "scene_tags": []}'),
            ])
            start = await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs", json={
                "provider_id": prov_id,
                "model": "fake-vision",
                "mode": "calibration",
                "calibration_size": 2,
                "batch_mode": "1x1",
            })
            assert start.status_code == 200, start.text
            run_id = start.json()["run_id"]
            job_id = start.json()["job_id"]
            assert start.json()["total"] == 2
            job = await wait_for_job(env, job_id)
            assert job["status"] == "completed", job
            # Config key MUST be `tag_run_id`, NEVER `run_id`!
            async with env.Session() as db:
                jrow = await db.get(BackgroundJob, job_id)
                assert jrow.config["tag_run_id"] == run_id
                assert "run_id" not in jrow.config

            run_info = (await env.client.get(f"{API}/datasets/{ds_id}/attributes/tag-runs/{run_id}")).json()
            assert run_info["status"] == "calibration_ready"
            assert run_info["tagged_images"] == 2

            cal = (await env.client.get(f"{API}/datasets/{ds_id}/attributes/tag-runs/{run_id}/calibration")).json()
            assert len(cal["items"]) == 2
            first_img = cal["items"][0]["image_id"]
            second_img = cal["items"][1]["image_id"]

            # OOV correction rejected with 400.
            bad = await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/tag-runs/{run_id}/calibration/correct",
                json={"image_id": first_img, "corrections": {"subject_type": "invalid_val"}},
            )
            assert bad.status_code == 400

            # Click-to-correct both calibration images (1 agrees, 1 disagrees on subject_type).
            c1 = await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/tag-runs/{run_id}/calibration/correct",
                json={
                    "image_id": first_img,
                    "corrections": {"subject_type": "character", "scene_tags": ["outdoors"]},
                },
            )
            assert c1.status_code == 200, c1.text
            c2 = await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/tag-runs/{run_id}/calibration/correct",
                json={
                    "image_id": second_img,
                    "corrections": {"subject_type": "other", "scene_tags": ["night"]},
                },
            )
            assert c2.status_code == 200, c2.text
            matrix = c2.json()["disagreement"]
            assert matrix["reviewed_count"] == 2
            assert matrix["per_axis"]["subject_type"]["agreement_rate"] == 0.5
            assert matrix["per_axis"]["subject_type"]["confusion"]["other"]["scenery"] == 1

            # Verify human correction wrote authoritative `source="manual"` rows on second_img.
            async with env.Session() as db:
                rows = list((await db.execute(
                    select(ImageAttribute).where(ImageAttribute.image_id == second_img)
                )).scalars().all())
                assert {r.value_key for r in rows} == {"other", "night"}
                assert all(r.source == "manual" for r in rows)

            # Promote calibration_ready -> full: only the 3 remaining images are tagged!
            fake_llm.replies.extend([
                Reply(text='{"subject_type": "character", "scene_tags": []}'),
                Reply(text='{"subject_type": "scenery", "scene_tags": ["night"]}'),
                Reply(text='{"subject_type": "other", "scene_tags": []}'),
            ])
            res = await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs/{run_id}/resume")
            assert res.status_code == 200, res.text
            assert res.json()["total"] == 3
            job2 = await wait_for_job(env, res.json()["job_id"])
            assert job2["status"] == "completed", job2

            final_run = (await env.client.get(f"{API}/datasets/{ds_id}/attributes/tag-runs/{run_id}")).json()
            assert final_run["status"] == "completed"
            assert final_run["mode"] == "full"
            assert final_run["tagged_images"] == 5

            # Deleting the run keeps curated image_attributes intact!
            del_r = await env.client.delete(f"{API}/datasets/{ds_id}/attributes/tag-runs/{run_id}")
            assert del_r.status_code == 204
            async with env.Session() as db:
                remaining_attrs = list((await db.execute(select(ImageAttribute))).scalars().all())
                assert len(remaining_attrs) >= 5

    run(scenario())


# ── Incremental axes_needed diffing ────────────────────────────────────────────


def test_incremental_axes_needed_skips_fresh_and_tags_new_or_stale_only(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds_id, prov_id, img_ids, axes = await _setup_dataset_and_provider(env, n_images=2)

            # Manually tag img_0 on subject_type -> fresh manual.
            await env.client.post(f"{API}/datasets/{ds_id}/attributes/assign", json={
                "image_ids": [img_ids[0]],
                "axis_id": axes[0]["id"],
                "set_values": ["character"],
            })

            # First full run: img_0 needs ONLY scene_tags, img_1 needs BOTH axes!
            est = (await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs/estimate", json={
                "provider_id": prov_id, "model": "fake-vision", "mode": "full", "batch_mode": "1x1",
            })).json()
            assert est["per_axis_needed"] == {"subject_type": 1, "scene_tags": 2}

            orig_pick = fake_llm._pick

            def _pick_by_prompt(body):
                prompt_text = json.dumps(body.get("messages") or [])
                if "subject_type" in prompt_text:
                    return Reply(text='{"subject_type": "scenery", "scene_tags": ["night"]}')
                return Reply(text='{"scene_tags": ["outdoors"]}')

            fake_llm._pick = _pick_by_prompt
            before_calls = len([r for r in fake_llm.requests if r["path"].endswith("/chat/completions")])
            try:
                r1 = await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs", json={
                    "provider_id": prov_id, "model": "fake-vision", "mode": "full", "batch_mode": "1x1",
                })
                job1 = await wait_for_job(env, r1.json()["job_id"])
                assert job1["status"] == "completed", job1
            finally:
                fake_llm._pick = orig_pick
            calls = [r for r in fake_llm.requests if r["path"].endswith("/chat/completions")][before_calls:]
            assert len(calls) == 2
            prompt_sets = {("subject_type" in json.dumps(c["json"]["messages"])) for c in calls}
            assert prompt_sets == {True, False}

            # Verify img_0 kept its manual subject_type="character".
            async with env.Session() as db:
                a0 = (await db.execute(
                    select(ImageAttribute).where(
                        ImageAttribute.image_id == img_ids[0],
                        ImageAttribute.axis_id == axes[0]["id"],
                    )
                )).scalar_one()
                assert a0.value_key == "character" and a0.source == "manual"

            # Re-running immediately with same axes finds 0 images to tag!
            r_noop = await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs", json={
                "provider_id": prov_id, "model": "fake-vision", "mode": "full", "batch_mode": "1x1",
            })
            assert r_noop.status_code == 200 and r_noop.json()["job_id"] is None

            # Update rubric on subject_type -> only img_1 (model row) becomes stale; img_0 (manual) stays fresh!
            patch = await env.client.patch(
                f"{API}/datasets/{ds_id}/attributes/axes/{axes[0]['id']}",
                json={"rubric": "Updated strict rubric."},
            )
            assert patch.status_code == 200
            est2 = (await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs/estimate", json={
                "provider_id": prov_id, "model": "fake-vision", "mode": "full", "batch_mode": "1x1",
            })).json()
            assert est2["images_to_tag"] == 1
            assert est2["per_axis_needed"] == {"subject_type": 1, "scene_tags": 0}

            # Rotating pixel_tag on img_0 via record_in_place makes even manual rows stale.
            async with env.Session() as db:
                im0 = await db.get(Image, img_ids[0])
                record_in_place(im0, "crop", box=[0, 0, 10, 10])
                await db.commit()
            est3 = (await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs/estimate", json={
                "provider_id": prov_id, "model": "fake-vision", "mode": "full", "batch_mode": "1x1",
            })).json()
            assert est3["images_to_tag"] == 2
            assert est3["per_axis_needed"] == {"subject_type": 2, "scene_tags": 1}

    run(scenario())


# ── Batch modes, json_schema retry, per-cell 1x1 fallback, length retry ───────


def test_sheet_2x2_json_schema_retry_and_per_cell_1x1_fallback(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds_id, prov_id, img_ids, axes = await _setup_dataset_and_provider(
                env, n_images=4, recommended_mode="contact_sheet", vision_regime="flat_cost",
            )
            # Call 1 (prompt-only sheet_2x2): invalid JSON (positional array)
            # Call 2 (json_schema retry): valid A1, B1, A2, but B2 has an OOV value!
            # Call 3 (per-cell 1x1 fallback for B2): recovers B2 cleanly!
            fake_llm.replies.extend([
                Reply(text='[{"subject_type": "character"}]'),
                Reply(text=json.dumps({
                    "A1": {"subject_type": "character", "scene_tags": ["outdoors"]},
                    "B1": {"subject_type": "scenery", "scene_tags": []},
                    "A2": {"subject_type": "other", "scene_tags": ["night"]},
                    "B2": {"subject_type": "BOGUS_OOV", "scene_tags": []},
                })),
                Reply(text='{"subject_type": "scenery", "scene_tags": ["outdoors"]}'),
            ])

            start = await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs", json={
                "provider_id": prov_id, "model": "fake-vision", "mode": "full", "batch_mode": "auto",
            })
            assert start.status_code == 200, start.text
            job = await wait_for_job(env, start.json()["job_id"])
            assert job["status"] == "completed", job
            assert job["result_data"]["resolved_batch_mode"] == "sheet_2x2"
            assert job["result_data"]["tagged"] == 4
            assert job["result_data"]["fallback_cells"] == 1
            assert job["result_data"]["calls"] == 3

            # Verify Call 2 sent `response_format.type == "json_schema"`.
            reqs = [r["json"] for r in fake_llm.requests if r["path"].endswith("/chat/completions")]
            assert "response_format" not in reqs[0]
            assert reqs[1]["response_format"]["type"] == "json_schema"
            # Verify no OOV value entered image_attributes, and B2 has used_fallback=True.
            async with env.Session() as db:
                all_vals = set((await db.execute(select(ImageAttribute.value_key))).scalars().all())
                assert "BOGUS_OOV" not in all_vals
                res_rows = list((await db.execute(
                    select(AttributeTagResult).where(AttributeTagResult.tag_run_id == start.json()["run_id"])
                )).scalars().all())
                assert sum(1 for r in res_rows if r.used_fallback) == 1

    run(scenario())


def test_length_cutoff_retries_at_4x_cap_and_429_backs_off(fake_llm, tmp_path, monkeypatch):
    monkeypatch.setattr(attribute_tagger, "BACKOFF_BASE_S", 0.0)
    monkeypatch.setattr(attribute_tagger, "BACKOFF_MAX_S", 0.0)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds_id, prov_id, _, _ = await _setup_dataset_and_provider(env, n_images=1, max_concurrent=4)
            # Call 1: 429 rate limit -> backs off and drops adaptive concurrency
            # Call 2: cut off at finish_reason="length" -> retries at RETRY_CAP_FACTOR (4x)
            # Call 3: succeeds!
            fake_llm.replies.extend([
                Reply(status=429, error={"error": {"message": "slow down"}}),
                Reply(text='{"subject_type": "char', finish_reason="length"),
                Reply(text='{"subject_type": "character", "scene_tags": ["outdoors"]}'),
            ])
            start = await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs", json={
                "provider_id": prov_id, "model": "fake-vision", "mode": "full", "batch_mode": "1x1",
            })
            job = await wait_for_job(env, start.json()["job_id"])
            assert job["status"] == "completed", job
            assert job["result_data"]["tagged"] == 1
            assert job["result_data"]["rate_limited"] == 1

            reqs = [r["json"] for r in fake_llm.requests if r["path"].endswith("/chat/completions")]
            assert len(reqs) == 3
            # 4x length retry is clamped to the provider's max_tokens ceiling (512).
            assert reqs[2]["max_tokens"] == min(
                reqs[1]["max_tokens"] * attribute_tagger.RETRY_CAP_FACTOR, 512
            )

    run(scenario())


# ── Budget pause, error pause, resume & job_retry ─────────────────────────────


def test_paused_budget_and_resume_with_raised_budget(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds_id, prov_id, _, _ = await _setup_dataset_and_provider(env, n_images=3)
            # Budget = 500 tokens: first image uses 600 -> run pauses at paused_budget before image 2!
            fake_llm.replies.extend([
                Reply(text='{"subject_type": "character", "scene_tags": []}', prompt_tokens=550, completion_tokens=50),
                Reply(text='{"subject_type": "scenery", "scene_tags": []}', prompt_tokens=100, completion_tokens=20),
                Reply(text='{"subject_type": "other", "scene_tags": []}', prompt_tokens=100, completion_tokens=20),
            ])
            start = await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs", json={
                "provider_id": prov_id,
                "model": "fake-vision",
                "mode": "full",
                "batch_mode": "1x1",
                "max_tokens_budget": 500,
            })
            run_id = start.json()["run_id"]
            job1 = await wait_for_job(env, start.json()["job_id"])
            assert job1["status"] == "completed"
            assert job1["result_data"]["paused_reason"] == "budget"
            assert job1["result_data"]["tagged"] == 1

            run1 = (await env.client.get(f"{API}/datasets/{ds_id}/attributes/tag-runs/{run_id}")).json()
            assert run1["status"] == "paused_budget"
            assert run1["tagged_images"] == 1

            # Raise budget via resume -> tags the remaining 2 images and completes!
            res = await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/tag-runs/{run_id}/resume",
                json={"max_tokens_budget": 5000},
            )
            assert res.status_code == 200 and res.json()["total"] == 2
            job2 = await wait_for_job(env, res.json()["job_id"])
            assert job2["status"] == "completed", job2
            run2 = (await env.client.get(f"{API}/datasets/{ds_id}/attributes/tag-runs/{run_id}")).json()
            assert run2["status"] == "completed" and run2["tagged_images"] == 3

    run(scenario())


def test_paused_error_and_job_retry_resumes_cleanly(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds_id, prov_id, _, _ = await _setup_dataset_and_provider(env, n_images=2)
            # Image 1 succeeds; Image 2 hits 401 auth error -> job fails & run pauses with paused_error.
            fake_llm.replies.extend([
                Reply(text='{"subject_type": "character", "scene_tags": []}'),
                Reply(status=401, error={"error": {"message": "bad key"}}),
                # On job retry, only image 2 runs and succeeds!
                Reply(text='{"subject_type": "scenery", "scene_tags": ["night"]}'),
            ])
            start = await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs", json={
                "provider_id": prov_id, "model": "fake-vision", "mode": "full", "batch_mode": "1x1",
            })
            run_id = start.json()["run_id"]
            job1_id = start.json()["job_id"]
            job1 = await wait_for_job(env, job1_id)
            assert job1["status"] == "failed", job1
            assert job1["retryable"] is True

            run1 = (await env.client.get(f"{API}/datasets/{ds_id}/attributes/tag-runs/{run_id}")).json()
            assert run1["status"] == "paused_error" and run1["tagged_images"] == 1

            # Retry via `POST /jobs/{id}/retry` (exercises `job_retry._retry_attribute_tag`).
            retry_r = await env.client.post(f"{API}/jobs/{job1_id}/retry")
            assert retry_r.status_code == 200, retry_r.text
            assert retry_r.json()["total"] == 1
            job2 = await wait_for_job(env, retry_r.json()["job_id"])
            assert job2["status"] == "completed", job2
            assert job2["label"].startswith("Retry: ")

            run2 = (await env.client.get(f"{API}/datasets/{ds_id}/attributes/tag-runs/{run_id}")).json()
            assert run2["status"] == "completed" and run2["tagged_images"] == 2

    run(scenario())


def test_out_of_tree_path_refused_before_llm_call(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds_id, prov_id, img_ids, _ = await _setup_dataset_and_provider(env, n_images=1)
            # Point image file_path outside datasets_dir.
            outside = tmp_path / "secret.png"
            outside.write_bytes(_png_bytes())
            async with env.Session() as db:
                im = await db.get(Image, img_ids[0])
                im.file_path = str(outside)
                await db.commit()

            before_calls = len(fake_llm.requests)
            start = await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs", json={
                "provider_id": prov_id, "model": "fake-vision", "mode": "full", "batch_mode": "1x1",
            })
            job = await wait_for_job(env, start.json()["job_id"])
            assert job["status"] == "completed"
            assert job["result_data"]["failed_count"] == 1
            assert OUT_OF_TREE_SEND_MSG in job["result_data"]["failed"][0]["error"]
            assert len(fake_llm.requests) == before_calls

    run(scenario())


def test_multi_part_batch_mode_auto_selected_for_area_scaled(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds_id, prov_id, img_ids, _ = await _setup_dataset_and_provider(
                env, n_images=3, recommended_mode="multi_part", vision_regime="area_scaled", tag="mp",
            )
            fake_llm.replies.append(Reply(text=json.dumps({
                "A1": {"subject_type": "character", "scene_tags": ["outdoors"]},
                "A2": {"subject_type": "scenery", "scene_tags": []},
                "A3": {"subject_type": "other", "scene_tags": ["night"]},
            })))
            start = await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs", json={
                "provider_id": prov_id, "model": "fake-vision", "mode": "full", "batch_mode": "auto",
            })
            assert start.status_code == 200, start.text
            job = await wait_for_job(env, start.json()["job_id"])
            assert job["status"] == "completed", job
            assert job["result_data"]["resolved_batch_mode"] == "multi_part"
            assert job["result_data"]["tagged"] == 3
            assert job["result_data"]["calls"] == 1
            req = [r["json"] for r in fake_llm.requests if r["path"].endswith("/chat/completions")][-1]
            user_parts = req["messages"][1]["content"]
            img_parts = [p for p in user_parts if p.get("type") == "image_url"]
            assert len(img_parts) == 3

    run(scenario())


def test_scope_spec_validation_and_filtering(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds_id, prov_id, img_ids, _ = await _setup_dataset_and_provider(env, n_images=2, tag="scope")
            # Put a third image in subfolder "sub".
            sub_img = await upload_image(env, ds_id, "sub_only.png", data=_png_bytes(), subfolder="sub")

            # Valid gallery filter scope_spec narrows to subfolder "sub" (1 image).
            est = await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs/estimate", json={
                "provider_id": prov_id,
                "model": "fake-vision",
                "mode": "full",
                "scope_spec": {"subfolder": "sub"},
            })
            assert est.status_code == 200, est.text
            assert est.json()["total_in_scope"] == 1

            # Unknown scope_spec key -> 400 (never silently expands to whole dataset).
            bad_key = await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs/estimate", json={
                "provider_id": prov_id, "model": "fake-vision", "scope_spec": {"bogus_key": 1},
            })
            assert bad_key.status_code == 400

            # Mistyped filter value -> 400 (never unhandled 500 ValidationError).
            bad_type = await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs/estimate", json={
                "provider_id": prov_id, "model": "fake-vision", "scope_spec": {"min_score": "not-a-float"},
            })
            assert bad_type.status_code == 400

            # Combining image_ids and scope_spec -> 400.
            both = await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs/estimate", json={
                "provider_id": prov_id,
                "model": "fake-vision",
                "image_ids": [sub_img["id"]],
                "scope_spec": {"subfolder": "sub"},
            })
            assert both.status_code == 400

            # Non-string scope_spec.image_ids -> 400; oversized -> 422.
            bad_ids = await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs/estimate", json={
                "provider_id": prov_id, "model": "fake-vision", "scope_spec": {"image_ids": [{"a": 1}]},
            })
            assert bad_ids.status_code == 400
            too_many = await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs/estimate", json={
                "provider_id": prov_id,
                "model": "fake-vision",
                "scope_spec": {"image_ids": [f"id-{i}" for i in range(20_001)]},
            })
            assert too_many.status_code == 422

    run(scenario())


def test_empty_multi_axis_incremental_diffing_and_manual_protection(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds_id, prov_id, img_ids, axes = await _setup_dataset_and_provider(env, n_images=1, tag="empty-multi")

            # Tag with scene_tags = [] (empty multi) + include_uncertain=True.
            fake_llm.replies.append(Reply(
                text='{"subject_type": "character", "scene_tags": [], "uncertain": true}'
            ))
            r1 = await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs", json={
                "provider_id": prov_id,
                "model": "fake-vision",
                "mode": "calibration",
                "calibration_size": 1,
                "batch_mode": "1x1",
                "include_uncertain": True,
            })
            run_id = r1.json()["run_id"]
            job1 = await wait_for_job(env, r1.json()["job_id"])
            assert job1["status"] == "completed", job1

            # Calibration payload exposes `uncertain=True` and strips internal `_pixel_tag`.
            cal = (await env.client.get(f"{API}/datasets/{ds_id}/attributes/tag-runs/{run_id}/calibration")).json()
            assert cal["items"][0]["uncertain"] is True
            assert "_pixel_tag" not in cal["items"][0]["predicted"]

            # Immediate re-estimate sees 0 images needing tagging (empty `scene_tags: []` is fresh!).
            est1 = (await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs/estimate", json={
                "provider_id": prov_id, "model": "fake-vision", "mode": "full",
            })).json()
            assert est1["images_to_tag"] == 0
            assert est1["per_axis_needed"] == {"subject_type": 0, "scene_tags": 0}

            # User confirms manual `scene_tags: []` during calibration, then updates scene_tags rubric.
            corr = await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/tag-runs/{run_id}/calibration/correct",
                json={"image_id": img_ids[0], "corrections": {"scene_tags": []}},
            )
            assert corr.status_code == 200, corr.text
            assert "_pixel_tag" not in corr.json()["items"][0]["human_corrected"]
            assert (await env.client.patch(
                f"{API}/datasets/{ds_id}/attributes/axes/{axes[1]['id']}",
                json={"rubric": "Updated multi rubric."},
            )).status_code == 200

            # Manual `[]` stays protected under overwrite_manual=False even after rubric edit!
            est2 = (await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs/estimate", json={
                "provider_id": prov_id, "model": "fake-vision", "mode": "full",
            })).json()
            assert est2["per_axis_needed"]["scene_tags"] == 0

            # Pixel edit via record_in_place invalidates even manual `[]`.
            async with env.Session() as db:
                im0 = await db.get(Image, img_ids[0])
                record_in_place(im0, "crop", box=[0, 0, 10, 10])
                await db.commit()
            est3 = (await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs/estimate", json={
                "provider_id": prov_id, "model": "fake-vision", "mode": "full",
            })).json()
            assert est3["per_axis_needed"] == {"subject_type": 1, "scene_tags": 1}

    run(scenario())


def test_daily_budget_pause_corrupt_sheet_fallback_and_reconcile(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            # 1. Daily billed budget pause mid-run.
            ds_id, prov_id, img_ids, _ = await _setup_dataset_and_provider(
                env, n_images=2, billed=True, tag="daily-b"
            )
            patch_b = await env.client.patch(
                f"{API}/settings/thresholds", json={"analyst_daily_budget_tokens": 1500}
            )
            assert patch_b.status_code == 200, patch_b.text
            fake_llm.replies.append(
                Reply(text='{"subject_type": "character", "scene_tags": []}', prompt_tokens=1500, completion_tokens=100)
            )
            r = await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs", json={
                "provider_id": prov_id, "model": "fake-vision", "mode": "full", "batch_mode": "1x1",
            })
            run_id = r.json()["run_id"]
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "completed" and job["result_data"]["paused_reason"] == "budget"
            run_info = (await env.client.get(f"{API}/datasets/{ds_id}/attributes/tag-runs/{run_id}")).json()
            assert run_info["status"] == "paused_budget" and run_info["tagged_images"] == 1

            # 2. Corrupt file inside a 2x2 contact sheet falls back per-cell so healthy neighbor succeeds.
            ds2, prov2, img_ids2, _ = await _setup_dataset_and_provider(
                env, n_images=2, recommended_mode="contact_sheet", vision_regime="flat_cost", tag="corrupt"
            )
            async with env.Session() as db:
                bad_im = await db.get(Image, img_ids2[0])
                from pathlib import Path
                Path(bad_im.file_path).write_bytes(b"not-a-valid-image")
            fake_llm.replies.append(Reply(text='{"subject_type": "scenery", "scene_tags": ["outdoors"]}'))
            r2 = await env.client.post(f"{API}/datasets/{ds2}/attributes/tag-runs", json={
                "provider_id": prov2, "model": "fake-vision", "mode": "full", "batch_mode": "auto",
            })
            job2 = await wait_for_job(env, r2.json()["job_id"])
            assert job2["status"] == "completed", job2
            assert job2["result_data"]["tagged"] == 1
            assert job2["result_data"]["failed_count"] == 1
            assert job2["result_data"]["fallback_cells"] == 2

            # 3. Startup reconciliation settles stranded running/calibrating runs to paused_error.
            from backend.models.attributes import AttributeTagRun
            async with env.Session() as db:
                stranded = AttributeTagRun(
                    dataset_id=ds2, status="running", mode="full",
                    provider_id=prov2, model="fake-vision", axes_snapshot=[],
                )
                db.add(stranded)
                await db.commit()
                stranded_id = stranded.id
            async with env.Session() as db:
                count = await attribute_tagger.reconcile_interrupted_tag_runs(db)
                assert count == 1
                fixed = await db.get(AttributeTagRun, stranded_id)
                assert fixed.status == "paused_error" and "Interrupted" in (fixed.error or "")

    run(scenario())


def test_consecutive_errors_pause_and_pixel_edit_mid_call_skipped(fake_llm, tmp_path, monkeypatch):
    monkeypatch.setattr(attribute_tagger, "MAX_CONSECUTIVE_ERRORS", 2)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds_id, prov_id, img_ids, _ = await _setup_dataset_and_provider(env, n_images=3, tag="consec")
            # 2 consecutive 500s -> pauses at paused_error before touching image 3!
            fake_llm.replies.extend([
                Reply(status=500, error={"error": {"message": "boom 1"}}),
                Reply(status=500, error={"error": {"message": "boom 2"}}),
                Reply(text='{"subject_type": "character", "scene_tags": []}'),
            ])
            r = await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs", json={
                "provider_id": prov_id, "model": "fake-vision", "mode": "full", "batch_mode": "1x1",
            })
            run_id = r.json()["run_id"]
            job = await wait_for_job(env, r.json()["job_id"])
            assert job["status"] == "failed", job
            run_info = (await env.client.get(f"{API}/datasets/{ds_id}/attributes/tag-runs/{run_id}")).json()
            assert run_info["status"] == "paused_error" and run_info["failed_images"] == 2

            # Mid-call pixel_tag rotation skips the write without incrementing consecutive_errors
            # and increments run.skipped_images.
            ds2, prov2, img_ids2, _ = await _setup_dataset_and_provider(env, n_images=1, tag="mid-px")
            real_call = attribute_tagger._BatchCaller.call_and_parse

            async def _rotate_during_call(self, *args, **kwargs):
                out = await real_call(self, *args, **kwargs)
                async with env.Session() as db:
                    im = await db.get(Image, img_ids2[0])
                    record_in_place(im, "crop", box=[0, 0, 8, 8])
                    await db.commit()
                return out

            monkeypatch.setattr(attribute_tagger._BatchCaller, "call_and_parse", _rotate_during_call)
            fake_llm.replies.append(Reply(text='{"subject_type": "character", "scene_tags": []}'))
            r2 = await env.client.post(f"{API}/datasets/{ds2}/attributes/tag-runs", json={
                "provider_id": prov2, "model": "fake-vision", "mode": "full", "batch_mode": "1x1",
            })
            job2 = await wait_for_job(env, r2.json()["job_id"])
            assert job2["status"] == "completed", job2
            assert job2["result_data"]["skipped"] == 1 and job2["result_data"]["tagged"] == 0
            run2 = (await env.client.get(f"{API}/datasets/{ds2}/attributes/tag-runs/{r2.json()['run_id']}")).json()
            assert run2["skipped_images"] == 1

    run(scenario())


# ── Review regression tests (M13 Phase 3 PR 2) ────────────────────────────────


def test_retry_old_calibration_job_refused_after_calibration_ready_or_full(fake_llm, tmp_path):
    """Finding 2: retrying a failed calibration job once the run reached `calibration_ready`
    or `full` must return 409 and never promote the run to full tagging."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds_id, prov_id, _, _ = await _setup_dataset_and_provider(env, n_images=5, tag="f2")
            fake_llm.replies.append(Reply(status=401, error={"error": {"message": "bad key"}}))
            fake_llm.replies.extend(
                Reply(text='{"subject_type": "character", "scene_tags": []}') for _ in range(10)
            )
            st = (await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs", json={
                "provider_id": prov_id, "model": "fake-vision", "mode": "calibration",
                "calibration_size": 2, "batch_mode": "1x1",
            })).json()
            j1 = await wait_for_job(env, st["job_id"])
            assert j1["status"] == "failed"

            res = (await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs/{st['run_id']}/resume")).json()
            await wait_for_job(env, res["job_id"])
            run_ready = (await env.client.get(f"{API}/datasets/{ds_id}/attributes/tag-runs/{st['run_id']}")).json()
            assert run_ready["status"] == "calibration_ready" and run_ready["tagged_images"] == 2

            # Retrying old calibration job while calibration_ready -> 409, no full run started.
            retry_r = await env.client.post(f"{API}/jobs/{st['job_id']}/retry")
            assert retry_r.status_code == 409, retry_r.text
            after = (await env.client.get(f"{API}/datasets/{ds_id}/attributes/tag-runs/{st['run_id']}")).json()
            assert (after["status"], after["mode"], after["tagged_images"]) == ("calibration_ready", "calibration", 2)

            # Promote explicitly via /resume -> completes full run; old calibration retry stays 409.
            promo = (await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs/{st['run_id']}/resume")).json()
            await wait_for_job(env, promo["job_id"])
            retry_after_full = await env.client.post(f"{API}/jobs/{st['job_id']}/retry")
            assert retry_after_full.status_code == 409, retry_after_full.text

    run(scenario())


def test_resume_refuses_rubric_edit_or_deleted_axis_but_allows_cosmetic_edit(fake_llm, tmp_path):
    """Finding 3 (Decision A): resume returns 409 when an axis was edited (rubric_hash
    changed) or deleted since the run started, while cosmetic edits still resume cleanly."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds_id, prov_id, _, axes = await _setup_dataset_and_provider(env, n_images=4, tag="f3")
            fake_llm.replies.extend(
                Reply(text='{"subject_type": "character", "scene_tags": ["night"]}') for _ in range(12)
            )
            st = (await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs", json={
                "provider_id": prov_id, "model": "fake-vision", "mode": "calibration",
                "calibration_size": 1, "batch_mode": "1x1",
            })).json()
            await wait_for_job(env, st["job_id"])

            # Cosmetic edit (display_name) keeps rubric_hash unchanged -> resume allowed.
            assert (await env.client.patch(
                f"{API}/datasets/{ds_id}/attributes/axes/{axes[0]['id']}",
                json={"display_name": "Primary Subject"},
            )).status_code == 200

            # Rubric edit changes rubric_hash -> resume refused with 409 without mutating run.
            assert (await env.client.patch(
                f"{API}/datasets/{ds_id}/attributes/axes/{axes[0]['id']}",
                json={"rubric": "Updated rubric guidance."},
            )).status_code == 200
            r_edited = await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs/{st['run_id']}/resume")
            assert r_edited.status_code == 409 and "subject_type" in r_edited.json()["detail"]
            run_still = (await env.client.get(f"{API}/datasets/{ds_id}/attributes/tag-runs/{st['run_id']}")).json()
            assert run_still["status"] == "calibration_ready" and run_still["mode"] == "calibration"

            # Deleted axis -> resume refused with 409 naming the deleted axis.
            st2 = (await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs", json={
                "provider_id": prov_id, "model": "fake-vision", "mode": "calibration",
                "calibration_size": 1, "batch_mode": "1x1", "overwrite_fresh": True,
            })).json()
            await wait_for_job(env, st2["job_id"])
            assert (await env.client.delete(
                f"{API}/datasets/{ds_id}/attributes/axes/{axes[1]['id']}"
            )).status_code == 204
            r_deleted = await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs/{st2['run_id']}/resume")
            assert r_deleted.status_code == 409 and "scene_tags" in r_deleted.json()["detail"]

            # Cosmetic-only edit on a fresh run resumes cleanly to completion.
            fake_llm.replies.extend(
                Reply(text='{"subject_type": "character"}') for _ in range(6)
            )
            st3 = (await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs", json={
                "provider_id": prov_id, "model": "fake-vision", "mode": "calibration",
                "calibration_size": 1, "batch_mode": "1x1", "overwrite_fresh": True,
            })).json()
            await wait_for_job(env, st3["job_id"])
            assert (await env.client.patch(
                f"{API}/datasets/{ds_id}/attributes/axes/{axes[0]['id']}",
                json={"display_name": "Cosmetic Rename Only"},
            )).status_code == 200
            r_cosmetic = await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs/{st3['run_id']}/resume")
            assert r_cosmetic.status_code == 200, r_cosmetic.text
            job3 = await wait_for_job(env, r_cosmetic.json()["job_id"])
            assert job3["status"] == "completed"

    run(scenario())


def test_resume_orders_untried_before_previously_failed_images(fake_llm, tmp_path, monkeypatch):
    """Finding 4: persistent per-image failures are packed after untried images on resume
    (both full and calibration runs) so they never block remaining untried images."""
    from backend.ml import openai_compat_captioner

    bad: set[str] = set()

    async def _answer(self, messages, rubric, cell_keys, **_):
        self.tokens_in += 10
        sent = json.dumps(messages)
        if any(name in sent for name in bad):
            err = "always fails"
            return {"valid": False, "error": err, "cells": {}, "cell_errors": {}}, attribute_tagger._CallOutcome(error=err)
        return (
            {"valid": True, "cells": {"_single": {"subject_type": "character", "scene_tags": []}}, "cell_errors": {}},
            attribute_tagger._CallOutcome(),
        )

    monkeypatch.setattr(openai_compat_captioner, "encode_data_url", lambda p, px: f"data:{os.path.basename(p)}")
    monkeypatch.setattr(attribute_tagger._BatchCaller, "call_and_parse", _answer)

    async def scenario():
        async with api_env(tmp_path) as env:
            ds_id, prov_id, ids, _ = await _setup_dataset_and_provider(env, n_images=14, tag="f4")
            name = {iid: f"img_{i:02d}.png" for i, iid in enumerate(ids)}
            bad.update(name[iid] for iid in sorted(ids)[1:10:2])  # 5 bad, interleaved
            st = (await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs", json={
                "provider_id": prov_id, "model": "fake-vision", "mode": "full",
                "batch_mode": "1x1", "max_tokens_budget": 100,
            })).json()
            await wait_for_job(env, st["job_id"])
            first = (await env.client.get(f"{API}/datasets/{ds_id}/attributes/tag-runs/{st['run_id']}")).json()
            assert (first["status"], first["tagged_images"], first["failed_images"]) == ("paused_budget", 5, 5)

            # On resume, all 4 untried images execute before the 5 persistent failures.
            r = (await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/tag-runs/{st['run_id']}/resume",
                json={"max_tokens_budget": 1_000_000},
            )).json()
            await wait_for_job(env, r["job_id"])
            after = (await env.client.get(f"{API}/datasets/{ds_id}/attributes/tag-runs/{st['run_id']}")).json()
            assert after["tagged_images"] == 9

    run(scenario())


def test_batch_server_error_skips_1x1_fallback_while_400_keeps_it(fake_llm, tmp_path, monkeypatch):
    """Finding 5: 5xx / timeout / exhausted-429 errors on a batch never fan out into N 1x1
    fallback calls, while HTTP 400/422 still falls back per image."""
    monkeypatch.setattr(attribute_tagger, "BACKOFF_BASE_S", 0.0)
    monkeypatch.setattr(attribute_tagger, "BACKOFF_MAX_S", 0.0)
    monkeypatch.setattr(attribute_tagger, "MAX_429_RETRIES", 1)

    async def scenario():
        async with api_env(tmp_path) as env:
            # 1. HTTP 500 on 2x2 sheet -> 1 call total, 0 fallback calls.
            ds1, prov1, _, _ = await _setup_dataset_and_provider(env, n_images=4, tag="f5-500")
            before = len([r for r in fake_llm.requests if r["path"].endswith("/chat/completions")])
            fake_llm.replies.extend(Reply(status=500, error={"error": {"message": "boom"}}) for _ in range(10))
            st1 = (await env.client.post(f"{API}/datasets/{ds1}/attributes/tag-runs", json={
                "provider_id": prov1, "model": "fake-vision", "mode": "full", "batch_mode": "sheet_2x2",
            })).json()
            j1 = await wait_for_job(env, st1["job_id"])
            calls1 = len([r for r in fake_llm.requests if r["path"].endswith("/chat/completions")]) - before
            assert calls1 == 1
            assert j1["result_data"]["failed_count"] == 4
            assert j1["result_data"]["fallback_cells"] == 0

            # 2. Exhausted HTTP 429 on 2x2 sheet -> 2 calls (initial + 1 retry), 0 fallback calls.
            fake_llm.replies.clear()
            ds2, prov2, _, _ = await _setup_dataset_and_provider(env, n_images=4, tag="f5-429")
            before2 = len([r for r in fake_llm.requests if r["path"].endswith("/chat/completions")])
            fake_llm.replies.extend(Reply(status=429, error={"error": {"message": "rate"}}) for _ in range(10))
            st2 = (await env.client.post(f"{API}/datasets/{ds2}/attributes/tag-runs", json={
                "provider_id": prov2, "model": "fake-vision", "mode": "full", "batch_mode": "sheet_2x2",
            })).json()
            j2 = await wait_for_job(env, st2["job_id"])
            calls2 = len([r for r in fake_llm.requests if r["path"].endswith("/chat/completions")]) - before2
            assert calls2 == 2
            assert j2["result_data"]["fallback_cells"] == 0

            # 3. HTTP 400 on multi_part (rejected multi-image payload) still falls back to 1x1!
            fake_llm.replies.clear()
            ds3, prov3, _, _ = await _setup_dataset_and_provider(env, n_images=2, tag="f5-400")
            # Call 1 (with THINKING_OFF): 400; Call 2 (plain multi_part): 400; Calls 3 & 4 (1x1): succeed!
            fake_llm.replies.extend([
                Reply(status=400, error={"error": {"message": "too many images"}}),
                Reply(status=400, error={"error": {"message": "still too many images"}}),
                Reply(text='{"subject_type": "character", "scene_tags": []}'),
                Reply(text='{"subject_type": "scenery", "scene_tags": []}'),
            ])
            st3 = (await env.client.post(f"{API}/datasets/{ds3}/attributes/tag-runs", json={
                "provider_id": prov3, "model": "fake-vision", "mode": "full", "batch_mode": "multi_part",
            })).json()
            j3 = await wait_for_job(env, st3["job_id"])
            assert j3["status"] == "completed" and j3["result_data"]["tagged"] == 2
            assert j3["result_data"]["fallback_cells"] == 2

    run(scenario())


def test_empty_multi_coverage_does_not_hide_stale_live_rows(fake_llm, tmp_path):
    """Findings 6a & 6b: stored `[]` coverage is trusted only when the image has zero live
    rows on that axis, in both `compute_axes_needed` and `_write_image_prediction`."""
    async def scenario():
        async with api_env(tmp_path) as env:
            # 6a: unapplied calibration correction `[]` with apply_to_image=False.
            ds1, prov1, ids1, axes1 = await _setup_dataset_and_provider(env, n_images=1, tag="f6a")
            fake_llm.replies.append(Reply(text='{"subject_type": "character", "scene_tags": ["night"]}'))
            st1 = (await env.client.post(f"{API}/datasets/{ds1}/attributes/tag-runs", json={
                "provider_id": prov1, "model": "fake-vision", "mode": "calibration",
                "calibration_size": 1, "batch_mode": "1x1",
            })).json()
            await wait_for_job(env, st1["job_id"])
            corr = await env.client.post(
                f"{API}/datasets/{ds1}/attributes/tag-runs/{st1['run_id']}/calibration/correct",
                json={"image_id": ids1[0], "corrections": {"scene_tags": []}, "apply_to_image": False},
            )
            assert corr.status_code == 200
            assert (await env.client.patch(
                f"{API}/datasets/{ds1}/attributes/axes/{axes1[1]['id']}", json={"rubric": "New rules."}
            )).status_code == 200

            fake_llm.replies.append(Reply(text='{"scene_tags": ["outdoors"]}'))
            st1_redo = (await env.client.post(f"{API}/datasets/{ds1}/attributes/tag-runs", json={
                "provider_id": prov1, "model": "fake-vision", "mode": "full", "batch_mode": "1x1",
            })).json()
            assert st1_redo["job_id"] is not None
            await wait_for_job(env, st1_redo["job_id"])
            axes_after = {a["key"]: a for a in (await env.client.get(f"{API}/datasets/{ds1}/attributes/axes")).json()["axes"]}
            assert axes_after["scene_tags"]["stale_count"] == 0

            # 6b: undone rubric edit after an earlier `[]` run must not hide stale live rows.
            ds2, prov2, _, axes2 = await _setup_dataset_and_provider(env, n_images=1, tag="f6b")
            fake_llm.replies.extend([
                Reply(text='{"subject_type": "character", "scene_tags": []}'),
                Reply(text='{"scene_tags": ["night"]}'),
            ])
            await wait_for_job(env, (await env.client.post(f"{API}/datasets/{ds2}/attributes/tag-runs", json={
                "provider_id": prov2, "model": "fake-vision", "mode": "full", "batch_mode": "1x1",
            })).json()["job_id"])
            assert (await env.client.patch(
                f"{API}/datasets/{ds2}/attributes/axes/{axes2[1]['id']}", json={"rubric": "second"}
            )).status_code == 200
            await wait_for_job(env, (await env.client.post(f"{API}/datasets/{ds2}/attributes/tag-runs", json={
                "provider_id": prov2, "model": "fake-vision", "mode": "full", "batch_mode": "1x1",
            })).json()["job_id"])
            assert (await env.client.patch(
                f"{API}/datasets/{ds2}/attributes/axes/{axes2[1]['id']}", json={"rubric": ""}
            )).status_code == 200
            est = (await env.client.post(f"{API}/datasets/{ds2}/attributes/tag-runs/estimate", json={
                "provider_id": prov2, "model": "fake-vision", "mode": "full",
            })).json()
            assert est["per_axis_needed"]["scene_tags"] == 1

    run(scenario())


def test_resume_preserves_include_uncertain_and_custom_labels(fake_llm, tmp_path):
    """Findings 8a & 8b: `include_uncertain` survives promotion and is exposed on the run,
    resume accepts `label` and carries forward a start label when omitted, and retry carries it too."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds_id, prov_id, _, _ = await _setup_dataset_and_provider(env, n_images=3, tag="f8")
            fake_llm.replies.extend(
                Reply(text='{"subject_type": "character", "scene_tags": [], "uncertain": false}')
                for _ in range(6)
            )
            st = (await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs", json={
                "provider_id": prov_id, "model": "fake-vision", "mode": "calibration",
                "calibration_size": 1, "batch_mode": "1x1",
                "include_uncertain": True, "label": "Mine",
            })).json()
            j1 = await wait_for_job(env, st["job_id"])
            assert j1["label"] == "Mine"
            run_info = (await env.client.get(f"{API}/datasets/{ds_id}/attributes/tag-runs/{st['run_id']}")).json()
            assert run_info["include_uncertain"] is True

            # Promote without passing include_uncertain, with explicit new label -> include_uncertain kept, label updated.
            r1 = (await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/tag-runs/{st['run_id']}/resume",
                json={"label": "Mine, all"},
            )).json()
            j2 = await wait_for_job(env, r1["job_id"])
            assert j2["label"] == "Mine, all"
            last_req = [r for r in fake_llm.requests if r["path"].endswith("/chat/completions")][-1]["json"]
            assert "uncertain" in json.dumps(last_req)

            # Resume without passing label preserves the start job's custom label; retry prefixes "Retry: ".
            fake_llm.replies.clear()
            ds2, prov2, _, _ = await _setup_dataset_and_provider(env, n_images=2, tag="f8-retry")
            fake_llm.replies.extend([
                Reply(status=401, error={"error": {"message": "bad key"}}),
                Reply(text='{"subject_type": "character", "scene_tags": []}'),
                Reply(status=401, error={"error": {"message": "bad key again"}}),
                Reply(text='{"subject_type": "scenery", "scene_tags": []}'),
            ])
            st2 = (await env.client.post(f"{API}/datasets/{ds2}/attributes/tag-runs", json={
                "provider_id": prov2, "model": "fake-vision", "mode": "full",
                "batch_mode": "1x1", "label": "Batch A",
            })).json()
            j_fail1 = await wait_for_job(env, st2["job_id"])
            assert j_fail1["status"] == "failed"

            ret_resp = await env.client.post(f"{API}/jobs/{st2['job_id']}/retry")
            assert ret_resp.status_code == 200, ret_resp.text
            j_ret = await wait_for_job(env, ret_resp.json()["job_id"])
            assert j_ret["label"] == "Retry: Batch A"
            assert j_ret["status"] == "failed"

            # Plain /resume with no label still preserves "Batch A" (without stacking "Retry: ").
            res_keep = await env.client.post(f"{API}/datasets/{ds2}/attributes/tag-runs/{st2['run_id']}/resume")
            assert res_keep.status_code == 200, res_keep.text
            j_keep = await wait_for_job(env, res_keep.json()["job_id"])
            assert j_keep["status"] == "completed"
            assert j_keep["label"] == "Batch A"

    run(scenario())


def test_shutdown_leaves_run_paused_error_and_stale_cancelled_job_ignored(fake_llm, tmp_path, monkeypatch):
    """Findings 11a & 11b (event-driven, no sleeps): shutdown records `paused_error` rather
    than `cancelled`, and an older cancelled job dequeued after a resumed job does not clobber
    the resumed run's `running` status."""
    from backend.workers.job_queue import job_queue

    # 11a: Shutdown during an in-flight tag run -> paused_error.
    async def scenario_11a():
        orig_raw = attribute_tagger._BatchCaller._raw_request
        calls = 0
        in_second = asyncio.Event()
        release_second = asyncio.Event()

        async def _gated_raw(self, *args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                in_second.set()
                await release_second.wait()
            return await orig_raw(self, *args, **kwargs)

        monkeypatch.setattr(attribute_tagger._BatchCaller, "_raw_request", _gated_raw)
        async with api_env(tmp_path / "s11a") as env:
            ds_id, prov_id, _, _ = await _setup_dataset_and_provider(env, n_images=3, tag="f11a")
            fake_llm.replies.extend(
                Reply(text='{"subject_type": "character", "scene_tags": []}') for _ in range(5)
            )
            st = (await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs", json={
                "provider_id": prov_id, "model": "fake-vision", "mode": "full", "batch_mode": "1x1",
            })).json()
            await asyncio.wait_for(in_second.wait(), timeout=5.0)
            stop_task = asyncio.create_task(job_queue.stop(grace=5.0))
            deadline = asyncio.get_running_loop().time() + 5.0
            while not job_queue.cancel_requested(st["job_id"]):
                assert asyncio.get_running_loop().time() < deadline, "job_queue.stop() never requested cancel"
                await asyncio.sleep(0.005)
            release_second.set()
            await stop_task
            run_after = (await env.client.get(f"{API}/datasets/{ds_id}/attributes/tag-runs/{st['run_id']}")).json()
            assert run_after["status"] == "paused_error"
            assert "Interrupted" in (run_after["error"] or "")

    run(scenario_11a())
    monkeypatch.undo()

    # 11b: Old cancelled queued job dequeued after a newer resumed job does not clobber status.
    async def scenario_11b():
        async def _enqueue_blocker(env, gate: asyncio.Event, started: asyncio.Event | None = None):
            async with env.Session() as db:
                job = BackgroundJob(job_type="blocker", total_items=1, config={})
                db.add(job)
                await db.commit()

            async def _body(job_id: str) -> None:
                if started is not None:
                    started.set()
                await gate.wait()

            await job_queue.enqueue(job, _body)

        async with api_env(tmp_path / "s11b") as env:
            ds_id, prov_id, _, _ = await _setup_dataset_and_provider(env, n_images=1, tag="f11b")
            fake_llm.replies.append(Reply(text='{"subject_type": "character", "scene_tags": []}'))
            gate1, gate2, blocker2_started = asyncio.Event(), asyncio.Event(), asyncio.Event()
            await _enqueue_blocker(env, gate1)
            st = (await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs", json={
                "provider_id": prov_id, "model": "fake-vision", "mode": "full", "batch_mode": "1x1",
            })).json()
            assert (await env.client.delete(f"{API}/jobs/{st['job_id']}")).status_code == 204
            await _enqueue_blocker(env, gate2, started=blocker2_started)
            res = (await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs/{st['run_id']}/resume")).json()

            # Unblock blocker 1 -> worker skips old cancelled job & settles it, then enters blocker 2.
            gate1.set()
            await asyncio.wait_for(blocker2_started.wait(), timeout=5.0)
            mid_status = (await env.client.get(f"{API}/datasets/{ds_id}/attributes/tag-runs/{st['run_id']}")).json()["status"]
            gate2.set()
            j_final = await wait_for_job(env, res["job_id"])
            assert j_final["status"] == "completed"
            assert mid_status == "running"

    run(scenario_11b())


# ── Resume-estimate & budget cap clearing (Findings 8 & 12) ───────────────────


def test_resume_estimate_paused_budget_raise_and_clear_cap(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds_id, prov_id, _, _ = await _setup_dataset_and_provider(
                env, n_images=3, billed=True, tag="res-est-budget"
            )
            # First image uses 600 tokens > 500 cap -> pauses at paused_budget.
            fake_llm.replies.extend([
                Reply(text='{"subject_type": "character", "scene_tags": []}', prompt_tokens=550, completion_tokens=50),
                Reply(text='{"subject_type": "scenery", "scene_tags": []}', prompt_tokens=400, completion_tokens=20),
                Reply(text='{"subject_type": "other", "scene_tags": []}', prompt_tokens=400, completion_tokens=20),
            ])
            st = await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs", json={
                "provider_id": prov_id,
                "model": "fake-vision",
                "mode": "full",
                "batch_mode": "1x1",
                "max_tokens_budget": 500,
            })
            assert st.status_code == 200, st.text
            run_id = st.json()["run_id"]
            job1 = await wait_for_job(env, st.json()["job_id"])
            assert job1["status"] == "completed"
            assert job1["result_data"]["paused_reason"] == "budget"

            # Empty body resume-estimate reports current cap already reached + provider warning.
            est_r = await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs/{run_id}/resume-estimate")
            assert est_r.status_code == 200, est_r.text
            est = est_r.json()
            assert est["run_id"] == run_id
            assert est["mode"] == "full"
            assert est["promoting_to_full"] is False
            assert est["total_in_scope"] == 3
            assert est["images_to_tag"] == 2
            assert est["images_already_fresh"] == 1
            assert est["tokens_used"] == 600
            assert est["current_max_tokens_budget"] == 500
            assert est["effective_max_tokens_budget"] == 500
            assert est["max_tokens_budget"] == 500
            assert est["cap_already_reached"] is True
            assert est["exceeds_run_budget"] is True
            assert est["billed"] is True
            assert est["is_remote"] is False
            assert est["provider_name"].startswith("tag-prov-res-est-budget")
            assert est["provider_warning"] and "paid call" in est["provider_warning"]

            # Passing a raised cap clears cap_already_reached.
            est_raised = (await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/tag-runs/{run_id}/resume-estimate",
                json={"max_tokens_budget": 50_000},
            )).json()
            assert est_raised["current_max_tokens_budget"] == 500
            assert est_raised["effective_max_tokens_budget"] == 50_000
            assert est_raised["cap_already_reached"] is False
            assert est_raised["exceeds_run_budget"] is False

            # Passing clear_tokens_budget=True removes effective cap.
            est_cleared = (await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/tag-runs/{run_id}/resume-estimate",
                json={"clear_tokens_budget": True},
            )).json()
            assert est_cleared["current_max_tokens_budget"] == 500
            assert est_cleared["effective_max_tokens_budget"] is None
            assert est_cleared["max_tokens_budget"] is None
            assert est_cleared["cap_already_reached"] is False
            assert est_cleared["exceeds_run_budget"] is False

            # Passing both clear_tokens_budget=True and max_tokens_budget -> 400 on both endpoints.
            bad_est = await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/tag-runs/{run_id}/resume-estimate",
                json={"clear_tokens_budget": True, "max_tokens_budget": 5000},
            )
            assert bad_est.status_code == 400, bad_est.text
            bad_res = await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/tag-runs/{run_id}/resume",
                json={"clear_tokens_budget": True, "max_tokens_budget": 5000},
            )
            assert bad_res.status_code == 400, bad_res.text

            # Raising max_tokens_budget to 900 lets image 2 finish (total 1020 >= 900) and pauses again.
            res1 = await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/tag-runs/{run_id}/resume",
                json={"max_tokens_budget": 900},
            )
            assert res1.status_code == 200, res1.text
            assert res1.json()["total"] == 2
            job2 = await wait_for_job(env, res1.json()["job_id"])
            assert job2["status"] == "completed"
            assert job2["result_data"]["paused_reason"] == "budget"
            run2 = (await env.client.get(f"{API}/datasets/{ds_id}/attributes/tag-runs/{run_id}")).json()
            assert run2["status"] == "paused_budget"
            assert run2["max_tokens_budget"] == 900
            assert run2["tagged_images"] == 2

            # Clearing the cap via clear_tokens_budget=True sets max_tokens_budget=None and finishes.
            res2 = await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/tag-runs/{run_id}/resume",
                json={"clear_tokens_budget": True},
            )
            assert res2.status_code == 200, res2.text
            assert res2.json()["total"] == 1
            job3 = await wait_for_job(env, res2.json()["job_id"])
            assert job3["status"] == "completed", job3
            run3 = (await env.client.get(f"{API}/datasets/{ds_id}/attributes/tag-runs/{run_id}")).json()
            assert run3["status"] == "completed"
            assert run3["max_tokens_budget"] is None
            assert run3["tagged_images"] == 3

    run(scenario())


def test_resume_estimate_calibration_promote_and_rubric_drift_409(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds_id, prov_id, _, axes = await _setup_dataset_and_provider(
                env, n_images=4, billed=True, tag="res-est-cal"
            )
            fake_llm.replies.extend([
                Reply(text='{"subject_type": "character", "scene_tags": ["outdoors"]}', prompt_tokens=200, completion_tokens=40),
                Reply(text='{"subject_type": "scenery", "scene_tags": []}', prompt_tokens=210, completion_tokens=30),
            ])
            st = await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs", json={
                "provider_id": prov_id,
                "model": "fake-vision",
                "mode": "calibration",
                "calibration_size": 2,
                "batch_mode": "1x1",
                "max_tokens_budget": 10_000,
            })
            assert st.status_code == 200, st.text
            run_id = st.json()["run_id"]
            job1 = await wait_for_job(env, st.json()["job_id"])
            assert job1["status"] == "completed", job1

            # Promote estimate for calibration_ready run -> promoting_to_full=True, 2 remaining images.
            est_r = await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs/{run_id}/resume-estimate")
            assert est_r.status_code == 200, est_r.text
            est = est_r.json()
            assert est["run_id"] == run_id
            assert est["promoting_to_full"] is True
            assert est["mode"] == "full"
            assert est["total_in_scope"] == 4
            assert est["images_to_tag"] == 2
            assert est["images_already_fresh"] == 2
            assert est["tokens_used"] == 480
            assert est["current_max_tokens_budget"] == 10_000
            assert est["effective_max_tokens_budget"] == 10_000
            assert est["cap_already_reached"] is False
            assert est["provider_warning"] and "paid call" in est["provider_warning"]

            # Lowering cap below tokens_used marks cap_already_reached=True.
            est_low = (await env.client.post(
                f"{API}/datasets/{ds_id}/attributes/tag-runs/{run_id}/resume-estimate",
                json={"max_tokens_budget": 400},
            )).json()
            assert est_low["cap_already_reached"] is True
            assert est_low["exceeds_run_budget"] is True

            # Editing an axis rubric -> resume-estimate returns 409 immediately.
            patch = await env.client.patch(
                f"{API}/datasets/{ds_id}/attributes/axes/{axes[0]['id']}",
                json={"rubric": "Strict new rubric."},
            )
            assert patch.status_code == 200, patch.text
            drift_r = await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs/{run_id}/resume-estimate")
            assert drift_r.status_code == 409
            assert "subject_type" in drift_r.json()["detail"]

    run(scenario())


def test_tag_options_route_serializes_vision_status_and_cap_fields(tmp_path):
    """Route-level regression (Finding 2): `GET /attributes/tag-options` preserves
    `vision_status`, `capped_by_probe`, and `failed_px` for all four model states."""
    async def scenario():
        async with api_env(tmp_path) as env:
            ds_id = (await env.client.post(f"{API}/datasets/", json={"name": "ds-tag-opts"})).json()["id"]
            base = {"base_url": "http://localhost:9/v1", "send_images": True}
            p_un = (await env.client.post(f"{API}/providers/", json={**base, "name": "to-un", "default_model": "m-un"})).json()
            p_mix = (await env.client.post(f"{API}/providers/", json={**base, "name": "to-mix", "default_model": "m-ok", "max_image_px": 1024})).json()
            ts = "2026-12-31T00:00:00+00:00"
            async with env.Session() as db:
                row = await db.get(OpenAIProvider, p_mix["id"])
                row.vision_probe = {
                    "m-ok": {"ok": True, "checked_at": ts, "detail": "ok", "image_tokens": 258, "image_tokens_512": 258, "max_image_px": 1024, "vision_regime": "low_ceiling", "recommended_batch_mode": "1x1"},
                    "m-cap": {"ok": True, "checked_at": ts, "detail": "256 px only", "image_tokens": None, "max_image_px": None, "probe_px": 256, "capped_by_probe": True, "failed_px": 1024},
                    "m-fail": {"ok": False, "checked_at": ts, "detail": "failed"},
                }
                await db.commit()
            resp = await env.client.get(f"{API}/datasets/{ds_id}/attributes/tag-options")
            assert resp.status_code == 200, resp.text
            by_id = {p["id"]: {m["model"]: m for m in p["models"]} for p in resp.json()["providers"]}
            got = {k: (m["ok"], m["vision_status"], m["capped_by_probe"], m["failed_px"]) for p in (p_un["id"], p_mix["id"]) for k, m in by_id[p].items()}
            assert got == {"m-un": (False, "unchecked", False, None), "m-ok": (True, "passed", False, None), "m-cap": (False, "capped", True, 1024), "m-fail": (False, "failed", False, None)}

    run(scenario())
