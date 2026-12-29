"""REST endpoints for Analyst Plan-and-Run Auto Mode and Visual Audit review (M13 Phase 4)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_db
from backend.models import AnalystPlan, Chat, Dataset
from backend.models.analyst_plan import PLAN_STATUSES
from backend.schemas.analyst_plan import (
    AnalystPlanOut,
    PlanApproveRequest,
    PlanResumeRequest,
    VisualAuditOverrideRequest,
    VisualAuditResultOut,
    VisualAuditRunOut,
)
from backend.services import analyst_plan_service, visual_audit_service

router = APIRouter(tags=["analyst-plans"])


def _parse_status_filter(status: str | None) -> list[str] | None:
    if status is None or not status.strip():
        return None
    parts = [s.strip() for s in status.split(",") if s.strip()]
    if not parts:
        raise HTTPException(400, "Unknown plan status: empty status list")
    invalid = [s for s in parts if s not in PLAN_STATUSES]
    if invalid:
        raise HTTPException(400, f"Unknown plan status: {', '.join(invalid)}")
    return parts


@router.get("/plans", response_model=list[AnalystPlanOut])
async def list_plans(
    dataset_id: str | None = Query(default=None),
    status: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
):
    """List Analyst plans across datasets (or for one dataset), newest first.

    Used by TopBar's global paused/running plan pills (mirroring `GET /runs/`).
    `status` accepts a single status or a comma-separated list of statuses.
    """
    statuses = _parse_status_filter(status)
    stmt = select(AnalystPlan)
    if dataset_id is not None:
        stmt = stmt.where(AnalystPlan.dataset_id == dataset_id)
    if statuses is not None:
        stmt = stmt.where(AnalystPlan.status.in_(statuses))
    plans = list(
        (await db.execute(stmt.order_by(AnalystPlan.created_at.desc()).limit(limit)))
        .scalars()
        .all()
    )
    return await analyst_plan_service.serialize_plans(db, plans)


@router.get("/datasets/{dataset_id}/plans", response_model=list[AnalystPlanOut])
async def list_dataset_plans(
    dataset_id: str,
    status: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
):
    """Dataset-wide list of Analyst plans across all chat threads, newest first."""
    if await db.get(Dataset, dataset_id) is None:
        raise HTTPException(404, "Dataset not found")
    statuses = _parse_status_filter(status)
    stmt = select(AnalystPlan).where(AnalystPlan.dataset_id == dataset_id)
    if statuses is not None:
        stmt = stmt.where(AnalystPlan.status.in_(statuses))
    plans = list(
        (await db.execute(stmt.order_by(AnalystPlan.created_at.desc()).limit(limit)))
        .scalars()
        .all()
    )
    return await analyst_plan_service.serialize_plans(db, plans)


@router.get("/chats/{chat_id}/plans", response_model=list[AnalystPlanOut])
async def list_chat_plans(chat_id: str, db: AsyncSession = Depends(get_db)):
    if await db.get(Chat, chat_id) is None:
        raise HTTPException(404, "Chat not found")
    plans = list(
        (
            await db.execute(
                select(AnalystPlan)
                .where(AnalystPlan.chat_id == chat_id)
                .order_by(AnalystPlan.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    return await analyst_plan_service.serialize_plans(db, plans)


@router.get("/chats/{chat_id}/plans/{plan_id}", response_model=AnalystPlanOut)
async def get_chat_plan(chat_id: str, plan_id: str, db: AsyncSession = Depends(get_db)):
    if await db.get(Chat, chat_id) is None:
        raise HTTPException(404, "Chat not found")
    plan = await db.get(AnalystPlan, plan_id)
    if plan is None or plan.chat_id != chat_id:
        raise HTTPException(404, "Plan not found")
    return await analyst_plan_service.serialize_plan(db, plan)


@router.post("/chats/{chat_id}/plans/{plan_id}/approve", response_model=AnalystPlanOut)
async def approve_plan(
    chat_id: str,
    plan_id: str,
    body: PlanApproveRequest | None = None,
    db: AsyncSession = Depends(get_db),
):
    req = body or PlanApproveRequest()
    plan = await analyst_plan_service.approve_and_start_plan(
        db,
        chat_id,
        plan_id,
        allow_tier1=req.allow_tier1,
        max_tokens_budget=req.max_tokens_budget,
        provider_id=req.provider_id,
        model=req.model,
        visual_audit_lossless_images=req.visual_audit_lossless_images,
    )
    return await analyst_plan_service.serialize_plan(db, plan)


@router.post("/chats/{chat_id}/plans/{plan_id}/reject", response_model=AnalystPlanOut)
async def reject_plan(chat_id: str, plan_id: str, db: AsyncSession = Depends(get_db)):
    plan = await analyst_plan_service.reject_plan(db, chat_id, plan_id)
    return await analyst_plan_service.serialize_plan(db, plan)


@router.post("/chats/{chat_id}/plans/{plan_id}/pause", response_model=AnalystPlanOut)
async def pause_plan(chat_id: str, plan_id: str, db: AsyncSession = Depends(get_db)):
    plan = await analyst_plan_service.pause_plan(db, chat_id, plan_id)
    return await analyst_plan_service.serialize_plan(db, plan)


@router.post("/chats/{chat_id}/plans/{plan_id}/resume", response_model=AnalystPlanOut)
async def resume_plan(
    chat_id: str,
    plan_id: str,
    body: PlanResumeRequest | None = None,
    db: AsyncSession = Depends(get_db),
):
    req = body or PlanResumeRequest()
    plan = await analyst_plan_service.resume_plan(
        db,
        chat_id,
        plan_id,
        max_tokens_budget=req.max_tokens_budget,
        clear_tokens_budget=req.clear_tokens_budget,
        skip_failed_step=req.skip_failed_step,
        promote_calibration=req.promote_calibration,
        visual_audit_lossless_images=req.visual_audit_lossless_images,
    )
    return await analyst_plan_service.serialize_plan(db, plan)


@router.post("/chats/{chat_id}/plans/{plan_id}/cancel", response_model=AnalystPlanOut)
async def cancel_plan(chat_id: str, plan_id: str, db: AsyncSession = Depends(get_db)):
    plan = await analyst_plan_service.cancel_plan(db, chat_id, plan_id)
    return await analyst_plan_service.serialize_plan(db, plan)


# ── Visual Audit inspection & verdict override ─────────────────────────────────


@router.get(
    "/datasets/{dataset_id}/visual-audits/{audit_run_id}",
    response_model=VisualAuditRunOut,
)
async def get_visual_audit(
    dataset_id: str,
    audit_run_id: str,
    verdict: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
):
    if await db.get(Dataset, dataset_id) is None:
        raise HTTPException(404, "Dataset not found")
    try:
        run = await visual_audit_service.get_audit_run(db, dataset_id, audit_run_id)
        results = await visual_audit_service.list_audit_results(
            db, dataset_id, audit_run_id, verdict=verdict
        )
    except visual_audit_service.VisualAuditError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc
    locked, lock_reason = await analyst_plan_service.is_audit_overrides_locked(db, run)
    image_px, sent_px = await visual_audit_service.resolve_run_sent_px(db, run)
    lossless_images = await visual_audit_service.resolve_run_lossless_images(db, run)
    jpeg_fallback_count = await visual_audit_service.resolve_run_jpeg_fallback_count(db, run)
    out = VisualAuditRunOut.model_validate(run)
    out.image_px = image_px
    out.sent_image_px = sent_px
    out.lossless_images = lossless_images
    out.jpeg_fallback_count = jpeg_fallback_count
    out.overrides_locked = locked
    out.overrides_locked_reason = lock_reason
    out.results = [VisualAuditResultOut.model_validate(r) for r in results]
    return out


@router.post(
    "/datasets/{dataset_id}/visual-audits/{audit_run_id}/override",
    response_model=VisualAuditRunOut,
)
async def override_visual_audit_verdict(
    dataset_id: str,
    audit_run_id: str,
    body: VisualAuditOverrideRequest,
    db: AsyncSession = Depends(get_db),
):
    if await db.get(Dataset, dataset_id) is None:
        raise HTTPException(404, "Dataset not found")
    try:
        run = await visual_audit_service.override_audit_verdict(
            db,
            dataset_id,
            audit_run_id,
            image_id=body.image_id,
            verdict=body.verdict,
        )
        results = await visual_audit_service.list_audit_results(db, dataset_id, audit_run_id)
    except visual_audit_service.VisualAuditError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc
    locked, lock_reason = await analyst_plan_service.is_audit_overrides_locked(db, run)
    image_px, sent_px = await visual_audit_service.resolve_run_sent_px(db, run)
    lossless_images = await visual_audit_service.resolve_run_lossless_images(db, run)
    jpeg_fallback_count = await visual_audit_service.resolve_run_jpeg_fallback_count(db, run)
    out = VisualAuditRunOut.model_validate(run)
    out.image_px = image_px
    out.sent_image_px = sent_px
    out.lossless_images = lossless_images
    out.jpeg_fallback_count = jpeg_fallback_count
    out.overrides_locked = locked
    out.overrides_locked_reason = lock_reason
    out.results = [VisualAuditResultOut.model_validate(r) for r in results]
    return out
