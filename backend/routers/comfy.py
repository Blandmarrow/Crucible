"""ComfyUI generation queue: plans, prompt rows, and the generation job.

A plan stores an API-format ComfyUI workflow plus pinned parameters; rows hold
per-run values. The run endpoint queues a background job that submits each row
to the ComfyUI server sequentially, downloads the outputs, and ingests them
into the dataset. See docs/dev/comfyui.md, and docs/dev/comfyui/run.md for the
job.
"""
import asyncio
import contextlib
import copy
import json
import logging
import math
import random
import time
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import String, delete as sa_delete, func, literal, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_db, utcnow
from backend.licenses import FIELD_MAX_LEN
from backend.models import BackgroundJob, Dataset, Image
from backend.models.comfy import ComfyBlueprint, ComfyLeaf, ComfyLibraryPrompt, ComfyPlan, ComfyRow
from backend.schemas.app_data import ComfyGenSettings
from backend.schemas.comfy_blueprint import BlueprintSpec
from backend.services import blueprint_rewrite, blueprint_service
from backend.services.comfy_metadata import _workflow_checkpoints
from backend.services.comfy_rows import place_rows
from backend.services.comfy_library import (
    CATEGORY_MAX_LEN,
    dedupe_key,
    in_category,
    normalize_category,
    plan_category_move,
    remap_category,
)
from backend.services.comfy_service import (
    MAX_CONSECUTIVE_CONNECT_ERRORS,
    PER_ROW_TIMEOUT_S,
    ComfyClient,
    ComfyPartialRejection,
    ComfyRowError,
    check_history_error,
    effective_prompt,
    extract_output_images,
    history_entry_workflow,
    patch_workflow,
    workflow_format,
)

# How often `comfy_generate` polls `/history/{prompt_id}`. Module constant, read at
# call time, so tests can shrink it without waiting full seconds per poll.
POLL_INTERVAL_S = 1.0
from backend.services.threshold_service import get_thresholds
from backend.utils import (
    chunked,
    REGEX_TIMEOUT_SECONDS,
    SUBFOLDER_MAX_LEN,
    compile_user_regex,
    drop_declared_paths,
    join_subfolder,
    normalize_subfolder,
    remap_declared_paths,
    regex_error,
    regex_sub_deadline,
    sanitize_abs_path,
    slugify_filename,
    sql_has_prefix,
    sql_subtree,
    subfolder_ancestors,
    thumbnail_path_for,
    unique_filename_with_thumb,
)
from backend.workers.job_queue import job_queue, run_job_config, run_job_label

router = APIRouter(prefix="/comfy", tags=["comfy"])
logger = logging.getLogger(__name__)

INT_MODES = ("fixed", "random", "increment")
ROW_STATUSES = ("pending", "running", "completed", "failed")
NO_PROMPT_PIN_MSG = "No pinned parameter is marked as the prompt — pin one first"

# Upper bounds on taking a failed/cancelled row's prompt out of ComfyUI's queue
# (`ComfyClient.cancel_prompt`). The normal budget sits just above the client's
# own confirm window so that window, not this bound, normally decides. A hard
# cancel (`JobQueue.stop()` at shutdown) gets a short one: the process is going
# down and must not wait on a remote server.
REMOTE_CLEANUP_BUDGET_S = 6.0
REMOTE_CLEANUP_HARD_CANCEL_BUDGET_S = 1.5
# cancel_prompt outcomes meaning nothing of ours is left in ComfyUI.
_REMOTE_CLEANUP_CLEAN = ("removed", "interrupted", "not_found")


# ── Schemas ───────────────────────────────────────────────────────────────────

class PinnedParam(BaseModel):
    node_id: str
    input: str
    alias: str = Field(min_length=1, max_length=100)
    is_prompt: bool = False
    # per_row=True → queue-table column; False → run default only (no column).
    per_row: bool = True
    # Run-default override applied to every row without a row value; None/"" = template.
    value: str | int | float | bool | None = None
    # Integer params only: fixed (default) | random | increment, applied when no row value.
    int_mode: str | None = None


class PlanCreate(BaseModel):
    dataset_id: str
    name: str = Field(min_length=1, max_length=255)
    workflow_json: dict = Field(default_factory=dict)
    pinned_params: list[PinnedParam] = Field(default_factory=list)
    output_node_ids: list[str] = Field(default_factory=list)
    # Is this plan's output self-created? See `_comfy_output_provenance`.
    output_is_synthetic: bool = True


class PlanUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    workflow_json: dict | None = None
    pinned_params: list[PinnedParam] | None = None
    # [] clears back to auto (import all SaveImage outputs); absent = unchanged.
    output_node_ids: list[str] | None = None
    output_is_synthetic: bool | None = None


class RowCreate(BaseModel):
    values: dict = Field(default_factory=dict)


# What a folder write does with rows that came from the blueprint (they have a current
# leaf): refuse the whole write, move them and cut the link, or leave them where they are.
LinkedMode = Literal["refuse", "unlink", "skip"]


class FolderPathRequest(BaseModel):
    path: str = Field(max_length=512)


class FolderMoveRequest(BaseModel):
    path: str = Field(max_length=512)
    new_path: str = Field(max_length=512)


class PlanDuplicateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    include_rows: bool = False


class RowUpdate(BaseModel):
    values: dict | None = None
    sort_order: int | None = None
    # Per-row destination folder, nested under the run's base folder. `leaf_id` is
    # deliberately not settable — it is written by structured generation, not by hand.
    subfolder: str | None = Field(default=None, max_length=512)
    # What to do if this row came from the blueprint and the folder changes.
    linked: LinkedMode = "refuse"


class BulkLinesRequest(BaseModel):
    lines: list[str]
    # The folder the new rows are filed in ("" = the run's base folder): the folder in
    # view, for a library drop or an import (M6 §8c).
    subfolder: str = Field(default="", max_length=512)


class RowIdsRequest(BaseModel):
    row_ids: list[str]


class RowPlaceRequest(BaseModel):
    row_ids: list[str] = Field(min_length=1)
    # Land before or after this row; None = after the target folder's last row, or at
    # the end of the plan when no folder is given.
    anchor_row_id: str | None = None
    position: Literal["before", "after"] = "before"
    # None keeps each row's folder; a string, even "", re-files every row there.
    subfolder: str | None = Field(default=None, max_length=512)
    linked: LinkedMode = "refuse"


class RowCopyRequest(BaseModel):
    source_plan_id: str
    row_ids: list[str] = Field(min_length=1)
    move: bool = False
    # None keeps each row's own folder; a string, even "", files every copy there.
    subfolder: str | None = Field(default=None, max_length=512)
    # A move takes rows the source's blueprint counts out of it, as a folder move does.
    linked: LinkedMode = "refuse"


class RowResetRequest(BaseModel):
    row_ids: list[str] | None = None


class SetValueRequest(BaseModel):
    alias: str
    # None / "" clears the override on every row (back to the template value).
    value: str | int | float | bool | None = None


class SetSubfolderRequest(BaseModel):
    # "" files the selected rows straight into the run's base folder.
    subfolder: str = Field(default="", max_length=512)
    row_ids: list[str] | None = None  # None = every row of the plan; [] = none
    linked: LinkedMode = "refuse"


class LibraryAddRequest(BaseModel):
    category: str = Field(max_length=CATEGORY_MAX_LEN)
    prompts: list[str]


class LibraryMoveRequest(BaseModel):
    ids: list[str]
    category: str = Field(max_length=CATEGORY_MAX_LEN)


class LibraryIdsRequest(BaseModel):
    ids: list[str]


class LibraryPromptUpdate(BaseModel):
    text: str


class LibraryCategoryRequest(BaseModel):
    path: str = Field(max_length=CATEGORY_MAX_LEN)


class LibraryCategoryMoveRequest(BaseModel):
    path: str = Field(max_length=CATEGORY_MAX_LEN)
    new_path: str = Field(max_length=CATEGORY_MAX_LEN)


class GeneratePromptsRequest(BaseModel):
    provider_id: str
    model_name: str = ""  # empty → provider default_model
    # Standing rules for HOW prompts are written (style/format) — system message.
    system_instructions: str = Field(default="", max_length=20000)
    # The per-call ask: WHAT to generate now.
    instruction: str = Field(min_length=1, max_length=20000)
    batch_size: int = Field(default=5, ge=1, le=10)
    # Prompts that already exist (queue rows + prior batches) — the LLM is told
    # to diverge from them; this is the diversity mechanism.
    existing: list[str] = Field(default_factory=list)
    temperature: float = Field(default=0.9, ge=0.0, le=2.0)


class GeneratePromptsJobRequest(BaseModel):
    """Body of the background 'generate until N' job.

    Mirrors GeneratePromptsRequest's bounds, but deliberately has **no
    `existing` field**: the server derives the anti-similarity context from the
    plan itself. Every field here is bounded, which is what makes persisting
    `model_dump()` into `BackgroundJob.config` safe — `JobOut.config` is
    returned to the client verbatim, so the provider's api_key must never be
    able to reach it.
    """

    provider_id: str
    model_name: str = ""  # empty → provider default_model
    system_instructions: str = Field(default="", max_length=20000)
    instruction: str = Field(min_length=1, max_length=20000)
    batch_size: int = Field(default=5, ge=1, le=10)
    temperature: float = Field(default=0.9, ge=0.0, le=2.0)
    # Absolute ("until the plan holds N prompts"), not "N more" — so resuming
    # after a stop or a partial run is idempotent.
    target_count: int = Field(ge=1, le=200)
    # Controls only what the LLM is *shown*. Dedupe against existing rows is
    # unconditional (see the job's `seen` set).
    use_existing_context: bool = True
    label: str | None = Field(default=None, max_length=200)


BULK_EDIT_OPS = ("prepend", "append", "remove", "find_replace")


class RowsBulkEditRequest(BaseModel):
    operation: str
    text: str = Field(min_length=1)
    replacement: str = ""
    use_regex: bool = False
    row_ids: list[str] | None = None  # None = all rows of the plan


class RunRequest(BaseModel):
    plan_id: str
    row_ids: list[str] | None = None
    subfolder: str = ""
    set_caption: bool = True
    label: str | None = None


_SEED = Field(ge=0, le=2**31 - 1)


class BlueprintPut(BaseModel):
    spec: BlueprintSpec
    seed: int = _SEED


class BlueprintPreviewRequest(BaseModel):
    spec: BlueprintSpec
    seed: int = _SEED
    allow_over_cap: bool = False


class BlueprintApplyRequest(BlueprintPreviewRequest):
    # The preview's `rows_to_add`. A mismatch is a 409, so an edit that lands between
    # review and Apply cannot turn a reviewed 300 rows into 30,000.
    confirm_total: int = Field(ge=0)
    delete_orphan_pending: bool = False


class BlueprintTopUpRequest(BlueprintApplyRequest):
    """Apply, then run what the blueprint's folders still need. The run fields mirror
    RunRequest's, since Top up queues the same `comfy_generate` run."""

    subfolder: str = Field(default="", max_length=512)
    set_caption: bool = True
    label: str | None = Field(default=None, max_length=200)


class OutlineRequest(BaseModel):
    """Body of the outline job: one LLM call turning a brief into a draft blueprint.

    Bounded like GeneratePromptsJobRequest, because `model_dump()` lands in the job's
    `config`, which JobOut returns verbatim — the provider's api_key never may.
    """

    provider_id: str = Field(max_length=36)
    model_name: str = Field(default="", max_length=500)  # empty → provider default_model
    brief: str = Field(min_length=1, max_length=20000)
    temperature: float = Field(default=0.7, ge=0.0, le=2.0)
    label: str | None = Field(default=None, max_length=200)


class RewriteRequest(BaseModel):
    """Body of the §3 rewrite job. Bounded and secret-free, like OutlineRequest, for
    the same reason: `model_dump()` lands in the job's config."""

    provider_id: str = Field(max_length=36)
    model_name: str = Field(default="", max_length=500)  # empty → provider default_model
    batch_size: int = Field(default=5, ge=1, le=10)
    temperature: float = Field(default=0.7, ge=0.0, le=2.0)
    # The budget the user was shown (GET …/blueprint/rewrite). A mismatch is a 409, as
    # Apply's `confirm_total` is: rows edited in between change what the run may spend.
    confirm_budget: int = Field(ge=0)
    label: str | None = Field(default=None, max_length=200)


# Every job that writes or runs a plan's rows. A rewrite changes row text, so it may
# overlap none of them: a run loads its rows when it starts, and Apply and Top up
# count rows a rewrite is about to change.
_ROW_JOB_TYPES = ("comfy_generate", "comfy_prompts", "comfy_rewrite")


async def _current_leaf_ids(db: AsyncSession, plan_id: str) -> set[str]:
    """Ids of the plan's CURRENT blueprint leaves. A row whose `leaf_id` is not in this
    set is either hand-made (NULL) or an orphan of a deleted leaf; neither is "linked"."""
    return set((await db.execute(
        select(ComfyLeaf.id)
        .join(ComfyBlueprint, ComfyLeaf.blueprint_id == ComfyBlueprint.id)
        .where(ComfyBlueprint.plan_id == plan_id)
    )).scalars().all())


async def _refuse_linked_subtree(db: AsyncSession, plan_id: str, path: str) -> None:
    """409 if any row in the folder's subtree came from the blueprint."""
    linked = await _current_leaf_ids(db, plan_id)
    if linked and (await db.execute(
        select(ComfyRow.id).where(
            ComfyRow.plan_id == plan_id, ComfyRow.leaf_id.in_(linked), _subtree_clause(path)
        ).limit(1)
    )).first():
        raise HTTPException(409, BLUEPRINT_FOLDER_MSG)


def _linked_refusal(n: int) -> str:
    return f"{n} of these rows came from the blueprint. Moving them unlinks them from it."


BLUEPRINT_FOLDER_MSG = "This folder comes from the blueprint. Rename it in the Blueprint tab."


def _descendant_clause(path: str):
    """Rows strictly below `path`. A prefix compare, not a LIKE: SQLite's LIKE ignores
    ASCII case, so `knight/%` also matched `Knight/a`, and a delete of `knight` took the
    other folder's rows with it (PM-034)."""
    return sql_has_prefix(ComfyRow.subfolder, path + "/")


def _subtree_clause(path: str):
    return sql_subtree(ComfyRow.subfolder, path)


async def _folder_state(db: AsyncSession, plan: ComfyPlan) -> tuple[set[str], list[str]]:
    """(every folder that exists, declared list). A folder exists if a row sits in it or
    below it, or the plan declares it or something below it."""
    subs = (await db.execute(
        select(ComfyRow.subfolder).where(ComfyRow.plan_id == plan.id).distinct()
    )).scalars().all()
    declared = list(plan.declared_folders or [])
    found: set[str] = set()
    for p in [*subs, *declared]:
        if p:
            found.add(p)
            found.update(subfolder_ancestors(p))
    return found, declared


@contextlib.asynccontextmanager
async def _plan_write_guard(db: AsyncSession, plan_id: str):
    """Apply's guard, for a folder write or a delete: under the plan lock, refuse while an
    automated run is live or a row job (run, prompt generation, rewrite) is queued or
    running. Not re-entrant: never take `_plan_lock` for the same plan inside it."""
    async with _plan_lock(plan_id):
        await _refuse_live_run(db, plan_id)
        if await _plan_job_active(db, plan_id, _ROW_JOB_TYPES):
            raise HTTPException(409, "A run, prompt-generation or rewrite job for this plan is queued or running — wait for it to finish")
        yield


async def _commit_plan_unique(db: AsyncSession, name: str, *, flush: bool = False) -> None:
    """Commit (or, with `flush`, only flush), turning a lost race on the plan-name unique
    index into the pre-check's 400. The index fires at the *first* flush of the new plan, so
    a route that flushes before its commit (`duplicate_plan`) must guard that flush too."""
    try:
        if flush:
            await db.flush()
        else:
            await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(400, f"Plan '{name}' already exists in this dataset")


def _plan_summary(plan: ComfyPlan, status_counts: dict[str, int]) -> dict:
    return {
        "id": plan.id,
        "dataset_id": plan.dataset_id,
        "name": plan.name,
        "row_count": sum(status_counts.values()),
        "status_counts": status_counts,
    }


def _plan_out(plan: ComfyPlan) -> dict:
    return {
        "id": plan.id,
        "dataset_id": plan.dataset_id,
        "name": plan.name,
        "workflow_json": plan.workflow_json or {},
        "pinned_params": plan.pinned_params or [],
        "output_node_ids": plan.output_node_ids or [],
        "output_is_synthetic": bool(plan.output_is_synthetic),
        "declared_folders": list(plan.declared_folders or []),
        "created_at": plan.created_at,
        "updated_at": plan.updated_at,
    }


def _row_out(row: ComfyRow) -> dict:
    return {
        "id": row.id,
        "plan_id": row.plan_id,
        "sort_order": row.sort_order,
        "subfolder": row.subfolder or "",
        "leaf_id": row.leaf_id,
        "prompt_origin": row.prompt_origin,
        "values": row.values or {},
        "status": row.status,
        "error_msg": row.error_msg,
        "image_id": row.image_id,
        "image_ids": row.image_ids or [],
        "prompt_id": row.prompt_id,
    }


