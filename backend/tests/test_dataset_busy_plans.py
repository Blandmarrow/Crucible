"""Tests for M13 Phase 4 PR 1: layered dataset_busy holds, versioning busy guards,
generalized job-queue terminal/pending-cancel hooks, job_retry plan refusal,
startup plan reconciliation, and Plan-and-Run threshold settings."""
from __future__ import annotations

from datetime import datetime

import pytest
from fastapi import HTTPException

from backend.models import (
    AnalystPlan,
    AnalystPlanStep,
    AttributeTagRun,
    BackgroundJob,
    Chat,
    VisualAuditRun,
)
from backend.services import (
    analyst_plan_service,
    dataset_busy,
    job_retry,
)
from backend.tests.conftest import api_env, run


def test_layered_busy_holds_and_plan_scope():
    ds_id = "ds-layered-test"
    plan_a = "plan-a"
    plan_b = "plan-b"

    # Nested regular busy() holds must not clear the outer hold when inner exits.
    with dataset_busy.busy(ds_id, "outer"):
        with dataset_busy.busy(ds_id, "inner"):
            assert dataset_busy.blocking_reason(ds_id) == "outer"
        assert dataset_busy.blocking_reason(ds_id) == "outer"
        with pytest.raises(HTTPException) as exc_info:
            dataset_busy.ensure_not_busy(ds_id)
        assert exc_info.value.status_code == 409
    assert dataset_busy.blocking_reason(ds_id) is None

    # Plan hold blocks external callers, allows its own plan_busy_scope (even across
    # nested step-level busy() blocks), and still blocks other plans.
    dataset_busy.acquire_plan_busy(ds_id, plan_a, "analyst plan running")
    try:
        assert dataset_busy.has_plan_busy(ds_id, plan_a)
        with pytest.raises(HTTPException) as ext_exc:
            dataset_busy.ensure_not_busy(ds_id)
        assert ext_exc.value.status_code == 409
        assert "analyst plan running" in ext_exc.value.detail

        with dataset_busy.plan_busy_scope(plan_a):
            dataset_busy.ensure_not_busy(ds_id)
            # Step-level busy() inside plan_a stays owned by plan_a and does not pop plan_a's hold.
            with dataset_busy.busy(ds_id, "snapshot"):
                dataset_busy.ensure_not_busy(ds_id)
            assert dataset_busy.has_plan_busy(ds_id, plan_a)

        with dataset_busy.plan_busy_scope(plan_b):
            with pytest.raises(HTTPException) as other_exc:
                dataset_busy.ensure_not_busy(ds_id)
            assert other_exc.value.status_code == 409

        # A non-plan hold still blocks plan_a's scope.
        with dataset_busy.busy(ds_id, "manual restore"):
            with dataset_busy.plan_busy_scope(plan_a):
                with pytest.raises(HTTPException) as non_plan_exc:
                    dataset_busy.ensure_not_busy(ds_id)
                assert non_plan_exc.value.status_code == 409
                assert "manual restore" in non_plan_exc.value.detail
    finally:
        dataset_busy.release_plan_busy(ds_id, plan_a)

    assert not dataset_busy.has_plan_busy(ds_id, plan_a)
    dataset_busy.ensure_not_busy(ds_id)


