"""End-to-end and unit tests for the resumable multi-axis attribute batch tagger,
stratified calibration + disagreement matrix, routes, and `job_retry` handler
(M13 Phase 3 PR 2).
"""
from __future__ import annotations

import io
import json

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

            # Provider with unchecked vision -> 409.
            _, prov_unchecked, _, _ = await _setup_dataset_and_provider(
                env, n_images=1, vision_ok=None, tag="unchecked"
            )
            r_un = await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs/estimate", json={
                "provider_id": prov_unchecked, "model": "fake-vision",
            })
            assert r_un.status_code == 409 and "vision check" in r_un.json()["detail"]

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

            fake_llm.replies.extend([
                Reply(text='{"scene_tags": ["outdoors"]}'),
                Reply(text='{"subject_type": "scenery", "scene_tags": ["night"]}'),
            ])
            r1 = await env.client.post(f"{API}/datasets/{ds_id}/attributes/tag-runs", json={
                "provider_id": prov_id, "model": "fake-vision", "mode": "full", "batch_mode": "1x1",
            })
            job1 = await wait_for_job(env, r1.json()["job_id"])
            assert job1["status"] == "completed", job1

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
            assert reqs[2]["max_tokens"] == reqs[1]["max_tokens"] * attribute_tagger.RETRY_CAP_FACTOR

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