def _comfy_source_meta(plan: ComfyPlan, row: ComfyRow, workflow: dict | None) -> dict:
    """Provenance `source_meta` for an image imported from a ComfyUI run.

    Records which plan/row produced it and the checkpoint(s) it came from, so a
    synthetic image can be traced back to its generator. Deliberately compact —
    the full workflow already lives in `generation_metadata`.
    """
    meta: dict = {"generator": "ComfyUI", "plan_id": plan.id, "plan_name": plan.name, "row_id": row.id}
    checkpoints = _workflow_checkpoints(workflow)
    if checkpoints:
        meta["checkpoint"] = checkpoints[0] if len(checkpoints) == 1 else checkpoints
    return meta


def _comfy_output_provenance(synthetic: bool, plan_name: str = "") -> dict:
    """Provenance columns to stamp on images imported from a ComfyUI run.

    `synthetic` is the plan's own declaration that its output is self-created —
    the only thing that can answer this, since nothing about the workflow or the
    dataset does. It is a per-plan choice because a dataset holds both kinds of
    plan at once, and no run-time inspection can tell them apart.

    On (the default): record the run's own provenance, including a **concrete**
    `attribution` naming the plan that generated the image. That string is there
    to be true, not to be pretty: a blank `attribution` is read by
    `resolve_provenance` as "inherit", so leaving it blank over a dataset that
    records an attribution default credited a real photographer for an AI image —
    straight into `CREDITS.md`, which is a legal attribution document. Writing the
    generator is both an honest statement of origin and the only way to stop the
    inheritance, since there is no vocabulary to extend here the way `no-license`
    extends the license one.

    `source_url` is **not** fixed by the same trick and still inherits, because
    every candidate value would be invented: a generated image has no per-image
    URL, and the ComfyUI server address is not a source. So a dataset default URL
    still reaches the manifest, and it is not a subtle artefact — `CREDITS.md`
    renders it as a bullet directly under the generated image's source group::

        ## Synthetic (AI-generated) (1 image(s))

        - **ComfyUI** (1 image(s))
          - [https://flickr.test/p/1](https://flickr.test/p/1)
          - Generated by ComfyUI plan "portraits"

    Closing that needs a way to record "explicitly nothing", which `resolve_provenance`
    has no vocabulary for on a free-text field — the way `no-license` provides it
    for the closed `license` vocabulary. Until then: set `source_url` per image,
    or keep generated and sourced material in separate datasets. Pinned by
    `test_comfy_output_provenance_follows_the_plans_synthetic_toggle`.

    Off: return `{}` so every field stays NULL and inherits the dataset's defaults
    — all four together. A derived image keeps its source's whole story, which is
    what stops a CC-BY-NC source hiding from the commercial-use export filter.
    """
    if not synthetic:
        return {}
    name = (plan_name or "").strip()
    attribution = f'Generated by ComfyUI plan "{name}"' if name else "Generated by ComfyUI"
    return {
        "license": "synthetic",
        "source_name": "ComfyUI",
        # Plan names are capped at 255 and `attribution` at 2000, so this cannot
        # overflow the column — but clamp anyway rather than rely on that pairing.
        "attribution": attribution[:FIELD_MAX_LEN["attribution"]],
    }


async def _get_plan(db: AsyncSession, plan_id: str) -> ComfyPlan:
    plan = await db.get(ComfyPlan, plan_id)
    if not plan:
        raise HTTPException(404, "Plan not found")
    return plan


def _prompt_alias(plan: ComfyPlan) -> str | None:
    """The alias of the pin marked as the prompt, if any (at most one exists)."""
    return next((p["alias"] for p in (plan.pinned_params or []) if p.get("is_prompt")), None)


def _validate_pins(pins: list[PinnedParam]) -> list[dict]:
    aliases = [p.alias for p in pins]
    if len(set(aliases)) != len(aliases):
        raise HTTPException(400, "Pinned parameter aliases must be unique")
    if sum(1 for p in pins if p.is_prompt) > 1:
        raise HTTPException(400, "Only one pinned parameter can be marked as the prompt")
    for p in pins:
        if p.int_mode is not None and p.int_mode not in INT_MODES:
            raise HTTPException(400, f"int_mode must be one of {INT_MODES}")
        if p.is_prompt and not p.per_row:
            raise HTTPException(400, "The prompt parameter must be per-row (it is the queue's prompt column)")
    return [p.model_dump() for p in pins]


# ── Connection test ───────────────────────────────────────────────────────────

@router.get("/ping")
async def ping(url: str | None = None, db: AsyncSession = Depends(get_db)):
    base_url = (url or "").strip()
    if not base_url:
        thresholds = await get_thresholds(db)
        base_url = (thresholds.comfyui_url or "").strip()
    if not base_url:
        return {"ok": False, "error": "No ComfyUI URL configured"}
    try:
        await ComfyClient(base_url).ping()
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ── Workflow sync (pull from ComfyUI) ─────────────────────────────────────────

@router.get("/canvas-workflow")
async def canvas_workflow(db: AsyncSession = Depends(get_db)):
    """Pull the current workflow from ComfyUI.

    Tries the ComfyUI-CrucibleBridge snapshot (the live canvas, pushed by the
    browser extension) first; falls back to the last-queued history entry when
    the bridge is not installed or has no snapshot. See docs/dev/comfyui/sync.md.
    """
    thresholds = await get_thresholds(db)
    base_url = (thresholds.comfyui_url or "").strip()
    if not base_url:
        raise HTTPException(400, "No ComfyUI URL configured — set it in Settings → ComfyUI")
    client = ComfyClient(base_url)

    try:
        snap = await client.bridge_snapshot()
        if snap:
            wf = snap.get("workflow")
            if workflow_format(wf) == "api":
                return {
                    "workflow": wf,
                    "source": "bridge",
                    "name": snap.get("name"),
                    "node_count": len(wf),
                    "age_seconds": snap.get("age_seconds"),
                }
            # Bridge installed but no (valid) snapshot yet → try history.
        entry = await client.last_history_entry()
    except httpx.HTTPError as e:
        raise HTTPException(502, f"ComfyUI unreachable at {base_url}: {e}")

    wf = history_entry_workflow(entry) if entry else None
    if wf is not None:
        return {
            "workflow": wf,
            "source": "history",
            "name": None,
            "node_count": len(wf),
            "age_seconds": None,
        }
    raise HTTPException(
        404,
        "No workflow available from ComfyUI — install the ComfyUI-CrucibleBridge "
        "extension (extras/ComfyUI-CrucibleBridge) and keep a ComfyUI browser tab "
        "open, or queue the workflow once in ComfyUI and retry",
    )


# ── Workflow folder scan ──────────────────────────────────────────────────────

_WORKFLOW_SCAN_MAX_FILES = 500
_WORKFLOW_SNIFF_MAX_BYTES = 5 * 1024 * 1024