def test_versioning_write_routes_respect_plan_busy_hold(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("ver-busy")
            ds_id = ds["id"]
            await env.client.patch(
                "/api/v1/settings/thresholds", json={"versioning_mode": "auto"}
            )
            # Create one baseline snapshot and a branch before acquiring plan hold.
            snap_r = await env.client.post(
                f"/api/v1/datasets/{ds_id}/versions",
                json={"name": "v0", "description": "init"},
            )
            assert snap_r.status_code == 200, snap_r.text
            ver_id = snap_r.json()["id"]

            br_r = await env.client.post(
                f"/api/v1/datasets/{ds_id}/versions/branches",
                json={"name": "alt", "include_snapshot": False},
            )
            assert br_r.status_code == 200, br_r.text
            branch_id = br_r.json()["id"]

            dataset_busy.acquire_plan_busy(ds_id, "plan-lock-test", "analyst plan running")
            try:
                checks = [
                    ("POST", f"/api/v1/datasets/{ds_id}/versions", {"name": "v1", "description": ""}),
                    ("POST", f"/api/v1/datasets/{ds_id}/versions/branches", {"name": "b2", "include_snapshot": False}),
                    ("POST", f"/api/v1/datasets/{ds_id}/versions/branches/{branch_id}/checkout", {}),
                    ("DELETE", f"/api/v1/datasets/{ds_id}/versions/branches/{branch_id}", None),
                    ("PATCH", f"/api/v1/datasets/{ds_id}/versions/{ver_id}", {"is_pinned": True}),
                    ("DELETE", f"/api/v1/datasets/{ds_id}/versions/{ver_id}", None),
                    ("POST", f"/api/v1/datasets/{ds_id}/versions/{ver_id}/restore", {"handle_extra_images": "keep"}),
                    ("POST", f"/api/v1/datasets/{ds_id}/versions/prune", None),
                ]
                for method, url, payload in checks:
                    r = await env.client.request(method, url, json=payload)
                    assert r.status_code == 409, f"{method} {url} -> {r.status_code} {r.text}"
                    assert "analyst plan running" in r.json()["detail"]
            finally:
                dataset_busy.release_plan_busy(ds_id, "plan-lock-test")

            # Once released, writes succeed again.
            ok_r = await env.client.patch(
                f"/api/v1/datasets/{ds_id}/versions/{ver_id}", json={"is_pinned": True}
            )
            assert ok_r.status_code == 200

    run(scenario())


def test_plan_threshold_settings_defaults_and_bounds(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            r = await env.client.get("/api/v1/settings/thresholds")
            assert r.status_code == 200
            data = r.json()
            assert data["analyst_plan_allow_tier1"] is False
            assert data["analyst_plan_budget_tokens"] == 500_000

            bad = await env.client.patch(
                "/api/v1/settings/thresholds",
                json={"analyst_plan_budget_tokens": 500},
            )
            assert bad.status_code == 422

            ok = await env.client.patch(
                "/api/v1/settings/thresholds",
                json={"analyst_plan_allow_tier1": True, "analyst_plan_budget_tokens": 250_000},
            )
            assert ok.status_code == 200
            assert ok.json()["analyst_plan_allow_tier1"] is True
            assert ok.json()["analyst_plan_budget_tokens"] == 250_000

    run(scenario())


def test_pending_cancel_settles_visual_audit_then_plan_and_releases_busy(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("plan-cancel")
            ds_id = ds["id"]
            async with env.Session() as db:
                chat = Chat(dataset_id=ds_id, title="plan chat")
                db.add(chat)
                await db.flush()

                plan = AnalystPlan(
                    chat_id=chat.id,
                    dataset_id=ds_id,
                    title="Test Plan",
                    goal="Curate dataset",
                    status="running",
                    privacy_snapshot={},
                    axes_rubric_hashes={},
                )
                db.add(plan)
                await db.flush()

                audit = VisualAuditRun(
                    dataset_id=ds_id,
                    plan_id=plan.id,
                    model="fake-vision",
                    audit_goal="Check sharpness",
                    status="running",
                    total_images=4,
                )
                db.add(audit)
                await db.flush()

                job = BackgroundJob(
                    job_type="visual_audit",
                    label="Visual audit",
                    dataset_id=ds_id,
                    status="pending",
                    total_items=4,
                    config={
                        "audit_run_id": audit.id,
                        "analyst_plan_id": plan.id,
                    },
                )
                db.add(job)
                await db.flush()
                audit.last_job_id = job.id

                step = AnalystPlanStep(
                    plan_id=plan.id,
                    step_index=0,
                    kind="visual_audit",
                    tier=0,
                    title="Visual audit",
                    status="running",
                    params_json={},
                    job_id=job.id,
                )
                db.add(step)
                await db.commit()
                plan_id, audit_id, job_id = plan.id, audit.id, job.id

            dataset_busy.acquire_plan_busy(ds_id, plan_id)
            try:
                r = await env.client.delete(f"/api/v1/jobs/{job_id}")
                assert r.status_code == 204
            finally:
                # Should already be released by advance_plan, ensure clean teardown.
                still_busy = dataset_busy.has_plan_busy(ds_id, plan_id)
                dataset_busy.release_plan_busy(ds_id, plan_id)
            assert not still_busy

            async with env.Session() as db:
                audit_row = await db.get(VisualAuditRun, audit_id)
                plan_row = await db.get(AnalystPlan, plan_id)
                assert audit_row is not None and audit_row.status == "cancelled"
                assert plan_row is not None and plan_row.status == "paused"
                assert plan_row.steps[0].status == "cancelled"

    run(scenario())


def test_job_queue_after_terminal_orders_leaf_before_orchestrator(tmp_path, monkeypatch):
    from backend.workers.job_queue import job_queue

    order: list[str] = []

    async def fake_settle(job_id, status, error=None):
        order.append(f"leaf:{job_id}:{status}")

    async def fake_advance(plan_id, job_id):
        order.append(f"plan:{plan_id}:{job_id}")

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("order-hook")
            async with env.Session() as db:
                job = BackgroundJob(
                    job_type="visual_audit",
                    dataset_id=ds["id"],
                    status="completed",
                    config={"audit_run_id": "a1", "analyst_plan_id": "p1"},
                )
                db.add(job)
                await db.commit()
                job_obj = job

            from backend.services import visual_audit_service

            monkeypatch.setattr(visual_audit_service, "settle_after_job", fake_settle)
            monkeypatch.setattr(analyst_plan_service, "advance_plan", fake_advance)

            await job_queue._after_terminal(job_obj)
            assert order == [f"leaf:{job_obj.id}:completed", f"plan:p1:{job_obj.id}"]

    run(scenario())


def test_job_retry_refuses_plan_owned_job(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("retry-refuse")
            async with env.Session() as db:
                job = BackgroundJob(
                    job_type="visual_audit",
                    dataset_id=ds["id"],
                    status="failed",
                    config={"audit_run_id": "a1", "analyst_plan_id": "plan-123"},
                )
                db.add(job)
                await db.commit()
                assert job_retry.is_retryable(job) is False
                r = await env.client.post(f"/api/v1/jobs/{job.id}/retry")
                assert r.status_code == 409
                assert "analyst plan" in r.json()["detail"].lower()

    run(scenario())


def test_reconcile_interrupted_plans_handles_completed_and_interrupted_steps(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("reconcile-plans")
            ds_id = ds["id"]
            async with env.Session() as db:
                chat = Chat(dataset_id=ds_id, title="c")
                db.add(chat)
                await db.flush()

                j_done = BackgroundJob(
                    job_type="quality_score",
                    dataset_id=ds_id,
                    status="completed",
                    finished_at=datetime.utcnow(),
                )
                j_fail = BackgroundJob(
                    job_type="visual_audit",
                    dataset_id=ds_id,
                    status="failed",
                    error_msg="Interrupted",
                )
                db.add_all([j_done, j_fail])
                await db.flush()

                p1 = AnalystPlan(
                    chat_id=chat.id,
                    dataset_id=ds_id,
                    title="Plan 1",
                    status="running",
                    privacy_snapshot={},
                    axes_rubric_hashes={},
                    current_step_index=0,
                )
                p2 = AnalystPlan(
                    chat_id=chat.id,
                    dataset_id=ds_id,
                    title="Plan 2",
                    status="waking",
                    privacy_snapshot={},
                    axes_rubric_hashes={},
                    current_step_index=0,
                )
                db.add_all([p1, p2])
                await db.flush()

                db.add_all([
                    AnalystPlanStep(
                        plan_id=p1.id, step_index=0, kind="ensure_scores",
                        title="Score", status="running", params_json={}, job_id=j_done.id,
                    ),
                    AnalystPlanStep(
                        plan_id=p1.id, step_index=1, kind="visual_audit",
                        title="Audit", status="pending", params_json={},
                    ),
                    AnalystPlanStep(
                        plan_id=p2.id, step_index=0, kind="visual_audit",
                        title="Audit", status="running", params_json={}, job_id=j_fail.id,
                    ),
                ])
                await db.commit()
                p1_id, p2_id = p1.id, p2.id

            dataset_busy.acquire_plan_busy(ds_id, p1_id)
            dataset_busy.acquire_plan_busy(ds_id, p2_id)
            async with env.Session() as db:
                count = await analyst_plan_service.reconcile_interrupted_plans(db)
            assert count == 2
            assert not dataset_busy.has_plan_busy(ds_id)

            async with env.Session() as db:
                p1_row = await db.get(AnalystPlan, p1_id)
                p2_row = await db.get(AnalystPlan, p2_id)
                assert p1_row is not None and p1_row.status == "paused"
                assert p1_row.steps[0].status == "done"
                assert p1_row.current_step_index == 1
                assert p2_row is not None and p2_row.status == "paused"
                assert p2_row.steps[0].status == "pending"
                assert p2_row.steps[0].job_id is None

    run(scenario())


def test_job_queue_propagates_plan_busy_scope_into_plan_owned_job(tmp_path, monkeypatch):
    import asyncio

    from backend.tests.conftest import wait_for_job
    from backend.workers.job_queue import job_queue

    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("plan-scope-job")
            ds_id = ds["id"]
            seen_ok = False
            inner_kept_plan_hold = False
            advanced_event = asyncio.Event()
            advanced_plans: list[str] = []

            # Keep step 1 pending after step 0 settles so advance_plan's handoff does
            # not immediately execute the unconfigured visual_audit step and release
            # the plan busy hold before we assert on it.
            async def _stub_advance_plan_steps(pid: str) -> None:
                advanced_plans.append(pid)
                advanced_event.set()

            monkeypatch.setattr(
                analyst_plan_service, "_advance_plan_steps", _stub_advance_plan_steps
            )

            async with env.Session() as db:
                chat = Chat(dataset_id=ds_id, title="scope chat")
                db.add(chat)
                await db.flush()
                plan = AnalystPlan(
                    chat_id=chat.id,
                    dataset_id=ds_id,
                    title="Two-Step Plan",
                    status="running",
                    privacy_snapshot={},
                    axes_rubric_hashes={},
                )
                db.add(plan)
                await db.flush()
                job = BackgroundJob(
                    job_type="create_snapshot",
                    dataset_id=ds_id,
                    status="pending",
                    config={"analyst_plan_id": plan.id},
                )
                db.add(job)
                await db.flush()
                db.add_all([
                    AnalystPlanStep(
                        plan_id=plan.id, step_index=0, kind="ensure_scores",
                        title="Step 0", status="running", params_json={}, job_id=job.id,
                    ),
                    AnalystPlanStep(
                        plan_id=plan.id, step_index=1, kind="visual_audit",
                        title="Step 1", status="pending", params_json={},
                    ),
                ])
                await db.commit()
                plan_id, job_id = plan.id, job.id

            async def _worker_fn(job_id: str) -> None:
                nonlocal seen_ok, inner_kept_plan_hold
                # Must pass ensure_not_busy for its own plan_id inside the worker task.
                dataset_busy.ensure_not_busy(ds_id)
                with dataset_busy.busy(ds_id, "snapshot"):
                    dataset_busy.ensure_not_busy(ds_id)
                inner_kept_plan_hold = dataset_busy.has_plan_busy(ds_id, plan_id)
                seen_ok = True

            dataset_busy.acquire_plan_busy(ds_id, plan_id)
            try:
                await job_queue.enqueue(job, _worker_fn)
                final = await wait_for_job(env, job_id)
                assert final["status"] == "completed"
                assert seen_ok is True
                assert inner_kept_plan_hold is True
                await asyncio.wait_for(advanced_event.wait(), timeout=5.0)
                assert advanced_plans == [plan_id]
                # Step 1 is still pending, so the plan remains running and holds its lock.
                assert dataset_busy.has_plan_busy(ds_id, plan_id)
            finally:
                dataset_busy.release_plan_busy(ds_id, plan_id)

            # Orphan plan hold (e.g. plan row deleted mid-job) is released by advance_plan.
            dataset_busy.acquire_plan_busy(ds_id, "deleted-plan-id")
            await analyst_plan_service.advance_plan("deleted-plan-id", job_id)
            assert not dataset_busy.has_plan_busy(ds_id, "deleted-plan-id")

    run(scenario())


def test_delete_chat_releases_active_plan_busy_hold(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("delete-chat-plan")
            ds_id = ds["id"]
            async with env.Session() as db:
                chat = Chat(dataset_id=ds_id, title="to delete")
                db.add(chat)
                await db.flush()
                plan = AnalystPlan(
                    chat_id=chat.id,
                    dataset_id=ds_id,
                    title="Active Plan",
                    status="running",
                    privacy_snapshot={},
                    axes_rubric_hashes={},
                )
                db.add(plan)
                await db.commit()
                chat_id, plan_id = chat.id, plan.id

            dataset_busy.acquire_plan_busy(ds_id, plan_id)
            assert dataset_busy.has_plan_busy(ds_id, plan_id)
            r = await env.client.delete(f"/api/v1/chats/{chat_id}")
            assert r.status_code == 204
            assert not dataset_busy.has_plan_busy(ds_id, plan_id)
            dataset_busy.ensure_not_busy(ds_id)

    run(scenario())


def test_advance_plan_respects_paused_budget_child_run(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("plan-budget-child")
            ds_id = ds["id"]
            async with env.Session() as db:
                chat = Chat(dataset_id=ds_id, title="c")
                db.add(chat)
                await db.flush()
                plan = AnalystPlan(
                    chat_id=chat.id,
                    dataset_id=ds_id,
                    title="Plan Budget",
                    status="running",
                    privacy_snapshot={},
                    axes_rubric_hashes={},
                )
                db.add(plan)
                await db.flush()
                audit = VisualAuditRun(
                    dataset_id=ds_id,
                    plan_id=plan.id,
                    model="fake-vision",
                    audit_goal="Check",
                    status="paused_budget",
                    pause_reason="Plan token cap reached.",
                    total_images=10,
                )
                db.add(audit)
                await db.flush()
                job = BackgroundJob(
                    job_type="visual_audit",
                    dataset_id=ds_id,
                    status="completed",
                    config={"audit_run_id": audit.id, "analyst_plan_id": plan.id},
                )
                db.add(job)
                await db.flush()
                db.add(
                    AnalystPlanStep(
                        plan_id=plan.id,
                        step_index=0,
                        kind="visual_audit",
                        title="Audit",
                        status="running",
                        params_json={},
                        job_id=job.id,
                    )
                )
                await db.commit()
                plan_id, job_id = plan.id, job.id

            dataset_busy.acquire_plan_busy(ds_id, plan_id)
            await analyst_plan_service.advance_plan(plan_id, job_id)
            assert not dataset_busy.has_plan_busy(ds_id, plan_id)
            async with env.Session() as db:
                plan_row = await db.get(AnalystPlan, plan_id)
                assert plan_row is not None
                assert plan_row.status == "paused_budget"
                assert plan_row.steps[0].status == "pending"

    run(scenario())


def test_reconcile_interrupted_plans_preserves_calibration_and_paused_budget(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            ds = await env.create_dataset("reconcile-cal-budget")
            ds_id = ds["id"]
            async with env.Session() as db:
                chat = Chat(dataset_id=ds_id, title="c")
                db.add(chat)
                await db.flush()

                # Plan 1: calibration completed during shutdown grace -> awaiting_calibration
                p_cal = AnalystPlan(
                    chat_id=chat.id,
                    dataset_id=ds_id,
                    title="Cal Plan",
                    status="running",
                    privacy_snapshot={},
                    axes_rubric_hashes={},
                )
                tag_run = AttributeTagRun(
                    dataset_id=ds_id,
                    model="fake-vision",
                    mode="calibration",
                    status="calibration_ready",
                )
                # Plan 2: visual audit hit budget during shutdown grace -> paused_budget
                p_bud = AnalystPlan(
                    chat_id=chat.id,
                    dataset_id=ds_id,
                    title="Budget Plan",
                    status="running",
                    privacy_snapshot={},
                    axes_rubric_hashes={},
                )
                audit_run = VisualAuditRun(
                    dataset_id=ds_id,
                    model="fake-vision",
                    audit_goal="Check",
                    status="paused_budget",
                    pause_reason="Plan token cap reached.",
                    total_images=10,
                )
                db.add_all([p_cal, tag_run, p_bud, audit_run])
                await db.flush()

                j_cal = BackgroundJob(
                    job_type="attribute_tag",
                    dataset_id=ds_id,
                    status="completed",
                    finished_at=datetime.utcnow(),
                    config={"tag_run_id": tag_run.id, "analyst_plan_id": p_cal.id},
                )
                j_bud = BackgroundJob(
                    job_type="visual_audit",
                    dataset_id=ds_id,
                    status="completed",
                    finished_at=datetime.utcnow(),
                    config={"audit_run_id": audit_run.id, "analyst_plan_id": p_bud.id},
                )
                db.add_all([j_cal, j_bud])
                await db.flush()

                db.add_all([
                    AnalystPlanStep(
                        plan_id=p_cal.id,
                        step_index=0,
                        kind="tag_attributes",
                        title="Calibrate",
                        status="running",
                        params_json={},
                        job_id=j_cal.id,
                    ),
                    AnalystPlanStep(
                        plan_id=p_bud.id,
                        step_index=0,
                        kind="visual_audit",
                        title="Audit",
                        status="running",
                        params_json={},
                        job_id=j_bud.id,
                    ),
                ])
                await db.commit()
                p_cal_id, j_cal_id = p_cal.id, j_cal.id
                p_bud_id, j_bud_id = p_bud.id, j_bud.id

            dataset_busy.acquire_plan_busy(ds_id, p_cal_id)
            dataset_busy.acquire_plan_busy(ds_id, p_bud_id)
            async with env.Session() as db:
                count = await analyst_plan_service.reconcile_interrupted_plans(db)
            assert count == 2
            assert not dataset_busy.has_plan_busy(ds_id)

            async with env.Session() as db:
                cal_row = await db.get(AnalystPlan, p_cal_id)
                assert cal_row is not None
                assert cal_row.status == "awaiting_calibration"
                assert cal_row.steps[0].status == "awaiting_calibration"
                assert cal_row.steps[0].job_id == j_cal_id

                bud_row = await db.get(AnalystPlan, p_bud_id)
                assert bud_row is not None
                assert bud_row.status == "paused_budget"
                assert "Plan token cap" in (bud_row.pause_reason or "")
                assert bud_row.steps[0].status == "pending"
                assert bud_row.steps[0].job_id == j_bud_id

    run(scenario())
