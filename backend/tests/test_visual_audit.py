"""Tests for resumable `visual_audit_service.py` (M13 Phase 4 PR 1)."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from PIL import Image as PILImage
from sqlalchemy import select

from backend.models import (
    AnalystPlan,
    BackgroundJob,
    Chat,
    ChatImageSet,
    ChatImageSetMember,
    Image,
    LlmUsage,
    OpenAIProvider,
    VisualAuditResult,
    VisualAuditRun,
)
from backend.services import chat_runner, visual_audit_service
from backend.tests.conftest import api_env, run, wait_for_job
from backend.tests.fake_llm import Reply


def _make_png(path, color=(120, 180, 210), size=(64, 64)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    PILImage.new("RGB", size, color).save(path)


async def _seed_vision_provider(
    env,
    *,
    billed: bool = True,
    recommended_batch_mode: str = "multi_part",
    vision_ok: bool = True,
    send_images: bool = True,
) -> OpenAIProvider:
    async with env.Session() as db:
        prov = OpenAIProvider(
            name="Audit Vision",
            base_url="http://fake-llm.local/v1",
            api_key="sk-test",
            default_model="fake-vision",
            send_images=send_images,
            billed=billed,
            max_concurrent=2,
            vision_probe={
                "fake-vision": {
                    "ok": vision_ok,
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


async def _seed_images_and_set(env, ds_id: str, count: int = 3) -> tuple[list[str], str]:
    ds_dir = env.datasets_dir / "audit-ds" / "images"
    ids: list[str] = []
    async with env.Session() as db:
        for i in range(count):
            p = ds_dir / f"img_{i}.png"
            _make_png(p, color=(40 * i % 255, 100, 180))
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

        img_set = ChatImageSet(
            dataset_id=ds_id,
            kind="quota_set",
            recipe={"target_total": count},
            privacy_categories=["numbers"],
            member_count=count,
        )
        db.add(img_set)
        await db.flush()
        for rank, iid in enumerate(ids):
            db.add(
                ChatImageSetMember(
                    set_id=img_set.id,
                    image_id=iid,
                    part="keep",
                    rank=rank,
                    score=1.0 - rank * 0.1,
                )
            )
        await db.commit()
        return ids, img_set.id


def test_resolve_audit_batch_mode_never_picks_contact_sheet():
    prov_sheet = SimpleNamespace(
        vision_probe={"m": {"recommended_batch_mode": "contact_sheet"}}
    )
    prov_low = SimpleNamespace(
        vision_probe={"m": {"recommended_batch_mode": "1x1"}}
    )
    assert visual_audit_service.resolve_audit_batch_mode("auto", prov_sheet, "m") == "multi_part"
    assert visual_audit_service.resolve_audit_batch_mode("auto", prov_low, "m") == "1x1"
    assert visual_audit_service.resolve_audit_batch_mode("1x1", prov_sheet, "m") == "1x1"
    assert visual_audit_service.resolve_audit_batch_mode("multi_part", prov_low, "m") == "multi_part"
    with pytest.raises(visual_audit_service.VisualAuditError):
        visual_audit_service.resolve_audit_batch_mode("sheet_2x2", prov_sheet, "m")


def test_visual_audit_multi_part_fallback_usage_isolation_and_override(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("audit-ds")
            ds_id = ds["id"]
            prov = await _seed_vision_provider(env, billed=True, recommended_batch_mode="multi_part")
            img_ids, set_id = await _seed_images_and_set(env, ds_id, count=3)

            async with env.Session() as db:
                chat = Chat(dataset_id=ds_id, title="audit chat", provider_id=prov.id, model="fake-vision")
                db.add(chat)
                await db.flush()
                plan = AnalystPlan(
                    chat_id=chat.id,
                    dataset_id=ds_id,
                    title="Audit Plan",
                    status="running",
                    privacy_snapshot={},
                    axes_rubric_hashes={},
                )
                db.add(plan)
                await db.commit()
                chat_id, plan_id = chat.id, plan.id

            # Reply 1 (multi_part): intentionally omits A3 so A3 falls back to 1x1!
            # Reply 2 (json_schema retry for multi_part): still omits A3 so fallback triggers.
            # Reply 3 (1x1 fallback for A3): returns flag_retag.
            fake_llm.replies += [
                Reply(
                    text=json.dumps({
                        "A1": {"verdict": "keep", "reason": "Sharp subject"},
                        "A2": {"verdict": "drop", "reason": "Heavy motion blur"},
                    }),
                    prompt_tokens=800,
                    completion_tokens=60,
                ),
                Reply(
                    text=json.dumps({
                        "A1": {"verdict": "keep", "reason": "Sharp subject"},
                        "A2": {"verdict": "drop", "reason": "Heavy motion blur"},
                    }),
                    prompt_tokens=800,
                    completion_tokens=60,
                ),
                Reply(
                    text=json.dumps({"verdict": "flag_retag", "reason": "Looks like scenery"}),
                    prompt_tokens=320,
                    completion_tokens=25,
                ),
            ]

            async with env.Session() as db:
                est = await visual_audit_service.estimate_audit_run(
                    db,
                    ds_id,
                    provider_id=prov.id,
                    model="fake-vision",
                    audit_goal="Crisp frames only",
                    source_set_id=set_id,
                    source_set_part="keep",
                )
                assert est["resolved_batch_mode"] == "multi_part"
                assert est["images_to_audit"] == 3
                assert est["estimated_batches"] == 1

                started = await visual_audit_service.start_run(
                    db,
                    ds_id,
                    provider_id=prov.id,
                    model="fake-vision",
                    audit_goal="Crisp frames only",
                    source_set_id=set_id,
                    source_set_part="keep",
                    plan_id=plan_id,
                )
            assert started["run_id"] is not None
            assert started["job_id"] is not None
            await wait_for_job(env, started["job_id"])

            async with env.Session() as db:
                run_row = await db.get(VisualAuditRun, started["run_id"])
                assert run_row is not None
                assert run_row.status == "completed"
                assert run_row.audited_images == 3
                assert run_row.keep_count == 1
                assert run_row.drop_count == 1
                assert run_row.flag_retag_count == 1
                assert run_row.fallback_cells == 1

                # LlmUsage recorded under source="plan_job" with plan_id, isolated from chat cap.
                usage_rows = list((await db.execute(select(LlmUsage))).scalars().all())
                assert len(usage_rows) == 3
                assert all(u.source == "plan_job" and u.plan_id == plan_id for u in usage_rows)
                assert await chat_runner.billed_used(db, chat_id=chat_id) == 0
                plan_used = await chat_runner.billed_used_for_plan(db, plan_id)
                assert plan_used == (800 + 60) * 2 + (320 + 25)
                assert await chat_runner.billed_used(db) == plan_used

                # Dropped IDs + human_override updates counts & dropped list.
                assert await visual_audit_service.dropped_image_ids(db, run_row.id) == [img_ids[1]]
                updated = await visual_audit_service.override_audit_verdict(
                    db, ds_id, run_row.id, image_id=img_ids[1], verdict="keep"
                )
                assert updated.keep_count == 2
                assert updated.drop_count == 0
                assert await visual_audit_service.dropped_image_ids(db, run_row.id) == []

                summary = await visual_audit_service.audit_summary_dict(db, run_row.id)
                assert summary["keep_count"] == 2
                assert summary["flag_retag_count"] == 1
                assert len(summary["retag_samples"]) == 1

    run(scenario())


def test_visual_audit_budget_pause_and_resume(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("audit-ds")
            ds_id = ds["id"]
            prov = await _seed_vision_provider(env, billed=True, recommended_batch_mode="1x1")
            img_ids, set_id = await _seed_images_and_set(env, ds_id, count=3)

            # Cap at 500 tokens so wave 1 (concurrency=2 -> 2 images, 600 tokens) triggers
            # paused_budget before image 3!
            fake_llm.replies += [
                Reply(text=json.dumps({"verdict": "keep", "reason": "ok"}), prompt_tokens=280, completion_tokens=20),
                Reply(text=json.dumps({"verdict": "drop", "reason": "blur"}), prompt_tokens=280, completion_tokens=20),
                Reply(text=json.dumps({"verdict": "keep", "reason": "ok 3"}), prompt_tokens=280, completion_tokens=20),
            ]

            async with env.Session() as db:
                started = await visual_audit_service.start_run(
                    db,
                    ds_id,
                    provider_id=prov.id,
                    model="fake-vision",
                    audit_goal="Quality check",
                    source_set_id=set_id,
                    batch_mode="1x1",
                    max_tokens_budget=500,
                )
            await wait_for_job(env, started["job_id"])

            async with env.Session() as db:
                run_row = await db.get(VisualAuditRun, started["run_id"])
                assert run_row is not None
                assert run_row.status == "paused_budget"
                assert run_row.audited_images == 2

                # Resume with raised cap: only the remaining 1 image is sent!
                resumed = await visual_audit_service.resume_run(
                    db, run_row, max_tokens_budget=2000
                )
                assert resumed["total"] == 1
            await wait_for_job(env, resumed["job_id"])

            async with env.Session() as db:
                run_row = await db.get(VisualAuditRun, started["run_id"])
                assert run_row is not None
                assert run_row.status == "completed"
                assert run_row.audited_images == 3
                assert run_row.keep_count == 2
                assert run_row.drop_count == 1
                assert len(fake_llm.requests) == 3

    run(scenario())


def test_visual_audit_refuses_out_of_tree_path_without_calling_llm(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("audit-ds")
            ds_id = ds["id"]
            prov = await _seed_vision_provider(env, billed=False, recommended_batch_mode="1x1")

            outside = tmp_path / "secret_outside.png"
            _make_png(outside)
            async with env.Session() as db:
                img = Image(
                    dataset_id=ds_id,
                    filename="escape.png",
                    file_path=str(outside),
                    width=64,
                    height=64,
                )
                db.add(img)
                await db.commit()
                img_id = img.id

            async with env.Session() as db:
                started = await visual_audit_service.start_run(
                    db,
                    ds_id,
                    provider_id=prov.id,
                    model="fake-vision",
                    audit_goal="Check",
                    image_ids=[img_id],
                    batch_mode="1x1",
                )
            await wait_for_job(env, started["job_id"])

            # Zero outbound requests to LLM, and PM-023 ensures job is NOT completed green!
            assert len(fake_llm.requests) == 0
            async with env.Session() as db:
                run_row = await db.get(VisualAuditRun, started["run_id"])
                job_row = await db.get(BackgroundJob, started["job_id"])
                res_row = await db.get(VisualAuditResult, (started["run_id"], img_id))
                assert run_row is not None and run_row.status == "paused_error"
                assert job_row is not None and job_row.status == "failed"
                assert res_row is not None and res_row.status == "failed"
                assert "outside" in (res_row.error or "").lower()

    run(scenario())


def test_visual_audit_reconcile_and_standalone_job_retry(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("audit-ds")
            ds_id = ds["id"]
            prov = await _seed_vision_provider(env, billed=False, recommended_batch_mode="1x1")
            img_ids, set_id = await _seed_images_and_set(env, ds_id, count=1)

            async with env.Session() as db:
                run_row = VisualAuditRun(
                    dataset_id=ds_id,
                    source_set_id=set_id,
                    source_set_part="keep",
                    provider_id=prov.id,
                    model="fake-vision",
                    audit_goal="Check",
                    batch_mode="1x1",
                    status="running",
                    total_images=1,
                )
                db.add(run_row)
                await db.flush()
                job = BackgroundJob(
                    job_type="visual_audit",
                    dataset_id=ds_id,
                    status="failed",
                    config={"audit_run_id": run_row.id},
                )
                db.add(job)
                await db.flush()
                run_row.last_job_id = job.id
                await db.commit()
                run_id, job_id = run_row.id, job.id

            async with env.Session() as db:
                n = await visual_audit_service.reconcile_interrupted_visual_audits(db)
            assert n == 1
            async with env.Session() as db:
                rrow = await db.get(VisualAuditRun, run_id)
                assert rrow is not None and rrow.status == "paused_error"

            fake_llm.replies += [
                Reply(text=json.dumps({"verdict": "keep", "reason": "clean"}), prompt_tokens=200, completion_tokens=20),
            ]
            retry_r = await env.client.post(f"/api/v1/jobs/{job_id}/retry")
            assert retry_r.status_code == 200, retry_r.text
            assert retry_r.json()["total"] == 1
            await wait_for_job(env, retry_r.json()["job_id"])

            async with env.Session() as db:
                rrow = await db.get(VisualAuditRun, run_id)
                assert rrow is not None and rrow.status == "completed"
                assert rrow.keep_count == 1
                assert len(img_ids) == 1

    run(scenario())


def test_visual_audit_image_ids_scope_resumes_unvisited_and_billed_inference(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("audit-ds")
            ds_id = ds["id"]
            # billed=None on a remote URL must infer billed=True in estimate_audit_run!
            prov = await _seed_vision_provider(env, billed=None, recommended_batch_mode="1x1")
            img_ids, _set_id = await _seed_images_and_set(env, ds_id, count=3)

            async with env.Session() as db:
                est = await visual_audit_service.estimate_audit_run(
                    db,
                    ds_id,
                    provider_id=prov.id,
                    model="fake-vision",
                    audit_goal="Sharpness",
                    image_ids=img_ids,
                )
                assert est["billed"] is True

            fake_llm.replies += [
                Reply(text=json.dumps({"verdict": "keep", "reason": "ok 1"}), prompt_tokens=280, completion_tokens=20),
                Reply(text=json.dumps({"verdict": "keep", "reason": "ok 2"}), prompt_tokens=280, completion_tokens=20),
                Reply(text=json.dumps({"verdict": "drop", "reason": "blur 3"}), prompt_tokens=280, completion_tokens=20),
            ]
            async with env.Session() as db:
                started = await visual_audit_service.start_run(
                    db,
                    ds_id,
                    provider_id=prov.id,
                    model="fake-vision",
                    audit_goal="Sharpness",
                    image_ids=img_ids,
                    batch_mode="1x1",
                    max_tokens_budget=250,
                )
            await wait_for_job(env, started["job_id"])

            async with env.Session() as db:
                run_row = await db.get(VisualAuditRun, started["run_id"])
                assert run_row is not None
                assert run_row.status == "paused_budget"
                assert run_row.audited_images == 1
                assert run_row.scope_image_ids == img_ids

                resumed = await visual_audit_service.resume_run(
                    db, run_row, clear_tokens_budget=True
                )
                assert resumed["total"] == 2
            await wait_for_job(env, resumed["job_id"])

            async with env.Session() as db:
                run_row = await db.get(VisualAuditRun, started["run_id"])
                assert run_row is not None
                assert run_row.status == "completed"
                assert run_row.audited_images == 3
                assert run_row.keep_count == 2
                assert run_row.drop_count == 1

    run(scenario())


def test_visual_audit_fatal_auth_after_partial_progress_and_retry_error_mapping(fake_llm, tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("audit-ds")
            ds_id = ds["id"]
            prov = await _seed_vision_provider(env, billed=True, recommended_batch_mode="1x1")
            img_ids, set_id = await _seed_images_and_set(env, ds_id, count=2)

            # Image 1 succeeds, image 2 hits 401 -> PM-023 job MUST fail (not completed green).
            fake_llm.replies += [
                Reply(text=json.dumps({"verdict": "keep", "reason": "ok"}), prompt_tokens=200, completion_tokens=20),
                Reply(status=401, error={"error": {"message": "Invalid API key"}}),
            ]
            async with env.Session() as db:
                started = await visual_audit_service.start_run(
                    db,
                    ds_id,
                    provider_id=prov.id,
                    model="fake-vision",
                    audit_goal="Check",
                    source_set_id=set_id,
                    batch_mode="1x1",
                )
            final_job = await wait_for_job(env, started["job_id"])
            assert final_job["status"] == "failed"

            async with env.Session() as db:
                run_row = await db.get(VisualAuditRun, started["run_id"])
                assert run_row is not None and run_row.status == "paused_error"
                assert run_row.audited_images == 1
                assert run_row.failed_images == 1
                # Overriding a failed row must raise 409 VisualAuditError.
                with pytest.raises(visual_audit_service.VisualAuditError) as exc_info:
                    await visual_audit_service.override_audit_verdict(
                        db, ds_id, run_row.id, image_id=img_ids[1], verdict="keep"
                    )
                assert exc_info.value.status_code == 409

                # Deleting the provider makes /jobs/{id}/retry return 409 (not 500).
                prov_row = await db.get(OpenAIProvider, prov.id)
                await db.delete(prov_row)
                await db.commit()

            retry_r = await env.client.post(f"/api/v1/jobs/{started['job_id']}/retry")
            assert retry_r.status_code == 409

    run(scenario())