@router.get("/workflow-files")
async def list_workflow_files(dir: str | None = None, db: AsyncSession = Depends(get_db)):
    """Scan a folder (recursively) for ComfyUI workflow .json files.

    `dir` falls back to the comfy_workflow_dir setting. Each file is sniffed as
    api / ui / invalid so the client can offer only loadable (API-format) ones.
    """
    scan_dir = (dir or "").strip()
    if not scan_dir:
        thresholds = await get_thresholds(db)
        scan_dir = (thresholds.comfy_workflow_dir or "").strip()
    if not scan_dir:
        raise HTTPException(400, "No folder given — set a workflow folder in Settings → ComfyUI or pick one")
    p = sanitize_abs_path(scan_dir)
    if not p.is_dir():
        raise HTTPException(404, "Folder not found")

    def _scan() -> list[dict]:
        files: list[dict] = []
        for f in sorted(p.rglob("*.json"), key=lambda x: x.name.lower()):
            if not f.is_file():
                continue
            if len(files) >= _WORKFLOW_SCAN_MAX_FILES:
                break
            try:
                stat = f.stat()
            except OSError:
                continue
            try:
                if stat.st_size > _WORKFLOW_SNIFF_MAX_BYTES:
                    fmt = "invalid"
                else:
                    fmt = workflow_format(json.loads(f.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                fmt = "invalid"
            files.append({
                "name": str(f.relative_to(p)),
                "path": str(f),
                "size_bytes": stat.st_size,
                "modified_at": datetime.fromtimestamp(stat.st_mtime).isoformat(),
                "format": fmt,
            })
        return files

    try:
        files = await asyncio.get_running_loop().run_in_executor(None, _scan)
    except PermissionError:
        raise HTTPException(403, "Access denied")
    return {"dir": str(p), "files": files}


@router.get("/workflow-file")
async def load_workflow_file(path: str):
    """Read one .json workflow file; returns the parsed API-format workflow."""
    p = sanitize_abs_path(path)
    if not p.is_file():
        raise HTTPException(404, "File not found")
    if p.stat().st_size > _WORKFLOW_SNIFF_MAX_BYTES:
        raise HTTPException(400, "File too large to be a workflow export")
    try:
        parsed = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise HTTPException(400, f"Could not parse JSON: {e}")
    fmt = workflow_format(parsed)
    if fmt == "ui":
        raise HTTPException(
            400,
            'UI-format export — in ComfyUI use "Workflow → Export (API)" and save that file instead',
        )
    if fmt != "api":
        raise HTTPException(400, "Not an API-format workflow ({node_id: {class_type, inputs}})")
    return {"workflow": parsed}


# ── Prompt library ────────────────────────────────────────────────────────────
# Global (no dataset/plan FK): saved prompt texts grouped by category, reusable across
# plans and datasets. A category is a `/` path shown as a tree (M6 §8c), normalized by
# `services.comfy_library.normalize_category`; texts are unique per category by
# `dedupe_key`, a rule every write here upholds.

def _category_or_400(raw: str) -> str:
    category = normalize_category(raw)
    if not category:
        raise HTTPException(400, "Category must not be empty")
    return category


def _category_subtree_clause(path: str):
    """SQL twin of `comfy_library.in_category`: the category or anything below it. A
    prefix compare, never LIKE, which ignores ASCII case (see `_descendant_clause`)."""
    return sql_subtree(ComfyLibraryPrompt.category, path)


def _library_out(p: ComfyLibraryPrompt) -> dict:
    # created_at is naive UTC (repo-wide convention) — currently ordering-only;
    # if it is ever displayed, treat it as UTC at the display point.
    return {"id": p.id, "category": p.category, "text": p.text, "created_at": p.created_at.isoformat()}


async def _library_by_ids(db: AsyncSession, ids: list[str]) -> list[ComfyLibraryPrompt]:
    out: list[ComfyLibraryPrompt] = []
    for chunk in chunked(list(dict.fromkeys(ids))):
        out.extend((await db.execute(
            select(ComfyLibraryPrompt).where(ComfyLibraryPrompt.id.in_(chunk))
        )).scalars().all())
    return out


@router.get("/library")
async def list_library_prompts(db: AsyncSession = Depends(get_db)):
    prompts = (
        await db.execute(
            select(ComfyLibraryPrompt).order_by(
                ComfyLibraryPrompt.category, ComfyLibraryPrompt.created_at
            )
        )
    ).scalars().all()
    return {"prompts": [_library_out(p) for p in prompts]}


@router.post("/library")
async def add_library_prompts(body: LibraryAddRequest, db: AsyncSession = Depends(get_db)):
    """Add prompts to a category; case/whitespace-insensitive duplicates are skipped."""
    category = _category_or_400(body.category)
    existing = (
        await db.execute(
            select(ComfyLibraryPrompt.text).where(ComfyLibraryPrompt.category == category)
        )
    ).scalars().all()
    seen = {dedupe_key(t) for t in existing}
    created = skipped = 0
    for raw in body.prompts:
        text = raw.strip()
        if not text:
            continue
        key = dedupe_key(text)
        if key in seen:
            skipped += 1
            continue
        seen.add(key)
        db.add(ComfyLibraryPrompt(category=category, text=text))
        created += 1
    await db.commit()
    return {"created": created, "skipped": skipped}


@router.patch("/library/{prompt_id}")
async def update_library_prompt(
    prompt_id: str, body: LibraryPromptUpdate, db: AsyncSession = Depends(get_db)
):
    """Edit a saved prompt's text. Text only: re-filing is `library/move`, so there is one
    set of merge rules. An edit that would duplicate another prompt in the same category
    is refused (409) rather than merged — the user is typing, not filing."""
    text = body.text.strip()
    if not text:
        raise HTTPException(400, "Prompt text must not be empty")
    prompt = await db.get(ComfyLibraryPrompt, prompt_id)
    if prompt is None:
        raise HTTPException(404, "Library prompt not found")
    key = dedupe_key(text)
    others = (await db.execute(
        select(ComfyLibraryPrompt.text).where(
            ComfyLibraryPrompt.category == prompt.category, ComfyLibraryPrompt.id != prompt.id
        )
    )).scalars().all()
    if any(dedupe_key(t) == key for t in others):
        raise HTTPException(409, "That prompt is already in this category")
    prompt.text = text
    await db.commit()
    return _library_out(prompt)


@router.post("/library/move")
async def move_library_prompts(body: LibraryMoveRequest, db: AsyncSession = Depends(get_db)):
    """Re-categorize prompts, upholding the same per-category uniqueness as the add
    path: a moved prompt whose text already exists in the target category (or arrives
    twice in one batch) is deleted instead — merged, since it exists there either way."""
    category = _category_or_400(body.category)
    prompts = await _library_by_ids(db, body.ids)
    moving = {p.id for p in prompts}
    target = (
        await db.execute(
            select(ComfyLibraryPrompt.id, ComfyLibraryPrompt.text).where(
                ComfyLibraryPrompt.category == category
            )
        )
    ).all()
    seen = {dedupe_key(t) for pid, t in target if pid not in moving}
    # Selected prompts already in the target stay put and occupy their keys.
    for p in prompts:
        if p.category == category:
            seen.add(dedupe_key(p.text))
    moved = merged = 0
    for p in prompts:
        if p.category == category:
            continue
        key = dedupe_key(p.text)
        if key in seen:
            await db.delete(p)
            merged += 1
        else:
            p.category = category
            seen.add(key)
            moved += 1
    await db.commit()
    return {"moved": moved, "merged": merged}


@router.post("/library/delete")
async def delete_library_prompts(body: LibraryIdsRequest, db: AsyncSession = Depends(get_db)):
    prompts = await _library_by_ids(db, body.ids)
    for p in prompts:
        await db.delete(p)
    await db.commit()
    return {"deleted": len(prompts)}


@router.post("/library/categories/move")
async def move_library_category(
    body: LibraryCategoryMoveRequest, db: AsyncSession = Depends(get_db)
):
    """Rename or re-nest a category with everything below it. Landing on a category
    that already exists **merges** into it (a duplicate text is deleted, as in
    `library/move`), where a folder move 409s: a category is only a label on prompts, so
    there is no second thing to collide with. The UI says it merges."""
    path = _category_or_400(body.path)
    new_path = _category_or_400(body.new_path)
    if new_path == path:
        return {"moved": 0, "merged": 0}
    if in_category(new_path, path):
        raise HTTPException(400, "A category cannot move inside itself")
    prompts = (await db.execute(
        select(ComfyLibraryPrompt)
        .where(_category_subtree_clause(path) | _category_subtree_clause(new_path))
        .order_by(ComfyLibraryPrompt.created_at, ComfyLibraryPrompt.id)
    )).scalars().all()
    if not any(in_category(p.category, path) for p in prompts):
        raise HTTPException(404, "No such category")
    moves, merges = plan_category_move(
        ((p.id, p.category, p.text) for p in prompts), path, new_path
    )
    longest = max(
        (len(remap_category(p.category, path, new_path)) for p in prompts if in_category(p.category, path)),
        default=0,
    )
    if longest > CATEGORY_MAX_LEN:
        raise HTTPException(400, f"Moving it makes a category path longer than {CATEGORY_MAX_LEN} characters")
    merge_ids = set(merges)
    for p in prompts:
        if p.id in merge_ids:
            await db.delete(p)
        elif p.id in moves:
            p.category = moves[p.id]
    await db.commit()
    return {"moved": len(moves), "merged": len(merges)}


@router.post("/library/categories/delete")
async def delete_library_category(
    body: LibraryCategoryRequest, db: AsyncSession = Depends(get_db)
):
    """Delete every prompt in a category and below it."""
    path = _category_or_400(body.path)
    result = await db.execute(
        sa_delete(ComfyLibraryPrompt).where(_category_subtree_clause(path))
    )
    await db.commit()
    return {"deleted": result.rowcount or 0}


# ── Plan CRUD ─────────────────────────────────────────────────────────────────

@router.get("/plans")
async def list_plans(dataset_id: str, db: AsyncSession = Depends(get_db)):
    plans = (
        await db.execute(
            select(ComfyPlan).where(ComfyPlan.dataset_id == dataset_id).order_by(ComfyPlan.created_at)
        )
    ).scalars().all()
    counts = (
        await db.execute(
            select(ComfyRow.plan_id, ComfyRow.status, func.count(ComfyRow.id))
            .join(ComfyPlan, ComfyRow.plan_id == ComfyPlan.id)
            .where(ComfyPlan.dataset_id == dataset_id)
            .group_by(ComfyRow.plan_id, ComfyRow.status)
        )
    ).all()
    status_counts: dict[str, dict[str, int]] = {}
    for plan_id, status, n in counts:
        status_counts.setdefault(plan_id, {})[status] = n
    return [
        {
            "id": p.id,
            "dataset_id": p.dataset_id,
            "name": p.name,
            "row_count": sum(status_counts.get(p.id, {}).values()),
            "status_counts": status_counts.get(p.id, {}),
        }
        for p in plans
    ]


@router.post("/plans")
async def create_plan(body: PlanCreate, db: AsyncSession = Depends(get_db)):
    ds = await db.get(Dataset, body.dataset_id)
    if not ds:
        raise HTTPException(404, "Dataset not found")
    dup = await db.execute(
        select(ComfyPlan.id).where(ComfyPlan.dataset_id == body.dataset_id, ComfyPlan.name == body.name)
    )
    if dup.first():
        raise HTTPException(400, f"Plan '{body.name}' already exists in this dataset")
    plan = ComfyPlan(
        dataset_id=body.dataset_id,
        name=body.name,
        workflow_json=body.workflow_json,
        pinned_params=_validate_pins(body.pinned_params),
        output_node_ids=body.output_node_ids,
        output_is_synthetic=body.output_is_synthetic,
    )
    db.add(plan)
    await _commit_plan_unique(db, body.name)
    return _plan_out(plan)


@router.get("/plans/{plan_id}")
async def get_plan(plan_id: str, db: AsyncSession = Depends(get_db)):
    return _plan_out(await _get_plan(db, plan_id))


@router.get("/plans/{plan_id}/gen-settings")
async def get_gen_settings(plan_id: str, db: AsyncSession = Depends(get_db)):
    return {"value": (await _get_plan(db, plan_id)).gen_settings}


@router.put("/plans/{plan_id}/gen-settings")
async def put_gen_settings(plan_id: str, body: ComfyGenSettings, db: AsyncSession = Depends(get_db)):
    await _get_plan(db, plan_id)
    value = body.model_dump()
    # `updated_at` is pinned to itself to suppress `onupdate`. ComfyPage keys the workflow
    # editor on `plan.id + plan.updated_at`, and this form saves as the user types, so a
    # bump here would remount that editor underneath them.
    await db.execute(
        update(ComfyPlan)
        .where(ComfyPlan.id == plan_id)
        .values(gen_settings=value, updated_at=ComfyPlan.updated_at)
    )
    await db.commit()
    return {"value": value}


@router.patch("/plans/{plan_id}")
async def update_plan(plan_id: str, body: PlanUpdate, db: AsyncSession = Depends(get_db)):
    plan = await _get_plan(db, plan_id)
    if body.name is not None and body.name != plan.name:
        dup = await db.execute(
            select(ComfyPlan.id).where(
                ComfyPlan.dataset_id == plan.dataset_id,
                ComfyPlan.name == body.name,
                ComfyPlan.id != plan_id,
            )
        )
        if dup.first():
            raise HTTPException(400, f"Plan '{body.name}' already exists in this dataset")
        plan.name = body.name
    if body.workflow_json is not None:
        plan.workflow_json = body.workflow_json
    if body.pinned_params is not None:
        plan.pinned_params = _validate_pins(body.pinned_params)
    if body.output_node_ids is not None:
        plan.output_node_ids = list(body.output_node_ids)
    if body.output_is_synthetic is not None:
        plan.output_is_synthetic = body.output_is_synthetic
    await db.commit()
    return _plan_out(plan)


@router.delete("/plans/{plan_id}", status_code=204)
async def delete_plan(plan_id: str, db: AsyncSession = Depends(get_db)):
    """Refused whenever a folder write is: a live run/prompt/rewrite job, or a running or
    paused automated Run."""
    plan = await _get_plan(db, plan_id)
    async with _plan_write_guard(db, plan_id):
        await db.delete(plan)
        await db.commit()


@router.post("/plans/{plan_id}/duplicate")
async def duplicate_plan(plan_id: str, body: PlanDuplicateRequest, db: AsyncSession = Depends(get_db)):
    """Copy a plan: workflow, pins, outputs, settings, folders and the blueprint's spec
    (not its draft). With `include_rows`, also the leaves and the rows, reset to pending.
    Never runs, jobs or images."""
    src = await _get_plan(db, plan_id)
    dup = await db.execute(
        select(ComfyPlan.id).where(ComfyPlan.dataset_id == src.dataset_id, ComfyPlan.name == body.name)
    )
    if dup.first():
        raise HTTPException(400, f"Plan '{body.name}' already exists in this dataset")
    plan = ComfyPlan(
        dataset_id=src.dataset_id,
        name=body.name,
        workflow_json=copy.deepcopy(src.workflow_json or {}),
        pinned_params=copy.deepcopy(src.pinned_params or []),
        output_node_ids=list(src.output_node_ids or []),
        output_is_synthetic=bool(src.output_is_synthetic),
        gen_settings=copy.deepcopy(src.gen_settings),
        declared_folders=list(src.declared_folders or []),
    )
    db.add(plan)
    await _commit_plan_unique(db, body.name, flush=True)
    leaf_map: dict[str, str] = {}
    src_bp = (await db.execute(select(ComfyBlueprint).where(ComfyBlueprint.plan_id == plan_id))).scalars().first()
    if src_bp:
        bp = ComfyBlueprint(
            plan_id=plan.id, spec=copy.deepcopy(src_bp.spec or {}), seed=src_bp.seed, brief=src_bp.brief,
        )
        db.add(bp)
        await db.flush()
        if body.include_rows:
            leaves = (await db.execute(
                select(ComfyLeaf).where(ComfyLeaf.blueprint_id == src_bp.id).order_by(ComfyLeaf.sort_order)
            )).scalars().all()
            new_leaves: list[tuple[str, ComfyLeaf]] = []
            for lf in leaves:
                new = ComfyLeaf(
                    blueprint_id=bp.id, scenario=lf.scenario, path=lf.path, target=lf.target,
                    entity_ids=copy.deepcopy(lf.entity_ids or {}), cursor=lf.cursor, sort_order=lf.sort_order,
                )
                db.add(new)
                new_leaves.append((lf.id, new))
            await db.flush()  # ids are minted at flush
            leaf_map = {old_id: lf.id for old_id, lf in new_leaves}
    counts: dict[str, int] = {}
    if body.include_rows:
        rows = (await db.execute(
            select(ComfyRow).where(ComfyRow.plan_id == plan_id).order_by(ComfyRow.sort_order, ComfyRow.created_at)
        )).scalars().all()
        # Renumbered in the source's (sort_order, created_at) order: the copies all get a
        # fresh created_at, so tied sort_orders would otherwise come back in any order.
        for i, r in enumerate(rows):
            db.add(ComfyRow(
                plan_id=plan.id, sort_order=i, subfolder=r.subfolder or "",
                leaf_id=leaf_map.get(r.leaf_id) if r.leaf_id else None,
                prompt_origin=r.prompt_origin, values=copy.deepcopy(r.values or {}),
                status="pending", error_msg=None, image_id=None, image_ids=[], prompt_id=None,
            ))
        if rows:
            counts["pending"] = len(rows)
    await _commit_plan_unique(db, body.name)
    return _plan_summary(plan, counts)


@router.post("/plans/{plan_id}/folders")
async def create_folder(plan_id: str, body: FolderPathRequest, db: AsyncSession = Depends(get_db)):
    plan = await _get_plan(db, plan_id)
    path = normalize_subfolder(body.path)
    if not path:
        raise HTTPException(400, "Folder name is required")
    async with _plan_write_guard(db, plan_id):
        # Loaded before the lock: re-read, or two writes racing on it lose one's folders.
        await db.refresh(plan, ["declared_folders"])
        existing, declared = await _folder_state(db, plan)
        if path in existing:
            raise HTTPException(409, f"Folder '{path}' already exists")
        plan.declared_folders = list(dict.fromkeys([*declared, *subfolder_ancestors(path), path]))
        await db.commit()
    return _plan_out(plan)


@router.post("/plans/{plan_id}/folders/move")
async def move_folder(plan_id: str, body: FolderMoveRequest, db: AsyncSession = Depends(get_db)):
    """Re-path a folder and its subtree: rows, and the declared list. A label change only."""
    plan = await _get_plan(db, plan_id)
    path = normalize_subfolder(body.path)
    new_path = normalize_subfolder(body.new_path)
    if not path or not new_path:
        raise HTTPException(400, "Folder path and new path are required")
    if new_path == path or new_path.startswith(path + "/"):
        raise HTTPException(400, "A folder cannot be moved onto itself or into itself")
    async with _plan_write_guard(db, plan_id):
        await db.refresh(plan, ["declared_folders"])
        existing, declared = await _folder_state(db, plan)
        if path not in existing:
            raise HTTPException(404, f"Folder '{path}' not found")
        if new_path in existing:
            raise HTTPException(409, f"Folder '{new_path}' already exists")
        longest = max(
            len(new_path) + len(p) - len(path)
            for p in existing if p == path or p.startswith(path + "/")
        )
        if longest > SUBFOLDER_MAX_LEN:
            raise HTTPException(400, f"Moving it makes a folder path longer than {SUBFOLDER_MAX_LEN} characters")
        await _refuse_linked_subtree(db, plan_id, path)
        exact = await db.execute(
            update(ComfyRow).where(ComfyRow.plan_id == plan_id, ComfyRow.subfolder == path).values(subfolder=new_path)
        )
        desc = await db.execute(
            update(ComfyRow)
            .where(ComfyRow.plan_id == plan_id)
            .where(_descendant_clause(path))
            .values(subfolder=literal(new_path, type_=String) + func.substr(ComfyRow.subfolder, len(path) + 1))
        )
        plan.declared_folders = remap_declared_paths(declared, path, new_path)
        await db.commit()
    return {"updated": (exact.rowcount or 0) + (desc.rowcount or 0)}


@router.post("/plans/{plan_id}/folders/delete")
async def delete_folder(plan_id: str, body: FolderPathRequest, db: AsyncSession = Depends(get_db)):
    """Delete a folder's rows and forget it and its subfolders. Images are never touched."""
    plan = await _get_plan(db, plan_id)
    path = normalize_subfolder(body.path)
    if not path:
        raise HTTPException(400, "Folder path is required")
    async with _plan_write_guard(db, plan_id):
        await db.refresh(plan, ["declared_folders"])
        existing, declared = await _folder_state(db, plan)
        if path not in existing:
            raise HTTPException(404, f"Folder '{path}' not found")
        await _refuse_linked_subtree(db, plan_id, path)
        res = await db.execute(
            sa_delete(ComfyRow).where(ComfyRow.plan_id == plan_id, _subtree_clause(path))
        )
        plan.declared_folders = drop_declared_paths(declared, path)
        await db.commit()
    return {"deleted": res.rowcount or 0}


# ── Row CRUD ──────────────────────────────────────────────────────────────────

@router.get("/plans/{plan_id}/rows")
async def list_rows(plan_id: str, db: AsyncSession = Depends(get_db)):
    await _get_plan(db, plan_id)
    rows = (
        await db.execute(
            select(ComfyRow).where(ComfyRow.plan_id == plan_id).order_by(ComfyRow.sort_order, ComfyRow.created_at)
        )
    ).scalars().all()
    linked = await _current_leaf_ids(db, plan_id)
    return [{**_row_out(r), "blueprint_linked": r.leaf_id in linked} for r in rows]


def _plan_prompt_texts(plan: ComfyPlan, rows: Iterable[ComfyRow]) -> list[tuple[ComfyRow, str]]:
    """(row, effective prompt) for every row whose prompt is non-empty.

    The single definition of "what prompt does this row run with" outside the
    run itself: row value → run default → template, the same chain
    `patch_workflow` resolves. Used by the prompts listing and by the
    prompt-generation job's existing-context/dedupe seed.
    """
    workflow = plan.workflow_json or {}
    pinned = plan.pinned_params or []
    out: list[tuple[ComfyRow, str]] = []
    for r in rows:
        prompt = effective_prompt(workflow, pinned, r.values or {}) or ""
        if prompt.strip():
            out.append((r, prompt))
    return out


async def _plan_rows(db: AsyncSession, plan_id: str) -> list[ComfyRow]:
    return list(
        (
            await db.execute(
                select(ComfyRow)
                .where(ComfyRow.plan_id == plan_id)
                .order_by(ComfyRow.sort_order, ComfyRow.created_at)
            )
        ).scalars().all()
    )


@router.get("/plans/{plan_id}/prompts")
async def list_plan_prompts(plan_id: str, db: AsyncSession = Depends(get_db)):
    """Effective prompt text of each row — used to reuse prompts across plans/datasets.

    Returns the row → run-default → template prompt for every row (the same chain
    the run uses), so prompts can be browsed and imported into another plan even
    when the two plans have different pinned parameters. Rows whose effective
    prompt is empty are omitted.
    """
    plan = await _get_plan(db, plan_id)
    rows = await _plan_rows(db, plan_id)
    return {
        "prompts": [
            {"row_id": r.id, "prompt": prompt, "status": r.status}
            for r, prompt in _plan_prompt_texts(plan, rows)
        ]
    }


_plan_locks: dict[str, asyncio.Lock] = {}


def _plan_lock(plan_id: str) -> asyncio.Lock:
    """Serializes the plan's row writers from their 409 check to their commit.

    Blueprint Apply, `run_plan` and `generate_prompts_job` each check for a live job
    and then commit; the blueprint PUT takes it too, for the first save's create. Without one lock across all three, two double-clicked Applies
    both pass and give each leaf its rows twice, and a run created between an Apply's
    check and its commit loads pending rows that Apply then deletes. One process
    serves the app, so an in-process lock is enough.
    """
    return _plan_locks.setdefault(plan_id, asyncio.Lock())


async def _plan_job_active(db: AsyncSession, plan_id: str, job_types: tuple[str, ...]) -> bool:
    """Is a job of one of these types pending or running for this plan?

    Matched on job type *and* `config["plan_id"]`, so a run on one plan never blocks
    prompt generation on another (`test_conflict_paths_http.py` pins both directions).
    """
    active = (
        await db.execute(
            select(BackgroundJob.config).where(
                BackgroundJob.job_type.in_(job_types),
                BackgroundJob.status.in_(("pending", "running")),
            )
        )
    ).scalars().all()
    return any((config or {}).get("plan_id") == plan_id for config in active)


_REWRITE_LIVE_MSG = "A prompt rewrite for this plan is queued or running — edit its rows when it finishes"


async def _refuse_during_rewrite(db: AsyncSession, plan_id: str) -> None:
    """409 for a write of row `values` while a rewrite is live. The table builds a PATCH
    from its cached row, so an edit to any cell would put back the template text the
    pass just replaced, and mark it `manual` so it is never rewritten again; and the
    pass's read-then-UPDATE would lose an edit landing between the two."""
    if await _plan_job_active(db, plan_id, ("comfy_rewrite",)):
        raise HTTPException(409, _REWRITE_LIVE_MSG)


_RUN_LIVE_FOLDER_MSG = "This plan is running — change folders when the run finishes"


async def _refuse_folder_change_during_run(db: AsyncSession, plan_id: str) -> None:
    """409 for a folder change while a `comfy_generate` job is live. The run files each
    row by the `subfolder` of the row it loaded at start, so a change made now would show
    a folder the image never went to. Callers hold the plan lock, which `_start_run`
    takes too, so no run can start between this check and their commit."""
    if await _plan_job_active(db, plan_id, ("comfy_generate",)):
        raise HTTPException(409, _RUN_LIVE_FOLDER_MSG)


def _mark_manual_if_prompt_changed(row: ComfyRow, alias: str | None, old: dict, new: dict) -> None:
    """A hand edit of the prompt makes it the user's: the §3 rewrite never touches it."""
    if alias and old.get(alias) != new.get(alias):
        row.prompt_origin = blueprint_rewrite.ORIGIN_MANUAL


async def _next_sort_order(db: AsyncSession, plan_id: str) -> int:
    max_order = (
        await db.execute(select(func.max(ComfyRow.sort_order)).where(ComfyRow.plan_id == plan_id))
    ).scalar()
    return (max_order + 1) if max_order is not None else 0


@router.post("/plans/{plan_id}/rows")
async def create_row(plan_id: str, body: RowCreate, db: AsyncSession = Depends(get_db)):
    """Add one row. Refused under a live automated Run, as `rows/bulk` and `rows/copy` are:
    its next pass would take the row as its own."""
    await _get_plan(db, plan_id)
    async with _plan_lock(plan_id):
        await _refuse_live_run(db, plan_id)
        row = ComfyRow(plan_id=plan_id, sort_order=await _next_sort_order(db, plan_id), values=body.values)
        db.add(row)
        await db.commit()
    return _row_out(row)


@router.post("/plans/{plan_id}/rows/bulk")
async def bulk_add_rows(plan_id: str, body: BulkLinesRequest, db: AsyncSession = Depends(get_db)):
    plan = await _get_plan(db, plan_id)
    prompt_alias = _prompt_alias(plan)
    if not prompt_alias:
        raise HTTPException(400, NO_PROMPT_PIN_MSG)
    subfolder = normalize_subfolder(body.subfolder)
    lines = [ln.strip() for ln in body.lines if ln.strip()]
    # Under the plan lock, so the check and the insert are one step for this route. An
    # automated Run is created by `run_service.start_run` under the dataset lock, not this
    # one, so a Run starting in that gap is not excluded: the same window Apply has.
    async with _plan_lock(plan_id):
        await _refuse_live_run(db, plan_id)
        order = await _next_sort_order(db, plan_id)
        for i, line in enumerate(lines):
            db.add(ComfyRow(
                plan_id=plan_id, sort_order=order + i, subfolder=subfolder,
                values={prompt_alias: line},
            ))
        await db.commit()
    return {"created": len(lines)}


@router.patch("/rows/{row_id}")
async def update_row(row_id: str, body: RowUpdate, db: AsyncSession = Depends(get_db)):
    row = await db.get(ComfyRow, row_id)
    if not row:
        raise HTTPException(404, "Row not found")
    if body.values is not None:
        await _refuse_during_rewrite(db, row.plan_id)
        _mark_manual_if_prompt_changed(
            row, _prompt_alias(await _get_plan(db, row.plan_id)), row.values or {}, body.values
        )
        row.values = dict(body.values)
        # Edited values invalidate a previous result; keep image links for reference.
        if row.status in ("completed", "failed"):
            row.status = "pending"
            row.error_msg = None
            row.prompt_id = None
    # A folder edit holds the plan lock from its checks to its commit: an unlink clears
    # `leaf_id`, which Apply counts, and the run guard must not race `_start_run`.
    lock = _plan_lock(row.plan_id) if body.subfolder is not None else contextlib.nullcontext()
    async with lock:
        if body.subfolder is not None:
            # Deliberately NOT a reset, unlike a `values` edit: a folder change does not
            # change the image that would be produced, only where the next one is filed.
            # Resetting would make the next run regenerate an image that is already correct.
            # Placed after the `values` branch so a combined PATCH still resets.
            new_folder = normalize_subfolder(body.subfolder)
            if new_folder != (row.subfolder or ""):
                await _refuse_folder_change_during_run(db, row.plan_id)
                linked_ids = await _current_leaf_ids(db, row.plan_id)
                if row.leaf_id in linked_ids:
                    if body.linked == "refuse":
                        raise HTTPException(409, _linked_refusal(1))
                    if body.linked == "unlink":
                        # A paused or running automated run would read the leaf short
                        # on its next pass and queue refills; Apply refuses it too.
                        await _refuse_live_run(db, row.plan_id)
                        row.subfolder = new_folder
                        row.leaf_id = None
                    # "skip": leave the row where it is.
                else:
                    row.subfolder = new_folder
        if body.sort_order is not None:
            row.sort_order = body.sort_order
        await db.commit()
    return _row_out(row)


@router.post("/plans/{plan_id}/rows/delete")
async def delete_rows(plan_id: str, body: RowIdsRequest, db: AsyncSession = Depends(get_db)):
    """Refused whenever a folder write is (`_plan_write_guard`): a live run, prompt or
    rewrite job, or a running or paused automated Run. A run holds the rows it loaded at
    start and commits `status` on each in turn, so deleting one under it fails the job."""
    await _get_plan(db, plan_id)
    async with _plan_write_guard(db, plan_id):
        rows: list[ComfyRow] = []
        for chunk in chunked(list(dict.fromkeys(body.row_ids))):
            rows.extend((await db.execute(
                select(ComfyRow).where(ComfyRow.plan_id == plan_id, ComfyRow.id.in_(chunk))
            )).scalars().all())
        for r in rows:
            await db.delete(r)
        await db.commit()
    return {"deleted": len(rows)}


@router.post("/plans/{plan_id}/rows/reorder", status_code=204)
async def reorder_rows(plan_id: str, body: RowIdsRequest, db: AsyncSession = Depends(get_db)):
    await _get_plan(db, plan_id)
    rows = (
        await db.execute(select(ComfyRow).where(ComfyRow.plan_id == plan_id))
    ).scalars().all()
    by_id = {r.id: r for r in rows}
    if set(body.row_ids) != set(by_id):
        raise HTTPException(400, "row_ids must contain exactly the plan's row ids")
    for i, rid in enumerate(body.row_ids):
        by_id[rid].sort_order = i
    await db.commit()


@router.post("/plans/{plan_id}/rows/place")
async def place_rows_endpoint(plan_id: str, body: RowPlaceRequest, db: AsyncSession = Depends(get_db)):
    """Move rows to a spot in the run order, optionally re-filing them, in one step: the
    drag between rows and the row menu's Move up/down (M6 §8c). The server computes the
    whole order, unlike `rows/reorder`, whose full id list goes stale the moment another
    tab adds a row.

    A folder change takes `set_rows_subfolder`'s rules — the run guard, and `linked` for
    rows the blueprint counts; a skipped row neither moves folder nor changes place. The
    plan lock is taken once; never nest `_plan_write_guard` in it (not re-entrant).
    """
    await _get_plan(db, plan_id)
    subfolder = normalize_subfolder(body.subfolder) if body.subfolder is not None else None
    wanted = list(dict.fromkeys(body.row_ids))
    async with _plan_lock(plan_id):
        rows = (await db.execute(
            select(ComfyRow).where(ComfyRow.plan_id == plan_id)
            .order_by(ComfyRow.sort_order, ComfyRow.created_at)
        )).scalars().all()
        by_id = {r.id: r for r in rows}
        if any(i not in by_id for i in wanted):
            raise HTTPException(400, "row_ids must belong to this plan")
        if body.anchor_row_id is not None:
            if body.anchor_row_id not in by_id:
                raise HTTPException(400, "anchor_row_id must belong to this plan")
            if body.anchor_row_id in wanted:
                raise HTTPException(400, "The anchor row cannot be one of the rows being placed")
        moving = wanted
        unlinked = skipped = 0
        if subfolder is not None:
            changing = [by_id[i] for i in wanted if (by_id[i].subfolder or "") != subfolder]
            if changing:
                await _refuse_folder_change_during_run(db, plan_id)
                linked_ids = await _current_leaf_ids(db, plan_id)
                n_linked = sum(1 for r in changing if r.leaf_id in linked_ids)
                if n_linked and body.linked == "refuse":
                    raise HTTPException(409, _linked_refusal(n_linked))
                if n_linked and body.linked == "unlink":
                    await _refuse_live_run(db, plan_id)
                skip: set[str] = set()
                for r in changing:
                    if r.leaf_id in linked_ids:
                        if body.linked == "skip":
                            skip.add(r.id)
                            continue
                        r.leaf_id = None
                        unlinked += 1
                    r.subfolder = subfolder
                skipped = len(skip)
                moving = [i for i in wanted if i not in skip]
        end_after = None
        if body.anchor_row_id is None and subfolder is not None:
            mv = set(moving)
            in_target = [r.id for r in rows if (r.subfolder or "") == subfolder and r.id not in mv]
            end_after = in_target[-1] if in_target else None
        order = place_rows([r.id for r in rows], moving, body.anchor_row_id, body.position, end_after)
        for i, rid in enumerate(order):
            by_id[rid].sort_order = i
        await db.commit()
    return {"placed": len(moving), "unlinked": unlinked, "skipped": skipped}


_SOURCE_LIVE_MSG = "The source plan has a run or prompt job live — move its rows when it finishes"


@router.post("/plans/{plan_id}/rows/copy")
async def copy_rows(plan_id: str, body: RowCopyRequest, db: AsyncSession = Depends(get_db)):
    """Copy (or move) rows from another plan, in any dataset, into this one (M6 §8c,
    ruling 3: a drop on a plan copies, Shift moves).

    Each new row carries what still means something in the target:
    - the source's **effective** prompt (row → run default → template), under the
      target's prompt alias — the two plans may name their prompt pins differently;
    - every other value whose alias is a **per-row** pin in the target. Not a run-default
      pin: `patch_workflow` applies any alias, so a carried value would silently override
      that pin's default with no column to show it;
    - the row's folder, unless `subfolder` overrides it.
    It starts pending, with no `leaf_id` (the target's blueprint never made it) and no
    `prompt_origin` (NULL is hand-added, like `rows/bulk`). A row whose effective prompt
    is empty is skipped, and a move leaves it in the source.

    A move also deletes the source rows, so it takes the source's folder-write checks
    inline: no automated run, no row job, no running row, and `linked` for rows the
    source's blueprint counts. Either way the **target** refuses while it has a running or
    paused automated Run, like Apply and `rows/bulk`; copying *from* such a plan is fine.
    Each plan's lock is taken once, in id order: `asyncio.Lock` is not re-entrant.
    """
    if body.source_plan_id == plan_id:
        raise HTTPException(400, "Those rows are already in this plan")
    target = await _get_plan(db, plan_id)
    source = await _get_plan(db, body.source_plan_id)
    target_prompt = _prompt_alias(target)
    if not target_prompt:
        raise HTTPException(400, NO_PROMPT_PIN_MSG)
    subfolder = normalize_subfolder(body.subfolder) if body.subfolder is not None else None
    carried = {
        p["alias"] for p in (target.pinned_params or []) if p.get("per_row")
    } - {target_prompt, _prompt_alias(source)}
    first, second = sorted((plan_id, source.id))
    async with _plan_lock(first), _plan_lock(second):
        wanted = list(dict.fromkeys(body.row_ids))
        rows: list[ComfyRow] = []
        for chunk in chunked(wanted):
            rows.extend((await db.execute(
                select(ComfyRow).where(ComfyRow.plan_id == source.id, ComfyRow.id.in_(chunk))
            )).scalars().all())
        if len(rows) != len(wanted):
            raise HTTPException(400, "row_ids must belong to the source plan")
        rows.sort(key=lambda r: (r.sort_order, r.created_at))
        await _refuse_live_run(db, target.id)
        skipped_linked = skipped_no_prompt = unlinked = 0
        linked_moved: set[str] = set()
        if body.move:
            await _refuse_live_run(db, source.id)
            if await _plan_job_active(db, source.id, _ROW_JOB_TYPES):
                raise HTTPException(409, _SOURCE_LIVE_MSG)
            if any(r.status == "running" for r in rows):
                raise HTTPException(409, "A running row cannot be moved")
            linked_ids = await _current_leaf_ids(db, source.id)
            n_linked = sum(1 for r in rows if r.leaf_id in linked_ids)
            if n_linked and body.linked == "refuse":
                raise HTTPException(409, _linked_refusal(n_linked))
            if body.linked == "skip":
                skipped_linked = n_linked
                rows = [r for r in rows if r.leaf_id not in linked_ids]
            else:
                linked_moved = {r.id for r in rows if r.leaf_id in linked_ids}
        workflow = source.workflow_json or {}
        pinned = source.pinned_params or []
        order = await _next_sort_order(db, plan_id)
        done = 0
        for r in rows:
            prompt = (effective_prompt(workflow, pinned, r.values or {}) or "").strip()
            if not prompt:
                skipped_no_prompt += 1
                continue
            values = {a: copy.deepcopy(v) for a, v in (r.values or {}).items() if a in carried}
            values[target_prompt] = prompt
            db.add(ComfyRow(
                plan_id=plan_id, sort_order=order + done,
                subfolder=subfolder if subfolder is not None else (r.subfolder or ""),
                values=values,
            ))
            done += 1
            if body.move:
                if r.id in linked_moved:
                    unlinked += 1
                await db.delete(r)
        await db.commit()
    return {
        "moved" if body.move else "copied": done,
        "skipped": skipped_no_prompt + skipped_linked,
        "skipped_no_prompt": skipped_no_prompt,
        "skipped_linked": skipped_linked,
        "unlinked": unlinked,
    }


@router.post("/plans/{plan_id}/rows/set-value")
async def set_value_all_rows(plan_id: str, body: SetValueRequest, db: AsyncSession = Depends(get_db)):
    """Set (or clear) one pinned parameter's value on every row of the plan.

    Same semantics as editing a cell via PATCH /rows/{id}: completed/failed rows
    whose values change reset to pending (image links are kept).
    """
    plan = await _get_plan(db, plan_id)
    aliases = {p["alias"] for p in (plan.pinned_params or [])}
    if body.alias not in aliases:
        raise HTTPException(400, f"No pinned parameter with alias {body.alias!r}")
    await _refuse_during_rewrite(db, plan_id)
    clear = body.value in (None, "")
    prompt_alias = _prompt_alias(plan)
    rows = (
        await db.execute(select(ComfyRow).where(ComfyRow.plan_id == plan_id))
    ).scalars().all()
    updated = 0
    for r in rows:
        vals = dict(r.values or {})
        if clear:
            if body.alias not in vals:
                continue
            del vals[body.alias]
        else:
            if vals.get(body.alias) == body.value:
                continue
            vals[body.alias] = body.value
        _mark_manual_if_prompt_changed(r, prompt_alias, r.values or {}, vals)
        r.values = vals
        if r.status in ("completed", "failed"):
            r.status = "pending"
            r.error_msg = None
            r.prompt_id = None
        updated += 1
    await db.commit()
    return {"updated": updated}


@router.post("/plans/{plan_id}/rows/set-subfolder")
async def set_rows_subfolder(
    plan_id: str, body: SetSubfolderRequest, db: AsyncSession = Depends(get_db)
):
    """Set the destination folder on a selection of rows (or every row).

    Deliberately its own endpoint rather than a branch inside `set_value_all_rows`:
    that one is hard-gated on the plan's pinned aliases and resets any row it
    changes, and a folder is neither a pinned parameter nor a reason to regenerate.

    Completed rows keep their images and their status — see the carve-out in
    `update_row`. Nothing is declared on the dataset here: an edit is plan intent,
    and declaring on every commit would fill `Dataset.declared_subfolders` with
    typos. Declaration happens once, at run start.
    """
    await _get_plan(db, plan_id)
    subfolder = normalize_subfolder(body.subfolder)
    stmt = select(ComfyRow).where(ComfyRow.plan_id == plan_id)
    # The plan lock for every mode, not only unlink: the run guard below must not race
    # `_start_run`, which takes it too.
    async with _plan_lock(plan_id):
        if body.row_ids is not None:
            rows = []
            for chunk in chunked(list(dict.fromkeys(body.row_ids))):
                rows.extend((await db.execute(stmt.where(ComfyRow.id.in_(chunk)))).scalars().all())
        else:
            rows = (await db.execute(stmt)).scalars().all()
        linked_ids = await _current_leaf_ids(db, plan_id)
        changing = [r for r in rows if (r.subfolder or "") != subfolder]
        if changing:
            await _refuse_folder_change_during_run(db, plan_id)
        n_linked = sum(1 for r in changing if r.leaf_id in linked_ids)
        if n_linked and body.linked == "refuse":
            raise HTTPException(409, _linked_refusal(n_linked))
        if n_linked and body.linked == "unlink":
            # As in update_row: a live automated run would refill the leaves this empties.
            await _refuse_live_run(db, plan_id)
        updated = 0
        for r in changing:
            if r.leaf_id in linked_ids:
                if body.linked == "skip":
                    continue
                r.leaf_id = None  # "unlink"
            r.subfolder = subfolder
            updated += 1
        await db.commit()
    return {"updated": updated}


async def _check_daily_billed_budget(db: AsyncSession, provider) -> str | None:
    """Return an explanation when `provider` is billed and today's billed token total
    has reached `analyst_daily_budget_tokens`; otherwise None."""
    from backend.schemas.openai_provider import provider_is_billed
    from backend.services import chat_runner

    if not provider_is_billed(provider):
        return None
    thresholds = await get_thresholds(db)
    budget = int(thresholds.analyst_daily_budget_tokens)
    used = await chat_runner.billed_used(db)
    if used >= budget:
        return (
            f"Daily billed token budget reached ({used:,} / {budget:,} tokens). "
            "Raise the daily budget in Settings → Analyst, switch to a local provider, "
            "or try again tomorrow."
        )
    return None


async def _check_daily_billed_budget_fresh(provider) -> str | None:
    """Fresh-session wrapper around `_check_daily_billed_budget` for mid-job checks."""
    from backend.database import AsyncSessionLocal
    from backend.schemas.openai_provider import provider_is_billed

    if not provider_is_billed(provider):
        return None
    async with AsyncSessionLocal() as s:
        return await _check_daily_billed_budget(s, provider)


@router.post("/generate-prompts")
async def generate_prompts_endpoint(body: GeneratePromptsRequest, db: AsyncSession = Depends(get_db)):
    """One LLM batch call → {prompts}. The client loops for 'generate until N'."""
    from backend.ml.prompt_generator import generate_prompts
    from backend.models.openai_provider import OpenAIProvider
    from backend.schemas.openai_provider import provider_is_billed

    provider = await db.get(OpenAIProvider, body.provider_id)
    if not provider:
        raise HTTPException(404, "Provider not found")
    model_name = body.model_name.strip() or provider.default_model
    if not model_name:
        raise HTTPException(400, "No model given and the provider has no default model")
    budget_err = await _check_daily_billed_budget(db, provider)
    if budget_err:
        raise HTTPException(409, budget_err)
    from backend.services import llm_limiter, llm_server

    gpu_busy = await llm_server.active_exclusive_gpu_reason_if_enabled(provider.base_url, db)
    if gpu_busy is not None:
        raise HTTPException(
            409,
            f"{provider.name} is temporarily unloaded while {gpu_busy} is using the GPU. "
            "Wait for it to finish, or choose another provider.",
        )
    billed = provider_is_billed(provider)
    try:
        await llm_server.prepare_gpu_for_local_llm(provider.base_url)
        parsed = await generate_prompts(
            base_url=provider.base_url,
            api_key=provider.api_key,
            model_name=model_name,
            instruction=body.instruction,
            system_instructions=body.system_instructions,
            batch_size=body.batch_size,
            existing=body.existing,
            temperature=body.temperature,
            max_tokens=provider.max_tokens,
            timeout_s=provider.timeout_s,
            provider_id=provider.id,
            max_concurrent=provider.max_concurrent,
            priority=llm_limiter.INTERACTIVE,
            billed=billed,
            record_usage=True,
            usage_source="batch_job",
            job_id=None,
        )
    except Exception as e:
        raise HTTPException(502, f"Prompt generation failed: {e}")
    return {"prompts": parsed.prompts, "model": model_name}


@router.post("/plans/{plan_id}/generate-prompts")
async def generate_prompts_job(
    plan_id: str, body: GeneratePromptsJobRequest, db: AsyncSession = Depends(get_db)
):
    """Background 'generate until N': loop LLM batches, inserting rows per batch.

    Durable counterpart of POST /comfy/generate-prompts. Because rows are
    committed as each batch lands, closing the modal (or navigating away, or a
    Stop) never discards LLM calls already paid for. Runs on the shared
    job_queue, so it serialises behind captioning/ComfyUI runs — see
    docs/dev/comfyui/prompts.md.

    Everything that could fail predictably is checked here rather than minutes
    later inside the job.
    """
    from backend.models.openai_provider import OpenAIProvider

    plan = await _get_plan(db, plan_id)
    if not _prompt_alias(plan):
        # Without this you could burn a full generation run and then be unable
        # to insert a single row.
        raise HTTPException(400, NO_PROMPT_PIN_MSG)

    provider = await db.get(OpenAIProvider, body.provider_id)
    if not provider:
        raise HTTPException(404, "Provider not found")
    if not (body.model_name.strip() or provider.default_model):
        raise HTTPException(400, "No model given and the provider has no default model")
    budget_err = await _check_daily_billed_budget(db, provider)
    if budget_err:
        raise HTTPException(409, budget_err)

    # One prompt-generation job at a time per plan (mirrors the run guard).
    # Held to the job's commit, like the run's guard, against a blueprint Apply.
    async with _plan_lock(plan_id):
        if await _plan_job_active(db, plan_id, ("comfy_prompts",)):
            raise HTTPException(409, "A prompt-generation job for this plan is already queued or running")
        if await _plan_job_active(db, plan_id, ("comfy_rewrite",)):
            raise HTTPException(409, "A prompt rewrite for this plan is queued or running — wait for it to finish")

        existing_count = len(_plan_prompt_texts(plan, await _plan_rows(db, plan_id)))
        if existing_count >= body.target_count:
            raise HTTPException(
                400,
                f"The plan already holds {existing_count} prompt{'s' if existing_count != 1 else ''} — "
                f"raise the target above that to generate more",
            )
        to_generate = body.target_count - existing_count

        # plan_id is a path param, so model_dump() omits it — but the 409 guard above
        # reads config["plan_id"], so inject it explicitly.
        config = body.model_dump()
        config["plan_id"] = plan_id
        auto_label = f"Prompts: {plan.name} — {to_generate} more (to {body.target_count})"
        job = BackgroundJob(
            job_type="comfy_prompts",
            label=body.label or auto_label,
            dataset_id=plan.dataset_id,
            total_items=to_generate,
            config=config,
        )
        db.add(job)
        await db.commit()

    dataset_id = plan.dataset_id
    provider_id = body.provider_id
    requested_model = body.model_name.strip()
    instruction = body.instruction
    system_instructions = body.system_instructions
    batch_size = body.batch_size
    temperature = body.temperature
    target_count = body.target_count
    use_existing_context = body.use_existing_context

    async def _run(job_id: str) -> None:
        from backend.database import AsyncSessionLocal
        from backend.ml.prompt_generator import generate_prompts
        from backend.models.openai_provider import OpenAIProvider as Provider
        from backend.workers.progress import broadcaster

        async with AsyncSessionLocal() as session:
            # Re-check on dequeue: the plan, its prompt pin and the provider can
            # all change while the job waits behind others in the queue. Raise
            # rather than return — a silent return is reported as success.
            plan_row = await session.get(ComfyPlan, plan_id)
            if not plan_row:
                raise RuntimeError("The plan was deleted before this job started")
            alias = _prompt_alias(plan_row)
            if not alias:
                raise RuntimeError("The plan's prompt pin was removed before this job started")
            prov = await session.get(Provider, provider_id)
            if not prov:
                raise RuntimeError("The LLM provider was deleted before this job started")
            model_name = requested_model or prov.default_model
            if not model_name:
                raise RuntimeError("The provider no longer has a default model")

            existing = [t for _, t in _plan_prompt_texts(plan_row, await _plan_rows(session, plan_id))]
            total = target_count - len(existing)
            if total <= 0:
                # Rows were added while the job waited in the queue. Fail loudly
                # rather than "complete" having created nothing.
                raise RuntimeError(
                    f"The plan already holds {len(existing)} prompts (target was {target_count}) — "
                    f"nothing to generate"
                )
            # Dedupe covers existing rows AND everything generated this run — the
            # old client-side loop only deduped against the review textarea.
            seen = {t.strip().lower() for t in existing}
            generated: list[str] = []
            created = 0
            filtered_total = 0
            calls = 0
            stop_reason = "target"
            error_note = ""
            # Every iteration is a paid call and duplicates are dropped, so a
            # model trickling near-duplicates must not loop forever.
            max_calls = max(12, math.ceil(total / batch_size) * 3)

            async def _emit(done: int, message: str) -> None:
                await broadcaster.emit(job_id, {
                    "type": "progress",
                    "job_id": job_id,
                    "job_type": "comfy_prompts",
                    "status": "running",
                    "done": done,
                    "total": total,
                    "percent": round(done / total * 100, 1) if total else 100.0,
                    "message": message,
                    "dataset_id": dataset_id,
                    # plan_id/requested ride the running events only; the
                    # worker's terminal event carries neither, but jobStore
                    # merges by job id so they persist client-side.
                    "plan_id": plan_id,
                    "requested": total,
                })

            # Emitted BEFORE the first call, which can take the provider's whole
            # configured timeout (default 300 s): this is the
            # first event carrying plan_id, and TopBar's invalidation needs it.
            await _emit(0, f"Generating prompts (0/{total})")
            from backend.schemas.openai_provider import provider_is_billed
            from backend.services import llm_limiter, llm_server

            billed = provider_is_billed(prov)
            await llm_server.prepare_gpu_for_local_llm(prov.base_url)

            while created < total and calls < max_calls:
                if job_queue.cancel_requested(job_id):
                    stop_reason = "cancelled"
                    break
                budget_err = await _check_daily_billed_budget_fresh(prov)
                if budget_err:
                    stop_reason = "daily_budget"
                    error_note = budget_err
                    break
                calls += 1
                context = (existing if use_existing_context else []) + generated
                try:
                    parsed = await generate_prompts(
                        base_url=prov.base_url,
                        api_key=prov.api_key,
                        model_name=model_name,
                        instruction=instruction,
                        system_instructions=system_instructions,
                        batch_size=batch_size,
                        existing=context,
                        temperature=temperature,
                        max_tokens=prov.max_tokens,
                        timeout_s=prov.timeout_s,
                        provider_id=prov.id,
                        max_concurrent=prov.max_concurrent,
                        priority=llm_limiter.BACKGROUND,
                        stop=lambda: job_queue.cancel_requested(job_id),
                        billed=billed,
                        record_usage=True,
                        usage_source="batch_job",
                        job_id=job_id,
                    )
                except llm_limiter.SlotSkipped:
                    calls -= 1
                    stop_reason = "cancelled"
                    break
                except Exception as e:
                    # Rows already committed are real. Discarding them because
                    # call 8 of 10 timed out is the worse error.
                    if created:
                        logger.warning("comfy_prompts: stopping after provider error", exc_info=True)
                        stop_reason = "provider_error"
                        error_note = str(e)
                        break
                    raise RuntimeError(f"Prompt generation failed: {e}")

                filtered_total += parsed.filtered
                new: list[str] = []
                for p in parsed.prompts:
                    text = p.strip()
                    key = text.lower()
                    if not key or key in seen:
                        continue
                    seen.add(key)
                    new.append(text)
                    if created + len(new) >= total:
                        break  # don't overshoot the target within a batch
                if not new:
                    stop_reason = "no_new"
                    break

                order = await _next_sort_order(session, plan_id)
                for i, text in enumerate(new):
                    session.add(ComfyRow(plan_id=plan_id, sort_order=order + i, values={alias: text}))
                generated.extend(new)
                created += len(new)
                await session.commit()
                await _emit(created, f"Generated {created}/{total} prompts")

                # A Stop arriving during an LLM call still yields prompts that
                # were paid for, so check again after committing them. Guarded on
                # created < total because only a cancel that actually cut the run
                # short is a cancel: reaching the target on the same iteration a
                # Stop lands is a completed job, and the loop condition ends it
                # either way — this keeps the reported outcome honest.
                if created < total and job_queue.cancel_requested(job_id):
                    stop_reason = "cancelled"
                    break

            if created < total and stop_reason == "target":
                stop_reason = "call_cap"

            job_row = await session.get(BackgroundJob, job_id)
            if job_row:
                result_data = {
                    "created": created,
                    "requested": total,
                    "filtered": filtered_total,
                    "calls": calls,
                    "stop_reason": stop_reason,
                    "plan_id": plan_id,
                }
                if error_note:
                    result_data["error"] = error_note
                job_row.result_data = result_data
                # The worker re-reads total_items after _run and emits it as both
                # done and total; leaving it at the request would render 20/20
                # for a run that made 7. The shortfall lives in result_data.
                job_row.total_items = created
            await session.commit()

            # Commit first, THEN raise: a plain return here would let the worker
            # overwrite the user's cancel with "completed".
            if stop_reason == "cancelled":
                job_queue.raise_if_cancelled(job_id)

            if created == 0:
                # PM-004: "_run returned without raising" is a proxy for
                # "prompts were generated" — generate_prompts returns [] without
                # raising when the model emits unparseable prose. Report the
                # actual state, and keep the prefix identical to the sync path's
                # 502 so both read the same.
                reasons = {
                    "no_new": "the model returned no new prompts — try rephrasing the request "
                              "or lowering the temperature",
                    "call_cap": f"the model kept returning duplicates ({calls} calls, no new prompts)",
                    "provider_error": error_note,
                    "daily_budget": error_note,
                }
                raise RuntimeError(
                    f"Prompt generation failed: {reasons.get(stop_reason) or 'no prompts were generated'}"
                )

    await job_queue.enqueue(job, _run)
    return {"job_id": job.id, "total": to_generate}


@router.post("/plans/{plan_id}/rows/bulk-edit")
async def bulk_edit_rows(plan_id: str, body: RowsBulkEditRequest, db: AsyncSession = Depends(get_db)):
    """Bulk text operation on the prompt column (mirrors caption bulk-edit semantics).

    The base text per row is its effective prompt (row value → run default →
    template); the result is written into the row's values, and changed
    completed/failed rows reset to pending. Returns {affected, skipped}.
    """
    if body.operation not in BULK_EDIT_OPS:
        raise HTTPException(400, f"operation must be one of {BULK_EDIT_OPS}")
    plan = await _get_plan(db, plan_id)
    pinned = plan.pinned_params or []
    prompt_alias = _prompt_alias(plan)
    if not prompt_alias:
        raise HTTPException(400, NO_PROMPT_PIN_MSG)
    await _refuse_during_rewrite(db, plan_id)
    workflow = plan.workflow_json or {}

    stmt = select(ComfyRow).where(ComfyRow.plan_id == plan_id)
    if body.row_ids is not None:
        rows = []
        for chunk in chunked(list(dict.fromkeys(body.row_ids))):
            rows.extend((await db.execute(stmt.where(ComfyRow.id.in_(chunk)))).scalars().all())
    else:
        rows = (await db.execute(stmt)).scalars().all()

    if body.use_regex:
        try:
            pattern = compile_user_regex(body.text)
        except regex_error as e:
            raise HTTPException(400, f"Invalid regex: {e}")

    bases = [(row, effective_prompt(workflow, pinned, row.values or {}) or "") for row in rows]

    def _transform() -> list[tuple[ComfyRow, str, str]]:
        # One deadline for the whole batch, enforced inside the regex engine.
        deadline = time.monotonic() + REGEX_TIMEOUT_SECONDS
        out = []
        for row, base in bases:
            if body.operation == "prepend":
                new = body.text + base
            elif body.operation == "append":
                new = base + body.text
            elif not base:
                continue  # remove/find_replace skip empty prompts
            elif body.use_regex:
                repl = "" if body.operation == "remove" else body.replacement
                new = regex_sub_deadline(pattern, repl, base, deadline)
            else:
                repl = "" if body.operation == "remove" else body.replacement
                new = base.replace(body.text, repl)
            out.append((row, base, new))
        return out

    # Offload so a long batch doesn't stall the event loop; `regex` releases the GIL
    # during matching, so this genuinely runs concurrently and the deadline is real.
    try:
        transformed = await asyncio.get_running_loop().run_in_executor(None, _transform)
    except regex_error as e:
        # A bad replacement template (`\9`) compiles with the pattern but fails on
        # the first match. _transform writes nothing, so a 400 leaves every row as is.
        raise HTTPException(400, f"Invalid regex: {e}")
    except TimeoutError:
        raise HTTPException(408, "Regex evaluation timed out")

    affected = 0
    for row, base, new in transformed:
        if new == base:
            continue  # no-op (e.g. find/replace with no match) — don't touch the row
        vals = dict(row.values or {})
        vals[prompt_alias] = new
        row.values = vals
        row.prompt_origin = blueprint_rewrite.ORIGIN_MANUAL
        if row.status in ("completed", "failed"):
            row.status = "pending"
            row.error_msg = None
            row.prompt_id = None
        affected += 1
    await db.commit()
    return {"affected": affected, "skipped": len(rows) - affected}


@router.post("/plans/{plan_id}/rows/reset")
async def reset_rows(plan_id: str, body: RowResetRequest, db: AsyncSession = Depends(get_db)):
    await _get_plan(db, plan_id)
    stmt = select(ComfyRow).where(ComfyRow.plan_id == plan_id, ComfyRow.status == "failed")
    if body.row_ids:
        rows = []
        for chunk in chunked(list(dict.fromkeys(body.row_ids))):
            rows.extend((await db.execute(stmt.where(ComfyRow.id.in_(chunk)))).scalars().all())
    else:
        rows = (await db.execute(stmt)).scalars().all()
    for r in rows:
        r.status = "pending"
        r.error_msg = None
        r.prompt_id = None
    await db.commit()
    return {"reset": len(rows)}


# ── Blueprint (structured generation) ─────────────────────────────────────────
# docs/dev/comfyui/structured.md. Expansion is inline, never a job: it is pure CPU plus
# one bulk insert under the row cap.

# Pydantic's names for the branches of `Scenario.combine`'s union, which appear in an
# error's location. Listed exactly: a pattern ("starts uppercase") would also drop a
# user's invalid key such as an axis named "Character", the very thing to report.
_UNION_BRANCH_TAGS = {"str", "constrained-str", "CombineItem"}


def _blueprint_out(bp) -> dict | None:
    if bp is None:
        return None
    return {"spec": bp.spec or {}, "seed": bp.seed, "brief": bp.brief, "draft": bp.draft, "updated_at": bp.updated_at}


@router.get("/plans/{plan_id}/blueprint")
async def get_blueprint(plan_id: str, db: AsyncSession = Depends(get_db)):
    await _get_plan(db, plan_id)
    return {"value": _blueprint_out(await blueprint_service.load_blueprint(db, plan_id))}


@router.put("/plans/{plan_id}/blueprint")
async def put_blueprint(plan_id: str, body: BlueprintPut, db: AsyncSession = Depends(get_db)):
    """Save the spec as the user edits it. Writes no rows; Apply does that."""
    plan = await _get_plan(db, plan_id)
    # Under the plan lock: a plan's first save and an Apply would otherwise both see
    # no blueprint, both create one, and the second would hit its unique index.
    async with _plan_lock(plan_id):
        bp = await blueprint_service.save_spec(db, plan, body.spec, body.seed)
        await db.commit()
    return {"value": _blueprint_out(bp)}


@router.post("/plans/{plan_id}/blueprint/preview")
async def preview_blueprint(plan_id: str, body: BlueprintPreviewRequest, db: AsyncSession = Depends(get_db)):
    """What Apply would do with this spec. Reads the spec from the body, not the saved
    row, so the live preview follows edits that have not been saved yet."""
    plan = await _get_plan(db, plan_id)
    return await blueprint_service.preview(db, plan, body.spec, body.seed, allow_over_cap=body.allow_over_cap)


async def _refuse_live_run(db: AsyncSession, plan_id: str) -> None:
    """409 while an automated run on this plan is running or paused (M6 §5).

    A manual Apply or Top up between its passes would add rows the run then counts as
    its own, or file them outside its budget. A rewrite stays allowed: a run paused on
    rows waiting for one sends the user here to run it.
    """
    from backend.models import Run

    live = (await db.execute(
        select(Run.id).where(Run.plan_id == plan_id, Run.status.in_(("running", "paused"))).limit(1)
    )).first()
    if live is not None:
        raise HTTPException(409, "An automated run on this plan is running or paused — finish or cancel it on the Runs page first")


@router.post("/plans/{plan_id}/blueprint/apply")
async def apply_blueprint(plan_id: str, body: BlueprintApplyRequest, db: AsyncSession = Depends(get_db)):
    plan = await _get_plan(db, plan_id)
    alias = _prompt_alias(plan)
    if not alias:
        raise HTTPException(400, NO_PROMPT_PIN_MSG)
    async with _plan_lock(plan_id):
        # Inside the lock: a run starting between a check outside it and the lock
        # would otherwise find rows added under it.
        await _refuse_live_run(db, plan_id)
        # A run loaded its rows at start and must not lose pending ones to the orphan
        # delete; a prompt job seeds its dedupe set once. Neither may overlap an Apply.
        if await _plan_job_active(db, plan_id, _ROW_JOB_TYPES):
            raise HTTPException(409, "A run, prompt-generation or rewrite job for this plan is queued or running — wait for it to finish")
        try:
            return await blueprint_service.apply(
                db, plan, body.spec, body.seed,
                prompt_alias=alias,
                start_order=await _next_sort_order(db, plan_id),
                confirm_total=body.confirm_total,
                allow_over_cap=body.allow_over_cap,
                delete_orphan_pending=body.delete_orphan_pending,
            )
        except blueprint_service.BlueprintInvalid as e:
            raise HTTPException(400, f"The blueprint has errors: {e}")
        except blueprint_service.OverCap as e:
            raise HTTPException(400, str(e))
        except blueprint_service.TotalChanged as e:
            raise HTTPException(409, str(e))


async def fill_blueprint(
    db: AsyncSession, plan: ComfyPlan, spec: BlueprintSpec, seed: int, *,
    prompt_alias: str, confirm_total: int | None, allow_over_cap: bool, delete_orphan_pending: bool,
    exclude_leaf_ids: frozenset[str] = frozenset(),
    run_rewrites: frozenset[str] = frozenset(),
) -> dict:
    """Top up's fill, without its run: Apply, then reset the blueprint's failed rows and
    list its pending ones. Top up and an automated run's `prompts` stage both call it.

    The caller holds the plan lock and has checked that no `_ROW_JOB_TYPES` job is
    live. Rows a rewrite-enabled scenario has not had rewritten yet would run as
    template text, so when there are any it stops after Apply: nothing is reset and
    `pending` is empty. Returns `{created, reset, deleted_rows, awaiting_rewrite,
    pending}`, raising the HTTPExceptions Apply's errors always mapped to.

    An automated run passes the scenarios it rewrites itself as `run_rewrites`, so
    their rows do not stop the fill, and the leaves it abandoned as
    `exclude_leaf_ids`, which get no rows and are not listed (M6 §5).
    """
    try:
        applied = await blueprint_service.apply(
            db, plan, spec, seed,
            prompt_alias=prompt_alias,
            start_order=await _next_sort_order(db, plan.id),
            confirm_total=confirm_total,
            allow_over_cap=allow_over_cap,
            delete_orphan_pending=delete_orphan_pending,
            exclude_leaf_ids=exclude_leaf_ids,
        )
    except blueprint_service.BlueprintInvalid as e:
        raise HTTPException(400, f"The blueprint has errors: {e}")
    except blueprint_service.OverCap as e:
        raise HTTPException(400, str(e))
    except blueprint_service.TotalChanged as e:
        raise HTTPException(409, str(e))
    out = {"created": applied["created"], "reset": 0, "deleted_rows": applied["deleted_rows"], "awaiting_rewrite": 0, "pending": []}
    awaiting = await blueprint_rewrite.count_awaiting(db, plan.id, prompt_alias, skip_scenarios=run_rewrites)
    if awaiting:
        return {**out, "awaiting_rewrite": awaiting}
    reset, pending = await blueprint_service.prepare_top_up(db, plan, exclude_leaf_ids=exclude_leaf_ids)
    return {**out, "reset": reset, "pending": pending}


@router.post("/plans/{plan_id}/blueprint/top-up")
async def top_up_blueprint(plan_id: str, body: BlueprintTopUpRequest, db: AsyncSession = Depends(get_db)):
    """Fill every folder that came up short: Apply, reset the blueprint's failed rows,
    and run its pending ones.

    Targets are absolute, so pressing it again once the folders are full adds nothing
    and queues nothing (`job_id: null`). The spec comes from the body, as for Apply, so
    what runs is what the preview showed (docs/dev/comfyui/structured.md § Top up).
    """
    plan = await _get_plan(db, plan_id)
    alias = _prompt_alias(plan)
    if not alias:
        raise HTTPException(400, NO_PROMPT_PIN_MSG)
    # Before anything is written: a missing ComfyUI URL or a `..` base folder must not
    # leave rows added for a run that is then refused.
    await _run_preflight(db, plan)
    normalize_subfolder(body.subfolder)
    # One lock from the 409 check to the run's commit. Released in between, a second
    # press queued on the lock would pass the check (no job yet), add nothing, and then
    # hit the run's 409 — an error toast over a run that did start.
    async with _plan_lock(plan_id):
        await _refuse_live_run(db, plan_id)
        if await _plan_job_active(db, plan_id, _ROW_JOB_TYPES):
            raise HTTPException(409, "A run, prompt-generation or rewrite job for this plan is queued or running — wait for it to finish")
        out = await fill_blueprint(
            db, plan, body.spec, body.seed,
            prompt_alias=alias,
            confirm_total=body.confirm_total,
            allow_over_cap=body.allow_over_cap,
            delete_orphan_pending=body.delete_orphan_pending,
        )
        pending = out.pop("pending")
        out.update({"job_id": None, "total": 0})
        if not pending:
            return out
        try:
            run = await _start_run(db, RunRequest(
                plan_id=plan_id, row_ids=pending, subfolder=body.subfolder,
                set_caption=body.set_caption,
                label=body.label or f"ComfyUI top up: {plan.name} — {len(pending)} row{'s' if len(pending) != 1 else ''}",
            ), hold_lock=False)
        except HTTPException as e:
            # The fill is committed: say so, or the error reads as "nothing happened".
            raise HTTPException(
                e.status_code,
                f"Applied: {out['created']} row{'s' if out['created'] != 1 else ''} added, "
                f"{out['reset']} reset. Could not start the run: {e.detail}",
            ) from e
    return {**out, "job_id": run["job_id"], "total": run["total"]}


@router.delete("/plans/{plan_id}/blueprint/draft", status_code=204)
async def discard_blueprint_draft(plan_id: str, db: AsyncSession = Depends(get_db)):
    """Clear the outline call's draft: after *Use it* (the client has saved it as the
    spec) or *Discard*. Idempotent."""
    await _get_plan(db, plan_id)
    async with _plan_lock(plan_id):
        bp = await blueprint_service.load_blueprint(db, plan_id)
        if bp is not None and bp.draft is not None:
            bp.draft = None
            await db.commit()


@router.post("/plans/{plan_id}/blueprint/outline")
async def outline_blueprint(plan_id: str, body: OutlineRequest, db: AsyncSession = Depends(get_db)):
    """One LLM call: a brief → a draft blueprint, saved on `blueprint.draft` for review.

    Its own job type, since it writes no rows: it never conflicts with a run or a
    prompt job, and the user reviews the draft before anything expands. The brief
    goes in the user message and is never written into the plan's saved
    instructions, which the user owns (docs/dev/comfyui/structured-llm.md § The outline call).
    """
    from backend.models.openai_provider import OpenAIProvider

    plan = await _get_plan(db, plan_id)
    provider = await db.get(OpenAIProvider, body.provider_id)
    if not provider:
        raise HTTPException(404, "Provider not found")
    if not (body.model_name.strip() or provider.default_model):
        raise HTTPException(400, "No model given and the provider has no default model")
    budget_err = await _check_daily_billed_budget(db, provider)
    if budget_err:
        raise HTTPException(409, budget_err)

    async with _plan_lock(plan_id):
        if await _plan_job_active(db, plan_id, ("comfy_outline",)):
            raise HTTPException(409, "A blueprint draft for this plan is already being written")
        config = body.model_dump()
        # A path param, so model_dump() omits it; the guard above and TopBar read it.
        config["plan_id"] = plan_id
        job = BackgroundJob(
            job_type="comfy_outline",
            label=body.label or f"Blueprint draft: {plan.name}",
            dataset_id=plan.dataset_id,
            total_items=1,
            config=config,
        )
        db.add(job)
        # The brief is kept now, not on success, so a failed draft never costs the
        # user a long brief they would have to retype.
        bp = await blueprint_service.load_blueprint(db, plan_id)
        if bp is None:
            bp = await blueprint_service.save_spec(db, plan, BlueprintSpec(), random.randrange(2**31))
        bp.brief = body.brief
        await db.commit()

    dataset_id = plan.dataset_id
    provider_id = body.provider_id
    requested_model = body.model_name.strip()
    brief = body.brief
    temperature = body.temperature

    async def _run(job_id: str) -> None:
        from backend.database import AsyncSessionLocal
        from backend.ml.prompt_generator import generate_outline
        from backend.models.openai_provider import OpenAIProvider as Provider
        from backend.workers.progress import broadcaster

        async with AsyncSessionLocal() as session:
            # Re-check on dequeue, and raise rather than return: a silent return
            # is reported as success.
            plan_row = await session.get(ComfyPlan, plan_id)
            if not plan_row:
                raise RuntimeError("The plan was deleted before this job started")
            prov = await session.get(Provider, provider_id)
            if not prov:
                raise RuntimeError("The LLM provider was deleted before this job started")
            model_name = requested_model or prov.default_model
            if not model_name:
                raise RuntimeError("The provider no longer has a default model")
            instructions = ((plan_row.gen_settings or {}).get("instructions") or "").strip()
            from backend.schemas.openai_provider import provider_is_billed

            billed = provider_is_billed(prov)
            budget_err = await _check_daily_billed_budget(session, prov)
            if budget_err:
                raise RuntimeError(f"Blueprint draft failed: {budget_err}")
            base_url, api_key = prov.base_url, prov.api_key
            max_tokens, timeout_s = prov.max_tokens, prov.timeout_s
            max_concurrent = prov.max_concurrent

        # Emitted before the call, which can take the provider's whole timeout: it is
        # the first event carrying plan_id, which TopBar's invalidation needs.
        await broadcaster.emit(job_id, {
            "type": "progress", "job_id": job_id, "job_type": "comfy_outline", "status": "running",
            "done": 0, "total": 1, "percent": 0.0, "message": "Drafting a blueprint…",
            "dataset_id": dataset_id, "plan_id": plan_id,
        })
        from backend.services import llm_limiter, llm_server

        await llm_server.prepare_gpu_for_local_llm(base_url)
        try:
            raw = await generate_outline(
                base_url=base_url, api_key=api_key, model_name=model_name, brief=brief,
                system_instructions=instructions, temperature=temperature,
                max_tokens=max_tokens, timeout_s=timeout_s,
                provider_id=provider_id, max_concurrent=max_concurrent,
                priority=llm_limiter.BACKGROUND,
                stop=lambda: job_queue.cancel_requested(job_id),
                billed=billed,
                record_usage=True,
                usage_source="batch_job",
                job_id=job_id,
            )
        except llm_limiter.SlotSkipped:
            job_queue.raise_if_cancelled(job_id)
            raise RuntimeError("Blueprint draft was cancelled")
        except Exception as e:
            raise RuntimeError(f"Blueprint draft failed: {e}") from e
        # Cancellation is polled after the call, the one slow step. A Stop pressed
        # during it must not save a draft and report "draft ready".
        job_queue.raise_if_cancelled(job_id)
        # Structural validation only: a draft with semantic errors (an unknown
        # placeholder, a duplicate folder) is still saved, and the review panel
        # shows its errors. One the schema cannot hold has nothing to review.
        try:
            spec = BlueprintSpec.model_validate(raw)
        except ValidationError as e:
            # A union field reports one error per branch; the deepest is the one that
            # names the real problem (`take`, not "should be a string"), and its branch
            # tags (`CombineItem`, `constrained-str`) mean nothing to a user.
            worst = max(e.errors(), key=lambda err: len(err["loc"]))
            where = ".".join(str(p) for p in worst["loc"] if p not in _UNION_BRANCH_TAGS)
            raise RuntimeError(f"Blueprint draft failed: the model's draft is malformed at {where}: {worst['msg']}") from e

        async with AsyncSessionLocal() as session:
            plan_row = await session.get(ComfyPlan, plan_id)
            if not plan_row:
                raise RuntimeError("The plan was deleted while the draft was being written")
            async with _plan_lock(plan_id):
                bp = await blueprint_service.load_blueprint(session, plan_id)
                if bp is None:
                    # The spec stays empty: the draft waits for review like any other.
                    bp = await blueprint_service.save_spec(
                        session, plan_row, BlueprintSpec(), random.randrange(2**31)
                    )
                bp.draft = spec.model_dump()
                bp.brief = brief
                job_row = await session.get(BackgroundJob, job_id)
                if job_row is not None:
                    job_row.result_data = {
                        "plan_id": plan_id,
                        "axes": len(spec.axes),
                        "scenarios": len(spec.scenarios),
                    }
                await session.commit()

    await job_queue.enqueue(job, _run)
    return {"job_id": job.id}


@router.get("/plans/{plan_id}/blueprint/rewrite")
async def rewrite_estimate(plan_id: str, batch_size: int = 5, db: AsyncSession = Depends(get_db)):
    """What the §3 rewrite would do now, with this batch size: {rows, leaves, calls,
    budget}. The Rewrite dialog shows it and sends `budget` back as `confirm_budget`."""
    plan = await _get_plan(db, plan_id)
    if not 1 <= batch_size <= 10:
        raise HTTPException(400, "batch_size must be between 1 and 10")
    alias = _prompt_alias(plan)
    if not alias:
        return blueprint_rewrite.estimate([], batch_size)
    return blueprint_rewrite.estimate(await blueprint_rewrite.select_targets(db, plan_id, alias), batch_size)


@router.post("/plans/{plan_id}/blueprint/rewrite")
async def rewrite_blueprint(plan_id: str, body: RewriteRequest, db: AsyncSession = Depends(get_db)):
    """The optional LLM pass (M6 §3): rewrite the template prompts of every scenario
    that has `rewrite` on into prose, one leaf at a time.

    Its own job type, not `comfy_prompts`: it updates rows rather than appending them
    and reports different numbers. A leaf that fails keeps its template prompts
    (docs/dev/comfyui/structured-llm.md § The rewrite pass).
    """
    from backend.models.openai_provider import OpenAIProvider

    plan = await _get_plan(db, plan_id)
    alias = _prompt_alias(plan)
    if not alias:
        raise HTTPException(400, NO_PROMPT_PIN_MSG)
    bp = await blueprint_service.load_blueprint(db, plan_id)
    if bp is None:
        raise HTTPException(404, "This plan has no blueprint")
    provider = await db.get(OpenAIProvider, body.provider_id)
    if not provider:
        raise HTTPException(404, "Provider not found")
    if not (body.model_name.strip() or provider.default_model):
        raise HTTPException(400, "No model given and the provider has no default model")
    budget_err = await _check_daily_billed_budget(db, provider)
    if budget_err:
        raise HTTPException(409, budget_err)

    async with _plan_lock(plan_id):
        if await _plan_job_active(db, plan_id, _ROW_JOB_TYPES):
            raise HTTPException(409, "A run, prompt-generation or rewrite job for this plan is queued or running — wait for it to finish")
        # The scenarios the user reviewed. The job rewrites only these, so one switched on
        # while it waits in the queue is not rewritten against a budget sized without it.
        scenarios = sorted(blueprint_rewrite.rewrite_scenarios(BlueprintSpec.model_validate(bp.spec or {})))
        res = await start_rewrite_job(
            db, plan,
            provider_id=body.provider_id, model_name=body.model_name, batch_size=body.batch_size,
            temperature=body.temperature, scenarios=scenarios, confirm_budget=body.confirm_budget,
            label=body.label,
        )
    if res["job_id"] is None:
        raise HTTPException(
            400, "Nothing to rewrite — turn on 'Rewrite into prose' on a scenario and Apply it first"
        )
    return res


async def start_rewrite_job(
    db: AsyncSession, plan: ComfyPlan, *,
    provider_id: str, model_name: str, batch_size: int, temperature: float, scenarios: list[str],
    confirm_budget: int | None = None, label: str | None = None,
    row_ids: list[str] | None = None, max_requests: int | None = None,
    run_id: str | None = None, run_stage: str | None = None, label_prefix: str = "",
    sit_out_failures: bool = False,
) -> dict:
    """Queue a `comfy_rewrite` job over `scenarios` (and only `row_ids`, when given).

    The route and an automated run's `rewrite` stage both call it. The caller holds the
    plan lock and has checked that no `_ROW_JOB_TYPES` job is live; the route has also
    checked the provider and the blueprint. Returns `{job_id, total, budget}`, with
    `job_id: None` when nothing is left to rewrite. A `confirm_budget` that no longer
    matches is a 409, as the route always answered; a run passes none, and caps the
    calls with `max_requests` instead (its paid-call cap).

    With `sit_out_failures` (a looping run), a pass in which every leaf failed
    completes rather than raising: those leaves sit out the pass and the next pass
    retries them (M6 §5). A provider or write error, or a cancel, still fails the job.
    A run that does not loop has no next pass, so PM-004's rule holds for it: nothing
    rewritten is a failure.

    The calls made so far are written to the job row after every batch, so a job
    killed mid-pass still records what it spent (the run's paid-call cap reads it).
    """
    alias = _prompt_alias(plan)
    if not alias:
        raise HTTPException(400, NO_PROMPT_PIN_MSG)
    plan_id = plan.id
    only = set(row_ids) if row_ids is not None else None
    est = blueprint_rewrite.estimate(
        await blueprint_rewrite.select_targets(db, plan_id, alias, set(scenarios), row_ids=only), batch_size
    )
    if not est["rows"]:
        return {"job_id": None, "total": 0, "budget": 0}
    from backend.models.openai_provider import OpenAIProvider

    prov_check = await db.get(OpenAIProvider, provider_id)
    if prov_check is not None:
        budget_err = await _check_daily_billed_budget(db, prov_check)
        if budget_err:
            raise HTTPException(409, budget_err)
    if confirm_budget is not None and est["budget"] != confirm_budget:
        raise HTTPException(
            409, f"The rewrite now needs up to {est['budget']} LLM calls, not the {confirm_budget} you reviewed — review it again"
        )
    confirmed_budget = est["budget"] if confirm_budget is None else confirm_budget
    if max_requests is not None:
        confirmed_budget = min(confirmed_budget, max_requests)
    config = {
        "provider_id": provider_id, "model_name": model_name, "batch_size": batch_size,
        "temperature": temperature, "confirm_budget": confirm_budget, "label": label,
        # The guards and TopBar read plan_id.
        "plan_id": plan_id, "scenarios": list(scenarios),
    }
    if row_ids is not None:
        config["row_ids"] = list(row_ids)
    n, m = est["rows"], est["leaves"]
    job = BackgroundJob(
        job_type="comfy_rewrite",
        label=run_job_label(
            label_prefix,
            label or f"Rewrite: {plan.name} — {n} prompt{'s' if n != 1 else ''} in {m} folder{'s' if m != 1 else ''}",
        ),
        dataset_id=plan.dataset_id,
        total_items=n,
        config=run_job_config(config, run_id, run_stage),
    )
    db.add(job)
    await db.commit()

    dataset_id = plan.dataset_id
    requested_model = model_name.strip()
    reviewed = set(scenarios)

    async def _run(job_id: str) -> None:
        from backend.database import AsyncSessionLocal
        from backend.ml import prompt_generator
        from backend.models.openai_provider import OpenAIProvider as Provider
        from backend.workers.progress import broadcaster

        async with AsyncSessionLocal() as session:
            # Re-check on dequeue, and raise rather than return: a silent return is
            # reported as success.
            plan_row = await session.get(ComfyPlan, plan_id)
            if not plan_row:
                raise RuntimeError("The plan was deleted before this job started")
            alias = _prompt_alias(plan_row)
            if not alias:
                raise RuntimeError("The plan's prompt pin was removed before this job started")
            prov = await session.get(Provider, provider_id)
            if not prov:
                raise RuntimeError("The LLM provider was deleted before this job started")
            model_name = requested_model or prov.default_model
            if not model_name:
                raise RuntimeError("The provider no longer has a default model")
            # The plan's saved "Generate prompts" instructions: read, never written.
            instructions = ((plan_row.gen_settings or {}).get("instructions") or "").strip()
            targets = await blueprint_rewrite.select_targets(session, plan_id, alias, reviewed, row_ids=only)
            if not targets:
                raise RuntimeError("Prompt rewrite failed: no rows wait for a rewrite any more")
            from backend.schemas.openai_provider import provider_is_billed

            billed = provider_is_billed(prov)
            budget_err = await _check_daily_billed_budget(session, prov)
            if budget_err:
                raise RuntimeError(f"Prompt rewrite failed: {budget_err}")
            base_url, api_key = prov.base_url, prov.api_key
            max_tokens, timeout_s = prov.max_tokens, prov.timeout_s
            max_concurrent = prov.max_concurrent

        # Rows may have gone while the job waited; never spend more than was confirmed.
        budget = min(confirmed_budget, blueprint_rewrite.estimate(targets, batch_size)["budget"])
        requested = sum(len(t.rows) for t in targets)
        budget_hit: dict[str, str | None] = {"error": None}

        async def _emit(done: int, message: str) -> None:
            await broadcaster.emit(job_id, {
                "type": "progress", "job_id": job_id, "job_type": "comfy_rewrite", "status": "running",
                "done": done, "total": requested,
                "percent": round(done / requested * 100, 1) if requested else 100.0,
                "message": message, "dataset_id": dataset_id, "plan_id": plan_id,
            })

        # Before the first call, which can take the provider's whole timeout: it is
        # the first event carrying plan_id, which TopBar's invalidation needs.
        await _emit(0, f"Rewriting prompts (0/{requested})")

        async def _write(pairs: list[tuple[str, str]]) -> int:
            async with AsyncSessionLocal() as s:
                written = await blueprint_rewrite.write_rewrites(s, alias, pairs)
                await s.commit()
            return written

        async def _before_request() -> None:
            err = await _check_daily_billed_budget_fresh(prov)
            if err:
                budget_hit["error"] = err
                raise prompt_generator.BudgetExhausted()

        async def _on_batch(r, path: str) -> None:
            await _emit(r.rewritten, f"Rewrote {r.rewritten}/{requested} prompts ({path})")
            # What has been spent so far, in case the job dies before its final write.
            async with AsyncSessionLocal() as s:
                job_row = await s.get(BackgroundJob, job_id)
                if job_row is not None:
                    job_row.result_data = {**(job_row.result_data or {}), "calls": llm.requests}
                    await s.commit()
                if billed and budget_hit["error"] is None:
                    err = await _check_daily_billed_budget(s, prov)
                    if err:
                        budget_hit["error"] = err

        from backend.services import llm_limiter, llm_server

        await llm_server.prepare_gpu_for_local_llm(base_url)
        stop_fn = lambda: job_queue.cancel_requested(job_id) or budget_hit["error"] is not None  # noqa: E731
        llm = prompt_generator.RewriteSession(
            base_url=base_url, api_key=api_key, model_name=model_name,
            system_instructions=instructions, temperature=temperature,
            max_tokens=max_tokens, timeout_s=timeout_s, max_requests=budget,
            provider_id=provider_id, max_concurrent=max_concurrent,
            priority=llm_limiter.BACKGROUND,
            stop=stop_fn,
            billed=billed,
            record_usage=True,
            usage_source="batch_job",
            job_id=job_id,
            before_request=_before_request if billed else None,
        )
        try:
            result = await blueprint_rewrite.run_pass(
                targets, session=llm, write=_write, batch_size=batch_size,
                cancelled=stop_fn, on_batch=_on_batch,
            )
        finally:
            close_fn = getattr(llm, "close", None)
            if close_fn is not None:
                await close_fn()
        if budget_hit["error"] is not None:
            result.stop_reason = "daily_budget"
            result.error = budget_hit["error"]

        async with AsyncSessionLocal() as session:
            job_row = await session.get(BackgroundJob, job_id)
            if job_row:
                job_row.result_data = {
                    "plan_id": plan_id,
                    "rewritten": result.rewritten,
                    "requested": result.requested,
                    "leaves": result.leaves,
                    "leaves_done": result.leaves_done,
                    "leaves_failed": result.leaves_failed,
                    "failed_paths": result.failed_paths[:50],
                    "calls": result.calls,
                    "budget": budget,
                    "mode": result.mode,
                    "stop_reason": result.stop_reason,
                    "error": result.error,
                }
                # The worker emits total_items as both done and total at the end.
                job_row.total_items = result.rewritten
            await session.commit()

        # Commit first, THEN raise: a plain return would let the worker overwrite the
        # user's cancel with "completed".
        if result.stop_reason == "cancelled":
            job_queue.raise_if_cancelled(job_id)
        if sit_out_failures and result.stop_reason not in ("provider_error", "write_error", "daily_budget"):
            # Inside a run, folders that failed sit out the pass; the run reads the
            # result and goes on, and its next pass retries them.
            return
        if result.rewritten == 0:
            # PM-004: returning is not proof that anything was rewritten.
            reasons = {
                "call_budget": f"the call budget of {budget} ran out before any batch came back",
                "too_many_failures": f"{result.leaves_failed} folders failed",
                "done": f"every folder failed ({result.leaves_failed})",
            }
            detail = result.error or reasons.get(result.stop_reason) or "no prompts were rewritten"
            raise RuntimeError(f"Prompt rewrite failed: {detail}")

    await job_queue.enqueue(job, _run)
    return {"job_id": job.id, "total": est["rows"], "budget": est["budget"]}


# ── Run ───────────────────────────────────────────────────────────────────────

async def _run_preflight(db: AsyncSession, plan: ComfyPlan) -> tuple[str, Dataset]:
    """What a run needs before anything is queued: the ComfyUI URL and the dataset.

    Its own function so Top up can check it *before* Apply writes rows, rather than
    write them and then refuse the run.
    """
    if not plan.workflow_json:
        raise HTTPException(400, "Plan has no workflow — paste an API-format workflow JSON first")

    thresholds = await get_thresholds(db)
    comfy_url = (thresholds.comfyui_url or "").strip()
    if not comfy_url:
        raise HTTPException(400, "No ComfyUI URL configured — set it in Settings")

    dataset = await db.get(Dataset, plan.dataset_id)
    if not dataset:
        raise HTTPException(404, "Dataset not found")
    return comfy_url, dataset


@router.post("/run")
async def run_plan(body: RunRequest, db: AsyncSession = Depends(get_db)):
    return await _start_run(db, body)


async def _start_run(
    db: AsyncSession,
    body: RunRequest,
    *,
    hold_lock: bool = True,
    run_id: str | None = None,
    run_stage: str | None = None,
    label_prefix: str = "",
) -> dict:
    """Pre-flight, 409 guard and enqueue for a `comfy_generate` run: `POST /comfy/run`,
    and Top up's run of the pending rows.

    Takes the plan lock unless `hold_lock=False`, which a caller already holding it
    must pass — `asyncio.Lock` is not re-entrant, so taking it again would deadlock.
    """
    plan = await _get_plan(db, body.plan_id)
    comfy_url, dataset = await _run_preflight(db, plan)

    # One run at a time per plan. The check and the job's commit hold the plan lock,
    # so a blueprint Apply cannot pass its own guard in between and then delete
    # pending rows this run is about to load.
    async with _plan_lock(body.plan_id) if hold_lock else contextlib.nullcontext():
        if await _plan_job_active(db, body.plan_id, ("comfy_generate",)):
            raise HTTPException(409, "A generation run for this plan is already queued or running")
        # A run loads its rows now; a rewrite would change their text under it.
        if await _plan_job_active(db, body.plan_id, ("comfy_rewrite",)):
            raise HTTPException(409, "A prompt rewrite for this plan is queued or running — wait for it to finish")

        if body.row_ids:
            # Chunked under SQLite's bind limit, then put back in the SQL order.
            rows = []
            for chunk in chunked(list(dict.fromkeys(body.row_ids))):
                rows.extend((await db.execute(
                    select(ComfyRow).where(ComfyRow.plan_id == body.plan_id, ComfyRow.id.in_(chunk))
                )).scalars().all())
            rows.sort(key=lambda r: (r.sort_order, r.created_at))
        else:
            stmt = select(ComfyRow).where(ComfyRow.plan_id == body.plan_id, ComfyRow.status == "pending")
            rows = (await db.execute(stmt.order_by(ComfyRow.sort_order, ComfyRow.created_at))).scalars().all()
        if not rows:
            raise HTTPException(400, "No rows to run")
        row_ids = [r.id for r in rows]

        n = len(row_ids)
        auto_label = f"ComfyUI: {plan.name} — {n} row{'s' if n != 1 else ''}"
        job = BackgroundJob(
            job_type="comfy_generate",
            label=run_job_label(label_prefix, body.label or auto_label),
            dataset_id=plan.dataset_id,
            total_items=n,
            config=run_job_config(body.model_dump(), run_id, run_stage),
        )
        db.add(job)
        await db.commit()

    plan_id = body.plan_id
    plan_name = plan.name
    # Captured as a plain str for the stats refresh in `_run_with_stats`: that
    # runs after `_run`'s session is gone, and reading `.dataset_id` off an ORM
    # object there could lazy-load on a closed/expired session.
    run_dataset_id = plan.dataset_id
    subfolder = normalize_subfolder(body.subfolder)
    set_caption = body.set_caption

    async def _run(job_id: str) -> None:
        from backend.services.llm_server import exclusive_gpu_hold

        async with exclusive_gpu_hold(f"ComfyUI generation ({plan_name})"):
            await _run_inner(job_id)

    async def _run_inner(job_id: str) -> None:
        from backend.database import AsyncSessionLocal
        from backend.services.caption_service import _write_txt_sidecar
        from backend.services.dataset_service import (
            RegisteredFile,
            _register_file_sync,
            declare_subfolders,
            refresh_stats,
        )
        from backend.services.llm_server import free_local_llm_servers
        from backend.workers.progress import broadcaster

        # With Settings → LLM Providers' Local GPU Handoff on, local LLM servers drop
        # their models before ComfyUI needs the card — for a run (whose handoff stage has
        # usually done it already; this is then one /health call) and for a generation
        # started by hand. Best effort: it never raises.
        for note in await free_local_llm_servers():
            logger.info("comfy_generate %s: %s", job_id, note)

        async with AsyncSessionLocal() as session:
            plan_row = await session.get(ComfyPlan, plan_id)
            ds = await session.get(Dataset, plan_row.dataset_id) if plan_row else None
            if not plan_row or not ds:
                return  # plan/dataset deleted after the job was enqueued
            workflow = plan_row.workflow_json or {}
            pinned = plan_row.pinned_params or []
            output_node_ids = plan_row.output_node_ids or []

            run_rows = []
            for chunk in chunked(list(dict.fromkeys(row_ids))):
                run_rows.extend((
                    await session.execute(select(ComfyRow).where(ComfyRow.id.in_(chunk)))
                ).scalars().all())
            run_rows.sort(key=lambda r: (r.sort_order, r.created_at))
            total = len(run_rows)

            images_dir = Path(ds.folder_path) / "images"
            thumbs_dir = Path(ds.folder_path) / "thumbnails"
            images_dir.mkdir(parents=True, exist_ok=True)
            thumbs_dir.mkdir(parents=True, exist_ok=True)
            existing = await session.execute(select(Image.filename).where(Image.dataset_id == ds.id))
            db_filenames: set[str] = {r[0] for r in existing.all()}
            occupied_thumb_stems: set[str] = {p.stem for p in thumbs_dir.glob("*.webp")}
            planned_thumb_stems: set[str] = set()
            stem_slug = slugify_filename(plan_row.name) or "comfy"

            # Declared once, before the loop, for two reasons. `declare_subfolders`
            # **commits**, and inside the row loop that would durably commit a
            # half-written row and break the per-row atomicity the `except` handler's
            # rollback depends on — here the session holds only reads, so the commit
            # writes nothing but `declared_subfolders` (and `expire_on_commit=False`
            # leaves `ds`/`run_rows` usable). It is also the better behaviour: the whole folder
            # tree appears in the sidebar as the run starts rather than filling in row
            # by row. A cancelled run leaves declared-but-empty folders, which
            # `list_subfolders` already supports and the user can delete.
            run_targets = {join_subfolder(subfolder, r.subfolder or "") for r in run_rows}
            run_targets.discard("")  # a "" path would declare a nameless folder, forever
            if run_targets:
                await declare_subfolders(session, ds.id, sorted(run_targets))

            output_provenance = _comfy_output_provenance(
                plan_row.output_is_synthetic, plan_row.name
            )

            client = ComfyClient(comfy_url)
            loop = asyncio.get_running_loop()
            created_image_ids: list[str] = []
            failed_row_ids: list[str] = []
            consecutive_connect_errors = 0

            async def _remove_remote_prompt(prompt_id: str | None, budget_s: float) -> str:
                """Take this run's prompt (by id, and by our client_id = job_id) out of
                ComfyUI's queue. Never raises an Exception: a budget overrun or an
                unexpected error is reported as "still_running" — unconfirmed is not
                gone. A CancelledError still propagates (it is not an Exception)."""
                try:
                    async with asyncio.timeout(budget_s):
                        return await client.cancel_prompt(prompt_id, job_id)
                except Exception:
                    logger.warning(
                        "comfy_generate: queue cleanup for prompt %s did not finish", prompt_id,
                        exc_info=True,
                    )
                    return "still_running"

            def _write_and_register(data: bytes, dest: Path, thumb: str) -> RegisteredFile:
                dest.write_bytes(data)
                # `.provenance` is deliberately ignored: ComfyUI output has no
                # sidecar/EXIF provenance worth capturing and sets its own below.
                return _register_file_sync(dest, thumb)

            async def _emit(done: int, message: str, current: str = "") -> None:
                await broadcaster.emit(job_id, {
                    "type": "progress",
                    "job_id": job_id,
                    "job_type": "comfy_generate",
                    "status": "running",
                    "done": done,
                    "total": total,
                    "percent": round(done / total * 100, 1) if total else 100.0,
                    "current_item": current,
                    "message": message,
                    "dataset_id": ds.id,
                    # The page's busy set keys on it, so a run it did not start (another
                    # tab, a reload, an automated Run's stage) still locks its controls.
                    "plan_id": plan_id,
                })

            for i, row in enumerate(run_rows):
                job_queue.raise_if_cancelled(job_id)
                prompt_preview = (effective_prompt(workflow, pinned, row.values or {}) or "")[:80]
                row.status = "running"
                row.error_msg = None
                await session.commit()
                await _emit(i, f"Generating {i + 1}/{total}", prompt_preview)

                # Populated as the row's outputs are imported; used to roll back files +
                # Image rows if the row fails partway through (see the except handler).
                row_images: list[Image] = []
                row_files: list[Path] = []
                row_image_ids: list[str] = []
                row_id = row.id
                # What ComfyUI may still hold for this row (GPT-033): from the moment
                # submit may have reached ComfyUI until /history reports the prompt
                # finished, a failure or cancel must take *our* prompt out of
                # ComfyUI's queue, or the next row is stacked on top of it. prompt_id
                # can still be None then (a hard cancel mid-submit); cancel_prompt's
                # client_id (= job_id) sweep finds the prompt without it.
                prompt_id: str | None = None
                maybe_queued = False
                history_seen = False
                # Per-iteration locals, never hoisted: the broad handler's
                # `populate_existing` re-select repopulates `row.subfolder` after a
                # rollback, so a value read once before the loop would go stale.
                row_subfolder = join_subfolder(subfolder, row.subfolder or "")
                # The row's **own** leaf, not the combined path: naming files after the
                # combined path would silently rename every future file for a user who
                # only ever sets a run-level base folder. Guarded explicitly rather than
                # `slugify_filename(x) or stem_slug` — `slugify_filename` ends in
                # `or "image"` and can never return something falsy. Taken from the
                # normalized path, so a stored `a/..`, `a/b/` or `a\b` names the file
                # after the same folder the image is filed in.
                own_leaf = join_subfolder(row.subfolder or "").rsplit("/", 1)[-1]
                row_stem = slugify_filename(own_leaf) if own_leaf else stem_slug
                try:
                    wf = patch_workflow(workflow, pinned, row.values or {}, i)
                    # Built from `wf` — the graph actually submitted, with this row's
                    # values patched in — not the plan template, whose model loader may
                    # be overridden by a pin. Computed once per row, not per output image.
                    row_source_meta = _comfy_source_meta(plan_row, row, wf)
                    maybe_queued = True
                    try:
                        prompt_id = await client.submit(wf, client_id=job_id)
                    except ComfyPartialRejection as e:
                        # Queued, but with outputs dropped: the row fails like a 400,
                        # yet ComfyUI holds a prompt, so `maybe_queued` stays True and
                        # the handler below takes it back out by id.
                        prompt_id = e.prompt_id
                        raise
                    except (ComfyRowError, httpx.ConnectError, httpx.ConnectTimeout):
                        # Rejected (400) or never connected: nothing was queued, so
                        # there is nothing to clean — and no reason to let a /queue
                        # hiccup turn a rejected workflow into an aborted run.
                        maybe_queued = False
                        raise
                    consecutive_connect_errors = 0
                    row.prompt_id = prompt_id
                    await session.commit()

                    deadline = time.monotonic() + PER_ROW_TIMEOUT_S
                    while True:
                        if job_queue.cancel_requested(job_id):
                            # Our prompt is taken out of ComfyUI by the
                            # CancelledError handler below, after the row reset.
                            row.status = "pending"
                            await session.commit()
                            raise asyncio.CancelledError()
                        entry = await client.poll_history(prompt_id)
                        if entry is not None:
                            history_seen = True
                            break
                        if time.monotonic() > deadline:
                            raise ComfyRowError(
                                f"timed out after {int(PER_ROW_TIMEOUT_S / 60)} min waiting for ComfyUI"
                            )
                        await asyncio.sleep(POLL_INTERVAL_S)

                    err = check_history_error(entry)
                    if err:
                        raise ComfyRowError(err)
                    image_refs = extract_output_images(entry, output_node_ids)
                    if not image_refs:
                        raise ComfyRowError(
                            f"selected output node(s) {', '.join(output_node_ids)} produced no "
                            "images — review the workflow and the plan's output-node selection"
                            if output_node_ids
                            else "workflow produced no output images — add a SaveImage node, or "
                            "select an output node (e.g. a PreviewImage) in Workflow & Pins"
                        )

                    # Per-row atomicity: row_files / row_images (declared above) track every
                    # file + Image created for this row so a failure partway through a
                    # multi-output row leaves no stray files on disk and no orphan Image rows
                    # (which would otherwise surface in the gallery under a "failed" row).
                    for ref in image_refs:
                        data = await client.fetch_image(
                            ref["filename"], ref.get("subfolder", ""), ref.get("type", "output")
                        )
                        suffix = Path(ref["filename"]).suffix.lower() or ".png"
                        # One occupancy set per run, never one per folder: these guard
                        # `uq_dataset_filename` and the flat `thumbnails/` directory,
                        # both per-dataset and blind to the virtual subfolder. Two rows
                        # in `a/close` and `b/close` correctly yield `close.png` and
                        # `close_001.png`.
                        new_name = unique_filename_with_thumb(
                            images_dir, row_stem, suffix, db_filenames,
                            occupied_thumb_stems, planned_thumb_stems,
                        )
                        dest = images_dir / new_name
                        thumb_path = thumbnail_path_for(dest)
                        # Track BEFORE writing: _write_and_register can raise after
                        # dest is on disk (corrupt bytes → PIL error during register),
                        # and unlink(missing_ok=True) makes early tracking harmless.
                        row_files.extend((dest, Path(thumb_path)))
                        reg = await loop.run_in_executor(
                            None, _write_and_register, data, dest, thumb_path
                        )
                        gen_meta = reg.gen_meta
                        img = Image(
                            dataset_id=ds.id,
                            filename=new_name,
                            original_filename=ref["filename"],
                            subfolder=row_subfolder,
                            file_path=str(dest),
                            thumbnail_path=thumb_path,
                            generation_metadata=gen_meta,
                            source_meta=copy.deepcopy(row_source_meta),
                            **output_provenance,
                            **reg.info,
                        )
                        if set_caption:
                            caption = effective_prompt(workflow, pinned, row.values or {})
                            if caption:
                                img.caption_text = caption
                                img.captioned_by = "comfyui"
                                img.captioned_at = utcnow()
                                row_files.append(dest.with_suffix(".txt"))
                                _write_txt_sidecar(str(dest), caption)
                        session.add(img)
                        await session.flush()
                        row_images.append(img)
                        row_image_ids.append(img.id)

                    row.image_id = row_image_ids[0]
                    row.image_ids = row_image_ids
                    row.status = "completed"
                    row.error_msg = None
                    created_image_ids.extend(row_image_ids)
                except asyncio.CancelledError:
                    # Hard task cancellation (server shutdown) mid-import: remove the
                    # files already produced for this row (sync — guaranteed even if
                    # the loop refuses further awaits), then best-effort DB cleanup so
                    # the row doesn't stay committed as "running" with orphan images.
                    # The cooperative-cancel path above commits "pending" before any
                    # files are written, so this is idempotent with it.
                    for f in row_files:
                        try:
                            f.unlink(missing_ok=True)
                        except OSError:
                            pass
                    try:
                        for img_obj in row_images:
                            await session.delete(img_obj)
                        row.image_id = None
                        row.image_ids = []
                        row.status = "pending"
                        row.error_msg = None
                        await session.commit()
                    except Exception:
                        pass  # best-effort; a second CancelledError propagates below
                    # Last, after the row is safely back at "pending": take our prompt
                    # out of ComfyUI (GPT-033) — a targeted delete/interrupt, never the
                    # global /interrupt that would kill the user's own canvas prompt.
                    # `cancelling() > 0` means a real task cancel (JobQueue.stop() at
                    # shutdown), not the cooperative raise above: keep that one short.
                    if maybe_queued and not history_seen:
                        task = asyncio.current_task()
                        hard = task is not None and task.cancelling() > 0
                        outcome = await _remove_remote_prompt(
                            prompt_id,
                            REMOTE_CLEANUP_HARD_CANCEL_BUDGET_S if hard else REMOTE_CLEANUP_BUDGET_S,
                        )
                        if outcome not in _REMOTE_CLEANUP_CLEAN:
                            logger.warning(
                                "comfy_generate: cancelled row %s — ComfyUI prompt %s cleanup: %s",
                                row_id, prompt_id, outcome,
                            )
                    raise
                except Exception as e:
                    # Deliberately broad: an unexpected error (a refactor breaking a
                    # helper's signature, a PIL failure, a DB error) must still run the
                    # per-row cleanup below rather than orphan the files and Image rows
                    # this row already wrote and leave the row wedged at "running".
                    # CancelledError is handled above and re-raised; it is a
                    # BaseException on 3.8+ so it never reaches here.
                    #
                    # Order matters, and it is DB-error-first: after a failed flush the
                    # session is unusable until it is rolled back, so any DB work done
                    # before the rollback raises *inside the handler* and the cleanup
                    # never happens — files orphaned, row wedged at "running", run
                    # aborted. So: rollback, then the files (which no DB failure can
                    # affect), then the DB half guarded on its own.
                    try:
                        await session.rollback()
                    except Exception:
                        logger.warning("comfy_generate: rollback failed for row %s", row_id, exc_info=True)
                    for f in row_files:
                        try:
                            f.unlink(missing_ok=True)
                        except OSError:
                            pass
                    # The rollback discarded the flushed-but-uncommitted Image rows and
                    # expired `row`, so re-fetch it and delete by id — a no-op when the
                    # rollback already took the images, and the real cleanup if some
                    # later commit had made them durable.
                    try:
                        # Deliberately **not** a `prune_orphaned_duplicate_flags`
                        # site (PM-022): these rows were generated seconds ago and
                        # have never been through a duplicate scan, so nothing is
                        # flagged and nothing points at them.
                        if row_image_ids:
                            await session.execute(sa_delete(Image).where(Image.id.in_(row_image_ids)))
                        row = await session.get(ComfyRow, row_id) or row
                        row.image_id = None
                        row.image_ids = []
                        row.status = "failed"
                        row.error_msg = str(e)[:2000]
                        await session.commit()
                    except Exception:
                        # Second failure: the files are already gone, which is the half
                        # that cannot be repaired later. Leave the row for the operator.
                        logger.warning("comfy_generate: cleanup DB write failed for row %s", row_id, exc_info=True)
                    # A rollback expires every object in this session, and the loop
                    # keeps reading them: `row.values` next iteration, `plan_row.id`
                    # in `_comfy_source_meta`, `ds.id` in `_emit`/`refresh_stats`. An
                    # expired attribute load on an async session raises MissingGreenlet
                    # — so re-load them here, where the awaits are legal.
                    try:
                        await session.refresh(ds)
                        await session.refresh(plan_row)
                        for chunk in chunked(list(dict.fromkeys(row_ids))):
                            await session.execute(
                                select(ComfyRow)
                                .where(ComfyRow.id.in_(chunk))
                                .execution_options(populate_existing=True)
                            )
                    except Exception:
                        logger.warning("comfy_generate: reload after rollback failed", exc_info=True)
                    failed_row_ids.append(row_id)
                    logger.warning("comfy_generate: row %s failed", row_id, exc_info=True)
                    is_connect_error = isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout))
                    # The row is failed; ComfyUI may still hold its prompt (a timeout,
                    # a poll error). Take it out before the next row is submitted on
                    # top of it (GPT-033). After the row's own cleanup, so nothing
                    # here can leave files or the row behind.
                    cleanup = None
                    if maybe_queued and not history_seen:
                        cleanup = await _remove_remote_prompt(prompt_id, REMOTE_CLEANUP_BUDGET_S)
                    if cleanup is not None and cleanup not in _REMOTE_CLEANUP_CLEAN:
                        pid_text = prompt_id or "(id unknown)"
                        note = (
                            f"ComfyUI queue cleanup: prompt {pid_text} is still queued or running "
                            "in ComfyUI and could not be removed"
                            if cleanup == "still_running"
                            else f"ComfyUI queue cleanup: ComfyUI unreachable — prompt {pid_text} "
                            "may still be queued there"
                        )
                        try:
                            failed_row = await session.get(ComfyRow, row_id)
                            if failed_row is not None:
                                failed_row.error_msg = f"{str(e)[:1700]} — {note}"[:2000]
                                await session.commit()
                        except Exception:
                            logger.warning(
                                "comfy_generate: could not record cleanup outcome for row %s",
                                row_id, exc_info=True,
                            )
                    if cleanup == "still_running" and not is_connect_error:
                        # Submitting the next row would stack it on a prompt we could
                        # not remove — stop instead, like the connect breaker below.
                        await session.commit()
                        raise RuntimeError(
                            f"Could not remove ComfyUI prompt {prompt_id or '(id unknown)'} "
                            f"from ComfyUI's queue at {comfy_url} — aborting so the next row "
                            f"is not stacked on top of it; remaining rows left pending"
                        )
                    if is_connect_error:
                        consecutive_connect_errors += 1
                        if consecutive_connect_errors >= MAX_CONSECUTIVE_CONNECT_ERRORS:
                            await session.commit()
                            raise RuntimeError(
                                f"ComfyUI unreachable at {comfy_url} "
                                f"({consecutive_connect_errors} consecutive connection failures) — "
                                f"aborting; remaining rows left pending"
                            )
                    else:
                        consecutive_connect_errors = 0

                await session.commit()
                # Per row, not once at the end: `Dataset.image_count` is a stored
                # column, so the sidebar/gallery counters can only move if it is
                # rewritten as the run progresses — and a cancel or abort then finds
                # it already correct instead of stale by however many rows landed.
                # Before `_emit`, so the SSE event the frontend invalidates on is
                # sent after the column is fresh. `row_image_ids` is also non-empty
                # on the rollback path, where the recount is what makes it right.
                if row_image_ids:
                    await refresh_stats(session, run_dataset_id)
                await _emit(i + 1, f"Completed {i + 1}/{total}", prompt_preview)

            job_row = await session.get(BackgroundJob, job_id)
            if job_row:
                job_row.result_data = {
                    "created_image_ids": created_image_ids,
                    "failed_row_ids": failed_row_ids,
                    "completed": total - len(failed_row_ids),
                    "failed": len(failed_row_ids),
                }
            await session.commit()

    async def _run_with_stats(job_id: str) -> None:
        """`_run` plus a stats refresh on the paths that raise past the per-row one.

        The per-row refresh above is the last thing a row does, so a normal return
        needs nothing more — this wrapper acts only when `_run` raises: cancellation
        (`raise_if_cancelled` / the cooperative check in the poll loop) and the
        connect-error abort both raise straight out of the row loop, so anything
        the last row committed would otherwise never be counted. Wrapping the call
        rather than the body keeps the refresh outside `_run`'s `async with`: its
        session is closed before a second one opens, so there is no writer-lock
        contention on the abort path. Guarded by `except Exception`, which cannot
        swallow `CancelledError` — a failure here must not turn a cancelled job into
        a failed one.
        """
        from backend.database import AsyncSessionLocal
        from backend.services.dataset_service import refresh_stats

        try:
            await _run(job_id)
        except BaseException:
            try:
                async with AsyncSessionLocal() as stats_session:
                    await refresh_stats(stats_session, run_dataset_id)
            except Exception:
                logger.warning("comfy_generate: final stats refresh failed", exc_info=True)
            raise

    await job_queue.enqueue(job, _run_with_stats)
    return {"job_id": job.id, "total": n}
