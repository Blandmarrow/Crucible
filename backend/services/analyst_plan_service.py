"""Analyst Plan-and-Run Auto Mode orchestration, validation, and step execution (M13 Phase 4).

Implements Decision 27:
- **Validation & dry-run (`validate_and_dry_run_plan`):** strict closed-enum step kinds,
  per-kind Pydantic param validation (`extra="forbid"`), VRAM phase ordering
  (`ensure_scores` before vision LLM steps), CLIP coverage check, privacy checks,
  Tier 1 allowlist / Tier 2 permanent exclusion, and unified token estimation.
- **Lifecycle:** `create_draft_plan`, `approve_and_start_plan`, `reject_plan`,
  `pause_plan`, `resume_plan`, `cancel_plan`, `advance_plan`, and
  `reconcile_interrupted_plans`.
- **Deterministic step executors** (all inside `plan_busy_scope(plan.id)`):
  Tier 0 (`ensure_scores`, additive `create_axes`, `tag_attributes` with >60-image
  calibration pause + shortfall extrapolation, `find_near_duplicates`, `solve_quota`,
  `visual_audit`, `backfill_quota` capped at 2 immutable rounds, `make_set`) and
  double-opt-in Tier 1 (`apply_action` through `analyst_actions.execute_plan_tier1_action`
  with `ChatAction`/`ChatActionChange` Undo and one pre-plan snapshot).
- **Async wakeups:** scheduled via `asyncio.create_task` (never awaited inside
  `job_queue._after_terminal`), preserving prompt KV-cache prefix via `chat_runner`.

No router imports (`test_router_import_guard.py`).
"""
from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
import logging
import math
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import utcnow
from backend.models import (
    AnalystPlan,
    AnalystPlanStep,
    AttributeTagResult,
    AttributeTagRun,
    BackgroundJob,
    Chat,
    ChatMessage,
    Dataset,
    Image,
    LlmUsage,
    OpenAIProvider,
    VisualAuditRun,
)
from backend.models.analyst_plan import PLAN_ACTIVE_STATUSES, PLAN_STEP_KINDS
from backend.schemas.health import SCORE_FIELDS
from backend.schemas.image import ImageFilterParams
from backend.schemas.openai_provider import provider_is_billed
from backend.services import (
    analyst_actions,
    analyst_context,
    analyst_images,
    analyst_refs,
    attribute_service,
    attribute_tagger,
    chat_runner,
    image_filters,
    image_set_service,
    label_service,
    make_set_service,
    near_duplicate_service,
    quota_solver,
    version_service,
    vision_batching,
    visual_audit_service,
)
from backend.services.dataset_busy import (
    acquire_plan_busy,
    ensure_not_busy,
    plan_busy_scope,
    release_plan_busy,
    release_plan_busy_by_id,
)
from backend.services.threshold_service import get_thresholds
from backend.workers.job_queue import job_queue

logger = logging.getLogger(__name__)

MAX_PLAN_STEPS = 12
CALIBRATION_AUTO_THRESHOLD = 60
MAX_AUDIT_BACKFILL_ROUNDS = 2
SEVERE_SHORTFALL_RATIO = 0.80
CLIP_VECTOR_BYTES = 768 * 2  # 1536 bytes (768 float16 values)

TIER1_ACTIONS = analyst_actions.PLAN_TIER1_ACTIONS
VISION_STEP_KINDS = frozenset({"tag_attributes", "visual_audit"})
SET_PRODUCER_KINDS = frozenset({"find_near_duplicates", "solve_quota", "backfill_quota", "make_set"})
QUOTA_PRODUCER_KINDS = frozenset({"solve_quota", "backfill_quota"})
SCORE_CHECK_NAMES = ("technical", "aesthetic", "watermark", "embeddings", "dino", "nsfw")

_dataset_plan_locks: dict[str, asyncio.Lock] = {}
_plan_locks: dict[str, asyncio.Lock] = {}
_wakeup_tasks: set[asyncio.Task] = set()
_wakeup_by_chat: dict[str, set[asyncio.Task]] = {}
_wakeup_by_dataset: dict[str, set[asyncio.Task]] = {}
_wakeup_by_plan: dict[str, set[asyncio.Task]] = {}
_plan_wakeup_tokens: dict[str, int] = {}


def _dataset_plan_lock(dataset_id: str) -> asyncio.Lock:
    """Per-dataset lock always acquired BEFORE `_plan_lock(plan_id)` to serialize
    approvals and resumes on the same dataset without deadlocking."""
    lock = _dataset_plan_locks.get(dataset_id)
    if lock is None:
        lock = asyncio.Lock()
        _dataset_plan_locks[dataset_id] = lock
    return lock


def _plan_lock(plan_id: str) -> asyncio.Lock:
    lock = _plan_locks.get(plan_id)
    if lock is None:
        lock = asyncio.Lock()
        _plan_locks[plan_id] = lock
    return lock


def _bump_wakeup_token(plan_id: str) -> int:
    nxt = _plan_wakeup_tokens.get(plan_id, 0) + 1
    _plan_wakeup_tokens[plan_id] = nxt
    return nxt


def is_wakeup_token_current(plan_id: str, wakeup_token: int | None) -> bool:
    """Return True when `wakeup_token` matches the latest generation for `plan_id`
    (or when `wakeup_token` is None for direct un-tokenized calls)."""
    if wakeup_token is None:
        return True
    return _plan_wakeup_tokens.get(plan_id) == wakeup_token


def is_wakeup_pending(plan_id: str) -> bool:
    """Return True while an async wakeup task is currently in flight for `plan_id`."""
    tasks = _wakeup_by_plan.get(plan_id)
    return bool(tasks and any(not t.done() for t in tasks))


@dataclass(frozen=True)
class _WakeupSpec:
    plan_id: str
    chat_id: str
    dataset_id: str
    reason: str
    summary_lines: list[str]
    next_status: str
    expect_waking: bool
    wakeup_token: int


async def drain_wakeups() -> None:
    """Await all currently scheduled async plan wakeup tasks (primarily for tests/shutdown)."""
    tasks = list(_wakeup_tasks)
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


async def cancel_wakeups(
    *,
    chat_id: str | None = None,
    dataset_id: str | None = None,
    plan_id: str | None = None,
) -> None:
    """Cancel and await any in-flight plan wakeups for a chat, dataset, or single plan."""
    targets: list[asyncio.Task] = []
    if chat_id is not None:
        targets.extend(_wakeup_by_chat.get(chat_id, ()))
    if dataset_id is not None:
        targets.extend(_wakeup_by_dataset.get(dataset_id, ()))
    if plan_id is not None:
        targets.extend(_wakeup_by_plan.get(plan_id, ()))
    unique = [t for t in dict.fromkeys(targets) if not t.done()]
    for t in unique:
        t.cancel()
    if unique:
        await asyncio.wait(unique)


def _schedule_wakeup(spec: _WakeupSpec) -> None:
    """Fire an async wakeup task without awaiting it inside `_after_terminal`."""
    if not is_wakeup_token_current(spec.plan_id, spec.wakeup_token):
        return

    async def _runner() -> None:
        try:
            await chat_runner.run_plan_wakeup(
                spec.plan_id,
                reason=spec.reason,
                summary_lines=spec.summary_lines,
                next_status=spec.next_status,
                expect_waking=spec.expect_waking,
                wakeup_token=spec.wakeup_token,
            )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — wakeups must never crash background tasks
            logger.exception("Plan %s wakeup (%s) failed", spec.plan_id, spec.reason)

    task = asyncio.create_task(_runner(), name=f"plan-wakeup-{spec.plan_id[:8]}-{spec.reason}")
    _wakeup_tasks.add(task)
    _wakeup_by_chat.setdefault(spec.chat_id, set()).add(task)
    _wakeup_by_dataset.setdefault(spec.dataset_id, set()).add(task)
    _wakeup_by_plan.setdefault(spec.plan_id, set()).add(task)

    def _cleanup(t: asyncio.Task) -> None:
        _wakeup_tasks.discard(t)
        chat_set = _wakeup_by_chat.get(spec.chat_id)
        if chat_set is not None:
            chat_set.discard(t)
            if not chat_set:
                _wakeup_by_chat.pop(spec.chat_id, None)
        ds_set = _wakeup_by_dataset.get(spec.dataset_id)
        if ds_set is not None:
            ds_set.discard(t)
            if not ds_set:
                _wakeup_by_dataset.pop(spec.dataset_id, None)
        plan_set = _wakeup_by_plan.get(spec.plan_id)
        if plan_set is not None:
            plan_set.discard(t)
            if not plan_set:
                _wakeup_by_plan.pop(spec.plan_id, None)

    task.add_done_callback(_cleanup)


# ── Cleanup helpers (chat / dataset delete) ────────────────────────────────────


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


