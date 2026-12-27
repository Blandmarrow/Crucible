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
)
from backend.services import attribute_service, image_filters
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
    return AttributeAxesListOut(
        dataset_id=dataset_id,
        total_images=total,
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
