"""User-written data shared by every browser that opens this install: caption prompt
presets, prompt-generation presets, declared empty categories, the captioning workflow,
the Runs page form and the gallery selection bar.

See docs/dev/app-stored-data.md.
"""
import json

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_db
from backend.models.app_data import CaptionPromptPreset, DeclaredCategory, PromptGenPreset
from backend.models.threshold_settings import ThresholdSettings
from backend.schemas.app_data import (
    CaptioningWorkflowPut,
    CategoryCreate,
    CategoryRename,
    PresetCreate,
    PromptGenPresetCreate,
    SelectionBarPut,
)
from backend.services.threshold_service import DEFAULTS

router = APIRouter(prefix="/app-data", tags=["app-data"])

MAX_WORKFLOW_BYTES = 1_000_000


def _preset_out(preset: CaptionPromptPreset) -> dict:
    return {
        "id": preset.id,
        "name": preset.name,
        "model": preset.model,
        "style": preset.style,
        "prompt": preset.prompt,
    }


def _prompt_gen_preset_out(preset: PromptGenPreset) -> dict:
    return {"id": preset.id, "name": preset.name, "instructions": preset.instructions}


def _workflow_fits(value: dict) -> bool:
    return len(json.dumps(value)) <= MAX_WORKFLOW_BYTES


async def _ensure_settings_row(db: AsyncSession) -> None:
    """The singleton row doesn't exist until something first writes it."""
    await db.execute(
        sqlite_insert(ThresholdSettings).values(**DEFAULTS).on_conflict_do_nothing(index_elements=["id"])
    )


# ── Presets ───────────────────────────────────────────────────────────────────

@router.get("/presets")
async def list_presets(db: AsyncSession = Depends(get_db)):
    presets = (
        await db.execute(select(CaptionPromptPreset).order_by(CaptionPromptPreset.created_at))
    ).scalars().all()
    return [_preset_out(p) for p in presets]


@router.post("/presets")
async def create_preset(body: PresetCreate, db: AsyncSession = Depends(get_db)):
    preset = CaptionPromptPreset(**body.model_dump())
    db.add(preset)
    await db.commit()
    return _preset_out(preset)


@router.delete("/presets/{preset_id}")
async def delete_preset(preset_id: str, db: AsyncSession = Depends(get_db)):
    preset = await db.get(CaptionPromptPreset, preset_id)
    if not preset:
        raise HTTPException(404, "Preset not found")
    await db.delete(preset)
    await db.commit()
    return {"deleted": 1}


# ── Prompt-generation presets ─────────────────────────────────────────────────

@router.get("/prompt-gen-presets")
async def list_prompt_gen_presets(db: AsyncSession = Depends(get_db)):
    presets = (
        await db.execute(select(PromptGenPreset).order_by(PromptGenPreset.created_at))
    ).scalars().all()
    return [_prompt_gen_preset_out(p) for p in presets]


@router.post("/prompt-gen-presets")
async def create_prompt_gen_preset(body: PromptGenPresetCreate, db: AsyncSession = Depends(get_db)):
    preset = PromptGenPreset(**body.model_dump())
    db.add(preset)
    await db.commit()
    return _prompt_gen_preset_out(preset)


@router.delete("/prompt-gen-presets/{preset_id}")
async def delete_prompt_gen_preset(preset_id: str, db: AsyncSession = Depends(get_db)):
    preset = await db.get(PromptGenPreset, preset_id)
    if not preset:
        raise HTTPException(404, "Preset not found")
    await db.delete(preset)
    await db.commit()
    return {"deleted": 1}


# ── Declared categories ───────────────────────────────────────────────────────
# Names travel in the body or query, never the path: a category name can contain "/".

async def _insert_category(db: AsyncSession, name: str) -> bool:
    result = await db.execute(
        sqlite_insert(DeclaredCategory).values(name=name).on_conflict_do_nothing(index_elements=["name"])
    )
    return bool(result.rowcount)


@router.get("/categories")
async def list_categories(db: AsyncSession = Depends(get_db)):
    names = (
        await db.execute(select(DeclaredCategory.name).order_by(DeclaredCategory.name))
    ).scalars().all()
    return list(names)


@router.post("/categories")
async def create_category(body: CategoryCreate, db: AsyncSession = Depends(get_db)):
    created = await _insert_category(db, body.name)
    await db.commit()
    return {"name": body.name, "created": created}


