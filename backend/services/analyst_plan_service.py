"""Analyst Plan-and-Run orchestration hooks and startup reconciliation (M13 Phase 4).

PR 1 establishes the job-queue completion hook (`advance_plan`), per-plan lock,
chat-deletion cleanup helpers, and startup recovery (`reconcile_interrupted_plans`).
PR 2 extends this module with the full state machine, deterministic step executors,
Tier 1 Undo wrapper, and selective async wakeups.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import AnalystPlan, AttributeTagRun, BackgroundJob, VisualAuditRun
from backend.models.analyst_plan import PLAN_ACTIVE_STATUSES
from backend.services.dataset_busy import release_plan_busy, release_plan_busy_by_id
from backend.workers.job_queue import job_queue

logger = logging.getLogger(__name__)

_plan_locks: dict[str, asyncio.Lock] = {}


def _plan_lock(plan_id: str) -> asyncio.Lock:
    lock = _plan_locks.get(plan_id)
    if lock is None:
        lock = asyncio.Lock()
        _plan_locks[plan_id] = lock
    return lock


async def collect_chat_plan_cleanup(
    db: AsyncSession, chat_id: str
) -> list[tuple[str, str, list[str]]]:
    """Snapshot `(dataset_id, plan_id, active_job_ids)` for all plans owned by `chat_id`
    before the chat is deleted so busy holds and queued/running child jobs can be released
    right after commit."""
    plans = list(
        (await db.execute(select(AnalystPlan).where(AnalystPlan.chat_id == chat_id))).scalars().all()
    )
    out: list[tuple[str, str, list[str]]] = []
    for p in plans:
        job_ids = [s.job_id for s in p.steps if s.status == "running" and s.job_id]
        for jid in job_ids:
            jrow = await db.get(BackgroundJob, jid)
            if jrow is not None and jrow.status == "pending":
                jrow.status = "cancelled"
        out.append((p.dataset_id, p.id, job_ids))
    return out


def finish_plan_cleanup(items: list[tuple[str, str, list[str]]]) -> None:
    """Release plan busy holds and request cancellation on any active child jobs after
    their owning chat has been deleted and committed."""
    for ds_id, plan_id, job_ids in items:
        for jid in job_ids:
            job_queue.request_cancel(jid)
        release_plan_busy(ds_id, plan_id)


async def _child_run_status(
    db: AsyncSession, job: BackgroundJob
) -> tuple[str | None, str | None]:
    """Inspect a completed `attribute_tag` or `visual_audit` job's child run row so
    `paused_budget` / `calibration_ready` / `paused_error` outcomes are not mistaken
    for a completed plan step. Returns `(child_status, pause_reason)`."""
    cfg = job.config or {}
    if job.job_type == "visual_audit":
        audit_id = cfg.get("audit_run_id")
        if isinstance(audit_id, str) and audit_id:
            run = await db.get(VisualAuditRun, audit_id)
            if run is not None:
                return run.status, run.pause_reason or run.error_msg
    elif job.job_type == "attribute_tag":
        tag_id = cfg.get("tag_run_id")
        if isinstance(tag_id, str) and tag_id:
            run = await db.get(AttributeTagRun, tag_id)
            if run is not None:
                return run.status, run.error
    return None, None


async def advance_plan(plan_id: str, finished_job_id: str) -> None:
    """Advance an active `AnalystPlan` when one of its child jobs ends.

    Called from `job_queue._after_terminal` (after leaf run tables like
    `AttributeTagRun` or `VisualAuditRun` have already settled) and from
    `routers/jobs.py::cancel_job` for queued cancellations.
    """
    from backend.database import AsyncSessionLocal

    release_target: tuple[str, str] | None = None
    release_by_id = False

    async with _plan_lock(plan_id):
        async with AsyncSessionLocal() as db:
            plan = await db.get(AnalystPlan, plan_id)
            if plan is None:
                # Chat or plan was deleted while a child job ran; ensure no stale lock leaks.
                release_by_id = True
            elif plan.status == "running":
                job = await db.get(BackgroundJob, finished_job_id)
                if job is None:
                    return
                step = next(
                    (
                        s
                        for s in plan.steps
                        if s.status == "running" and s.job_id == finished_job_id
                    ),
                    None,
                )
                if step is None:
                    return

                now = datetime.utcnow()
                if job.status == "cancelled":
                    step.status = "cancelled"
                    step.finished_at = now
                    plan.status = "paused"
                    plan.pause_reason = "Child job was cancelled. Resume or cancel the plan."
                    release_target = (plan.dataset_id, plan.id)
                elif job.status == "failed":
                    step.status = "failed"
                    step.finished_at = now
                    step.error_msg = (job.error_msg or "Plan step job failed.")[:500]
                    plan.status = "paused_error"
                    plan.error_msg = step.error_msg
                    plan.pause_reason = step.error_msg
                    release_target = (plan.dataset_id, plan.id)
                else:
                    child_status, child_msg = await _child_run_status(db, job)
                    if child_status == "paused_budget":
                        step.status = "pending"
                        step.finished_at = None
                        plan.status = "paused_budget"
                        plan.pause_reason = (child_msg or "Token budget reached.")[:500]
                        release_target = (plan.dataset_id, plan.id)
                    elif child_status == "calibration_ready":
                        step.status = "awaiting_calibration"
                        step.finished_at = None
                        plan.status = "awaiting_calibration"
                        plan.pause_reason = (
                            "Calibration finished — review the disagreement matrix and approve full tagging."
                        )
                        release_target = (plan.dataset_id, plan.id)
                    elif child_status in ("paused_error", "failed"):
                        step.status = "failed"
                        step.finished_at = now
                        msg = (child_msg or "Plan step paused due to an error.")[:500]
                        step.error_msg = msg
                        plan.status = "paused_error"
                        plan.error_msg = msg
                        plan.pause_reason = msg
                        release_target = (plan.dataset_id, plan.id)
                    elif child_status == "cancelled":
                        step.status = "cancelled"
                        step.finished_at = now
                        plan.status = "paused"
                        plan.pause_reason = "Child job was cancelled. Resume or cancel the plan."
                        release_target = (plan.dataset_id, plan.id)
                    else:
                        step.status = "done"
                        step.finished_at = now
                        plan.current_step_index = max(
                            plan.current_step_index, step.step_index + 1
                        )
                        if plan.current_step_index >= len(plan.steps):
                            plan.status = "completed"
                            plan.finished_at = now
                            release_target = (plan.dataset_id, plan.id)
                await db.commit()

    # Release busy locks strictly AFTER db.commit() so no external mutation can race commit.
    if release_by_id:
        release_plan_busy_by_id(plan_id)
    elif release_target is not None:
        release_plan_busy(*release_target)


async def reconcile_interrupted_plans(db: AsyncSession) -> int:
    """On startup (right after `mark_interrupted_jobs` and leaf run reconcilers), move any
    `AnalystPlan` left `running` or `waking` to `paused` (or `awaiting_calibration` /
    `paused_budget` if its child run finished in that state during shutdown grace) and
    reconcile its interrupted running step.

    Mirrors `run_service.reconcile_interrupted_runs` and `advance_plan`: if a child job
    actually finished `completed` during shutdown grace AND its child run (if any) also
    completed cleanly, that step is marked `done`; if a calibration finished
    `calibration_ready`, both plan and step become `awaiting_calibration` keeping the job
    link; if the child run paused on budget (`paused_budget`), the plan becomes
    `paused_budget` keeping the job link; otherwise any interrupted `running` step resets
    to `pending` so resuming retries/resumes it cleanly. Even if the final step completed
    during shutdown grace, the plan pauses so Resume can deliver its completion summary.
    """
    rows = list(
        (
            await db.execute(
                select(AnalystPlan).where(AnalystPlan.status.in_(PLAN_ACTIVE_STATUSES))
            )
        ).scalars().all()
    )
    if not rows:
        return 0
    now = datetime.utcnow()
    to_release: list[tuple[str, str]] = []
    for plan in rows:
        to_release.append((plan.dataset_id, plan.id))
        awaiting_calibration = False
        paused_budget_reason: str | None = None
        for step in plan.steps:
            if step.status != "running":
                continue
            child = await db.get(BackgroundJob, step.job_id) if step.job_id else None
            if child is not None and child.status == "completed":
                child_status, child_msg = await _child_run_status(db, child)
                if child_status in (None, "completed"):
                    step.status = "done"
                    step.finished_at = child.finished_at or now
                    plan.current_step_index = max(plan.current_step_index, step.step_index + 1)
                    continue
                if child_status == "calibration_ready":
                    step.status = "awaiting_calibration"
                    step.finished_at = None
                    awaiting_calibration = True
                    continue
                if child_status == "paused_budget":
                    step.status = "pending"
                    step.finished_at = None
                    paused_budget_reason = (child_msg or "Token budget reached.")[:500]
                    continue
            step.status = "pending"
            step.job_id = None
            step.started_at = None
            step.finished_at = None
            step.error_msg = None

        if awaiting_calibration:
            plan.status = "awaiting_calibration"
            plan.pause_reason = (
                "Calibration finished — review the disagreement matrix and approve full tagging."
            )
        elif paused_budget_reason is not None:
            plan.status = "paused_budget"
            plan.pause_reason = paused_budget_reason
        else:
            plan.status = "paused"
            if plan.current_step_index >= len(plan.steps):
                plan.pause_reason = "Final step completed during shutdown. Resume to wrap up."
            else:
                plan.pause_reason = "Interrupted by server shutdown or restart. Resume to continue."
    await db.commit()
    for ds_id, pid in to_release:
        release_plan_busy(ds_id, pid)
    return len(rows)