async def collect_dataset_plan_cleanup(
    db: AsyncSession, dataset_id: str
) -> list[tuple[str, str, list[str]]]:
    """Snapshot `(dataset_id, plan_id, active_job_ids)` for all plans on `dataset_id`."""
    plans = list(
        (await db.execute(select(AnalystPlan).where(AnalystPlan.dataset_id == dataset_id)))
        .scalars()
        .all()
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
    their owning chat/dataset has been deleted and committed."""
    for ds_id, plan_id, job_ids in items:
        for jid in job_ids:
            job_queue.request_cancel(jid)
        release_plan_busy(ds_id, plan_id)


# ── Per-kind Pydantic parameter schemas (extra="forbid") ───────────────────────


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class _EnsureScoresParams(_StrictModel):
    checks: list[Literal["technical", "aesthetic", "watermark", "embeddings", "dino", "nsfw"]] = Field(
        default_factory=lambda: ["technical", "aesthetic", "embeddings"],
        min_length=1,
        max_length=6,
    )
    aesthetic_model: Literal["laion", "v2_5"] = "laion"
    only_unscored: bool = True
    from_step: int | None = Field(default=None, ge=0, le=MAX_PLAN_STEPS - 1)
    filter_number: int | None = Field(default=None, ge=1, le=1_000_000)

    @model_validator(mode="after")
    def _dedupe(self):
        self.checks = list(dict.fromkeys(self.checks))
        if self.from_step is not None and self.filter_number is not None:
            raise ValueError("Provide either from_step or filter_number, not both.")
        return self


class _AxisValueSpec(_StrictModel):
    key: str = Field(min_length=1, max_length=64)
    label: str = Field(default="", max_length=120)
    desc: str = Field(default="", max_length=300)


class _CreateAxisSpec(_StrictModel):
    key: str = Field(min_length=1, max_length=64)
    display_name: str = Field(default="", max_length=120)
    kind: Literal["single", "multi"] = "single"
    allowed_values: list[_AxisValueSpec] = Field(min_length=2, max_length=64)
    rubric: str = Field(default="", max_length=2000)


class _CreateAxesParams(_StrictModel):
    axes: list[_CreateAxisSpec] = Field(min_length=1, max_length=20)


class _TagAttributesParams(_StrictModel):
    axes: list[str] | None = Field(default=None, min_length=1, max_length=20)
    from_step: int | None = Field(default=None, ge=0, le=MAX_PLAN_STEPS - 1)
    filter_number: int | None = Field(default=None, ge=1, le=1_000_000)
    batch_mode: Literal["auto", "1x1", "multi_part", "sheet_2x2", "sheet_3x3"] = "auto"
    image_px: int | None = Field(default=None, ge=128, le=2**31 - 1)
    calibration_size: int = Field(default=30, ge=1, le=200)
    force_full: bool = False
    overwrite_manual: bool = False
    overwrite_fresh: bool = False
    include_uncertain: bool = False

    @model_validator(mode="after")
    def _check(self):
        if self.from_step is not None and self.filter_number is not None:
            raise ValueError("Provide either from_step or filter_number, not both.")
        if self.axes is not None:
            self.axes = list(dict.fromkeys(a.strip().lower() for a in self.axes if a.strip()))
            if not self.axes:
                raise ValueError("axes must not be empty.")
        return self


class _FindNearDuplicatesParams(_StrictModel):
    from_step: int | None = Field(default=None, ge=0, le=MAX_PLAN_STEPS - 1)
    filter_number: int | None = Field(default=None, ge=1, le=1_000_000)
    similarity_min: float = Field(default=0.96, ge=0.50, le=1.0)
    include_flagged: bool = False
    across_videos: bool = False
    keep_by: Literal["blur_score", "aesthetic_score", "resolution", "earliest"] = "blur_score"

    @model_validator(mode="after")
    def _check(self):
        if self.from_step is not None and self.filter_number is not None:
            raise ValueError("Provide either from_step or filter_number, not both.")
        return self


class _QuotaConstraintSpec(_StrictModel):
    axis: str = Field(min_length=1, max_length=64)
    value: str = Field(min_length=1, max_length=64)
    min_count: int | None = Field(default=None, ge=0, le=100_000)
    max_count: int | None = Field(default=None, ge=0, le=100_000)
    min_percent: float | None = Field(default=None, ge=0.0, le=100.0)
    max_percent: float | None = Field(default=None, ge=0.0, le=100.0)


class _RankTermSpec(_StrictModel):
    field: Literal[SCORE_FIELDS]  # type: ignore[valid-type]
    direction: Literal["desc", "asc"] = "desc"


class _SolveQuotaParams(_StrictModel):
    target_total: int = Field(ge=1, le=100_000)
    constraints: list[_QuotaConstraintSpec] = Field(default_factory=list, max_length=64)
    balance_axes: list[str] | None = Field(default=None, min_length=1, max_length=20)
    from_step: int | None = Field(default=None, ge=0, le=MAX_PLAN_STEPS - 1)
    filter_number: int | None = Field(default=None, ge=1, le=1_000_000)
    exclude_rejects: bool = True
    dedupe_similarity: float = Field(default=0.96, ge=0.50, le=1.0)
    no_dedupe: bool = False
    dedupe_across_videos: bool = False
    rank_by: list[_RankTermSpec] | None = Field(default=None, min_length=1, max_length=3)
    diversity_weight: float = Field(default=0.35, ge=0.0, le=1.0)
    pause_on_shortfall: bool = False

    @model_validator(mode="after")
    def _check(self):
        if self.from_step is not None and self.filter_number is not None:
            raise ValueError("Provide either from_step or filter_number, not both.")
        return self


class _VisualAuditParams(_StrictModel):
    audit_goal: str = Field(min_length=1, max_length=500)
    from_step: int | None = Field(default=None, ge=0, le=MAX_PLAN_STEPS - 1)
    filter_number: int | None = Field(default=None, ge=1, le=1_000_000)
    batch_mode: Literal["auto", "1x1", "multi_part"] = "auto"
    image_px: int | None = Field(default=None, ge=128, le=2**31 - 1)
    lossless_images: bool = True

    @model_validator(mode="after")
    def _check(self):
        if self.from_step is not None and self.filter_number is not None:
            raise ValueError("Provide either from_step or filter_number, not both.")
        if self.from_step is None and self.filter_number is None:
            raise ValueError("visual_audit requires from_step or filter_number.")
        return self


class _BackfillQuotaParams(_StrictModel):
    from_step: int | None = Field(default=None, ge=0, le=MAX_PLAN_STEPS - 1)
    audit_step: int | None = Field(default=None, ge=0, le=MAX_PLAN_STEPS - 1)


class _MakeSetParams(_StrictModel):
    all_of: list[int] | None = Field(default=None, min_length=1, max_length=20)
    any_of: list[int] | None = Field(default=None, min_length=1, max_length=20)
    none_of: list[int] | None = Field(default=None, min_length=1, max_length=20)
    all_of_steps: list[int] | None = Field(default=None, min_length=1, max_length=20)
    any_of_steps: list[int] | None = Field(default=None, min_length=1, max_length=20)
    none_of_steps: list[int] | None = Field(default=None, min_length=1, max_length=20)
    from_step: int | None = Field(default=None, ge=0, le=MAX_PLAN_STEPS - 1)
    rank_by: list[_RankTermSpec] | None = Field(default=None, min_length=1, max_length=3)
    random: bool = False
    take: int | None = Field(default=None, ge=1, le=100_000)
    take_percent: float | None = Field(default=None, gt=0.0, le=100.0)
    per: Literal["folder", "video", "label", "content_group"] | None = None

    @model_validator(mode="after")
    def _check(self):
        if self.rank_by is not None and self.random:
            raise ValueError("Give rank_by or random=true, not both.")
        if self.take is not None and self.take_percent is not None:
            raise ValueError("Give take or take_percent, not both.")
        if self.per is not None and self.take is None and self.take_percent is None:
            raise ValueError("per requires take or take_percent.")
        if (
            self.all_of is None
            and self.any_of is None
            and self.none_of is None
            and self.all_of_steps is None
            and self.any_of_steps is None
            and self.none_of_steps is None
            and self.from_step is None
            and self.rank_by is None
            and not self.random
            and self.take is None
            and self.take_percent is None
        ):
            raise ValueError("make_set requires at least one filter, step reference, rank_by, random, or take.")
        return self


class _ApplyActionParams(_StrictModel):
    action: str = Field(min_length=1, max_length=64)
    arg: str | None = Field(default=None, max_length=500)
    arg2: str | None = Field(default=None, max_length=500)
    from_step: int | None = Field(default=None, ge=0, le=MAX_PLAN_STEPS - 1)
    filter_number: int | None = Field(default=None, ge=1, le=1_000_000)
    scope: Literal["filter", "all", "threshold"] | None = None

    @model_validator(mode="after")
    def _check(self):
        self.action = self.action.strip().lower()
        if self.from_step is not None and self.filter_number is not None:
            raise ValueError("Provide either from_step or filter_number, not both.")
        return self


_STEP_PARAM_MODELS: dict[str, type[_StrictModel]] = {
    "ensure_scores": _EnsureScoresParams,
    "create_axes": _CreateAxesParams,
    "tag_attributes": _TagAttributesParams,
    "find_near_duplicates": _FindNearDuplicatesParams,
    "solve_quota": _SolveQuotaParams,
    "visual_audit": _VisualAuditParams,
    "backfill_quota": _BackfillQuotaParams,
    "make_set": _MakeSetParams,
    "apply_action": _ApplyActionParams,
}


# ── Validation & unified dry-run estimator ─────────────────────────────────────


@dataclass(frozen=True)
class _DraftAxis:
    key: str
    kind: str
    allowed_values: list[dict[str, Any]]


@dataclass
class PlanValidationResult:
    draft: dict[str, Any] | None = None
    warnings: list[str] = field(default_factory=list)
    error: str | None = None


def _step_required_privacy(kind: str, params: dict[str, Any]) -> set[str]:
    cats: set[str] = {"numbers"}
    if kind in VISION_STEP_KINDS:
        cats.add("images")
    if kind in ("create_axes", "tag_attributes", "solve_quota", "backfill_quota"):
        cats.add("identity")
    elif kind == "make_set":
        per = params.get("per")
        if per in ("folder", "video"):
            cats.add("file_names")
        elif per == "label":
            cats.add("tags")
    elif kind == "apply_action":
        act_name = str(params.get("action") or "")
        act = analyst_actions.ACTIONS.get(act_name)
        if act is not None:
            cats |= set(act.needs)
    return cats


async def _step_required_privacy_with_filters(
    db: AsyncSession,
    dataset_id: str,
    chat_id: str,
    kind: str,
    params: dict[str, Any],
    *,
    plan: AnalystPlan | None = None,
    step: AnalystPlanStep | None = None,
) -> set[str]:
    """Step privacy categories plus query-gating categories from any referenced filters or sets."""
    cats = _step_required_privacy(kind, params)
    specs: list[dict[str, Any]] = []
    if params.get("filter_number") is not None:
        sp = await analyst_refs.resolve_filter(db, chat_id, int(params["filter_number"]))
        if sp is not None:
            specs.append(sp)
    if kind == "make_set":
        for fld in ("all_of", "any_of", "none_of"):
            for fnum in params.get(fld) or ():
                sp = await analyst_refs.resolve_filter(db, chat_id, int(fnum))
                if sp is not None:
                    specs.append(sp)
    if plan is not None:
        if params.get("from_step") is not None:
            sc = await _resolve_step_scope(db, plan, {"from_step": int(params["from_step"])})
            if sc.spec is not None:
                specs.append(sc.spec)
        elif kind == "backfill_quota" and step is not None:
            parent_q = _find_parent_quota_step(plan, step)
            if parent_q is not None:
                sc = await _resolve_step_scope(db, plan, {"from_step": parent_q.step_index})
                if sc.spec is not None:
                    specs.append(sc.spec)
        if kind == "make_set":
            for fld in ("all_of_steps", "any_of_steps", "none_of_steps"):
                for sidx in params.get(fld) or ():
                    sc = await _resolve_step_scope(db, plan, {"from_step": int(sidx)})
                    if sc.spec is not None:
                        specs.append(sc.spec)
    for sp in specs:
        cats |= await image_set_service.spec_query_privacy_categories(db, dataset_id, sp)
    return cats


async def _effective_plan_privacy(
    db: AsyncSession, chat: Chat, provider: OpenAIProvider | None
) -> dict[str, bool]:
    """Effective privacy for a plan: intersection of the chat's current provider privacy
    and the plan's receiving provider privacy (never wider than either)."""
    plan_priv, _ = analyst_context.effective_privacy(provider, chat)
    if chat.provider_id and (provider is None or provider.id != chat.provider_id):
        chat_prov = await db.get(OpenAIProvider, chat.provider_id)
        chat_priv, _ = analyst_context.effective_privacy(chat_prov, chat)
        return {
            c: bool(plan_priv.get(c) and chat_priv.get(c))
            for c in set(plan_priv) | set(chat_priv)
        }
    return dict(plan_priv)


async def _axes_rubric_snapshot(db: AsyncSession, dataset_id: str) -> dict[str, str]:
    axes = await attribute_service.list_axes(db, dataset_id)
    return {a.key: (a.rubric_hash or "") for a in axes}


async def _count_filter_spec(
    db: AsyncSession, dataset_id: str, spec: dict[str, Any]
) -> int:
    """Count images in `dataset_id` matching a resolved filter spec."""
    clean = {k: v for k, v in spec.items() if k != "dataset_id"}
    fparams = ImageFilterParams(dataset_id=dataset_id, **clean)
    stmt = image_filters._apply_image_filters(select(func.count()).select_from(Image), fparams)
    return int(await db.scalar(stmt) or 0)


async def validate_and_dry_run_plan(
    db: AsyncSession,
    ds: Dataset,
    chat: Chat | None,
    raw_plan: dict[str, Any],
    privacy: dict[str, bool],
) -> PlanValidationResult:
    """Validate a `propose_plan` draft and compute per-step image/token dry-run estimates."""
    title = str(raw_plan.get("title") or "").strip()
    goal = str(raw_plan.get("goal") or "").strip()
    raw_steps = raw_plan.get("steps")
    if not title or len(title) > 120:
        return PlanValidationResult(error="Plan title must be 1–120 characters.")
    if not goal or len(goal) > 500:
        return PlanValidationResult(error="Plan goal must be 1–500 characters.")
    if not isinstance(raw_steps, list) or not (1 <= len(raw_steps) <= MAX_PLAN_STEPS):
        return PlanValidationResult(error=f"A plan must have between 1 and {MAX_PLAN_STEPS} steps.")

    thresholds = await get_thresholds(db)
    total_images = int(
        await db.scalar(select(func.count(Image.id)).where(Image.dataset_id == ds.id)) or 0
    )
    clip_valid_count = int(
        await db.scalar(
            select(func.count(Image.id)).where(
                Image.dataset_id == ds.id,
                Image.clip_embedding.is_not(None),
                func.length(Image.clip_embedding) == CLIP_VECTOR_BYTES,
            )
        )
        or 0
    )
    missing_clip = max(0, total_images - clip_valid_count)
    stale_scores_count = int(
        await db.scalar(
            select(func.count(Image.id)).where(
                Image.dataset_id == ds.id,
                Image.scores_stale.is_(True),
            )
        )
        or 0
    )

    existing_axes = await attribute_service.list_axes(db, ds.id)
    draft_axes: dict[str, Any] = {a.key: a for a in existing_axes}
    known_axes: dict[str, set[str]] = {
        a.key: {
            str(v.get("key") or "")
            for v in (a.allowed_values or [])
            if isinstance(v, dict) and v.get("key")
        }
        for a in existing_axes
    }
    planned_labels: set[str] = set()

    provider: OpenAIProvider | None = None
    model = ""
    if chat is not None and chat.provider_id:
        provider = await db.get(OpenAIProvider, chat.provider_id)
        model = (chat.model or (provider.default_model if provider is not None else "") or "").strip()

    validated_steps: list[dict[str, Any]] = []
    warnings: list[str] = []
    seen_vision_step = False
    has_prior_embeddings_step = False
    backfill_rounds = 0
    has_tier1 = False
    has_vision = False
    step_kinds_by_idx: dict[int, str] = {}
    step_est_size: dict[int, int] = {}
    filter_specs_cache: dict[int, dict[str, Any]] = {}
    filter_counts_cache: dict[int, int] = {}
    total_est_tokens = 0

    async def _get_filter_count(fnum: int) -> int:
        if fnum not in filter_counts_cache:
            filter_counts_cache[fnum] = await _count_filter_spec(db, ds.id, filter_specs_cache[fnum])
        return filter_counts_cache[fnum]

    async def _eval_make_set_filter_combo(
        all_nums: list[int], any_nums: list[int], none_nums: list[int]
    ) -> int:
        if not all_nums and not any_nums and not none_nums:
            return total_images
        if len(all_nums) == 1 and not any_nums and not none_nums:
            return await _get_filter_count(all_nums[0])
        if len(any_nums) == 1 and not all_nums and not none_nums:
            return await _get_filter_count(any_nums[0])
        ms_res = await make_set_service.build_make_set(
            db,
            ds.id,
            all_of_specs=[filter_specs_cache[n] for n in all_nums],
            any_of_specs=[filter_specs_cache[n] for n in any_nums],
            none_of_specs=[filter_specs_cache[n] for n in none_nums],
            rank_by=[],
            random_order=False,
            take=None,
            take_percent=None,
            per=None,
            seed="dry-run",
        )
        return ms_res.after_combine_count

    for idx, raw_st in enumerate(raw_steps):
        if not isinstance(raw_st, dict):
            return PlanValidationResult(error=f"Step {idx + 1} must be an object.")
        kind = str(raw_st.get("kind") or "").strip()
        st_title = str(raw_st.get("title") or "").strip()
        raw_params = raw_st.get("params") if isinstance(raw_st.get("params"), dict) else {}

        if kind not in PLAN_STEP_KINDS:
            return PlanValidationResult(
                error=f"Step {idx + 1}: unknown kind {kind!r}. Allowed: {', '.join(PLAN_STEP_KINDS)}."
            )
        if not st_title or len(st_title) > 120:
            return PlanValidationResult(error=f"Step {idx + 1}: title must be 1–120 characters.")

        param_model = _STEP_PARAM_MODELS[kind]
        try:
            parsed = param_model.model_validate(raw_params)
        except ValidationError as exc:
            err_parts = [
                f"{'.'.join(map(str, e.get('loc') or ()))}: {e.get('msg', 'invalid')}"
                for e in exc.errors(include_input=False, include_url=False)[:4]
            ]
            return PlanValidationResult(
                error=f"Step {idx + 1} ({kind}) invalid params: {'; '.join(err_parts)}"
            )
        params = parsed.model_dump(exclude_none=True)

        # VRAM phase ordering: GPU PyTorch scoring must precede vision LLM steps.
        if kind == "ensure_scores":
            if seen_vision_step:
                return PlanValidationResult(
                    error=(
                        f"Step {idx + 1} (ensure_scores) comes after a vision LLM step. "
                        "Move ensure_scores before tag_attributes and visual_audit to avoid VRAM thrashing."
                    )
                )
            if "embeddings" in params.get("checks", []):
                has_prior_embeddings_step = True
        if kind in VISION_STEP_KINDS:
            seen_vision_step = True
            has_vision = True

        # Privacy check for this step.
        needed_privacy = _step_required_privacy(kind, params)
        missing_priv = sorted(c for c in needed_privacy if not privacy.get(c))
        if missing_priv:
            return PlanValidationResult(
                error=(
                    f"Step {idx + 1} ({kind}) needs privacy categor"
                    f"{'ies' if len(missing_priv) > 1 else 'y'} {', '.join(missing_priv)}, "
                    "which this chat does not share."
                )
            )

        # Validate symbolic `from_step` / `audit_step` / `*_steps` references.
        def _check_ref(ref_idx: int, allowed_kinds: frozenset[str], field_name: str) -> str | None:
            if ref_idx >= idx:
                return f"Step {idx + 1} ({kind}): {field_name}={ref_idx} must refer to an earlier step (< {idx})."
            ref_kind = step_kinds_by_idx.get(ref_idx)
            if ref_kind not in allowed_kinds:
                return (
                    f"Step {idx + 1} ({kind}): {field_name}={ref_idx} points to {ref_kind!r}, "
                    f"expected one of {', '.join(sorted(allowed_kinds))}."
                )
            return None

        if "from_step" in params:
            allowed_src = QUOTA_PRODUCER_KINDS if kind == "backfill_quota" else SET_PRODUCER_KINDS
            err = _check_ref(params["from_step"], allowed_src, "from_step")
            if err:
                return PlanValidationResult(error=err)
        if kind == "backfill_quota":
            backfill_rounds += 1
            if backfill_rounds > MAX_AUDIT_BACKFILL_ROUNDS:
                return PlanValidationResult(
                    error=f"At most {MAX_AUDIT_BACKFILL_ROUNDS} backfill_quota rounds are allowed per plan."
                )
            if "audit_step" in params:
                err = _check_ref(params["audit_step"], frozenset({"visual_audit"}), "audit_step")
                if err:
                    return PlanValidationResult(error=err)
            elif not any(k == "visual_audit" for k in step_kinds_by_idx.values()):
                return PlanValidationResult(
                    error=f"Step {idx + 1} (backfill_quota) requires an earlier visual_audit step."
                )
            if "from_step" not in params and not any(
                k in QUOTA_PRODUCER_KINDS for k in step_kinds_by_idx.values()
            ):
                return PlanValidationResult(
                    error=f"Step {idx + 1} (backfill_quota) requires an earlier solve_quota step."
                )
        if kind == "make_set":
            for fld in ("all_of_steps", "any_of_steps", "none_of_steps"):
                for ref_i in params.get(fld) or ():
                    err = _check_ref(ref_i, SET_PRODUCER_KINDS, fld)
                    if err:
                        return PlanValidationResult(error=err)

        # Validate every referenced `filter_number` and `make_set` filter exists in chat
        # and passes privacy checks (Findings 12 & 14).
        referenced_filters: list[tuple[str, int]] = []
        if "filter_number" in params:
            referenced_filters.append(("filter_number", int(params["filter_number"])))
        if kind == "make_set":
            for fld in ("all_of", "any_of", "none_of"):
                for fnum in params.get(fld) or ():
                    referenced_filters.append((fld, int(fnum)))
        if referenced_filters:
            if chat is None:
                return PlanValidationResult(
                    error=f"Step {idx + 1} ({kind}): cannot resolve numbered filters without a chat."
                )
            for fld, fnum in referenced_filters:
                if fnum in filter_specs_cache:
                    spec = filter_specs_cache[fnum]
                else:
                    spec = await analyst_refs.resolve_filter(db, chat.id, fnum)
                    if spec is None:
                        return PlanValidationResult(
                            error=f"Step {idx + 1} ({kind}): [[filter:{fnum}]] ({fld}) was not found in this chat."
                        )
                    filter_priv = await image_set_service.spec_query_privacy_categories(db, ds.id, spec)
                    missing_fpriv = sorted(c for c in filter_priv if not privacy.get(c))
                    if missing_fpriv:
                        return PlanValidationResult(
                            error=(
                                f"Step {idx + 1} ({kind}): [[filter:{fnum}]] needs privacy categor"
                                f"{'ies' if len(missing_fpriv) > 1 else 'y'} {', '.join(missing_fpriv)}, "
                                "which this chat does not share."
                            )
                        )
                    filter_specs_cache[fnum] = spec

        # Kind-specific validation & dry-run estimates.
        tier = 0
        est_images = total_images
        est_tokens = 0
        if "from_step" in params and params["from_step"] in step_est_size:
            est_images = step_est_size[params["from_step"]]
        elif "filter_number" in params:
            est_images = await _get_filter_count(int(params["filter_number"]))

        if kind == "create_axes":
            clean_axes: list[dict[str, Any]] = []
            for ax in parsed.axes:  # type: ignore[attr-defined]
                try:
                    ax_key = attribute_service.normalize_slug_key(ax.key, field_name="axis key")
                except ValueError as exc:
                    return PlanValidationResult(error=f"Step {idx + 1} (create_axes): {exc}")
                if ax_key in attribute_service.RESERVED_AXIS_KEYS:
                    return PlanValidationResult(
                        error=f"Step {idx + 1} (create_axes): {ax_key!r} is a reserved axis key."
                    )
                val_keys: list[str] = []
                clean_vals: list[dict[str, str]] = []
                for v in ax.allowed_values:
                    try:
                        vk = attribute_service.normalize_slug_key(v.key, field_name="value key")
                    except ValueError as exc:
                        return PlanValidationResult(
                            error=f"Step {idx + 1} (create_axes): {exc} (on axis {ax_key!r})."
                        )
                    if vk in val_keys:
                        return PlanValidationResult(
                            error=f"Step {idx + 1} (create_axes): duplicate value key {vk!r} on axis {ax_key!r}."
                        )
                    val_keys.append(vk)
                    clean_vals.append({
                        "key": vk,
                        "label": (v.label or vk.replace("_", " ").title()).strip()[:120],
                        "desc": v.desc.strip()[:300],
                    })
                known_axes.setdefault(ax_key, set(val_keys))
                draft_axes.setdefault(
                    ax_key,
                    _DraftAxis(key=ax_key, kind=ax.kind, allowed_values=clean_vals),
                )
                clean_axes.append({
                    "key": ax_key,
                    "display_name": (ax.display_name or ax_key.replace("_", " ").title()).strip()[:120],
                    "kind": ax.kind,
                    "allowed_values": clean_vals,
                    "rubric": ax.rubric.strip()[:2000],
                })
            params["axes"] = clean_axes
            est_images = 0

        elif kind == "tag_attributes":
            req_axes = params.get("axes")
            if req_axes:
                missing_ax = [k for k in req_axes if k not in known_axes]
                if missing_ax:
                    return PlanValidationResult(
                        error=(
                            f"Step {idx + 1} (tag_attributes): unknown axis key(s) {', '.join(missing_ax)}. "
                            "Add a create_axes step earlier in the plan first."
                        )
                    )
                n_axes = len(req_axes)
            else:
                if not known_axes:
                    return PlanValidationResult(
                        error=(
                            f"Step {idx + 1} (tag_attributes): this dataset has no attribute axes yet. "
                            "Add a create_axes step earlier in the plan."
                        )
                    )
                n_axes = len(known_axes)

            cal_first = est_images > CALIBRATION_AUTO_THRESHOLD and not params.get("force_full", False)
            est_tokens = _estimate_vision_step_tokens(
                provider, model, est_images, n_axes=n_axes, task="attributes",
                batch_mode=str(params.get("batch_mode") or "auto"),
                image_px=params.get("image_px"),
            )
            if cal_first:
                cal_n = min(est_images, int(params.get("calibration_size") or 30))
                cal_tokens = _estimate_vision_step_tokens(
                    provider, model, cal_n, n_axes=n_axes, task="attributes",
                    batch_mode=str(params.get("batch_mode") or "auto"),
                    image_px=params.get("image_px"),
                )
                warnings.append(
                    f"Step {idx + 1} (tag_attributes) targets ~{est_images:,} images (> {CALIBRATION_AUTO_THRESHOLD}), "
                    f"so it will run {cal_n}-image calibration first (~{cal_tokens:,} tokens) and pause for review "
                    f"before full tagging (~{est_tokens:,} tokens total)."
                )

        elif kind == "find_near_duplicates":
            if missing_clip > 0 and not has_prior_embeddings_step:
                return PlanValidationResult(
                    error=(
                        f"Step {idx + 1} (find_near_duplicates): {missing_clip} of {total_images} images "
                        "lack valid CLIP embeddings. Prepend an ensure_scores step with checks=[\"embeddings\", ...]."
                    )
                )

        elif kind == "solve_quota":
            needs_clip = (not params.get("no_dedupe", False)) or float(params.get("diversity_weight", 0.35)) > 0.0
            if needs_clip and missing_clip > 0 and not has_prior_embeddings_step:
                return PlanValidationResult(
                    error=(
                        f"Step {idx + 1} (solve_quota): {missing_clip} of {total_images} images lack valid CLIP "
                        "embeddings needed for deduplication/diversity. Prepend ensure_scores with "
                        'checks=["embeddings", ...] (or set no_dedupe=true and diversity_weight=0).'
                    )
                )
            for c in params.get("constraints") or ():
                ak = str(c["axis"]).strip().lower()
                vk = str(c["value"]).strip().lower()
                c["axis"] = ak
                c["value"] = vk
                if ak not in known_axes:
                    return PlanValidationResult(
                        error=f"Step {idx + 1} (solve_quota): unknown axis {ak!r}. Define it in create_axes first."
                    )
                if vk not in known_axes[ak]:
                    return PlanValidationResult(
                        error=f"Step {idx + 1} (solve_quota): unknown value {vk!r} for axis {ak!r}."
                    )
            for ba in params.get("balance_axes") or ():
                if str(ba).strip().lower() not in known_axes:
                    return PlanValidationResult(
                        error=f"Step {idx + 1} (solve_quota): unknown balance axis {ba!r}."
                    )
            try:
                quota_solver._normalize_constraints(
                    list(params.get("constraints") or []),
                    draft_axes,
                    int(params["target_total"]),
                )
                raw_rank = params.get("rank_by")
                rank_pairs_q = (
                    [(str(r["field"]), str(r.get("direction") or "desc")) for r in raw_rank]
                    if isinstance(raw_rank, list)
                    else None
                )
                quota_solver._normalize_rank_by(rank_pairs_q)
            except ValueError as exc:
                return PlanValidationResult(error=f"Step {idx + 1} (solve_quota): {exc}")
            est_images = min(est_images, int(params["target_total"]))

        elif kind == "visual_audit":
            est_tokens = _estimate_vision_step_tokens(
                provider, model, est_images, n_axes=1, task="visual_audit",
                batch_mode=str(params.get("batch_mode") or "auto"),
                image_px=params.get("image_px"),
            )

        elif kind == "backfill_quota":
            if "from_step" in params and params["from_step"] in step_est_size:
                est_images = step_est_size[params["from_step"]]
            else:
                prev_q = max(
                    (i for i, k in step_kinds_by_idx.items() if k in QUOTA_PRODUCER_KINDS),
                    default=None,
                )
                if prev_q is not None and prev_q in step_est_size:
                    est_images = step_est_size[prev_q]

        elif kind == "make_set":
            if params.get("rank_by"):
                try:
                    quota_solver._normalize_rank_by(
                        [(str(r["field"]), str(r.get("direction") or "desc")) for r in params["rank_by"]]
                    )
                except ValueError as exc:
                    return PlanValidationResult(error=f"Step {idx + 1} (make_set): {exc}")
            all_fnums = [int(n) for n in (params.get("all_of") or ())]
            any_fnums = [int(n) for n in (params.get("any_of") or ())]
            none_fnums = [int(n) for n in (params.get("none_of") or ())]
            all_sidxs = [int(i) for i in (params.get("all_of_steps") or ())]
            if "from_step" in params:
                all_sidxs.append(int(params["from_step"]))
            any_sidxs = [int(i) for i in (params.get("any_of_steps") or ())]
            if any_sidxs:
                base_pool = await _eval_make_set_filter_combo(all_fnums, [], none_fnums)
                any_steps_cap = sum(step_est_size.get(s, total_images) for s in any_sidxs)
                if any_fnums:
                    any_f_pool = await _eval_make_set_filter_combo([], any_fnums, [])
                    any_cap = min(total_images, any_f_pool + any_steps_cap)
                else:
                    any_cap = min(total_images, any_steps_cap)
                est_images = min(base_pool, any_cap)
            else:
                est_images = await _eval_make_set_filter_combo(all_fnums, any_fnums, none_fnums)
            for sidx in all_sidxs:
                if sidx in step_est_size:
                    est_images = min(est_images, step_est_size[sidx])
            if params.get("per") is None:
                est_images = make_set_service._slice_count(
                    est_images,
                    int(params["take"]) if "take" in params else None,
                    float(params["take_percent"]) if "take_percent" in params else None,
                )

        elif kind == "apply_action":
            act_name = params["action"]
            if act_name not in TIER1_ACTIONS:
                return PlanValidationResult(
                    error=(
                        f"Step {idx + 1} (apply_action): {act_name!r} is not allowed in auto-run plans. "
                        f"Only reversible Tier 1 actions ({', '.join(sorted(TIER1_ACTIONS))}) may appear "
                        "in a plan; Tier 2 destructive or generative ops must be proposed as manual actions after."
                    )
                )
            tier = 1
            has_tier1 = True
            if act_name == "set_threshold":
                if not params.get("arg") or params.get("arg2") is None:
                    return PlanValidationResult(
                        error=f"Step {idx + 1} (apply_action set_threshold): requires arg (threshold name) and arg2 (number)."
                    )
                skey, _sval, _fmt = analyst_actions._parse_threshold_spec(
                    str(params["arg"]), str(params["arg2"])
                )
                if skey is None:
                    return PlanValidationResult(
                        error=f"Step {idx + 1} (apply_action set_threshold): {_fmt}"
                    )
                est_images = 0
            else:
                if act_name in ("add_label", "remove_label", "add_trigger_word", "remove_trigger_word") and not (
                    params.get("arg") or ""
                ).strip():
                    return PlanValidationResult(
                        error=f"Step {idx + 1} (apply_action {act_name}): requires non-empty arg."
                    )
                if act_name in ("replace_text", "merge_tags") and (
                    params.get("arg") is None or params.get("arg2") is None
                ):
                    return PlanValidationResult(
                        error=f"Step {idx + 1} (apply_action {act_name}): requires both arg and arg2."
                    )
                if act_name == "move_to_folder" and params.get("arg") is None:
                    return PlanValidationResult(
                        error=f"Step {idx + 1} (apply_action move_to_folder): requires arg (target subfolder)."
                    )
                if (
                    params.get("from_step") is None
                    and params.get("filter_number") is None
                    and params.get("scope") != "all"
                ):
                    return PlanValidationResult(
                        error=(
                            f"Step {idx + 1} (apply_action {act_name}): specify from_step, "
                            'filter_number, or scope="all".'
                        )
                    )
                action = analyst_actions.ACTIONS.get(act_name)
                if action is None or not action.inline or action.undo is None:
                    return PlanValidationResult(
                        error=f"Step {idx + 1} (apply_action {act_name}): action is not available for inline plan execution."
                    )
                if action.clean_args is not None:
                    cleaned_pair = await action.clean_args(db, params.get("arg") or "", params.get("arg2"))
                    if cleaned_pair is None:
                        return PlanValidationResult(
                            error=f"Step {idx + 1} (apply_action {act_name}): invalid arguments."
                        )
                elif action.clean_arg is not None:
                    cleaned_one = await action.clean_arg(db, params.get("arg") or "")
                    if act_name == "add_label":
                        if cleaned_one is None:
                            return PlanValidationResult(
                                error=f"Step {idx + 1} (apply_action add_label): invalid label name."
                            )
                        planned_labels.add(cleaned_one.casefold())
                    elif act_name == "remove_label":
                        if cleaned_one is None:
                            try:
                                cand = label_service.clean_label_name(params.get("arg") or "")
                            except HTTPException as exc:
                                return PlanValidationResult(
                                    error=f"Step {idx + 1} (apply_action remove_label): {exc.detail}"
                                )
                            if cand.casefold() not in planned_labels:
                                return PlanValidationResult(
                                    error=(
                                        f"Step {idx + 1} (apply_action remove_label): label {cand!r} "
                                        "does not exist and is not added by an earlier step in this plan."
                                    )
                                )
                    elif cleaned_one is None:
                        return PlanValidationResult(
                            error=f"Step {idx + 1} (apply_action {act_name}): invalid argument."
                        )

        step_kinds_by_idx[idx] = kind
        step_est_size[idx] = est_images
        total_est_tokens += est_tokens
        validated_steps.append({
            "step_index": idx,
            "kind": kind,
            "tier": tier,
            "title": st_title,
            "params": params,
            "estimate": {"images": est_images, "tokens": est_tokens},
        })

    if stale_scores_count > 0 and not any(s["kind"] == "ensure_scores" for s in validated_steps):
        warnings.append(
            f"{stale_scores_count} image(s) have stale scores from earlier edits; consider prepending ensure_scores."
        )

    if has_tier1 and not thresholds.analyst_plan_allow_tier1:
        warnings.append(
            "This plan includes Tier 1 edit step(s), but 'Allow plans to auto-run reversible edits' "
            "is currently OFF in Settings -> Analyst. Enable it there and tick the Plan Card confirmation "
            "box before approving, or remove the Tier 1 step."
        )

    if has_vision:
        if provider is None or not model:
            warnings.append("Select a vision-capable provider and model before approving this plan.")
        else:
            elig_err = attribute_tagger.eligibility_error(provider, model)
            if elig_err:
                warnings.append(f"Vision check required before approval: {elig_err}")

    if provider is not None and provider_is_billed(provider) and total_est_tokens > 0:
        daily_used = await chat_runner.billed_used(db)
        daily_cap = int(thresholds.analyst_daily_budget_tokens)
        plan_cap = int(thresholds.analyst_plan_budget_tokens)
        if total_est_tokens > plan_cap:
            warnings.append(
                f"Estimated tokens (~{total_est_tokens:,}) exceed the default per-plan cap ({plan_cap:,}); "
                "you can raise the cap on the Plan Card."
            )
        if daily_used + total_est_tokens > daily_cap:
            warnings.append(
                f"Estimated tokens (~{total_est_tokens:,}) plus today's usage ({daily_used:,}) exceed the "
                f"daily billed cap ({daily_cap:,})."
            )

    draft = {
        "title": title,
        "goal": goal,
        "estimated_tokens": total_est_tokens,
        "has_tier1_steps": has_tier1,
        "steps": validated_steps,
        "warnings": warnings,
    }
    return PlanValidationResult(draft=draft, warnings=warnings)


def _estimate_vision_step_tokens(
    provider: OpenAIProvider | None,
    model: str,
    image_count: int,
    *,
    n_axes: int,
    task: str,
    batch_mode: str = "auto",
    image_px: int | None = None,
) -> int:
    if image_count <= 0:
        return 0
    prov_max_px = max(
        1,
        int(getattr(provider, "max_image_px", None) or analyst_images.DEFAULT_IMAGE_PX),
    )
    single_px = min(image_px, prov_max_px) if image_px else prov_max_px
    cell_px = min(image_px or vision_batching.DEFAULT_CELL_PX, prov_max_px)
    sheet_px = min(image_px or vision_batching.DEFAULT_SHEET_PX, prov_max_px)

    if task == "visual_audit":
        arm = visual_audit_service.resolve_audit_batch_mode(
            batch_mode if batch_mode in visual_audit_service.AUDIT_BATCH_MODES else "auto",
            provider,
            model or None,
        )
        batch_size = 4 if arm == "multi_part" else 1
        if provider is not None and model:
            tok_cell = attribute_tagger._provider_image_tokens_at(provider, model, cell_px)
            tok_single = attribute_tagger._provider_image_tokens_at(provider, model, single_px)
        else:
            tok_cell = 258
            tok_single = analyst_images.fallback_image_tokens(single_px)
        if arm == "multi_part":
            single_imgs = 1 if (image_count % batch_size == 1) else 0
            multi_imgs = image_count - single_imgs
            img_tokens = multi_imgs * tok_cell + single_imgs * tok_single
        else:
            img_tokens = image_count * tok_single
        batches = math.ceil(image_count / batch_size)
        return img_tokens + image_count * 48 + batches * 240

    # `attributes`
    try:
        arm = vision_batching.resolve_batch_mode(batch_mode, provider, model or None)
    except ValueError:
        arm = "1x1"
    bs, _cols, _rows = vision_batching.arm_geometry(arm)
    batches = math.ceil(image_count / max(1, bs))
    if provider is not None and model:
        tok_single = attribute_tagger._provider_image_tokens_at(provider, model, single_px)
        tok_cell = attribute_tagger._provider_image_tokens_at(provider, model, cell_px)
        tok_sheet = attribute_tagger._provider_image_tokens_at(provider, model, sheet_px)
    else:
        tok_single = analyst_images.fallback_image_tokens(single_px)
        tok_cell = 258
        tok_sheet = 512
    if arm in ("sheet_2x2", "sheet_3x3"):
        single_batches = 1 if (image_count % bs == 1) else 0
        sheet_batches = batches - single_batches
        img_tokens = sheet_batches * tok_sheet + single_batches * tok_single
    elif arm == "multi_part":
        single_imgs = 1 if (image_count % bs == 1) else 0
        multi_imgs = image_count - single_imgs
        img_tokens = multi_imgs * tok_cell + single_imgs * tok_single
    else:
        img_tokens = image_count * tok_single
    prompt_tokens = batches * (180 + n_axes * 45)
    out_tokens = image_count * (20 + n_axes * 12)
    return img_tokens + prompt_tokens + out_tokens


# ── Creation & serialization helpers ───────────────────────────────────────────


async def create_draft_plan(
    db: AsyncSession,
    *,
    chat_id: str,
    message_id: int,
    dataset_id: str,
    draft: dict[str, Any],
) -> AnalystPlan:
    """Persist a staged `propose_plan` draft bound to a committed assistant `ChatMessage`."""
    plan = AnalystPlan(
        chat_id=chat_id,
        message_id=message_id,
        dataset_id=dataset_id,
        title=str(draft.get("title") or "")[:200],
        goal=str(draft.get("goal") or ""),
        status="draft",
        estimated_tokens=int(draft.get("estimated_tokens") or 0),
        current_step_index=0,
        privacy_snapshot={},
        axes_rubric_hashes={},
        allow_tier1=False,
        summary_json={"draft_warnings": list(draft.get("warnings") or [])},
    )
    db.add(plan)
    await db.flush()
    for st in draft.get("steps") or ():
        db.add(
            AnalystPlanStep(
                plan_id=plan.id,
                step_index=int(st["step_index"]),
                kind=str(st["kind"]),
                tier=int(st.get("tier") or 0),
                title=str(st.get("title") or "")[:200],
                status="pending",
                params_json=dict(st.get("params") or {}),
                result_json={"estimate": st.get("estimate")} if st.get("estimate") else None,
            )
        )
    await db.flush()
    await db.refresh(plan)
    return plan


_ACTION_LABELS: dict[str, str] = {
    "add_label": "Add label",
    "remove_label": "Remove label",
    "move_to_folder": "Move to folder",
    "replace_text": "Replace caption text",
    "add_trigger_word": "Add trigger word",
    "remove_trigger_word": "Remove trigger word",
    "merge_tags": "Merge tags",
    "set_threshold": "Set threshold",
}


def _describe_scope(params: dict[str, Any], *, default_label: str = "entire dataset") -> str:
    if params.get("from_step") is not None:
        return f"output of Step {int(params['from_step']) + 1}"
    if params.get("filter_number") is not None:
        return f"filter #{int(params['filter_number'])}"
    if params.get("scope") == "threshold":
        return "app-wide quality threshold"
    return default_label


def describe_plan_step(
    plan: AnalystPlan,
    step: AnalystPlanStep,
    *,
    provider: OpenAIProvider | None = None,
) -> list[str]:
    """Generate exact, server-authored description lines directly from `step.params_json`
    (never the model's `step.title`) so the Plan Card shows exactly what will run."""
    params = step.params_json if isinstance(step.params_json, dict) else {}
    kind = step.kind

    if kind == "apply_action":
        act = str(params.get("action") or "")
        label = _ACTION_LABELS.get(act, act)
        arg = params.get("arg")
        arg2 = params.get("arg2")
        if act == "set_threshold":
            return [
                f"Action: {label} ({act}) — {arg} = {arg2}",
                "Scope: app-wide quality threshold",
            ]
        if act in ("replace_text", "merge_tags"):
            return [
                f'Action: {label} ({act}) — "{arg}" -> "{arg2}"',
                f"Scope: {_describe_scope(params)}",
            ]
        if act == "move_to_folder":
            dest = arg if arg else "(dataset root)"
            return [
                f'Action: {label} ({act}) — "{dest}"',
                f"Scope: {_describe_scope(params)}",
            ]
        if arg is not None and arg2 is not None:
            act_line = f'Action: {label} ({act}) — "{arg}" -> "{arg2}"'
        elif arg is not None:
            act_line = f'Action: {label} ({act}) — "{arg}"'
        else:
            act_line = f"Action: {label} ({act})"
        return [act_line, f"Scope: {_describe_scope(params)}"]

    if kind == "visual_audit":
        lines: list[str] = []
        goal = str(params.get("audit_goal") or "").strip()
        if goal:
            lines.append(f"Goal: {goal}")
        lines.append(f"Scope: {_describe_scope(params)}")
        bm = params.get("batch_mode")
        if bm and bm != "auto":
            lines.append(f"Batch mode: {bm}")
        img_px = params.get("image_px")
        if isinstance(img_px, int) and not isinstance(img_px, bool):
            prov_max = (
                max(1, int(getattr(provider, "max_image_px", None) or analyst_images.DEFAULT_IMAGE_PX))
                if provider is not None
                else None
            )
            eff_px = min(img_px, prov_max) if prov_max is not None else img_px
            if prov_max is not None and eff_px < img_px:
                lines.append(f"Image resolution: {eff_px} px (clamped from {img_px} px)")
            else:
                lines.append(f"Image resolution: {eff_px} px")
        raw_lossless = params.get("lossless_images", True)
        lossless = raw_lossless if isinstance(raw_lossless, bool) else True
        lines.append(
            "Image encoding: PNG (lossless)"
            if lossless
            else "Image encoding: JPEG (q=90)"
        )
        return lines

    if kind == "solve_quota":
        lines = [f"Target: {params.get('target_total')} images"]
        for c in params.get("constraints") or ():
            if not isinstance(c, dict):
                continue
            bounds: list[str] = []
            if c.get("min_count") is not None:
                bounds.append(f">= {c['min_count']}")
            if c.get("max_count") is not None:
                bounds.append(f"<= {c['max_count']}")
            if c.get("min_percent") is not None:
                bounds.append(f">= {float(c['min_percent']):g}%")
            if c.get("max_percent") is not None:
                bounds.append(f"<= {float(c['max_percent']):g}%")
            bound_txt = f" ({', '.join(bounds)})" if bounds else ""
            lines.append(f"Constraint: {c.get('axis')}={c.get('value')}{bound_txt}")
        balance = params.get("balance_axes")
        if balance:
            lines.append(f"Balance axes: {', '.join(str(a) for a in balance)}")
        lines.append(f"Scope: {_describe_scope(params)}")
        if params.get("no_dedupe"):
            lines.append("Deduplication: off")
        return lines

    if kind == "tag_attributes":
        axes = params.get("axes")
        axes_txt = ", ".join(str(a) for a in axes) if axes else "all dataset axes"
        lines = [f"Axes: {axes_txt}", f"Scope: {_describe_scope(params)}"]
        if params.get("force_full"):
            lines.append("Mode: force full run (skip calibration)")
        bm = params.get("batch_mode")
        if bm and bm != "auto":
            lines.append(f"Batch mode: {bm}")
        img_px = params.get("image_px")
        if isinstance(img_px, int) and not isinstance(img_px, bool):
            prov_max = (
                max(1, int(getattr(provider, "max_image_px", None) or analyst_images.DEFAULT_IMAGE_PX))
                if provider is not None
                else None
            )
            eff_px = min(img_px, prov_max) if prov_max is not None else img_px
            if prov_max is not None and eff_px < img_px:
                lines.append(f"Image resolution: {eff_px} px (clamped from {img_px} px)")
            else:
                lines.append(f"Image resolution: {eff_px} px")
        return lines

    if kind == "create_axes":
        lines = []
        for ax in params.get("axes") or ():
            if not isinstance(ax, dict):
                continue
            vals = ", ".join(
                str(v.get("key") or "")
                for v in (ax.get("allowed_values") or ())
                if isinstance(v, dict) and v.get("key")
            )
            lines.append(f"Axis {ax.get('key')} ({ax.get('kind', 'single')}): {vals}")
        return lines

    if kind == "ensure_scores":
        checks = ", ".join(str(c) for c in (params.get("checks") or ["technical", "aesthetic", "embeddings"]))
        only = "unscored only" if params.get("only_unscored", True) else "rescore all"
        return [f"Checks: {checks} ({only})", f"Scope: {_describe_scope(params)}"]

    if kind == "find_near_duplicates":
        sim = float(params.get("similarity_min", 0.96))
        keep = str(params.get("keep_by") or "blur_score")
        return [f"Similarity >= {sim:g}, keep best by {keep}", f"Scope: {_describe_scope(params)}"]

    if kind == "backfill_quota":
        parts: list[str] = []
        if params.get("from_step") is not None:
            parts.append(f"quota from Step {int(params['from_step']) + 1}")
        if params.get("audit_step") is not None:
            parts.append(f"drops from Step {int(params['audit_step']) + 1}")
        if parts:
            return [f"Replace dropped slots ({', '.join(parts)})"]
        return ["Replace dropped quota slots from previous visual audit"]

    if kind == "make_set":
        src_parts: list[str] = []
        if params.get("from_step") is not None:
            src_parts.append(f"Step {int(params['from_step']) + 1}")
        for fld, prefix in (("all_of", "all of"), ("any_of", "any of"), ("none_of", "excluding")):
            vals = params.get(fld)
            if vals:
                src_parts.append(f"{prefix} " + ", ".join(f"filter #{int(n)}" for n in vals))
        for fld, prefix in (
            ("all_of_steps", "all of"),
            ("any_of_steps", "any of"),
            ("none_of_steps", "excluding"),
        ):
            vals = params.get(fld)
            if vals:
                src_parts.append(f"{prefix} " + ", ".join(f"Step {int(i) + 1}" for i in vals))
        sel_parts: list[str] = []
        if params.get("take") is not None:
            sel_parts.append(f"take {int(params['take'])}")
        elif params.get("take_percent") is not None:
            sel_parts.append(f"take {float(params['take_percent']):g}%")
        if params.get("per"):
            sel_parts.append(f"per {params['per']}")
        if params.get("rank_by"):
            rank_txt = ", ".join(
                f"{r.get('field')} {r.get('direction', 'desc')}"
                for r in params["rank_by"]
                if isinstance(r, dict)
            )
            if rank_txt:
                sel_parts.append(f"rank by {rank_txt}")
        elif params.get("random"):
            sel_parts.append("random order")
        lines = []
        if sel_parts:
            lines.append("Select: " + ", ".join(sel_parts))
        lines.append(f"Scope: {', '.join(src_parts) if src_parts else 'entire dataset'}")
        return lines

    return []


def enrich_plan_out(
    plan: AnalystPlan,
    out: Any,
    *,
    tokens_used: int | None = None,
    provider: OpenAIProvider | None = None,
) -> Any:
    """Attach sync runtime fields (`wakeup_pending`, optional `tokens_used`, and
    server-authored step `details`) onto an `AnalystPlanOut` model."""
    out.wakeup_pending = is_wakeup_pending(plan.id)
    if tokens_used is not None:
        out.tokens_used = tokens_used
    steps_by_id = {s.id: s for s in (plan.steps or [])}
    for step_out in out.steps:
        orm_step = steps_by_id.get(step_out.id)
        if orm_step is not None:
            step_out.details = describe_plan_step(plan, orm_step, provider=provider)
    return out


async def is_audit_overrides_locked(
    db: AsyncSession, run: VisualAuditRun
) -> tuple[bool, str | None]:
    """Return `(True, reason)` when `run` belongs to a plan whose downstream
    `backfill_quota` step for this audit has already completed or been skipped."""
    if not run.plan_id:
        return False, None
    plan = await db.get(AnalystPlan, run.plan_id)
    if plan is None:
        return False, None
    audit_step = next(
        (
            s for s in (plan.steps or [])
            if s.kind == "visual_audit"
            and isinstance(s.result_json, dict)
            and s.result_json.get("audit_run_id") == run.id
        ),
        None,
    )
    if audit_step is None:
        return False, None
    for s in plan.steps or ():
        if s.step_index <= audit_step.step_index or s.kind != "backfill_quota":
            continue
        target_audit_idx = (s.params_json or {}).get("audit_step")
        if target_audit_idx is None:
            has_later_audit = any(
                audit_step.step_index < other.step_index < s.step_index
                and other.kind == "visual_audit"
                for other in (plan.steps or ())
            )
            if has_later_audit:
                continue
        elif int(target_audit_idx) != audit_step.step_index:
            continue
        if s.status == "running":
            return (
                True,
                f"Overrides are locked while backfill (Step {s.step_index + 1}) is running.",
            )
        if s.status == "done":
            return (
                True,
                f"Overrides are locked because backfill (Step {s.step_index + 1}) has already run.",
            )
        if s.status == "skipped":
            return (
                True,
                f"Overrides are locked because backfill (Step {s.step_index + 1}) was already skipped.",
            )
    return False, None


async def sync_audit_step_result(db: AsyncSession, audit_run_id: str) -> None:
    """Refresh the owning `AnalystPlanStep.result_json` and plan summary counts after
    a visual audit verdict override (in the same DB transaction)."""
    run = await db.get(VisualAuditRun, audit_run_id)
    if run is None or not run.plan_id:
        return
    plan = await db.get(AnalystPlan, run.plan_id)
    if plan is None:
        return
    audit_step = next(
        (
            s for s in (plan.steps or [])
            if s.kind == "visual_audit"
            and isinstance(s.result_json, dict)
            and s.result_json.get("audit_run_id") == audit_run_id
        ),
        None,
    )
    if audit_step is None:
        return
    summary = await visual_audit_service.audit_summary_dict(db, audit_run_id)
    if summary:
        audit_step.result_json = summary
        _update_plan_summary(plan)


async def compute_plan_drift(
    db: AsyncSession,
    plan: AnalystPlan,
    chat: Chat | None,
    *,
    exclude_step_ids: set[str] | None = None,
) -> list[str]:
    """Return human-readable drift warnings between pinned approval state and live DB state."""
    warnings: list[str] = []
    excluded = exclude_step_ids or set()
    remaining = [
        s for s in (plan.steps or [])
        if s.id not in excluded
        and s.status in ("pending", "running", "awaiting_calibration", "failed", "cancelled")
    ]
    if not remaining:
        return warnings

    needs_vision = any(s.kind in VISION_STEP_KINDS for s in remaining)
    needs_tier1 = any(s.tier == 1 for s in remaining)

    if needs_vision:
        if not plan.provider_id:
            warnings.append("The plan's provider was deleted.")
        else:
            prov = await db.get(OpenAIProvider, plan.provider_id)
            if prov is None:
                warnings.append("The plan's provider was deleted.")
            else:
                elig = attribute_tagger.eligibility_error(prov, plan.model)
                if elig:
                    warnings.append(f"Vision provider/model drift: {elig}")

    if chat is not None and plan.privacy_snapshot:
        plan_prov = await db.get(OpenAIProvider, plan.provider_id) if plan.provider_id else None
        live_privacy = await _effective_plan_privacy(db, chat, plan_prov)
        needed: set[str] = set()
        for s in remaining:
            needed |= await _step_required_privacy_with_filters(
                db, plan.dataset_id, plan.chat_id, s.kind, s.params_json or {}, plan=plan, step=s
            )
        dropped = sorted(c for c in needed if plan.privacy_snapshot.get(c) and not live_privacy.get(c))
        if dropped:
            warnings.append(
                f"Chat privacy tightened since approval (disabled: {', '.join(dropped)})."
            )

    if plan.axes_rubric_hashes:
        live_hashes = await _axes_rubric_snapshot(db, plan.dataset_id)
        changed = [
            k for k, h in plan.axes_rubric_hashes.items()
            if live_hashes.get(k) != h
        ]
        if changed:
            warnings.append(
                f"Attribute axis rubric/values changed since approval ({', '.join(sorted(changed))})."
            )

    if needs_tier1:
        thresholds = await get_thresholds(db)
        if not thresholds.analyst_plan_allow_tier1:
            warnings.append(
                "Tier 1 auto-execution was turned OFF in Settings -> Analyst since this plan was approved."
            )

    return warnings


async def plan_tokens_used(
    db: AsyncSession,
    plans: Sequence[AnalystPlan],
    *,
    providers_by_id: dict[str, OpenAIProvider] | None = None,
) -> dict[str, int]:
    """Batch-compute live `tokens_used` per plan id without N+1 queries.

    Returns `{}` with 0 queries when `plans` is empty. Otherwise runs at most two
    batched `IN`-clause queries (`OpenAIProvider` and `LlmUsage`), returning billed
    totals for billed providers and all-row totals for free/local or deleted providers.
    """
    if not plans:
        return {}

    if providers_by_id is None:
        prov_ids = {p.provider_id for p in plans if p.provider_id}
        providers_by_id = {}
        if prov_ids:
            rows = (
                await db.execute(select(OpenAIProvider).where(OpenAIProvider.id.in_(prov_ids)))
            ).scalars().all()
            providers_by_id = {pr.id: pr for pr in rows}

    plan_ids = [p.id for p in plans]
    usage_rows = (
        await db.execute(
            select(
                LlmUsage.plan_id,
                LlmUsage.billed,
                func.coalesce(func.sum(LlmUsage.tokens_in + LlmUsage.tokens_out), 0),
            )
            .where(LlmUsage.plan_id.in_(plan_ids))
            .group_by(LlmUsage.plan_id, LlmUsage.billed)
        )
    ).all()
    billed_totals: dict[str, int] = {}
    all_totals: dict[str, int] = {}
    for pid, is_billed, total in usage_rows:
        if pid is None:
            continue
        t = int(total or 0)
        all_totals[pid] = all_totals.get(pid, 0) + t
        if is_billed:
            billed_totals[pid] = billed_totals.get(pid, 0) + t

    totals: dict[str, int] = {}
    for plan in plans:
        prov = providers_by_id.get(plan.provider_id) if plan.provider_id else None
        billed = prov is not None and provider_is_billed(prov)
        totals[plan.id] = billed_totals.get(plan.id, 0) if billed else all_totals.get(plan.id, 0)
    return totals


async def serialize_plans(db: AsyncSession, plans: list[AnalystPlan]) -> list[dict[str, Any]]:
    """Batch-serialize multiple `AnalystPlan` rows without N+1 lookups."""
    if not plans:
        return []
    from backend.schemas.analyst_plan import AnalystPlanOut

    thresholds = await get_thresholds(db)
    allow_tier1_setting = bool(thresholds.analyst_plan_allow_tier1)

    chat_ids = {p.chat_id for p in plans if p.chat_id}
    chats_by_id: dict[str, Chat] = {}
    if chat_ids:
        rows = (await db.execute(select(Chat).where(Chat.id.in_(chat_ids)))).scalars().all()
        chats_by_id = {c.id: c for c in rows}

    prov_ids = {p.provider_id for p in plans if p.provider_id}
    provs_by_id: dict[str, OpenAIProvider] = {}
    if prov_ids:
        rows = (await db.execute(select(OpenAIProvider).where(OpenAIProvider.id.in_(prov_ids)))).scalars().all()
        provs_by_id = {pr.id: pr for pr in rows}

    ds_ids = {p.dataset_id for p in plans if p.dataset_id}
    ds_by_id: dict[str, Dataset] = {}
    if ds_ids:
        rows = (await db.execute(select(Dataset).where(Dataset.id.in_(ds_ids)))).scalars().all()
        ds_by_id = {d.id: d for d in rows}

    tokens_by_id = await plan_tokens_used(db, plans, providers_by_id=provs_by_id)

    serialized: list[dict[str, Any]] = []
    for plan in plans:
        chat = chats_by_id.get(plan.chat_id)
        prov = provs_by_id.get(plan.provider_id) if plan.provider_id else None
        dataset = ds_by_id.get(plan.dataset_id)
        drift = (
            await compute_plan_drift(db, plan, chat)
            if plan.status in ("paused", "paused_budget", "paused_error", "awaiting_calibration")
            else []
        )
        out = AnalystPlanOut.model_validate(plan)
        out.has_tier1_steps = any(s.tier == 1 for s in (plan.steps or []))
        out.tier1_setting_enabled = allow_tier1_setting
        out.drift_warnings = drift
        out.chat_title = chat.title if chat is not None else None
        out.provider_name = prov.name if prov is not None else None
        out.dataset_name = dataset.name if dataset is not None else None
        enrich_plan_out(plan, out, tokens_used=tokens_by_id.get(plan.id, 0), provider=prov)
        serialized.append(out.model_dump())
    return serialized


async def serialize_plan(db: AsyncSession, plan: AnalystPlan) -> dict[str, Any]:
    """Build an `AnalystPlanOut`-compatible dict with live tokens_used and drift warnings."""
    return (await serialize_plans(db, [plan]))[0]


# ── Lifecycle transitions ──────────────────────────────────────────────────────


async def _get_plan_for_chat(db: AsyncSession, chat_id: str, plan_id: str) -> tuple[Chat, AnalystPlan]:
    chat = await db.get(Chat, chat_id)
    if chat is None:
        raise HTTPException(404, "Chat not found")
    plan = await db.get(AnalystPlan, plan_id)
    if plan is None or plan.chat_id != chat_id:
        raise HTTPException(404, "Plan not found")
    return chat, plan


async def _ensure_no_other_active_plan(db: AsyncSession, dataset_id: str, *, exclude_id: str) -> None:
    has_running_step = (
        select(AnalystPlanStep.id)
        .where(
            AnalystPlanStep.plan_id == AnalystPlan.id,
            AnalystPlanStep.status == "running",
        )
        .exists()
    )
    other = await db.scalar(
        select(AnalystPlan.id).where(
            AnalystPlan.dataset_id == dataset_id,
            or_(
                AnalystPlan.status.in_(PLAN_ACTIVE_STATUSES),
                and_(AnalystPlan.status == "paused", has_running_step),
            ),
            AnalystPlan.id != exclude_id,
        ).limit(1)
    )
    if other is not None:
        raise HTTPException(
            409, "Another analyst plan is already running on this dataset. Pause or cancel it first."
        )


async def approve_and_start_plan(
    db: AsyncSession,
    chat_id: str,
    plan_id: str,
    *,
    allow_tier1: bool = False,
    max_tokens_budget: int | None = None,
    provider_id: str | None = None,
    model: str | None = None,
    visual_audit_lossless_images: bool | None = None,
) -> AnalystPlan:
    """Approve a `draft` plan, acquire its plan-scoped `dataset_busy` hold, and start executing."""
    _chat0, _plan0 = await _get_plan_for_chat(db, chat_id, plan_id)
    ds_id = _plan0.dataset_id

    async with _dataset_plan_lock(ds_id):
        async with _plan_lock(plan_id):
            # Close the pre-lock read transaction so the locked checks open a fresh WAL snapshot.
            await db.rollback()
            chat, plan = await _get_plan_for_chat(db, chat_id, plan_id)
            if plan.status != "draft":
                raise HTTPException(
                    409, f"Only a draft plan can be approved (current status: {plan.status})."
                )

            await _ensure_no_other_active_plan(db, ds_id, exclude_id=plan.id)
            ensure_not_busy(ds_id)

            thresholds = await get_thresholds(db)
            has_tier1 = any(s.tier == 1 for s in plan.steps)
            if has_tier1:
                if not thresholds.analyst_plan_allow_tier1:
                    raise HTTPException(
                        409,
                        "This plan contains Tier 1 edit step(s), but Tier 1 plan execution is OFF in "
                        "Settings -> Analyst. Enable it there before approving.",
                    )
                if not allow_tier1:
                    raise HTTPException(
                        409,
                        "This plan contains Tier 1 edit step(s). Tick the confirmation box on the Plan Card "
                        "to opt in before approving.",
                    )

            eff_provider_id = provider_id if provider_id is not None else chat.provider_id
            prov = await db.get(OpenAIProvider, eff_provider_id) if eff_provider_id else None
            if eff_provider_id and prov is None:
                raise HTTPException(404, "Provider not found")
            eff_model = (
                (model or "").strip()
                or ((chat.model or "").strip() if (prov is not None and prov.id == chat.provider_id) else "")
                or ((prov.default_model or "").strip() if prov is not None else "")
            )

            has_vision = any(s.kind in VISION_STEP_KINDS for s in plan.steps)
            if has_vision:
                if prov is None or not eff_model:
                    raise HTTPException(
                        409, "Choose a vision-capable provider and model before approving this plan."
                    )
                await attribute_tagger.check_eligible(db, prov.id, eff_model)

            billed = prov is not None and provider_is_billed(prov)
            if billed and has_vision:
                daily_used = await chat_runner.billed_used(db)
                if daily_used >= int(thresholds.analyst_daily_budget_tokens):
                    raise HTTPException(
                        409,
                        f"Daily billed token budget already reached ({daily_used:,} / "
                        f"{int(thresholds.analyst_daily_budget_tokens):,} tokens). Raise it in Settings -> Analyst.",
                    )

            privacy = await _effective_plan_privacy(db, chat, prov)
            needed_privacy: set[str] = set()
            for s in plan.steps:
                needed_privacy |= await _step_required_privacy_with_filters(
                    db, ds_id, chat.id, s.kind, s.params_json or {}
                )
            missing_priv = sorted(c for c in needed_privacy if not privacy.get(c))
            if missing_priv:
                raise HTTPException(
                    409,
                    f"This chat no longer shares required privacy categories: {', '.join(missing_priv)}.",
                )

            eff_budget = max_tokens_budget
            if eff_budget is None and billed:
                eff_budget = int(thresholds.analyst_plan_budget_tokens)

            rubric_hashes = await _axes_rubric_snapshot(db, ds_id)

            # Re-verify no competing active plan, claim `draft -> running` atomically,
            # then check and acquire `dataset_busy` with zero awaits in between.
            await _ensure_no_other_active_plan(db, ds_id, exclude_id=plan.id)
            now = utcnow()
            claim_res = await db.execute(
                update(AnalystPlan)
                .where(AnalystPlan.id == plan.id, AnalystPlan.status == "draft")
                .values(
                    provider_id=prov.id if prov is not None else None,
                    model=eff_model,
                    privacy_snapshot=dict(privacy),
                    axes_rubric_hashes=rubric_hashes,
                    allow_tier1=bool(has_tier1 and allow_tier1 and thresholds.analyst_plan_allow_tier1),
                    max_tokens_budget=eff_budget,
                    status="running",
                    started_at=now,
                    pause_reason=None,
                    error_msg=None,
                    updated_at=now,
                )
                .execution_options(synchronize_session="fetch")
            )
            if (claim_res.rowcount or 0) != 1:
                await db.rollback()
                raise HTTPException(409, "Plan was already approved or changed concurrently.")

            if visual_audit_lossless_images is not None:
                for st in plan.steps or ():
                    if st.kind == "visual_audit":
                        updated_params = dict(st.params_json or {})
                        updated_params["lossless_images"] = bool(visual_audit_lossless_images)
                        st.params_json = updated_params

            try:
                ensure_not_busy(ds_id)
                acquire_plan_busy(ds_id, plan.id)
            except Exception:
                await db.rollback()
                raise

            try:
                await db.commit()
            except Exception:
                release_plan_busy(ds_id, plan.id)
                raise

    await _advance_plan_steps(plan_id)
    db.expire_all()
    refreshed = await db.get(AnalystPlan, plan_id)
    return refreshed if refreshed is not None else plan


async def reject_plan(db: AsyncSession, chat_id: str, plan_id: str) -> AnalystPlan:
    async with _plan_lock(plan_id):
        db.expire_all()
        _chat, plan = await _get_plan_for_chat(db, chat_id, plan_id)
        if plan.status != "draft":
            raise HTTPException(409, f"Only a draft plan can be rejected (current status: {plan.status}).")
        plan.status = "rejected"
        plan.finished_at = utcnow()
        await db.commit()
        await db.refresh(plan)
        return plan


async def pause_plan(db: AsyncSession, chat_id: str, plan_id: str) -> AnalystPlan:
    active_job_ids: list[str] = []
    pending_cancelled_jobs: list[BackgroundJob] = []
    release_now = False
    async with _plan_lock(plan_id):
        db.expire_all()
        _chat, plan = await _get_plan_for_chat(db, chat_id, plan_id)
        if plan.status not in ("running", "waking"):
            raise HTTPException(409, f"Plan cannot be paused from status {plan.status!r}.")
        _bump_wakeup_token(plan.id)
        now = utcnow()
        has_inflight_step = False
        for step in plan.steps or ():
            if step.status != "running":
                continue
            if step.job_id:
                jrow = await db.get(BackgroundJob, step.job_id)
                if jrow is not None and jrow.status == "pending":
                    jrow.status = "cancelled"
                    jrow.finished_at = now
                    step.status = "cancelled"
                    step.finished_at = now
                    pending_cancelled_jobs.append(jrow)
                    continue
                if jrow is not None and jrow.status == "running":
                    active_job_ids.append(step.job_id)
                    has_inflight_step = True
                    continue
            has_inflight_step = True
        plan.status = "paused"
        if has_inflight_step:
            plan.pause_reason = "Pausing… finishing the current batch."
        else:
            plan.pause_reason = "Paused by user."
            release_now = True
        await db.commit()
        ds_id = plan.dataset_id
        pid = plan.id

    for jrow in pending_cancelled_jobs:
        await job_queue.settle_pending_cancel(jrow)
    for jid in active_job_ids:
        job_queue.request_cancel(jid)
    if release_now:
        release_plan_busy(ds_id, pid)
    await db.refresh(plan)
    return plan


async def cancel_plan(db: AsyncSession, chat_id: str, plan_id: str) -> AnalystPlan:
    active_job_ids: list[str] = []
    async with _plan_lock(plan_id):
        db.expire_all()
        _chat, plan = await _get_plan_for_chat(db, chat_id, plan_id)
        if plan.status in ("completed", "cancelled", "rejected"):
            raise HTTPException(409, f"Plan is already {plan.status}.")
        _bump_wakeup_token(plan.id)
        now = utcnow()
        for step in plan.steps:
            if step.status == "running" and step.job_id:
                active_job_ids.append(step.job_id)
                jrow = await db.get(BackgroundJob, step.job_id)
                if jrow is not None and jrow.status == "pending":
                    jrow.status = "cancelled"
                    jrow.finished_at = now
            if step.status in ("pending", "running", "awaiting_calibration"):
                step.status = "cancelled"
                step.finished_at = now
        plan.status = "cancelled"
        plan.finished_at = now
        plan.pause_reason = None
        if isinstance(plan.summary_json, dict) and (
            "audit_review_run_id" in plan.summary_json
            or "audit_review_step_index" in plan.summary_json
        ):
            summary = dict(plan.summary_json)
            summary.pop("audit_review_run_id", None)
            summary.pop("audit_review_step_index", None)
            plan.summary_json = summary
        await db.commit()
        ds_id = plan.dataset_id
        pid = plan.id

    for jid in active_job_ids:
        job_queue.request_cancel(jid)
    await cancel_wakeups(plan_id=pid)
    release_plan_busy(ds_id, pid)
    await db.refresh(plan)
    return plan


async def resume_plan(
    db: AsyncSession,
    chat_id: str,
    plan_id: str,
    *,
    max_tokens_budget: int | None = None,
    clear_tokens_budget: bool = False,
    skip_failed_step: bool = False,
    promote_calibration: bool = False,
    visual_audit_lossless_images: bool | None = None,
) -> AnalystPlan:
    """Resume a paused, budget-paused, error-paused, or calibration-awaiting plan."""
    if clear_tokens_budget and max_tokens_budget is not None:
        raise HTTPException(400, "Cannot specify both max_tokens_budget and clear_tokens_budget.")

    _chat0, _plan0 = await _get_plan_for_chat(db, chat_id, plan_id)
    ds_id = _plan0.dataset_id

    should_advance = False

    async with _dataset_plan_lock(ds_id):
        async with _plan_lock(plan_id):
            # Close the pre-lock read transaction so the locked checks open a fresh WAL snapshot.
            await db.rollback()
            chat, plan = await _get_plan_for_chat(db, chat_id, plan_id)
            if plan.status not in ("paused", "paused_budget", "paused_error", "awaiting_calibration"):
                raise HTTPException(409, f"Plan cannot be resumed from status {plan.status!r}.")

            await _ensure_no_other_active_plan(db, ds_id, exclude_id=plan.id)
            ensure_not_busy(ds_id, allow_plan_id=plan.id)

            prev_status = plan.status

            if clear_tokens_budget:
                plan.max_tokens_budget = None
            elif max_tokens_budget is not None:
                plan.max_tokens_budget = max_tokens_budget

            if visual_audit_lossless_images is not None:
                for st in plan.steps or ():
                    if st.kind == "visual_audit" and st.status != "done":
                        updated_params = dict(st.params_json or {})
                        updated_params["lossless_images"] = bool(visual_audit_lossless_images)
                        st.params_json = updated_params

            # Re-pin rubric hashes when explicitly promoting after calibration review.
            if prev_status == "awaiting_calibration" and promote_calibration:
                plan.axes_rubric_hashes = await _axes_rubric_snapshot(db, ds_id)

            exclude_step_ids: set[str] | None = None
            if prev_status == "paused_error" and skip_failed_step:
                failed_st = next((s for s in plan.steps if s.status == "failed"), None)
                if failed_st is not None:
                    exclude_step_ids = {failed_st.id}

            drift = await compute_plan_drift(
                db, plan, chat, exclude_step_ids=exclude_step_ids
            )
            if drift:
                raise HTTPException(409, "Cannot resume plan due to drift: " + " ".join(drift))

            # Check plan budget headroom before re-acquiring busy.
            prov = await db.get(OpenAIProvider, plan.provider_id) if plan.provider_id else None
            billed = prov is not None and provider_is_billed(prov)
            if plan.max_tokens_budget is not None:
                used = await chat_runner.billed_used_for_plan(db, plan.id, include_free=not billed)
                if used >= plan.max_tokens_budget:
                    raise HTTPException(
                        409,
                        f"Plan token budget is already reached ({used:,} / {plan.max_tokens_budget:,} tokens). "
                        "Raise or clear max_tokens_budget to resume.",
                    )

            # Finding 12: check daily billed budget upfront before re-queueing vision steps.
            if billed:
                excluded = exclude_step_ids or set()
                has_remaining_vision = any(
                    s.id not in excluded
                    and s.status in ("pending", "running", "awaiting_calibration", "failed", "cancelled")
                    and s.kind in VISION_STEP_KINDS
                    for s in (plan.steps or [])
                )
                if has_remaining_vision:
                    thresholds = await get_thresholds(db)
                    daily_used = await chat_runner.billed_used(db)
                    daily_cap = int(thresholds.analyst_daily_budget_tokens)
                    if daily_used >= daily_cap:
                        raise HTTPException(
                            409,
                            f"Daily billed token budget already reached ({daily_used:,} / "
                            f"{daily_cap:,} tokens). Raise it in Settings -> Analyst before resuming.",
                        )

            _bump_wakeup_token(plan.id)

            # Settle any `running` or `cancelled` step before advancing (Finding 5).
            running_step = next((s for s in plan.steps if s.status == "running"), None)
            reattach_in_flight = False
            settled_non_running = False
            wakeup_req: _WakeupSpec | None = None

            if running_step is not None:
                job = await db.get(BackgroundJob, running_step.job_id) if running_step.job_id else None
                if job is not None and job.status in ("pending", "running"):
                    if job_queue.cancel_requested(job.id):
                        raise HTTPException(
                            409,
                            "Plan is still stopping the current batch. Try resuming in a moment.",
                        )
                    # Child job is still executing — re-attach without starting another step.
                    plan.current_step_index = running_step.step_index
                    reattach_in_flight = True
                elif job is not None and job.status in ("completed", "failed", "cancelled"):
                    settlement = await _settle_finished_step_job(db, plan, running_step, job)
                    if settlement.step_outcome in ("awaiting_calibration", "paused_error", "audit_review"):
                        wakeup_req = settlement.wakeup_req
                        settled_non_running = True
                    elif settlement.step_outcome == "paused_budget":
                        # If the user raised/cleared the budget (and daily billed budget allows),
                        # retry the step; otherwise stay paused_budget.
                        thresholds = await get_thresholds(db)
                        daily_blocked = (
                            billed
                            and await chat_runner.billed_used(db) >= int(thresholds.analyst_daily_budget_tokens)
                        )
                        if daily_blocked:
                            settled_non_running = True
                        else:
                            running_step.status = "pending"
                            running_step.job_id = None
                            running_step.finished_at = None
                            running_step.error_msg = None
                            plan.current_step_index = running_step.step_index
                    elif settlement.step_outcome == "cancelled":
                        running_step.status = "pending"
                        running_step.job_id = None
                        running_step.finished_at = None
                        running_step.error_msg = None
                        plan.current_step_index = running_step.step_index
                    # Else `done`: `_settle_finished_step_job` already marked it done and
                    # advanced `plan.current_step_index`.
                else:
                    # Orphaned `running` step with missing job row — reset to pending.
                    running_step.status = "pending"
                    running_step.job_id = None
                    running_step.finished_at = None
                    running_step.error_msg = None
                    plan.current_step_index = running_step.step_index

            elif prev_status == "paused_error":
                failed_step = next((s for s in plan.steps if s.status == "failed"), None)
                if failed_step is not None:
                    if skip_failed_step:
                        failed_step.status = "skipped"
                        failed_step.finished_at = utcnow()
                        plan.current_step_index = max(plan.current_step_index, failed_step.step_index + 1)
                    else:
                        failed_step.status = "pending"
                        failed_step.error_msg = None
                        failed_step.finished_at = None
                        failed_step.job_id = None
                        plan.current_step_index = failed_step.step_index

            elif prev_status == "awaiting_calibration":
                cal_step = next((s for s in plan.steps if s.status == "awaiting_calibration"), None)
                if cal_step is not None:
                    cal_step.status = "pending"
                    res = dict(cal_step.result_json or {})
                    res["promote_calibration"] = True
                    cal_step.result_json = res
                    plan.current_step_index = cal_step.step_index

            else:
                cancelled_step = next((s for s in plan.steps if s.status == "cancelled"), None)
                if cancelled_step is not None:
                    cancelled_step.status = "pending"
                    cancelled_step.job_id = None
                    cancelled_step.finished_at = None
                    cancelled_step.error_msg = None
                    plan.current_step_index = cancelled_step.step_index

            if settled_non_running:
                await db.commit()
                release_plan_busy(ds_id, plan.id)
                if wakeup_req is not None:
                    _schedule_wakeup(wakeup_req)
            else:
                await _ensure_no_other_active_plan(db, ds_id, exclude_id=plan.id)
                plan.status = "running"
                plan.pause_reason = None
                plan.error_msg = None
                if isinstance(plan.summary_json, dict) and (
                    "audit_review_run_id" in plan.summary_json
                    or "audit_review_step_index" in plan.summary_json
                ):
                    summary = dict(plan.summary_json)
                    summary.pop("audit_review_run_id", None)
                    summary.pop("audit_review_step_index", None)
                    plan.summary_json = summary
                try:
                    ensure_not_busy(ds_id, allow_plan_id=plan.id)
                    acquire_plan_busy(ds_id, plan.id)
                except Exception:
                    await db.rollback()
                    raise
                try:
                    await db.commit()
                except Exception:
                    release_plan_busy(ds_id, plan.id)
                    raise
                should_advance = not reattach_in_flight

    if should_advance:
        await _advance_plan_steps(plan_id)

    db.expire_all()
    refreshed = await db.get(AnalystPlan, plan_id)
    return refreshed if refreshed is not None else plan


# ── Step execution engine ──────────────────────────────────────────────────────


def _step_filter_ref(plan: AnalystPlan, step_index: int) -> int | None:
    step = next((s for s in plan.steps if s.step_index == step_index), None)
    if step is None or not isinstance(step.result_json, dict):
        return None
    val = step.result_json.get("filter_ref")
    return int(val) if isinstance(val, int) and val > 0 else None


def _step_set_id(plan: AnalystPlan, step_index: int) -> str | None:
    step = next((s for s in plan.steps if s.step_index == step_index), None)
    if step is None or not isinstance(step.result_json, dict):
        return None
    val = step.result_json.get("set_id")
    return str(val) if isinstance(val, str) and val else None


@dataclass(frozen=True)
class _StepScope:
    unscoped: bool
    spec: dict[str, Any] | None = None


async def _resolve_step_scope(
    db: AsyncSession, plan: AnalystPlan, params: dict[str, Any]
) -> _StepScope:
    """Resolve `from_step` or `filter_number` unambiguously into `_StepScope`.

    Never confuses "no scope given" (`unscoped=True`) with "a scope was given and
    resolved to nothing/empty" (`unscoped=False, spec=None`).
    """
    if params.get("from_step") is not None:
        src_idx = int(params["from_step"])
        ref = _step_filter_ref(plan, src_idx)
        if ref is not None:
            spec = await analyst_refs.resolve_filter(db, plan.chat_id, ref)
            return _StepScope(unscoped=False, spec=spec)
        set_id = _step_set_id(plan, src_idx)
        if set_id is None:
            return _StepScope(unscoped=False, spec=None)
        src_set = await image_set_service.get_set(db, plan.dataset_id, set_id)
        if src_set is None:
            return _StepScope(unscoped=False, spec=None)
        part: str | None = None
        if src_set.kind == "near_duplicates":
            part = "extra"
        elif src_set.kind == "quota_set":
            part = "keep"
        spec_out: dict[str, Any] = {"image_set": set_id}
        if part is not None:
            spec_out["image_set_part"] = part
        return _StepScope(unscoped=False, spec=spec_out)
    if params.get("filter_number") is not None:
        spec = await analyst_refs.resolve_filter(db, plan.chat_id, int(params["filter_number"]))
        return _StepScope(unscoped=False, spec=spec)
    return _StepScope(unscoped=True, spec=None)


async def _resolve_step_scope_ids(
    db: AsyncSession, plan: AnalystPlan, params: dict[str, Any]
) -> list[str] | None:
    """Return sorted concrete image IDs if the step has a scope, `[]` if scoped-empty,
    or `None` only for an unscoped (whole-dataset) step."""
    scope = await _resolve_step_scope(db, plan, params)
    if scope.unscoped:
        return None
    if scope.spec is None:
        return []
    return sorted(await make_set_service._eval_spec_ids(db, plan.dataset_id, scope.spec))


def _update_plan_summary(plan: AnalystPlan) -> None:
    artifacts: list[dict[str, Any]] = []
    for s in plan.steps:
        res = s.result_json if isinstance(s.result_json, dict) else {}
        entry: dict[str, Any] = {
            "step_index": s.step_index,
            "kind": s.kind,
            "status": s.status,
        }
        for key in (
            "set_id",
            "parent_set_id",
            "filter_ref",
            "runner_up_filter_ref",
            "tag_run_id",
            "audit_run_id",
            "action_id",
            "selected_count",
            "target_total",
            "shortfall_count",
            "drop_count",
        ):
            if key in res and res[key] is not None:
                entry[key] = res[key]
        artifacts.append(entry)
    summary = dict(plan.summary_json or {})
    summary["steps"] = artifacts
    plan.summary_json = summary


def _build_completion_lines(
    plan: AnalystPlan, *, privacy: dict[str, bool] | None = None
) -> list[str]:
    show_identity = True if privacy is None else bool(privacy.get("identity"))
    header = f"Plan completed: {plan.title}." if show_identity else "Plan completed."
    lines = [header]
    for s in plan.steps:
        res = s.result_json if isinstance(s.result_json, dict) else {}
        ref = f" -> [[filter:{res['filter_ref']}]]" if isinstance(res.get("filter_ref"), int) else ""
        extra = ""
        if s.kind in ("solve_quota", "backfill_quota") and res.get("selected_count") is not None:
            extra = f" ({res['selected_count']}/{res.get('target_total', res['selected_count'])} selected)"
        elif s.kind == "visual_audit" and res.get("audited_images") is not None:
            extra = (
                f" (keep={res.get('keep_count', 0)}, drop={res.get('drop_count', 0)}, "
                f"flag_retag={res.get('flag_retag_count', 0)})"
            )
        elif s.kind == "apply_action" and res.get("summary"):
            if privacy is None:
                extra = f" ({res['summary']})"
            else:
                act_name = str(res.get("action") or (s.params_json or {}).get("action") or "")
                act = analyst_actions.ACTIONS.get(act_name)
                needed = set(act.needs) if act is not None else {"tags", "captions", "file_names"}
                if all(privacy.get(c) for c in needed):
                    extra = f" ({res['summary']})"
        lines.append(f"- Step {s.step_index + 1} [{s.kind}]: {s.status}{ref}{extra}")
    return lines


def build_wakeup_prompt_lines(
    plan: AnalystPlan,
    reason: str,
    summary_lines: list[str],
    privacy: dict[str, bool],
) -> list[str]:
    """Filter/redact wakeup summary lines against `privacy` before sending them to an LLM.

    Raw `summary_lines` stay untouched for local deterministic fallback messages (never
    sent to a remote provider), while the LLM wakeup prompt receives only lines permitted
    by the receiving-provider/chat intersected `privacy`.
    """
    if reason == "completed":
        return _build_completion_lines(plan, privacy=privacy)

    if reason == "calibration_ready":
        cal_step = next((s for s in plan.steps if s.status == "awaiting_calibration"), None)
        if cal_step is None:
            cal_step = next(
                (
                    s for s in reversed(plan.steps)
                    if s.kind == "tag_attributes"
                    and isinstance(s.result_json, dict)
                    and isinstance(s.result_json.get("calibration_extrapolation"), dict)
                ),
                None,
            )
        if cal_step is not None:
            res = cal_step.result_json if isinstance(cal_step.result_json, dict) else {}
            extrap = (
                res.get("calibration_extrapolation")
                if isinstance(res.get("calibration_extrapolation"), dict)
                else {}
            )
            lines = [
                f"Calibration finished on step {cal_step.step_index + 1} "
                f"({extrap.get('sample_size', 0)} of {extrap.get('pool_size', 0)} images)."
            ]
            warns = list(extrap.get("warnings") or [])
            if warns:
                if privacy.get("identity"):
                    for w in warns:
                        lines.append(f"- Shortfall projection: {w}")
                else:
                    lines.append(
                        f"- {len(warns)} shortfall projection(s) detected; "
                        "check the Plan Card for axis details."
                    )
            lines.append("Review calibration corrections, then resume to run full tagging.")
            return lines
        if privacy.get("identity"):
            return list(summary_lines)
        safe_cal: list[str] = []
        redacted_warns = 0
        for line in summary_lines:
            if line.startswith("- Shortfall projection:"):
                redacted_warns += 1
            else:
                safe_cal.append(line)
        if redacted_warns:
            safe_cal.append(
                f"- {redacted_warns} shortfall projection(s) detected; "
                "check the Plan Card for axis details."
            )
        return safe_cal or ["Calibration finished; check the Plan Card for details."]

    if reason == "paused_error":
        if all(privacy.get(c) for c in ("identity", "tags", "captions", "file_names")):
            return list(summary_lines)
        failed_step = next((s for s in plan.steps if s.status == "failed"), None)
        if failed_step is not None:
            return [
                f"Plan paused on step {failed_step.step_index + 1} ({failed_step.kind}) "
                "due to an error; check the Plan Card for details."
            ]
        return ["Plan paused due to an error; check the Plan Card for details."]

    if reason == "shortfall":
        safe_sf = [
            line for line in summary_lines
            if line.startswith("Quota shortfall on step ")
            or line.startswith("Continuing with remaining plan steps")
        ]
        return safe_sf or ["Quota shortfall detected on a plan step; check the Plan Card for details."]

    if reason == "paused":
        safe_paused = [
            line for line in summary_lines
            if line.startswith("Chat privacy tightened before step ")
            or line == "Owning chat was deleted."
            or line.startswith("Visual audit on step ")
            or line.startswith("Review the audit verdicts on the Plan Card")
        ]
        return safe_paused or ["Plan paused; check the Plan Card for details."]

    return [f"Plan update ({reason}); check the Plan Card for details."]


async def _extrapolate_calibration_shortfalls(
    db: AsyncSession, plan: AnalystPlan, tag_run: AttributeTagRun
) -> dict[str, Any]:
    """Project 30-image calibration class frequencies onto the full pool against any
    downstream `solve_quota` constraints in the plan."""
    results = list(
        (
            await db.execute(
                select(AttributeTagResult).where(
                    AttributeTagResult.tag_run_id == tag_run.id,
                    AttributeTagResult.status == "ok",
                )
            )
        )
        .scalars()
        .all()
    )
    sample_n = len(results)
    if sample_n == 0:
        return {"sample_size": 0, "pool_size": 0, "warnings": []}

    scope_rows = await attribute_tagger._resolve_scope_rows(
        db, plan.dataset_id, scope_spec=tag_run.scope_spec, include_clip=False
    )
    pool_n = len(scope_rows)

    counts: Counter[tuple[str, str]] = Counter()
    for r in results:
        pred = attribute_tagger._public_attr_map(r.human_corrected) or attribute_tagger._public_attr_map(r.predicted)
        if not isinstance(pred, dict):
            continue
        for ak, val in pred.items():
            if isinstance(val, str):
                counts[(ak, val)] += 1
            elif isinstance(val, list):
                for v in val:
                    if isinstance(v, str):
                        counts[(ak, v)] += 1

    extrap_warnings: list[str] = []
    projected: dict[str, dict[str, int]] = {}
    for (ak, vk), c in sorted(counts.items()):
        proj = int(round(c / sample_n * pool_n))
        projected.setdefault(ak, {})[vk] = proj

    for step in plan.steps:
        if step.kind != "solve_quota":
            continue
        params = step.params_json or {}
        target = int(params.get("target_total") or 0)
        for con in params.get("constraints") or ():
            ak = str(con.get("axis") or "")
            vk = str(con.get("value") or "")
            min_c = con.get("min_count")
            min_p = con.get("min_percent")
            req = int(min_c) if min_c is not None else 0
            if min_p is not None and target > 0:
                req = max(req, int(round(target * float(min_p) / 100.0)))
            if req <= 0:
                continue
            proj = projected.get(ak, {}).get(vk, 0)
            if proj < req:
                extrap_warnings.append(
                    f"{ak}={vk}: projected ~{proj} in {pool_n} images vs min {req} required in step {step.step_index + 1}"
                )

    return {
        "sample_size": sample_n,
        "pool_size": pool_n,
        "projected_counts": projected,
        "warnings": extrap_warnings,
    }


async def _exec_ensure_scores(
    db: AsyncSession, plan: AnalystPlan, step: AnalystPlanStep
) -> tuple[str, dict[str, Any], str | None]:
    params = step.params_json or {}
    checks = list(params.get("checks") or ["technical", "aesthetic", "embeddings"])
    aesthetic_model = str(params.get("aesthetic_model") or "laion")
    only_unscored = bool(params.get("only_unscored", True))
    image_ids = await _resolve_step_scope_ids(db, plan, params)
    if image_ids is not None and len(image_ids) == 0:
        return "skipped", {"reason": "No images in scope to score."}, None

    res = await analyst_actions.start_plan_score_job(
        db,
        plan.dataset_id,
        checks=checks,
        aesthetic_model=aesthetic_model,
        only_unscored=only_unscored,
        image_ids=image_ids,
        extra_config={"analyst_plan_id": plan.id, "analyst_plan_step_id": step.id},
    )
    job_id = res.get("job_id")
    if not job_id:
        return "skipped", {"checks": checks, "message": res.get("message") or "All images already scored."}, None
    return "running", {"checks": checks, "aesthetic_model": aesthetic_model}, str(job_id)


async def _exec_create_axes(
    db: AsyncSession, plan: AnalystPlan, step: AnalystPlanStep
) -> tuple[str, dict[str, Any], str | None]:
    params = step.params_json or {}
    existing = {a.key: a for a in await attribute_service.list_axes(db, plan.dataset_id)}
    created: list[str] = []
    reused: list[str] = []
    for spec in params.get("axes") or ():
        key = str(spec["key"]).strip().lower()
        if key in existing:
            reused.append(key)
            continue
        ax = await attribute_service.create_axis(
            db,
            plan.dataset_id,
            key=key,
            display_name=str(spec.get("display_name") or key.replace("_", " ").title()),
            kind=str(spec.get("kind") or "single"),
            allowed_values=list(spec.get("allowed_values") or []),
            rubric=str(spec.get("rubric") or ""),
        )
        existing[ax.key] = ax
        created.append(ax.key)
    hashes = dict(plan.axes_rubric_hashes or {})
    for key, ax in existing.items():
        hashes[key] = ax.rubric_hash or ""
    plan.axes_rubric_hashes = hashes
    return "done", {"created": created, "reused": reused}, None


async def _exec_tag_attributes(
    db: AsyncSession, plan: AnalystPlan, step: AnalystPlanStep
) -> tuple[str, dict[str, Any], str | None]:
    if not plan.provider_id or not plan.model:
        raise RuntimeError("No provider/model pinned for tag_attributes step.")
    params = step.params_json or {}
    prev_res = dict(step.result_json or {})
    existing_run_id = prev_res.get("tag_run_id")
    promoting = bool(prev_res.get("promote_calibration"))

    extra_cfg = {"analyst_plan_id": plan.id, "analyst_plan_step_id": step.id}

    # Resume existing tag run (from paused_budget / paused_error / awaiting_calibration).
    if isinstance(existing_run_id, str) and existing_run_id:
        run = await db.get(AttributeTagRun, existing_run_id)
        if run is not None and run.status in ("calibration_ready", "paused_budget", "paused_error", "cancelled"):
            try:
                res = await attribute_tagger.resume_run(
                    db,
                    run,
                    image_px=params.get("image_px"),
                    allow_promote=True,
                    label_prefix="Plan: ",
                    extra_config=extra_cfg,
                    plan_id=plan.id,
                )
                jid = res.get("job_id")
                if not jid:
                    return "done", {**prev_res, "tag_run_id": run.id, "promote_calibration": False}, None
                return "running", {**prev_res, "tag_run_id": run.id, "promote_calibration": False}, str(jid)
            except HTTPException as exc:
                # If the user edited rubrics during calibration review and clicked promote,
                # start a fresh full run with the updated rubrics instead of getting stuck.
                if not (promoting and exc.status_code == 409):
                    raise

    # Resolve axes by key.
    all_axes = await attribute_service.list_axes(db, plan.dataset_id)
    by_key = {a.key: a for a in all_axes}
    req_keys = params.get("axes")
    if req_keys:
        missing = [k for k in req_keys if k not in by_key]
        if missing:
            raise RuntimeError(f"Unknown attribute axis key(s): {', '.join(missing)}")
        axis_ids = [by_key[k].id for k in req_keys]
    else:
        axis_ids = [a.id for a in all_axes]
    if not axis_ids:
        raise RuntimeError("Dataset has no attribute axes to tag.")

    scope = await _resolve_step_scope(db, plan, params)
    image_ids: list[str] | None = None
    scope_spec: dict[str, Any] | None = None
    if not scope.unscoped:
        if scope.spec is None:
            return "skipped", {"reason": "No images in scope to tag."}, None
        image_ids = sorted(await make_set_service._eval_spec_ids(db, plan.dataset_id, scope.spec))
        if not image_ids:
            return "skipped", {"reason": "No images in scope to tag."}, None

    scope_rows = await attribute_tagger._resolve_scope_rows(
        db, plan.dataset_id, image_ids=image_ids, scope_spec=scope_spec, include_clip=False
    )
    axes_objs = [a for a in all_axes if a.id in set(axis_ids)]
    needed_map = await attribute_tagger.compute_axes_needed(
        db,
        scope_rows,
        attribute_tagger._snapshot_axes(axes_objs),
        dataset_id=plan.dataset_id,
        overwrite_manual=bool(params.get("overwrite_manual", False)),
        overwrite_fresh=bool(params.get("overwrite_fresh", False)),
    )
    needed_count = len(needed_map)
    if needed_count == 0:
        return "skipped", {"reason": "All images already have fresh attribute tags."}, None

    force_full = bool(params.get("force_full", False)) or promoting
    mode = "full" if (force_full or needed_count <= CALIBRATION_AUTO_THRESHOLD) else "calibration"
    res = await attribute_tagger.start_run(
        db,
        plan.dataset_id,
        provider_id=plan.provider_id,
        model=plan.model,
        axis_ids=axis_ids,
        mode=mode,
        batch_mode=str(params.get("batch_mode") or "auto"),
        calibration_size=int(params.get("calibration_size") or 30),
        overwrite_manual=bool(params.get("overwrite_manual", False)),
        overwrite_fresh=bool(params.get("overwrite_fresh", False)),
        include_uncertain=bool(params.get("include_uncertain", False)),
        image_px=params.get("image_px"),
        image_ids=image_ids,
        scope_spec=scope_spec,
        extra_config=extra_cfg,
        plan_id=plan.id,
    )
    if not res.get("job_id"):
        return "skipped", {"reason": res.get("message") or "All images already tagged."}, None
    return (
        "running",
        {
            **prev_res,
            "tag_run_id": res["run_id"],
            "mode": mode,
            "needed_count": needed_count,
            "promote_calibration": False,
        },
        str(res["job_id"]),
    )


async def _exec_find_near_duplicates(
    db: AsyncSession, plan: AnalystPlan, step: AnalystPlanStep
) -> tuple[str, dict[str, Any], str | None]:
    params = step.params_json or {}
    scope = await _resolve_step_scope(db, plan, params)
    if not scope.unscoped and scope.spec is None:
        return (
            "skipped",
            {
                "reason": "Source step produced no images for near-duplicate check.",
                "groups_count": 0,
                "extras_count": 0,
            },
            None,
        )
    filter_params = (
        ImageFilterParams(dataset_id=plan.dataset_id, **scope.spec)
        if scope.spec is not None
        else None
    )
    res = await near_duplicate_service.find_near_duplicates(
        db,
        plan.dataset_id,
        similarity_min=float(params.get("similarity_min", 0.96)),
        include_flagged=bool(params.get("include_flagged", False)),
        across_videos=bool(params.get("across_videos", False)),
        keep_by=str(params.get("keep_by") or "blur_score"),
        filter_params=filter_params,
    )
    if res.error:
        if res.total_candidates == 0 and filter_params is not None:
            return (
                "skipped",
                {"reason": res.error, "groups_count": 0, "extras_count": 0},
                None,
            )
        raise RuntimeError(res.error)
    if not res.groups:
        return "done", {"groups_count": 0, "extras_count": 0}, None

    members: list[tuple[str, int | None, str | None, float | None, int]] = []
    rank = 0
    for grp in res.groups:
        for m in grp.members:
            members.append(
                (m.image_id, grp.group_index, m.part, round(float(m.cos_to_keep), 4), rank)
            )
            rank += 1

    privacy_cats: set[str] = {"numbers"}
    if scope.spec is not None:
        privacy_cats |= await image_set_service.spec_query_privacy_categories(
            db, plan.dataset_id, scope.spec
        )
    recipe: dict[str, Any] = {
        "similarity_min": res.similarity_min,
        "across_videos": res.across_videos,
        "keep_by": res.keep_by,
        "include_flagged": res.include_flagged,
        "group_count": len(res.groups),
        "extra_count": res.total_extras,
    }
    if scope.spec is not None:
        recipe["scope_spec"] = dict(scope.spec)

    img_set = await image_set_service.create_set(
        db,
        chat_id=plan.chat_id,
        dataset_id=plan.dataset_id,
        kind="near_duplicates",
        recipe=recipe,
        privacy_categories=sorted(privacy_cats),
        members=members,
    )
    extras_ref = await analyst_refs.number_filter(
        db, plan.chat_id, {"image_set": img_set.id, "image_set_part": "extra"}
    )
    all_ref = await analyst_refs.number_filter(db, plan.chat_id, {"image_set": img_set.id})
    return (
        "done",
        {
            "set_id": img_set.id,
            "filter_ref": extras_ref,
            "all_filter_ref": all_ref,
            "groups_count": len(res.groups),
            "extras_count": res.total_extras,
        },
        None,
    )


async def _exec_solve_quota(
    db: AsyncSession, plan: AnalystPlan, step: AnalystPlanStep
) -> tuple[str, dict[str, Any], str | None]:
    params = step.params_json or {}
    scope = await _resolve_step_scope(db, plan, params)
    if not scope.unscoped and scope.spec is None:
        return (
            "skipped",
            {
                "reason": "Source step produced no images.",
                "selected_count": 0,
                "target_total": int(params["target_total"]),
            },
            None,
        )
    raw_rank = params.get("rank_by")
    rank_by = (
        [(str(r["field"]), str(r.get("direction") or "desc")) for r in raw_rank]
        if isinstance(raw_rank, list)
        else None
    )
    dedupe_sim = None if params.get("no_dedupe") else float(params.get("dedupe_similarity", 0.96))
    res = await quota_solver.solve_and_save_quota_set(
        db,
        dataset_id=plan.dataset_id,
        target_total=int(params["target_total"]),
        constraints=list(params.get("constraints") or []),
        balance_axes=params.get("balance_axes"),
        scope_spec=scope.spec,
        exclude_rejects=bool(params.get("exclude_rejects", True)),
        dedupe_similarity=dedupe_sim,
        dedupe_across_videos=bool(params.get("dedupe_across_videos", False)),
        rank_by=rank_by,
        diversity_weight=float(params.get("diversity_weight", 0.35)),
        chat_id=plan.chat_id,
        save_set=True,
    )
    if res.error:
        raise RuntimeError(res.error)
    keep_ref: int | None = None
    ru_ref: int | None = None
    if res.set_id:
        keep_ref = await analyst_refs.number_filter(
            db, plan.chat_id, {"image_set": res.set_id, "image_set_part": "keep"}
        )
        if res.runner_up_ids:
            ru_ref = await analyst_refs.number_filter(
                db, plan.chat_id, {"image_set": res.set_id, "image_set_part": "runner_up"}
            )
    shortfall_total = sum(r.shortfall for r in res.constraint_reports)
    ratio = len(res.selected_ids) / max(1, res.target_total)
    severe_shortfall = ratio < SEVERE_SHORTFALL_RATIO
    result_dict = {
        "set_id": res.set_id,
        "filter_ref": keep_ref,
        "runner_up_filter_ref": ru_ref,
        "selected_count": len(res.selected_ids),
        "runner_up_count": len(res.runner_up_ids),
        "target_total": res.target_total,
        "shortfall_count": shortfall_total,
        "severe_shortfall": severe_shortfall,
        "constraint_reports": [
            {
                "axis": r.axis,
                "value": r.value,
                "min_count": r.min_count,
                "selected_count": r.selected_count,
                "shortfall": r.shortfall,
            }
            for r in res.constraint_reports
        ],
    }
    return "done", result_dict, None


async def _exec_visual_audit(
    db: AsyncSession, plan: AnalystPlan, step: AnalystPlanStep
) -> tuple[str, dict[str, Any], str | None]:
    if not plan.provider_id or not plan.model:
        raise RuntimeError("No provider/model pinned for visual_audit step.")
    params = step.params_json or {}
    prev_res = dict(step.result_json or {})
    existing_audit_id = prev_res.get("audit_run_id")
    extra_cfg = {"analyst_plan_id": plan.id, "analyst_plan_step_id": step.id}

    raw_lossless = params.get("lossless_images", True)
    lossless_images = raw_lossless if isinstance(raw_lossless, bool) else True

    if isinstance(existing_audit_id, str) and existing_audit_id:
        existing_run = await db.get(VisualAuditRun, existing_audit_id)
        if existing_run is not None and existing_run.status in ("paused_budget", "paused_error", "cancelled"):
            res = await visual_audit_service.resume_run(
                db,
                existing_run,
                image_px=params.get("image_px"),
                lossless_images=lossless_images,
                label_prefix="Plan: ",
                extra_config=extra_cfg,
            )
            if not res.get("job_id"):
                summary = await visual_audit_service.audit_summary_dict(db, existing_run.id)
                return "done", summary, None
            return "running", {**prev_res, "audit_run_id": existing_run.id}, str(res["job_id"])

    scope = await _resolve_step_scope(db, plan, params)
    if scope.spec is None:
        return "skipped", {"reason": "No images in scope to audit."}, None

    source_set_id: str | None = None
    source_set_part: str | None = None
    image_ids: list[str] | None = None
    if (
        set(scope.spec.keys()) <= {"image_set", "image_set_part"}
        and isinstance(scope.spec.get("image_set"), str)
    ):
        source_set_id = scope.spec["image_set"]
        raw_part = scope.spec.get("image_set_part")
        source_set_part = str(raw_part) if isinstance(raw_part, str) and raw_part else None
    else:
        image_ids = sorted(await make_set_service._eval_spec_ids(db, plan.dataset_id, scope.spec))
        if not image_ids:
            return "skipped", {"reason": "No images in scope to audit."}, None

    res = await visual_audit_service.start_run(
        db,
        plan.dataset_id,
        provider_id=plan.provider_id,
        model=plan.model,
        audit_goal=str(params["audit_goal"]),
        source_set_id=source_set_id,
        source_set_part=source_set_part,
        image_ids=image_ids,
        batch_mode=str(params.get("batch_mode") or "auto"),
        image_px=params.get("image_px"),
        lossless_images=lossless_images,
        plan_id=plan.id,
        label_prefix="Plan: ",
        extra_config=extra_cfg,
    )
    if not res.get("job_id"):
        return "skipped", {"reason": res.get("message") or "No images to audit."}, None
    return "running", {"audit_run_id": res["run_id"], "source_set_id": source_set_id}, str(res["job_id"])


def _find_parent_quota_step(
    plan: AnalystPlan, backfill_step: AnalystPlanStep
) -> AnalystPlanStep | None:
    params = backfill_step.params_json or {}
    quota_idx = params.get("from_step")
    if quota_idx is not None:
        return next((s for s in plan.steps if s.step_index == int(quota_idx)), None)
    return next(
        (
            s
            for s in reversed(plan.steps)
            if s.step_index < backfill_step.step_index
            and s.kind in QUOTA_PRODUCER_KINDS
            and isinstance(s.result_json, dict)
            and isinstance(s.result_json.get("set_id"), str)
            and bool(s.result_json.get("set_id"))
        ),
        None,
    )


def _zero_drop_backfill_result(
    plan: AnalystPlan, backfill_step: AnalystPlanStep
) -> dict[str, Any]:
    """Carry forward the parent quota set's references and counts when a visual audit
    drops 0 images so downstream steps pointing `from_step` at `backfill_quota` still
    receive the curated set (Finding 6)."""
    result: dict[str, Any] = {
        "reason": "Visual audit dropped 0 images; no backfill needed.",
        "dropped_count": 0,
    }
    quota_step = _find_parent_quota_step(plan, backfill_step)
    qres = (
        quota_step.result_json
        if (quota_step is not None and isinstance(quota_step.result_json, dict))
        else None
    )
    if qres:
        parent_set_id = qres.get("set_id")
        if isinstance(parent_set_id, str) and parent_set_id:
            result["set_id"] = parent_set_id
            result["parent_set_id"] = parent_set_id
        for key in (
            "filter_ref",
            "runner_up_filter_ref",
            "selected_count",
            "target_total",
            "shortfall_count",
        ):
            if key in qres and qres[key] is not None:
                result[key] = qres[key]
    return result


async def _exec_backfill_quota(
    db: AsyncSession, plan: AnalystPlan, step: AnalystPlanStep
) -> tuple[str, dict[str, Any], str | None]:
    prior_done_backfills = sum(
        1 for s in plan.steps
        if s.step_index < step.step_index and s.kind == "backfill_quota" and s.status == "done"
    )
    if prior_done_backfills >= MAX_AUDIT_BACKFILL_ROUNDS:
        return "skipped", {"reason": f"Reached max audit backfill rounds ({MAX_AUDIT_BACKFILL_ROUNDS})."}, None

    params = step.params_json or {}
    quota_step = _find_parent_quota_step(plan, step)

    audit_idx = params.get("audit_step")
    if audit_idx is None:
        audit_step = next(
            (
                s for s in reversed(plan.steps)
                if s.step_index < step.step_index and s.kind == "visual_audit" and s.status == "done"
            ),
            None,
        )
    else:
        audit_step = next((s for s in plan.steps if s.step_index == int(audit_idx)), None)

    parent_set_id = (quota_step.result_json or {}).get("set_id") if quota_step else None
    audit_run_id = (audit_step.result_json or {}).get("audit_run_id") if audit_step else None
    if not isinstance(parent_set_id, str) or not parent_set_id:
        return "skipped", {"reason": "No parent quota set found to backfill."}, None
    if not isinstance(audit_run_id, str) or not audit_run_id:
        return "skipped", {"reason": "No visual audit run found to backfill from."}, None

    drops = await visual_audit_service.dropped_image_ids(db, audit_run_id)
    if not drops:
        return "skipped", _zero_drop_backfill_result(plan, step), None

    res = await quota_solver.backfill_quota_set(
        db,
        dataset_id=plan.dataset_id,
        parent_set_id=parent_set_id,
        drop_image_ids=drops,
        chat_id=plan.chat_id,
    )
    keep_ref: int | None = None
    ru_ref: int | None = None
    if res.set_id:
        keep_ref = await analyst_refs.number_filter(
            db, plan.chat_id, {"image_set": res.set_id, "image_set_part": "keep"}
        )
        if res.runner_up_ids:
            ru_ref = await analyst_refs.number_filter(
                db, plan.chat_id, {"image_set": res.set_id, "image_set_part": "runner_up"}
            )
    return (
        "done",
        {
            "set_id": res.set_id,
            "parent_set_id": parent_set_id,
            "filter_ref": keep_ref,
            "runner_up_filter_ref": ru_ref,
            "dropped_count": len(drops),
            "selected_count": len(res.selected_ids),
            "target_total": res.target_total,
            "shortfall_count": sum(r.shortfall for r in res.constraint_reports),
        },
        None,
    )


async def _exec_make_set(
    db: AsyncSession, plan: AnalystPlan, step: AnalystPlanStep
) -> tuple[str, dict[str, Any], str | None]:
    params = step.params_json or {}

    async def _resolve_refs(
        nums: list[int] | None, step_refs: list[int] | None
    ) -> tuple[list[dict[str, Any]], int, int]:
        specs: list[dict[str, Any]] = []
        requested = 0
        missing = 0
        for n in nums or ():
            requested += 1
            sp = await analyst_refs.resolve_filter(db, plan.chat_id, int(n))
            if sp is None:
                missing += 1
            else:
                specs.append(sp)
        for sidx in step_refs or ():
            requested += 1
            sc = await _resolve_step_scope(db, plan, {"from_step": int(sidx)})
            if sc.spec is None:
                missing += 1
            else:
                specs.append(sc.spec)
        return specs, requested, missing

    all_steps = list(params.get("all_of_steps") or [])
    if params.get("from_step") is not None:
        all_steps.append(int(params["from_step"]))
    all_specs, _all_req, all_missing = await _resolve_refs(params.get("all_of"), all_steps)
    if all_missing > 0:
        return "done", {"set_id": None, "selected_count": 0}, None

    any_specs, any_req, _any_missing = await _resolve_refs(
        params.get("any_of"), params.get("any_of_steps")
    )
    if any_req > 0 and not any_specs:
        return "done", {"set_id": None, "selected_count": 0}, None

    none_specs, _none_req, _none_missing = await _resolve_refs(
        params.get("none_of"), params.get("none_of_steps")
    )

    raw_rank = params.get("rank_by")
    rank_pairs = (
        [(str(r["field"]), str(r.get("direction") or "desc")) for r in raw_rank]
        if isinstance(raw_rank, list)
        else []
    )
    res = await make_set_service.build_make_set(
        db,
        plan.dataset_id,
        all_of_specs=all_specs,
        any_of_specs=any_specs,
        none_of_specs=none_specs,
        rank_by=rank_pairs,
        random_order=bool(params.get("random", False)),
        take=params.get("take"),
        take_percent=params.get("take_percent"),
        per=params.get("per"),
        seed=f"plan:{plan.id}:{step.step_index}",
    )
    if res.error:
        raise RuntimeError(res.error)
    if not res.members:
        return "done", {"set_id": None, "selected_count": 0}, None

    privacy_cats: set[str] = {"numbers"}
    for sp in (*all_specs, *any_specs, *none_specs):
        privacy_cats |= await image_set_service.spec_query_privacy_categories(db, plan.dataset_id, sp)
    per_val = params.get("per")
    if per_val in ("folder", "video"):
        privacy_cats.add("file_names")
    elif per_val == "label":
        privacy_cats.add("tags")

    recipe: dict[str, Any] = {k: v for k, v in params.items() if v is not None}
    if all_specs:
        recipe["all_of_specs"] = all_specs
    if any_specs:
        recipe["any_of_specs"] = any_specs
    if none_specs:
        recipe["none_of_specs"] = none_specs

    img_set = await image_set_service.create_set(
        db,
        chat_id=plan.chat_id,
        dataset_id=plan.dataset_id,
        kind="make_set",
        recipe=recipe,
        privacy_categories=sorted(privacy_cats),
        members=res.members,
    )
    ref = await analyst_refs.number_filter(db, plan.chat_id, {"image_set": img_set.id})
    return "done", {"set_id": img_set.id, "filter_ref": ref, "selected_count": len(res.members)}, None


async def _exec_apply_action(
    db: AsyncSession, plan: AnalystPlan, step: AnalystPlanStep
) -> tuple[str, dict[str, Any], str | None]:
    thresholds = await get_thresholds(db)
    if not plan.allow_tier1 or not thresholds.analyst_plan_allow_tier1:
        raise RuntimeError(
            "Tier 1 auto-execution is not enabled (requires both Settings -> Analyst toggle and Plan Card opt-in)."
        )

    chat = await db.get(Chat, plan.chat_id)
    if chat is None:
        raise RuntimeError("Owning chat was deleted.")

    params = step.params_json or {}
    act_name = str(params["action"])
    filter_num: int | None = None
    if act_name == "set_threshold":
        scope_kind = "threshold"
    elif params.get("from_step") is not None:
        scope = await _resolve_step_scope(db, plan, params)
        if scope.spec is None:
            return "skipped", {"reason": "Source step produced no image set for apply_action."}, None
        if not await make_set_service._eval_spec_ids(db, plan.dataset_id, scope.spec):
            return "skipped", {"reason": "No images in scope for apply_action."}, None
        filter_num = _step_filter_ref(plan, int(params["from_step"]))
        if filter_num is None:
            filter_num = await analyst_refs.number_filter(db, plan.chat_id, scope.spec)
        scope_kind = "filter"
    elif params.get("filter_number") is not None:
        scope = await _resolve_step_scope(db, plan, params)
        if scope.spec is None:
            return "skipped", {"reason": "Filter resolved to no images for apply_action."}, None
        if not await make_set_service._eval_spec_ids(db, plan.dataset_id, scope.spec):
            return "skipped", {"reason": "No images in scope for apply_action."}, None
        filter_num = int(params["filter_number"])
        scope_kind = "filter"
    else:
        scope_kind = "all"

    # Anchor ChatAction on the plan's message (or latest assistant message in chat).
    anchor_msg_id = plan.message_id
    if anchor_msg_id is None:
        anchor_msg_id = await db.scalar(
            select(ChatMessage.id)
            .where(ChatMessage.chat_id == plan.chat_id, ChatMessage.role == "assistant")
            .order_by(ChatMessage.seq.desc())
            .limit(1)
        )
    if anchor_msg_id is None:
        next_seq = int(
            await db.scalar(
                select(func.coalesce(func.max(ChatMessage.seq), -1)).where(ChatMessage.chat_id == plan.chat_id)
            )
        ) + 1
        anchor = ChatMessage(
            chat_id=plan.chat_id,
            seq=next_seq,
            role="assistant",
            content=f"Executing plan: {plan.title}",
            status="complete",
        )
        db.add(anchor)
        await db.flush()
        anchor_msg_id = anchor.id

    # Take one pre-plan snapshot before the FIRST image-modifying Tier 1 step executes.
    # Commit `plan.pre_plan_version_id` immediately so a later Tier 1 rollback never
    # unlinks the already-committed snapshot row (and doesn't hold SQLite's write lock).
    step_id = step.id
    pre_plan_version_id = plan.pre_plan_version_id
    if (
        act_name != "set_threshold"
        and pre_plan_version_id is None
        and thresholds.versioning_mode != "off"
        and thresholds.analyst_snapshot_before_action
    ):
        ver = await version_service.create_snapshot(
            db,
            plan.dataset_id,
            name=None,
            description=f"Taken before plan Tier 1 edits: {plan.title[:100]}",
            source="analyst_plan",
            require_complete=True,
        )
        pre_plan_version_id = ver.id
        plan.pre_plan_version_id = pre_plan_version_id
        await db.commit()

    action_row = await analyst_actions.execute_plan_tier1_action(
        db,
        chat,
        anchor_msg_id,
        action_name=act_name,
        scope_kind=scope_kind,
        filter_number=filter_num,
        arg=params.get("arg"),
        arg2=params.get("arg2"),
        pre_plan_version_id=pre_plan_version_id,
    )
    step_row = await db.get(AnalystPlanStep, step_id)
    if step_row is not None:
        step_row.chat_action_id = action_row.id
    res = dict(action_row.result or {})
    res["action_id"] = action_row.id
    res["action"] = act_name
    if pre_plan_version_id:
        res["pre_plan_version_id"] = pre_plan_version_id
    return "done", res, None


_STEP_EXECUTORS = {
    "ensure_scores": _exec_ensure_scores,
    "create_axes": _exec_create_axes,
    "tag_attributes": _exec_tag_attributes,
    "find_near_duplicates": _exec_find_near_duplicates,
    "solve_quota": _exec_solve_quota,
    "visual_audit": _exec_visual_audit,
    "backfill_quota": _exec_backfill_quota,
    "make_set": _exec_make_set,
    "apply_action": _exec_apply_action,
}


async def _check_live_step_privacy(
    db: AsyncSession, plan: AnalystPlan, step: AnalystPlanStep
) -> str | None:
    """Re-check live chat/provider privacy before running `step`. Returns a pause reason
    if live privacy no longer covers what this step needs, or `None` if allowed."""
    chat = await db.get(Chat, plan.chat_id)
    if chat is None:
        return "Owning chat was deleted."
    plan_prov = await db.get(OpenAIProvider, plan.provider_id) if plan.provider_id else None
    live_privacy = await _effective_plan_privacy(db, chat, plan_prov)
    needed = await _step_required_privacy_with_filters(
        db, plan.dataset_id, plan.chat_id, step.kind, step.params_json or {}, plan=plan, step=step
    )
    missing = sorted(c for c in needed if not live_privacy.get(c))
    if missing:
        return (
            f"Chat privacy tightened before step {step.step_index + 1} ({step.kind}); "
            f"required categories disabled: {', '.join(missing)}."
        )
    return None


async def _advance_plan_steps(plan_id: str) -> None:
    """Execute synchronous steps in order until a background job is queued, a decision
    boundary pauses the plan, or all steps complete."""
    from backend.database import AsyncSessionLocal

    release_target: tuple[str, str] | None = None
    release_by_id = False
    keep_busy = False

    try:
        async with _plan_lock(plan_id):
            with plan_busy_scope(plan_id):
                async with AsyncSessionLocal() as db:
                    while True:
                        plan = await db.get(AnalystPlan, plan_id)
                        if plan is None:
                            release_by_id = True
                            return
                        if plan.status != "running":
                            keep_busy = True
                            return
                        if any(s.status == "running" for s in plan.steps):
                            keep_busy = True
                            return

                        # Find next pending step at or after `current_step_index`.
                        step = next(
                            (
                                s for s in plan.steps
                                if s.step_index >= plan.current_step_index and s.status == "pending"
                            ),
                            None,
                        )
                        if step is None:
                            now = utcnow()
                            _update_plan_summary(plan)
                            plan.status = "waking"
                            plan.finished_at = now
                            token = _bump_wakeup_token(plan.id)
                            wakeup_spec = _WakeupSpec(
                                plan.id,
                                plan.chat_id,
                                plan.dataset_id,
                                "completed",
                                _build_completion_lines(plan),
                                "completed",
                                expect_waking=True,
                                wakeup_token=token,
                            )
                            await db.commit()
                            keep_busy = True
                            _schedule_wakeup(wakeup_spec)
                            break

                        # Re-check live chat/provider privacy between steps (Finding 7).
                        privacy_err = await _check_live_step_privacy(db, plan, step)
                        if privacy_err is not None:
                            plan.status = "paused"
                            plan.pause_reason = privacy_err[:500]
                            _update_plan_summary(plan)
                            token = _bump_wakeup_token(plan.id)
                            ds_id = plan.dataset_id
                            wakeup_spec = _WakeupSpec(
                                plan.id,
                                plan.chat_id,
                                ds_id,
                                "paused",
                                [privacy_err],
                                "paused",
                                expect_waking=False,
                                wakeup_token=token,
                            )
                            await db.commit()
                            release_plan_busy(ds_id, plan.id)
                            _schedule_wakeup(wakeup_spec)
                            break

                        # Keep plain scalar IDs before calling executor so rollback never
                        # touches expired ORM attributes (Finding 8).
                        dataset_id = plan.dataset_id
                        chat_id = plan.chat_id
                        step_id = step.id
                        step_index = step.step_index
                        step_kind = step.kind

                        plan.current_step_index = step_index
                        step.started_at = step.started_at or utcnow()
                        executor = _STEP_EXECUTORS.get(step_kind)
                        if executor is None:
                            step.status = "failed"
                            step.error_msg = f"Unsupported step kind: {step_kind}"
                            plan.status = "paused_error"
                            plan.error_msg = step.error_msg
                            plan.pause_reason = step.error_msg
                            _update_plan_summary(plan)
                            await db.commit()
                            release_target = (dataset_id, plan_id)
                            break

                        # Commit step start before invoking executor so SQLite's write lock
                        # is not held across slow CPU/disk steps.
                        await db.commit()

                        try:
                            st_status, result_data, job_id = await executor(db, plan, step)
                        except (HTTPException, Exception) as exc:  # noqa: BLE001
                            msg = (
                                str(exc.detail)
                                if isinstance(exc, HTTPException)
                                else (str(exc) or type(exc).__name__)
                            )[:500]
                            logger.warning(
                                "Plan %s step %d (%s) failed: %s",
                                plan_id,
                                step_index,
                                step_kind,
                                msg,
                            )
                            await db.rollback()
                            plan = await db.get(AnalystPlan, plan_id)
                            step = await db.get(AnalystPlanStep, step_id)
                            if plan is not None and step is not None:
                                step.status = "failed"
                                step.error_msg = msg
                                step.finished_at = utcnow()
                                plan.status = "paused_error"
                                plan.error_msg = msg
                                plan.pause_reason = msg
                                _update_plan_summary(plan)
                                token = _bump_wakeup_token(plan_id)
                                wakeup_spec = _WakeupSpec(
                                    plan_id,
                                    chat_id,
                                    dataset_id,
                                    "paused_error",
                                    [f"Plan paused on step {step_index + 1} ({step_kind}): {msg}"],
                                    "paused_error",
                                    expect_waking=False,
                                    wakeup_token=token,
                                )
                                await db.commit()
                                release_plan_busy(dataset_id, plan_id)
                                _schedule_wakeup(wakeup_spec)
                            else:
                                release_by_id = True
                            break

                        plan = await db.get(AnalystPlan, plan_id)
                        step = await db.get(AnalystPlanStep, step_id)
                        if plan is None or step is None:
                            release_by_id = True
                            break

                        step.status = st_status
                        step.result_json = result_data
                        if job_id is not None:
                            step.job_id = job_id
                        if st_status in ("done", "skipped"):
                            step.finished_at = utcnow()
                            plan.current_step_index = step_index + 1
                        _update_plan_summary(plan)

                        # Decision boundary: severe shortfall on solve_quota.
                        if (
                            st_status == "done"
                            and step_kind == "solve_quota"
                            and result_data.get("severe_shortfall")
                        ):
                            selected = int(result_data.get("selected_count") or 0)
                            target = int(result_data.get("target_total") or 0)
                            ref = result_data.get("filter_ref")
                            ref_txt = f" ([[filter:{ref}]])" if ref else ""
                            sf_line = (
                                f"Quota shortfall on step {step_index + 1}: selected {selected} of "
                                f"{target} images{ref_txt}."
                            )
                            if (step.params_json or {}).get("pause_on_shortfall"):
                                plan.status = "paused"
                                plan.pause_reason = sf_line[:500]
                                token = _bump_wakeup_token(plan_id)
                                wakeup_spec = _WakeupSpec(
                                    plan_id,
                                    chat_id,
                                    dataset_id,
                                    "shortfall",
                                    [sf_line],
                                    "paused",
                                    expect_waking=False,
                                    wakeup_token=token,
                                )
                                await db.commit()
                                release_plan_busy(dataset_id, plan_id)
                                _schedule_wakeup(wakeup_spec)
                                break
                            # Continue remaining steps after reporting shortfall if more steps exist.
                            has_more = any(
                                s.step_index >= plan.current_step_index and s.status == "pending"
                                for s in plan.steps
                            )
                            if has_more:
                                plan.status = "waking"
                                token = _bump_wakeup_token(plan_id)
                                wakeup_spec = _WakeupSpec(
                                    plan_id,
                                    chat_id,
                                    dataset_id,
                                    "shortfall",
                                    [sf_line, "Continuing with remaining plan steps after this update."],
                                    "running",
                                    expect_waking=True,
                                    wakeup_token=token,
                                )
                                await db.commit()
                                keep_busy = True
                                _schedule_wakeup(wakeup_spec)
                                break

                        await db.commit()
                        if st_status == "running":
                            # Background job is now in flight; `advance_plan` will continue on completion.
                            keep_busy = True
                            break
    finally:
        if release_target is not None:
            release_plan_busy(*release_target)
        elif release_by_id or not keep_busy:
            release_plan_busy_by_id(plan_id)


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


@dataclass
class _JobSettlement:
    should_continue: bool = False
    release_busy: bool = False
    wakeup_req: _WakeupSpec | None = None
    step_outcome: str = "done"  # "done" | "awaiting_calibration" | "paused_budget" | "paused_error" | "cancelled"


async def _settle_finished_step_job(
    db: AsyncSession,
    plan: AnalystPlan,
    step: AnalystPlanStep,
    job: BackgroundJob,
) -> _JobSettlement:
    """Apply identical terminal-job settlement rules for `advance_plan`, `resume_plan`,
    and `reconcile_interrupted_plans`."""
    now = utcnow()
    settlement = _JobSettlement()

    if job.status == "cancelled":
        step.status = "cancelled"
        step.finished_at = job.finished_at or now
        plan.status = "paused"
        plan.pause_reason = "Child job was cancelled. Resume or cancel the plan."
        settlement.release_busy = True
        settlement.step_outcome = "cancelled"
    elif job.status == "failed":
        step.status = "failed"
        step.finished_at = job.finished_at or now
        step.error_msg = (job.error_msg or "Plan step job failed.")[:500]
        plan.status = "paused_error"
        plan.error_msg = step.error_msg
        plan.pause_reason = step.error_msg
        token = _bump_wakeup_token(plan.id)
        settlement.release_busy = True
        settlement.step_outcome = "paused_error"
        settlement.wakeup_req = _WakeupSpec(
            plan.id,
            plan.chat_id,
            plan.dataset_id,
            "paused_error",
            [f"Plan paused on step {step.step_index + 1} ({step.kind}): {step.error_msg}"],
            "paused_error",
            expect_waking=False,
            wakeup_token=token,
        )
    else:
        child_status, child_msg = await _child_run_status(db, job)
        if child_status == "paused_budget":
            step.status = "pending"
            step.finished_at = None
            plan.status = "paused_budget"
            plan.pause_reason = (child_msg or "Token budget reached.")[:500]
            settlement.release_busy = True
            settlement.step_outcome = "paused_budget"
        elif child_status == "calibration_ready":
            step.status = "awaiting_calibration"
            step.finished_at = None
            plan.status = "awaiting_calibration"
            plan.pause_reason = (
                "Calibration finished — review the disagreement matrix and approve full tagging."
            )
            tag_id = (job.config or {}).get("tag_run_id")
            extrap: dict[str, Any] = {}
            if isinstance(tag_id, str) and tag_id:
                trun = await db.get(AttributeTagRun, tag_id)
                if trun is not None:
                    extrap = await _extrapolate_calibration_shortfalls(db, plan, trun)
            res_d = dict(step.result_json or {})
            res_d["calibration_extrapolation"] = extrap
            step.result_json = res_d
            token = _bump_wakeup_token(plan.id)
            cal_lines = [
                f"Calibration finished on step {step.step_index + 1} "
                f"({extrap.get('sample_size', 0)} of {extrap.get('pool_size', 0)} images)."
            ]
            for w in extrap.get("warnings") or ():
                cal_lines.append(f"- Shortfall projection: {w}")
            cal_lines.append("Review calibration corrections, then resume to run full tagging.")
            settlement.release_busy = True
            settlement.step_outcome = "awaiting_calibration"
            settlement.wakeup_req = _WakeupSpec(
                plan.id,
                plan.chat_id,
                plan.dataset_id,
                "calibration_ready",
                cal_lines,
                "awaiting_calibration",
                expect_waking=False,
                wakeup_token=token,
            )
        elif child_status in ("paused_error", "failed"):
            step.status = "failed"
            step.finished_at = job.finished_at or now
            msg = (child_msg or "Plan step paused due to an error.")[:500]
            step.error_msg = msg
            plan.status = "paused_error"
            plan.error_msg = msg
            plan.pause_reason = msg
            token = _bump_wakeup_token(plan.id)
            settlement.release_busy = True
            settlement.step_outcome = "paused_error"
            settlement.wakeup_req = _WakeupSpec(
                plan.id,
                plan.chat_id,
                plan.dataset_id,
                "paused_error",
                [f"Plan paused on step {step.step_index + 1} ({step.kind}): {msg}"],
                "paused_error",
                expect_waking=False,
                wakeup_token=token,
            )
        elif child_status == "cancelled":
            step.status = "cancelled"
            step.finished_at = job.finished_at or now
            if job.job_type == "attribute_tag":
                tag_id = (job.config or {}).get("tag_run_id")
                if isinstance(tag_id, str) and tag_id:
                    trun = await db.get(AttributeTagRun, tag_id)
                    if trun is not None:
                        res_d = dict(step.result_json or {})
                        res_d.update({
                            "tag_run_id": trun.id,
                            "tagged_images": trun.tagged_images,
                            "failed_images": trun.failed_images,
                            "skipped_images": trun.skipped_images,
                        })
                        step.result_json = res_d
            elif job.job_type == "visual_audit":
                audit_id = (job.config or {}).get("audit_run_id")
                if isinstance(audit_id, str) and audit_id:
                    step.result_json = await visual_audit_service.audit_summary_dict(db, audit_id)
            plan.status = "paused"
            plan.pause_reason = "Child job was cancelled. Resume or cancel the plan."
            settlement.release_busy = True
            settlement.step_outcome = "cancelled"
        else:
            step.status = "done"
            step.finished_at = job.finished_at or now
            audit_review_pause = False
            if job.job_type == "visual_audit":
                audit_id = (job.config or {}).get("audit_run_id")
                if isinstance(audit_id, str) and audit_id:
                    summary = await visual_audit_service.audit_summary_dict(db, audit_id)
                    step.result_json = summary
                    # Find a following pending `backfill_quota` step referencing this audit.
                    def _backfill_matches_audit(bf: AnalystPlanStep) -> bool:
                        target_idx = (bf.params_json or {}).get("audit_step")
                        if target_idx is not None:
                            return int(target_idx) == step.step_index
                        return not any(
                            step.step_index < other.step_index < bf.step_index
                            and other.kind == "visual_audit"
                            for other in plan.steps
                        )

                    backfill_st = next(
                        (
                            s for s in plan.steps
                            if s.step_index > step.step_index
                            and s.kind == "backfill_quota"
                            and s.status == "pending"
                            and _backfill_matches_audit(s)
                        ),
                        None,
                    )
                    drop_n = int(summary.get("drop_count") or 0)
                    flag_n = int(summary.get("flag_retag_count") or 0)
                    if backfill_st is not None:
                        if drop_n == 0 and flag_n == 0:
                            if backfill_st.step_index == step.step_index + 1:
                                backfill_st.status = "skipped"
                                backfill_st.finished_at = now
                                backfill_st.result_json = _zero_drop_backfill_result(plan, backfill_st)
                        else:
                            # Decision C / Finding 4: pause before backfill so the user can
                            # review and override audit verdicts before backfill runs.
                            audit_review_pause = True
                            plan.current_step_index = max(plan.current_step_index, step.step_index + 1)
                            plan.status = "paused"
                            parts: list[str] = []
                            if drop_n:
                                parts.append(f"{drop_n} drop{'s' if drop_n != 1 else ''}")
                            if flag_n:
                                parts.append(f"{flag_n} flagged image{'s' if flag_n != 1 else ''}")
                            plan.pause_reason = (
                                f"Visual audit found {' and '.join(parts)}. "
                                "Review verdicts before running backfill."
                            )[:500]
                            sjson = dict(plan.summary_json or {})
                            sjson["audit_review_run_id"] = audit_id
                            sjson["audit_review_step_index"] = step.step_index
                            plan.summary_json = sjson
                            token = _bump_wakeup_token(plan.id)
                            settlement.release_busy = True
                            settlement.should_continue = False
                            settlement.step_outcome = "audit_review"
                            settlement.wakeup_req = _WakeupSpec(
                                plan.id,
                                plan.chat_id,
                                plan.dataset_id,
                                "paused",
                                [
                                    f"Visual audit on step {step.step_index + 1} finished: "
                                    f"keep={int(summary.get('keep_count') or 0)}, "
                                    f"drop={drop_n}, flag_retag={flag_n}.",
                                    "Review the audit verdicts on the Plan Card, override any images if needed, "
                                    "then continue to run backfill.",
                                ],
                                "paused",
                                expect_waking=False,
                                wakeup_token=token,
                            )
            elif job.job_type == "attribute_tag":
                tag_id = (job.config or {}).get("tag_run_id")
                if isinstance(tag_id, str) and tag_id:
                    trun = await db.get(AttributeTagRun, tag_id)
                    if trun is not None:
                        res_d = dict(step.result_json or {})
                        res_d.update({
                            "tag_run_id": trun.id,
                            "tagged_images": trun.tagged_images,
                            "failed_images": trun.failed_images,
                            "skipped_images": trun.skipped_images,
                        })
                        step.result_json = res_d

            if not audit_review_pause:
                plan.current_step_index = max(plan.current_step_index, step.step_index + 1)
                settlement.should_continue = True
                settlement.step_outcome = "done"

    _update_plan_summary(plan)
    return settlement


async def advance_plan(plan_id: str, finished_job_id: str) -> None:
    """Advance an active `AnalystPlan` when one of its child jobs ends.

    Called from `job_queue._after_terminal` (after leaf run tables like
    `AttributeTagRun` or `VisualAuditRun` have already settled) and from
    `routers/jobs.py::cancel_job` for queued cancellations. Also settles a
    finishing step on a `paused` plan (Decision D) and releases its busy hold.
    """
    from backend.database import AsyncSessionLocal

    should_continue = False

    async with _plan_lock(plan_id):
        async with AsyncSessionLocal() as db:
            plan = await db.get(AnalystPlan, plan_id)
            if plan is None:
                release_plan_busy_by_id(plan_id)
                return
            if plan.status not in ("running", "paused"):
                return
            was_paused = plan.status == "paused"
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

            settlement = await _settle_finished_step_job(db, plan, step, job)
            release_busy = settlement.release_busy
            wakeup_req = settlement.wakeup_req

            if was_paused:
                if settlement.step_outcome == "done":
                    plan.status = "paused"
                    plan.pause_reason = (
                        f"Paused by user after step {step.step_index + 1} finished."
                    )
                    should_continue = False
                    release_busy = True
                elif settlement.step_outcome == "cancelled":
                    plan.status = "paused"
                    plan.pause_reason = "Paused by user."
                    should_continue = False
                    release_busy = True
                else:
                    should_continue = False
                    release_busy = True
            else:
                should_continue = settlement.should_continue

            ds_id = plan.dataset_id
            pid = plan.id
            await db.commit()

            # Release busy locks and schedule async wakeups strictly AFTER db.commit()
            # and BEFORE exiting AsyncSessionLocal() to avoid a poll race (Finding 3).
            if release_busy:
                release_plan_busy(ds_id, pid)
            if wakeup_req is not None:
                _schedule_wakeup(wakeup_req)

    if should_continue:
        await _advance_plan_steps(plan_id)


async def finish_wakeup(
    plan_id: str,
    *,
    next_status: str,
    pause_reason: str | None = None,
    wakeup_token: int | None = None,
) -> None:
    """Called by `chat_runner.run_plan_wakeup` once a wakeup turn ends. Transitions `waking`
    to `next_status`, releases `dataset_busy` if terminal/paused, or resumes stepping."""
    from backend.database import AsyncSessionLocal

    release_target: tuple[str, str] | None = None
    should_advance = False

    async with _plan_lock(plan_id):
        if not is_wakeup_token_current(plan_id, wakeup_token):
            return
        async with AsyncSessionLocal() as db:
            plan = await db.get(AnalystPlan, plan_id)
            if plan is None:
                release_plan_busy_by_id(plan_id)
                return
            if plan.status != "waking":
                return
            plan.status = next_status
            if pause_reason is not None:
                plan.pause_reason = pause_reason[:500]
            if next_status == "completed":
                plan.finished_at = plan.finished_at or utcnow()
                release_target = (plan.dataset_id, plan.id)
            elif next_status in ("paused", "paused_budget", "paused_error", "awaiting_calibration", "cancelled"):
                release_target = (plan.dataset_id, plan.id)
            elif next_status == "running":
                should_advance = True
            await db.commit()

    if release_target is not None:
        release_plan_busy(*release_target)
    if should_advance:
        await _advance_plan_steps(plan_id)


async def reconcile_interrupted_plans(db: AsyncSession) -> int:
    """On startup (right after `mark_interrupted_jobs` and leaf run reconcilers), move any
    `AnalystPlan` left `running` or `waking` — or any `paused` plan that still has a
    `running` step — into a clean resumable state."""
    has_running_step = (
        select(AnalystPlanStep.id)
        .where(
            AnalystPlanStep.plan_id == AnalystPlan.id,
            AnalystPlanStep.status == "running",
        )
        .exists()
    )
    rows = list(
        (
            await db.execute(
                select(AnalystPlan).where(
                    or_(
                        AnalystPlan.status.in_(PLAN_ACTIVE_STATUSES),
                        and_(AnalystPlan.status == "paused", has_running_step),
                    )
                )
            )
        )
        .scalars()
        .all()
    )
    if not rows:
        return 0
    to_release: list[tuple[str, str]] = []
    for plan in rows:
        was_paused = plan.status == "paused"
        orig_pause_reason = plan.pause_reason
        to_release.append((plan.dataset_id, plan.id))
        settled_special_status: str | None = None
        settled_done_step_index: int | None = None
        reset_running_step = False

        for step in plan.steps:
            if step.status != "running":
                continue
            child = await db.get(BackgroundJob, step.job_id) if step.job_id else None
            if child is not None and child.status == "completed":
                settlement = await _settle_finished_step_job(db, plan, step, child)
                if settlement.step_outcome in (
                    "awaiting_calibration",
                    "paused_budget",
                    "paused_error",
                    "audit_review",
                ):
                    settled_special_status = plan.status
                elif settlement.step_outcome == "cancelled":
                    step.status = "pending"
                    step.job_id = None
                    step.started_at = None
                    step.finished_at = None
                    step.error_msg = None
                    reset_running_step = True
                elif settlement.step_outcome == "done":
                    settled_done_step_index = step.step_index
                continue
            step.status = "pending"
            step.job_id = None
            step.started_at = None
            step.finished_at = None
            step.error_msg = None
            reset_running_step = True

        if settled_special_status is not None:
            # `_settle_finished_step_job` already set `plan.status` & `plan.pause_reason`.
            pass
        elif was_paused:
            plan.status = "paused"
            if (orig_pause_reason or "").startswith("Pausing"):
                if settled_done_step_index is not None:
                    plan.pause_reason = (
                        f"Paused by user after step {settled_done_step_index + 1} finished."
                    )
                elif reset_running_step:
                    plan.pause_reason = "Paused by user (interrupted step reset to pending)."
                else:
                    plan.pause_reason = "Paused by user."
            elif not orig_pause_reason:
                plan.pause_reason = "Interrupted by server shutdown or restart. Resume to continue."
            else:
                plan.pause_reason = orig_pause_reason
        else:
            plan.status = "paused"
            if plan.current_step_index >= len(plan.steps):
                plan.pause_reason = "Final step completed during shutdown. Resume to wrap up."
            else:
                plan.pause_reason = "Interrupted by server shutdown or restart. Resume to continue."
        _update_plan_summary(plan)
    await db.commit()
    for ds_id, pid in to_release:
        release_plan_busy(ds_id, pid)
    return len(rows)