@router.post("/categories/rename")
async def rename_category(body: CategoryRename, db: AsyncSession = Depends(get_db)):
    """Follows a category rename. A name that was never declared belongs to datasets
    alone, so there is nothing to do and the new name is not declared either."""
    declared = await db.get(DeclaredCategory, body.old_name)
    if not declared:
        return {"renamed": False}
    if body.new_name != body.old_name:
        await db.delete(declared)
        await db.flush()
        # The caller has already moved any datasets to this name, whatever it is, so a name
        # this table can't hold just stops being declared rather than failing the rename.
        new_name = body.new_name.strip()
        if 0 < len(new_name) <= 255:
            await _insert_category(db, new_name)
        await db.commit()
    return {"renamed": True}


@router.delete("/categories")
async def delete_category(name: str, db: AsyncSession = Depends(get_db)):
    """An exact match, as with a rename: see CategoryRename."""
    declared = await db.get(DeclaredCategory, name)
    if declared:
        await db.delete(declared)
        await db.commit()
    return {"deleted": 1 if declared else 0}


# ── Captioning workflow ───────────────────────────────────────────────────────

@router.get("/captioning-workflow")
async def get_captioning_workflow(db: AsyncSession = Depends(get_db)):
    value = (
        await db.execute(select(ThresholdSettings.captioning_workflow).where(ThresholdSettings.id == 1))
    ).scalar_one_or_none()
    return {"value": value}


@router.put("/captioning-workflow")
async def put_captioning_workflow(body: CaptioningWorkflowPut, db: AsyncSession = Depends(get_db)):
    if not _workflow_fits(body.value):
        raise HTTPException(413, "Captioning workflow is too large")
    await _ensure_settings_row(db)
    await db.execute(
        update(ThresholdSettings).where(ThresholdSettings.id == 1).values(captioning_workflow=body.value)
    )
    await db.commit()
    return {"value": body.value}


@router.delete("/captioning-workflow")
async def delete_captioning_workflow(db: AsyncSession = Depends(get_db)):
    await db.execute(
        update(ThresholdSettings).where(ThresholdSettings.id == 1).values(captioning_workflow=sa.null())
    )
    await db.commit()
    return {"value": None}


# ── The Runs page's start form (M6 §6) ────────────────────────────────────────
# Saved as the user edits it, so it is there on the next visit, from any browser. Its
# shape is the frontend's; it may hold this machine's provider ids and export folder,
# which is fine for a value that never leaves this install.

@router.get("/run-form")
async def get_run_form(db: AsyncSession = Depends(get_db)):
    value = (
        await db.execute(select(ThresholdSettings.run_form).where(ThresholdSettings.id == 1))
    ).scalar_one_or_none()
    return {"value": value}


@router.put("/run-form")
async def put_run_form(body: CaptioningWorkflowPut, db: AsyncSession = Depends(get_db)):
    if not _workflow_fits(body.value):
        raise HTTPException(413, "The run form is too large")
    await _ensure_settings_row(db)
    await db.execute(update(ThresholdSettings).where(ThresholdSettings.id == 1).values(run_form=body.value))
    await db.commit()
    return {"value": body.value}


@router.delete("/run-form")
async def delete_run_form(db: AsyncSession = Depends(get_db)):
    await db.execute(update(ThresholdSettings).where(ThresholdSettings.id == 1).values(run_form=sa.null()))
    await db.commit()
    return {"value": None}


# ── The gallery selection bar (review pass ruling 6) ──────────────────────────
# Which actions show on the bar and in what order, one choice for every dataset. The
# body is typed, unlike the forms above, because its shape is small and fixed.

@router.get("/selection-bar")
async def get_selection_bar(db: AsyncSession = Depends(get_db)):
    value = (
        await db.execute(select(ThresholdSettings.selection_bar).where(ThresholdSettings.id == 1))
    ).scalar_one_or_none()
    return {"value": value}


@router.put("/selection-bar")
async def put_selection_bar(body: SelectionBarPut, db: AsyncSession = Depends(get_db)):
    value = body.value.model_dump()
    await _ensure_settings_row(db)
    await db.execute(update(ThresholdSettings).where(ThresholdSettings.id == 1).values(selection_bar=value))
    await db.commit()
    return {"value": value}


@router.delete("/selection-bar")
async def delete_selection_bar(db: AsyncSession = Depends(get_db)):
    await db.execute(update(ThresholdSettings).where(ThresholdSettings.id == 1).values(selection_bar=sa.null()))
    await db.commit()
    return {"value": None}
