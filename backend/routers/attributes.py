"""First-class dataset attributes CRUD, summary, and assignment routes (M13 Phase 3)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_db
from backend.models import Dataset
from backend.schemas.attributes import (
    AttributeAssignOut,
    AttributeAssignRequest,
    AttributeAxesListOut,
    AttributeAxisCreate,
    AttributeAxisOut,
    AttributeAxisUpdate,
    AttributeAxisUpdateOut,
    AttributeCrosstabOut,
    AttributeSummaryOut,
    AttributeVerifyOut,
    AttributeVerifyRequest,
    AttributeTagEstimateOut,
    AttributeTagEstimateRequest,
    AttributeTagResumeEstimateOut,
    AttributeTagResumeEstimateRequest,
    AttributeTagResumeRequest,
    AttributeTagRunOut,
    AttributeTagStartOut,
    AttributeTagStartRequest,
    CalibrationCorrectRequest,
    CalibrationReviewOut,
    QuotaBackfillRequest,
    QuotaConstraintReportOut,
    QuotaSolveOut,
    QuotaSolveRequest,
    TagOptionsOut,
)
from backend.services import attribute_service, attribute_tagger, image_filters, quota_solver
from backend.services.dataset_busy import ensure_not_busy

router = APIRouter(prefix="/datasets/{dataset_id}/attributes", tags=["attributes"])


async def _require_dataset(db: AsyncSession, dataset_id: str) -> Dataset:
    ds = await db.get(Dataset, dataset_id)
    if ds is None:
        raise HTTPException(404, "Dataset not found")
    return ds


@router.get("/axes", response_model=AttributeAxesListOut)
async def list_axes(dataset_id: str, db: AsyncSession = Depends(get_db)):
    await _require_dataset(db, dataset_id)
    axes, total = await attribute_service.list_axes_with_stats(db, dataset_id)
    stale_total, _, _ = await attribute_service.stale_attribute_breakdown(db, dataset_id)
    return AttributeAxesListOut(
        dataset_id=dataset_id,
        total_images=total,
        stale_image_count=stale_total,
        axes=[AttributeAxisOut.model_validate(a) for a in axes],
    )


@router.post("/axes", response_model=AttributeAxisOut, status_code=201)
async def create_axis(
    dataset_id: str,
    body: AttributeAxisCreate,
    db: AsyncSession = Depends(get_db),
):
    await _require_dataset(db, dataset_id)
    ensure_not_busy(dataset_id)
    try:
        axis = await attribute_service.create_axis(
            db,
            dataset_id,
            key=body.key,
            display_name=body.display_name,
            kind=body.kind,
            allowed_values=[v.model_dump() for v in body.allowed_values],
            rubric=body.rubric,
            sort_order=body.sort_order,
        )
        await db.commit()
    except FileExistsError as exc:
        await db.rollback()
        raise HTTPException(409, str(exc)) from exc
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, f"An attribute axis with key {body.key!r} already exists") from exc
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(400, str(exc)) from exc

    axes, _ = await attribute_service.list_axes_with_stats(db, dataset_id)
    for item in axes:
        if item["id"] == axis.id:
            return AttributeAxisOut.model_validate(item)
    raise HTTPException(404, "Attribute axis not found")


@router.patch("/axes/{axis_id}", response_model=AttributeAxisUpdateOut)
async def update_axis(
    dataset_id: str,
    axis_id: str,
    body: AttributeAxisUpdate,
    db: AsyncSession = Depends(get_db),
):
    await _require_dataset(db, dataset_id)
    ensure_not_busy(dataset_id)
    try:
        axis, pruned = await attribute_service.update_axis(
            db,
            dataset_id,
            axis_id,
            display_name=body.display_name,
            allowed_values=[v.model_dump() for v in body.allowed_values] if body.allowed_values is not None else None,
            rubric=body.rubric,
            sort_order=body.sort_order,
            prune_removed=body.prune_removed,
        )
        if axis is None:
            raise HTTPException(404, "Attribute axis not found")
        await db.commit()
    except FileExistsError as exc:
        await db.rollback()
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(400, str(exc)) from exc

    axes, _ = await attribute_service.list_axes_with_stats(db, dataset_id)
    for item in axes:
        if item["id"] == axis.id:
            return AttributeAxisUpdateOut(**item, pruned_assignments=pruned)
    raise HTTPException(404, "Attribute axis not found")


@router.delete("/axes/{axis_id}", status_code=204)
async def delete_axis(dataset_id: str, axis_id: str, db: AsyncSession = Depends(get_db)):
    await _require_dataset(db, dataset_id)
    ensure_not_busy(dataset_id)
    deleted = await attribute_service.delete_axis(db, dataset_id, axis_id)
    if not deleted:
        raise HTTPException(404, "Attribute axis not found")
    await db.commit()


@router.get("/summary", response_model=AttributeSummaryOut)
async def attribute_summary(
    dataset_id: str,
    axis_a: str | None = Query(default=None),
    axis_b: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
):
    await _require_dataset(db, dataset_id)
    if (axis_a is None) != (axis_b is None):
        raise HTTPException(400, "Provide both axis_a and axis_b for a cross-tab matrix")
    axes, total = await attribute_service.list_axes_with_stats(db, dataset_id)
    stale_total, _, _ = await attribute_service.stale_attribute_breakdown(db, dataset_id)
    crosstab = None
    if axis_a is not None and axis_b is not None:
        try:
            ct = await attribute_service.dataset_crosstab(db, dataset_id, axis_a, axis_b)
            crosstab = AttributeCrosstabOut.model_validate(ct)
        except KeyError as exc:
            raise HTTPException(404, str(exc.args[0]) if exc.args else str(exc)) from exc
    return AttributeSummaryOut(
        dataset_id=dataset_id,
        total_images=total,
        stale_image_count=stale_total,
        axes=[AttributeAxisOut.model_validate(a) for a in axes],
        crosstab=crosstab,
    )


@router.post("/assign", response_model=AttributeAssignOut)
async def assign_attributes(
    dataset_id: str,
    body: AttributeAssignRequest,
    db: AsyncSession = Depends(get_db),
):
    await _require_dataset(db, dataset_id)
    ensure_not_busy(dataset_id)
    if len(body.image_ids) > image_filters.SELECT_ALL_ID_CAP:
        raise HTTPException(
            422, f"At most {image_filters.SELECT_ALL_ID_CAP} image_ids per request"
        )
    try:
        res = await attribute_service.assign_attributes(
            db,
            dataset_id,
            body.image_ids,
            axis_id=body.axis_id,
            set_values=body.set_values,
            add=body.add,
            remove=body.remove,
            clear=body.clear,
        )
        await db.commit()
    except KeyError as exc:
        await db.rollback()
        raise HTTPException(404, str(exc.args[0]) if exc.args else str(exc)) from exc
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(400, str(exc)) from exc
    return AttributeAssignOut.model_validate(res)


@router.post("/verify", response_model=AttributeVerifyOut)
async def verify_attributes(
    dataset_id: str,
    body: AttributeVerifyRequest,
    db: AsyncSession = Depends(get_db),
):
    await _require_dataset(db, dataset_id)
    ensure_not_busy(dataset_id)
    if len(body.image_ids) > image_filters.SELECT_ALL_ID_CAP:
        raise HTTPException(
            422, f"At most {image_filters.SELECT_ALL_ID_CAP} image_ids per request"
        )
    try:
        res = await attribute_service.verify_image_attributes(
            db,
            dataset_id,
            body.image_ids,
            axis_id=body.axis_id,
        )
        await db.commit()
    except KeyError as exc:
        await db.rollback()
        raise HTTPException(404, str(exc.args[0]) if exc.args else str(exc)) from exc
    return AttributeVerifyOut.model_validate(res)


# ── Batch vision tagger & calibration routes (M13 Phase 3 PR 2) ────────────────


@router.get("/tag-options", response_model=TagOptionsOut)
async def get_tag_options(dataset_id: str, db: AsyncSession = Depends(get_db)):
    await _require_dataset(db, dataset_id)
    res = await attribute_tagger.tag_options(db)
    return TagOptionsOut.model_validate(res)


@router.post("/tag-runs/estimate", response_model=AttributeTagEstimateOut)
async def estimate_tag_run(
    dataset_id: str,
    body: AttributeTagEstimateRequest,
    db: AsyncSession = Depends(get_db),
):
    if body.image_ids is not None and len(body.image_ids) > image_filters.SELECT_ALL_ID_CAP:
        raise HTTPException(
            422, f"At most {image_filters.SELECT_ALL_ID_CAP} image_ids per request"
        )
    res = await attribute_tagger.estimate_tag_run(
        db,
        dataset_id,
        provider_id=body.provider_id,
        model=body.model,
        axis_ids=body.axis_ids,
        batch_mode=body.batch_mode,
        mode=body.mode,
        calibration_size=body.calibration_size,
        overwrite_manual=body.overwrite_manual,
        overwrite_fresh=body.overwrite_fresh,
        include_uncertain=body.include_uncertain,
        image_px=body.image_px,
        max_tokens_budget=body.max_tokens_budget,
        image_ids=body.image_ids,
        scope_spec=body.scope_spec,
    )
    return AttributeTagEstimateOut.model_validate(res)


@router.get("/tag-runs", response_model=list[AttributeTagRunOut])
async def list_tag_runs(
    dataset_id: str,
    limit: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
):
    items = await attribute_tagger.list_runs(db, dataset_id, limit=limit)
    return [AttributeTagRunOut.model_validate(it) for it in items]


@router.post("/tag-runs", response_model=AttributeTagStartOut)
async def start_tag_run(
    dataset_id: str,
    body: AttributeTagStartRequest,
    db: AsyncSession = Depends(get_db),
):
    await _require_dataset(db, dataset_id)
    ensure_not_busy(dataset_id)
    if body.image_ids is not None and len(body.image_ids) > image_filters.SELECT_ALL_ID_CAP:
        raise HTTPException(
            422, f"At most {image_filters.SELECT_ALL_ID_CAP} image_ids per request"
        )
    res = await attribute_tagger.start_run(
        db,
        dataset_id,
        provider_id=body.provider_id,
        model=body.model,
        axis_ids=body.axis_ids,
        mode=body.mode,
        batch_mode=body.batch_mode,
        calibration_size=body.calibration_size,
        overwrite_manual=body.overwrite_manual,
        overwrite_fresh=body.overwrite_fresh,
        include_uncertain=body.include_uncertain,
        image_px=body.image_px,
        max_tokens_budget=body.max_tokens_budget,
        image_ids=body.image_ids,
        scope_spec=body.scope_spec,
        label=body.label,
    )
    return AttributeTagStartOut.model_validate(res)


@router.get("/tag-runs/{run_id}", response_model=AttributeTagRunOut)
async def get_tag_run(
    dataset_id: str,
    run_id: str,
    db: AsyncSession = Depends(get_db),
):
    await _require_dataset(db, dataset_id)
    run = await attribute_tagger.get_run(db, dataset_id, run_id)
    return AttributeTagRunOut.model_validate(await attribute_tagger.run_out(db, run))


@router.post("/tag-runs/{run_id}/resume-estimate", response_model=AttributeTagResumeEstimateOut)
async def estimate_resume_tag_run(
    dataset_id: str,
    run_id: str,
    body: AttributeTagResumeEstimateRequest | None = None,
    db: AsyncSession = Depends(get_db),
):
    await _require_dataset(db, dataset_id)
    run = await attribute_tagger.get_run(db, dataset_id, run_id)
    req = body or AttributeTagResumeEstimateRequest()
    res = await attribute_tagger.estimate_resume_run(
        db,
        run,
        max_tokens_budget=req.max_tokens_budget,
        clear_tokens_budget=req.clear_tokens_budget,
        batch_mode=req.batch_mode,
        image_px=req.image_px,
    )
    return AttributeTagResumeEstimateOut.model_validate(res)


@router.post("/tag-runs/{run_id}/resume", response_model=AttributeTagStartOut)
async def resume_tag_run(
    dataset_id: str,
    run_id: str,
    body: AttributeTagResumeRequest | None = None,
    db: AsyncSession = Depends(get_db),
):
    await _require_dataset(db, dataset_id)
    ensure_not_busy(dataset_id)
    run = await attribute_tagger.get_run(db, dataset_id, run_id)
    req = body or AttributeTagResumeRequest()
    res = await attribute_tagger.resume_run(
        db,
        run,
        max_tokens_budget=req.max_tokens_budget,
        clear_tokens_budget=req.clear_tokens_budget,
        batch_mode=req.batch_mode,
        include_uncertain=req.include_uncertain,
        image_px=req.image_px,
        label=req.label,
    )
    return AttributeTagStartOut.model_validate(res)


@router.get("/tag-runs/{run_id}/calibration", response_model=CalibrationReviewOut)
async def get_calibration_review(
    dataset_id: str,
    run_id: str,
    db: AsyncSession = Depends(get_db),
):
    await _require_dataset(db, dataset_id)
    res = await attribute_tagger.get_calibration_review(db, dataset_id, run_id)
    return CalibrationReviewOut.model_validate(res)


@router.post("/tag-runs/{run_id}/calibration/correct", response_model=CalibrationReviewOut)
async def correct_calibration_item(
    dataset_id: str,
    run_id: str,
    body: CalibrationCorrectRequest,
    db: AsyncSession = Depends(get_db),
):
    await _require_dataset(db, dataset_id)
    ensure_not_busy(dataset_id)
    res = await attribute_tagger.record_calibration_corrections(
        db,
        dataset_id,
        run_id,
        image_id=body.image_id,
        corrections=body.corrections,
        apply_to_image=body.apply_to_image,
    )
    return CalibrationReviewOut.model_validate(res)


@router.delete("/tag-runs/{run_id}", status_code=204)
async def delete_tag_run(
    dataset_id: str,
    run_id: str,
    db: AsyncSession = Depends(get_db),
):
    await _require_dataset(db, dataset_id)
    ensure_not_busy(dataset_id)
    await attribute_tagger.delete_run(db, dataset_id, run_id)


# ── Multi-axis quota solver routes (M13 Phase 3 PR 3) ──────────────────────────


def _quota_out(dataset_id: str, res: quota_solver.QuotaSolveResult) -> QuotaSolveOut:
    return QuotaSolveOut(
        dataset_id=dataset_id,
        set_id=res.set_id,
        parent_set_id=res.parent_set_id,
        target_total=res.target_total,
        selected_count=len(res.selected_ids),
        runner_up_count=len(res.runner_up_ids),
        candidate_count=res.candidate_count,
        unique_group_count=res.unique_group_count,
        dedupe_groups_collapsed=res.dedupe_groups_collapsed,
        missing_vector_count=res.missing_vector_count,
        missing_score_count=res.missing_score_count,
        stale_candidate_count=getattr(res, "stale_candidate_count", 0),
        stale_selected_count=getattr(res, "stale_selected_count", 0),
        mixed_aesthetic_models=list(res.mixed_aesthetic_models),
        constraints=[
            QuotaConstraintReportOut(
                axis=r.axis,
                value=r.value,
                min_count=r.min_count,
                max_count=r.max_count,
                supply_groups=r.supply_groups,
                selected_count=r.selected_count,
                met=r.met,
                shortfall=r.shortfall,
            )
            for r in res.constraint_reports
        ],
        balance_summary=res.balance_summary,
        dropped_count=res.dropped_count,
        elapsed_ms=round(res.elapsed_ms, 2),
    )


@router.post("/quota-solve", response_model=QuotaSolveOut)
async def solve_quota_route(
    dataset_id: str,
    body: QuotaSolveRequest,
    db: AsyncSession = Depends(get_db),
):
    await _require_dataset(db, dataset_id)
    try:
        res = await quota_solver.solve_and_save_quota_set(
            db,
            dataset_id=dataset_id,
            target_total=body.target_total,
            constraints=[c.model_dump(exclude_none=True) for c in body.constraints],
            balance_axes=body.balance_axes,
            scope_spec=body.scope_spec.model_dump(exclude_none=True) if body.scope_spec is not None else None,
            exclude_rejects=body.exclude_rejects,
            dedupe_similarity=body.dedupe_similarity,
            dedupe_across_videos=body.dedupe_across_videos,
            rank_by=[(r.field, r.direction) for r in body.rank_by] if body.rank_by is not None else None,
            diversity_weight=body.diversity_weight,
            chat_id=None,
            save_set=body.save_set,
        )
        if body.save_set and res.set_id is not None:
            await db.commit()
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(400, str(exc)) from exc
    return _quota_out(dataset_id, res)


@router.post("/quota-backfill", response_model=QuotaSolveOut)
async def backfill_quota_route(
    dataset_id: str,
    body: QuotaBackfillRequest,
    db: AsyncSession = Depends(get_db),
):
    await _require_dataset(db, dataset_id)
    try:
        res = await quota_solver.backfill_quota_set(
            db,
            dataset_id=dataset_id,
            parent_set_id=body.parent_set_id,
            drop_image_ids=body.drop_image_ids,
            chat_id=None,
        )
        if res.set_id is not None:
            await db.commit()
    except KeyError as exc:
        await db.rollback()
        raise HTTPException(404, str(exc.args[0]) if exc.args else str(exc)) from exc
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(400, str(exc)) from exc
    return _quota_out(dataset_id, res)
