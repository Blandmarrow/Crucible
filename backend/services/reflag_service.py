"""Re-flag images from stored quality scores without re-running models (Decision 25 Step 15).

Single source of truth for the five score-derived quality flags (blur, noise, uniformity,
watermark, NSFW):

- `FLAG_RULES` defines each rule's score column, flag key, setting name, comparison
  operator, and stored decimal precision.
- `evaluate_flag` evaluates a score against a threshold after rounding to the stored
  precision, so a full re-score and a re-flag from stored scores always agree, including
  right at the threshold boundary.
- `merge_flags_and_thresholds` is the one writer for `quality_flags` + `flag_thresholds`,
  always copying both JSON dicts before mutating (CLAUDE.md JSON invariant) and leaving
  unrelated keys (`is_duplicate`, `duplicate_of`, `has_ai_artifacts`, `gate_rejected`,
  `gate_reasons`) untouched.
- `sql_*` helpers build the exact SQLAlchemy predicates shared by `health_service` and
  `preview_reflag` so Health's out-of-date counts and the confirm modal never drift.
- `start_reflag` previews, validates pinned thresholds and busy/job guards, optionally
  takes a pre-reflag snapshot (controlled by a user toggle, never mandatory), and
  updates rows in chunks.
"""
from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Literal

from fastapi import HTTPException
from sqlalchemy import and_, case, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import BackgroundJob, Dataset, Image
from backend.services.dataset_busy import busy, ensure_not_busy
from backend.services.dataset_service import _stats_scan
from backend.services.gate_flags import under_rejects
from backend.services.threshold_service import format_threshold_value, get_thresholds
from backend.services import version_service
from backend.utils import chunked
from backend.workers.job_queue import job_queue
from backend.workers.progress import broadcaster

logger = logging.getLogger(__name__)

# Tolerance for comparing recorded float thresholds against current settings in SQLite.
THRESHOLD_EPS = 1e-9

# Chunk size for re-flagging rows (matches routers/quality.py::SCORE_CHUNK).
REFLAG_CHUNK = 1000

# When a re-flag takes a snapshot first (in either "auto" or "manual" versioning mode),
# datasets above this image count run snapshot + re-flag in a background job so the HTTP
# request never times out (matches routers/versioning.py::_SNAPSHOT_INLINE_LIMIT).
REFLAG_SNAPSHOT_INLINE_LIMIT = 100

CheckKey = Literal["blur", "noise", "uniformity", "watermark", "nsfw"]


@dataclass(frozen=True)
class FlagRule:
    check: CheckKey
    finding_id: str
    label: str
    score_col: str
    flag_key: str
    setting_key: str
    op: Literal["lt", "gt", "ge"]
    decimals: int


FLAG_RULES: tuple[FlagRule, ...] = (
    FlagRule("blur", "blurry", "Blur", "blur_score", "is_blurry", "blur_threshold", "lt", 3),
    FlagRule("noise", "noisy", "Noise", "noise_score", "is_noisy", "noise_threshold", "gt", 3),
    FlagRule("uniformity", "uniform", "Uniformity", "uniformity_score", "is_uniform", "uniformity_threshold", "lt", 3),
    FlagRule("watermark", "watermarked", "Watermark", "watermark_score", "has_watermark", "watermark_threshold", "ge", 4),
    FlagRule("nsfw", "nsfw", "NSFW", "nsfw_score", "is_nsfw", "nsfw_threshold", "ge", 4),
)

RULE_BY_CHECK: dict[str, FlagRule] = {r.check: r for r in FLAG_RULES}
RULE_BY_FINDING: dict[str, FlagRule] = {r.finding_id: r for r in FLAG_RULES}
RULE_BY_SETTING: dict[str, FlagRule] = {r.setting_key: r for r in FLAG_RULES}


def evaluate_flag(rule: FlagRule, score: float | None, threshold: float) -> bool:
    """Evaluate one score-derived quality flag on the rounded stored value.

    Rounding to `rule.decimals` here guarantees that the scorers (which store the rounded
    value) and re-flagging from stored scores always agree, even right at the threshold.
    A NULL score (unmeasured / failed measurement) is always False.
    """
    if score is None:
        return False
    rounded = round(float(score), rule.decimals)
    if rule.op == "lt":
        return rounded < threshold
    if rule.op == "gt":
        return rounded > threshold
    return rounded >= threshold


def merge_flags_and_thresholds(
    existing_flags: dict[str, Any] | None,
    existing_thresholds: dict[str, Any] | None,
    flag_updates: dict[str, Any] | None = None,
    threshold_updates: dict[str, float] | None = None,
    *,
    clear_threshold_keys: Iterable[str] = (),
    set_meta: dict[str, Any] | None = None,
    clear_meta: Iterable[str] = (),
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Copy-then-update both `quality_flags` and `flag_thresholds` without mutating inputs.

    Always returns fresh dict copies (or None when `flag_thresholds` would be empty) so
    SQLAlchemy's equality-based JSON change detection sees every write, and unrelated
    keys (`is_duplicate`, `duplicate_of`, `has_ai_artifacts`, `gate_rejected`,
    `gate_reasons`) are preserved verbatim.
    """
    flags = dict(existing_flags or {})
    if flag_updates:
        flags.update(flag_updates)

    thresholds = dict(existing_thresholds or {})
    for key in clear_threshold_keys:
        thresholds.pop(key, None)
    for key in clear_meta:
        thresholds.pop(key, None)
    if threshold_updates:
        for key, val in threshold_updates.items():
            thresholds[key] = float(val)
    if set_meta:
        thresholds.update(set_meta)

    return flags, (thresholds or None)


# --- Shared SQLAlchemy expressions (used by health_service and preview_reflag) ---


def sql_expected_flag(rule: FlagRule, threshold: float):
    col = getattr(Image, rule.score_col)
    if rule.op == "lt":
        return col < threshold
    if rule.op == "gt":
        return col > threshold
    return col >= threshold


def _sql_watermark_clip_sourced():
    """Watermark rows whose flag came from a CLIP watermark run (recorded threshold).

    Requires `flag_thresholds.watermark_threshold` to be recorded, which protects both
    pre-migration detection-synced rows (`flag_thresholds` is NULL) and post-migration
    detection-synced rows (detection clears `watermark_threshold` and sets
    `watermark_source="detection"`). Pre-migration CLIP watermark rows are left alone
    until a full watermark scoring run re-stamps their threshold.
    """
    return func.json_extract(Image.flag_thresholds, "$.watermark_threshold").is_not(None)


def sql_eligible(rule: FlagRule):
    """Rows whose flag for `rule` can be re-evaluated from stored scores.

    Excludes unscored rows, `scores_stale=True` rows (pixels changed since scoring —
    including watermark-inpainted rows whose old `watermark_score` is still stored), and
    watermark rows without a recorded `watermark_threshold` (detection-synced or
    pre-migration unknown-origin watermark flags).
    """
    col = getattr(Image, rule.score_col)
    cond = col.is_not(None) & Image.scores_stale.is_(False)
    if rule.check == "watermark":
        cond = cond & _sql_watermark_clip_sourced()
    return cond


def sql_stale_eligible(rule: FlagRule):
    """Scored rows skipped solely because `scores_stale=True`, matching `sql_eligible`'s
    source gate for watermark rows."""
    col = getattr(Image, rule.score_col)
    cond = col.is_not(None) & Image.scores_stale.is_(True)
    if rule.check == "watermark":
        cond = cond & _sql_watermark_clip_sourced()
    return cond


def _is_row_rule_eligible(rule: FlagRule, score: float | None, old_thresholds: dict[str, Any]) -> bool:
    """Python counterpart to `sql_eligible` (for rows already filtered to `scores_stale=False`)."""
    if score is None:
        return False
    if rule.check == "watermark" and old_thresholds.get("watermark_threshold") is None:
        return False
    return True


def sql_stored_flag_int(rule: FlagRule):
    """Non-null 0/1 expression for the stored flag so SQLite NULL never masks `!=`."""
    return case(
        (func.json_extract(Image.quality_flags, f"$.{rule.flag_key}") == 1, 1),
        else_=0,
    )


def sql_expected_flag_int(rule: FlagRule, threshold: float):
    return case((sql_expected_flag(rule, threshold), 1), else_=0)


def sql_outdated(rule: FlagRule, threshold: float):
    """Eligible rows whose recorded threshold differs from `threshold` OR whose stored
    flag disagrees with `threshold` (covers legacy pre-Step-15 rows with NULL thresholds)."""
    eligible = sql_eligible(rule)
    recorded = func.json_extract(Image.flag_thresholds, f"$.{rule.setting_key}")
    recorded_differs = and_(recorded.is_not(None), func.abs(recorded - threshold) > THRESHOLD_EPS)
    differs = sql_stored_flag_int(rule) != sql_expected_flag_int(rule, threshold)
    return eligible & or_(recorded_differs, differs)


def rule_aggregate_columns(
    rule: FlagRule,
    threshold: float,
    outside_rejects,
    *,
    prefix: str = "",
    include_eligible: bool = True,
) -> list:
    """Aggregate SQL columns for one rule, shared between `_health_counts_stmt` and
    `_reflag_preview_stmt` so Health and the confirm modal compute identical numbers."""
    eligible = sql_eligible(rule)
    stored_int = sql_stored_flag_int(rule)
    expected_int = sql_expected_flag_int(rule, threshold)
    differs = stored_int != expected_int
    recorded = func.json_extract(Image.flag_thresholds, f"$.{rule.setting_key}")
    outdated = eligible & or_(
        and_(recorded.is_not(None), func.abs(recorded - threshold) > THRESHOLD_EPS),
        differs,
    )
    after_int = case((eligible, expected_int), else_=stored_int)
    p = f"{prefix}{rule.check}_"
    stale_cond = sql_stale_eligible(rule)
    cols: list = []
    if include_eligible:
        cols.append(func.coalesce(func.sum(case((eligible, 1), else_=0)), 0).label(f"{p}eligible"))
    cols.extend([
        func.coalesce(func.sum(case((outdated, 1), else_=0)), 0).label(f"{p}outdated"),
        func.coalesce(func.sum(case((eligible & differs, 1), else_=0)), 0).label(f"{p}changed"),
        func.coalesce(func.sum(stored_int), 0).label(f"{p}before"),
        func.coalesce(func.sum(after_int), 0).label(f"{p}after"),
        func.coalesce(func.sum(case((outside_rejects, stored_int), else_=0)), 0).label(f"{p}before_outside"),
        func.coalesce(func.sum(case((outside_rejects, after_int), else_=0)), 0).label(f"{p}after_outside"),
        func.min(case((outdated & recorded.is_not(None), recorded), else_=None)).label(f"{p}rec_min"),
        func.max(case((outdated & recorded.is_not(None), recorded), else_=None)).label(f"{p}rec_max"),
        func.coalesce(func.sum(case((eligible & recorded.is_(None) & differs, 1), else_=0)), 0).label(f"{p}legacy"),
        func.coalesce(func.sum(case((stale_cond, 1), else_=0)), 0).label(f"{p}stale"),
    ])
    return cols


def _resolve_rules(checks: list[str] | None) -> list[FlagRule]:
    if checks is None:
        return list(FLAG_RULES)
    seen: list[FlagRule] = []
    for name in dict.fromkeys(checks):
        rule = RULE_BY_CHECK.get(name)
        if rule is None:
            raise HTTPException(422, f"Unknown check '{name}'. Must be one of: {', '.join(RULE_BY_CHECK)}")
        seen.append(rule)
    if not seen:
        raise HTTPException(422, "At least one check must be specified.")
    return seen


def _reflag_preview_stmt(
    dataset_id: str,
    subfolder: str | None,
    rules: list[FlagRule],
    threshold_map: dict[str, float],
):
    """Single pinned scan for re-flag preview counts. Registered in `test_stats_plan.py::SCANS`."""
    outside = ~under_rejects()
    cols: list = []
    outdated_exprs = []
    changed_exprs = []
    stale_exprs = []
    for rule in rules:
        t = threshold_map[rule.setting_key]
        cols.extend(rule_aggregate_columns(rule, t, outside))
        eligible = sql_eligible(rule)
        stored_int = sql_stored_flag_int(rule)
        expected_int = sql_expected_flag_int(rule, t)
        differs = stored_int != expected_int
        recorded = func.json_extract(Image.flag_thresholds, f"$.{rule.setting_key}")
        outdated_exprs.append(
            eligible & or_(
                and_(recorded.is_not(None), func.abs(recorded - t) > THRESHOLD_EPS),
                differs,
            )
        )
        changed_exprs.append(eligible & differs)
        stale_exprs.append(sql_stale_eligible(rule))
    cols.append(func.coalesce(func.sum(case((or_(*outdated_exprs), 1), else_=0)), 0).label("total_outdated_images"))
    cols.append(func.coalesce(func.sum(case((or_(*changed_exprs), 1), else_=0)), 0).label("total_changed_images"))
    cols.append(func.coalesce(func.sum(case((or_(*stale_exprs), 1), else_=0)), 0).label("total_skipped_stale"))
    return _stats_scan(select(*cols), dataset_id, subfolder)


def _format_threshold(v: float) -> str:
    return format_threshold_value(v)


def format_recorded_threshold(
    recorded_min: float | None,
    recorded_max: float | None,
    has_legacy: bool,
) -> float | str:
    """Human- and analyst-readable label for the threshold(s) that made outdated flags."""
    if recorded_min is None or recorded_max is None:
        return "earlier threshold"
    if abs(recorded_min - recorded_max) <= THRESHOLD_EPS and not has_legacy:
        return round(float(recorded_min), 6)
    lo = _format_threshold(recorded_min)
    hi = _format_threshold(recorded_max)
    if abs(recorded_min - recorded_max) <= THRESHOLD_EPS:
        return f"{lo} and earlier"
    return f"{lo}–{hi}" + (" and earlier" if has_legacy else "")


async def _active_scoring_job(db: AsyncSession, dataset_id: str) -> str | None:
    return (await db.execute(
        select(BackgroundJob.job_type)
        .where(
            BackgroundJob.dataset_id == dataset_id,
            BackgroundJob.job_type.in_(("quality_score", "quality_reflag")),
            BackgroundJob.status.in_(("pending", "running")),
        )
        .limit(1)
    )).scalar_one_or_none()


async def preview_reflag(
    db: AsyncSession,
    dataset_id: str,
    *,
    checks: list[str] | None = None,
    threshold_overrides: dict[str, float] | None = None,
) -> dict:
    """Compute exact before/after counts for re-flagging one dataset without writing anything.

    `threshold_overrides` maps setting keys (e.g. `{"blur_threshold": 150.0}`) to
    hypothetical values — unused in Step 15, shared with Step 16's threshold suggestions.
    """
    ds = await db.get(Dataset, dataset_id)
    if ds is None:
        raise HTTPException(404, "Dataset not found")
    rules = _resolve_rules(checks)
    thresholds = await get_thresholds(db)
    threshold_map = {
        r.setting_key: float((threshold_overrides or {}).get(r.setting_key, getattr(thresholds, r.setting_key)))
        for r in rules
    }
    row = (await db.execute(_reflag_preview_stmt(dataset_id, None, rules, threshold_map))).one()

    check_rows = []
    for rule in rules:
        p = f"{rule.check}_"
        rec_min = getattr(row, f"{p}rec_min")
        rec_max = getattr(row, f"{p}rec_max")
        check_rows.append({
            "check": rule.check,
            "finding_id": rule.finding_id,
            "label": rule.label,
            "flag_key": rule.flag_key,
            "setting_key": rule.setting_key,
            "current_threshold": threshold_map[rule.setting_key],
            "recorded_min": float(rec_min) if rec_min is not None else None,
            "recorded_max": float(rec_max) if rec_max is not None else None,
            "has_legacy": bool(getattr(row, f"{p}legacy")),
            "eligible_count": int(getattr(row, f"{p}eligible") or 0),
            "outdated_count": int(getattr(row, f"{p}outdated") or 0),
            "before_count": int(getattr(row, f"{p}before") or 0),
            "after_count": int(getattr(row, f"{p}after") or 0),
            "changed_count": int(getattr(row, f"{p}changed") or 0),
            "before_outside_rejects": int(getattr(row, f"{p}before_outside") or 0),
            "after_outside_rejects": int(getattr(row, f"{p}after_outside") or 0),
            "skipped_stale_count": int(getattr(row, f"{p}stale") or 0),
        })

    refusals: list[str] = []
    try:
        ensure_not_busy(dataset_id)
    except HTTPException as exc:
        refusals.append(str(exc.detail))
    active_job = await _active_scoring_job(db, dataset_id)
    if active_job:
        refusals.append(
            "A scoring or re-flag job is already running on this dataset. Try again when it finishes."
        )

    mode = thresholds.versioning_mode
    return {
        "dataset_id": dataset_id,
        "versioning_mode": mode,
        "can_snapshot": mode != "off",
        "default_take_snapshot": mode != "off",
        "checks": check_rows,
        "total_images_to_update": int(row.total_outdated_images or 0),
        "total_images_changing_flags": int(row.total_changed_images or 0),
        "skipped_stale_count": int(row.total_skipped_stale or 0),
        "refusals": refusals,
    }


async def reflag_dataset_rows(
    db: AsyncSession,
    dataset_id: str,
    rules: list[FlagRule],
    thresholds,
    *,
    job_id: str | None = None,
) -> dict:
    """Re-evaluate flags for `rules` on every non-stale scored image in `dataset_id`.

    Writes through `merge_flags_and_thresholds` in chunks of `REFLAG_CHUNK`, skipping
    rows whose `quality_flags` and `flag_thresholds` already match. Commits per chunk.
    """
    threshold_map = {r.setting_key: float(getattr(thresholds, r.setting_key)) for r in rules}
    eligible_any = or_(*(sql_eligible(r) for r in rules))
    ids = list((await db.execute(
        select(Image.id).where(Image.dataset_id == dataset_id, eligible_any).order_by(Image.id)
    )).scalars().all())

    stale_any = or_(*(sql_stale_eligible(r) for r in rules))
    skipped_stale = int((await db.execute(
        select(func.count(Image.id)).where(Image.dataset_id == dataset_id, stale_any)
    )).scalar() or 0)

    per_check: dict[str, dict[str, int]] = {
        r.check: {"before": 0, "after": 0, "changed": 0} for r in rules
    }
    # Include non-eligible rows (e.g. stale or detection-overridden) in before/after totals
    # so returned counts match preview_reflag's dataset-wide totals.
    for r in rules:
        non_eligible_flagged = int((await db.execute(
            select(func.coalesce(func.sum(sql_stored_flag_int(r)), 0))
            .where(Image.dataset_id == dataset_id, ~sql_eligible(r))
        )).scalar() or 0)
        per_check[r.check]["before"] += non_eligible_flagged
        per_check[r.check]["after"] += non_eligible_flagged

    updated_images = 0
    changed_images = 0
    total = len(ids)
    done = 0

    select_cols = [Image.id, Image.quality_flags, Image.flag_thresholds] + [
        getattr(Image, r.score_col) for r in rules
    ]

    for chunk_ids in chunked(ids, REFLAG_CHUNK):
        rows = (await db.execute(
            select(*select_cols).where(Image.id.in_(chunk_ids))
        )).all()
        updates: list[dict[str, Any]] = []
        for row in rows:
            old_flags = row.quality_flags or {}
            old_thresholds = row.flag_thresholds or {}
            flag_updates: dict[str, bool] = {}
            threshold_updates: dict[str, float] = {}
            row_flag_changed = False

            for r in rules:
                score = getattr(row, r.score_col)
                if not _is_row_rule_eligible(r, score, old_thresholds):
                    # Unscored or non-CLIP watermark flag: already counted in ~sql_eligible(r) above.
                    continue
                t = threshold_map[r.setting_key]
                old_val = bool(old_flags.get(r.flag_key))
                new_val = evaluate_flag(r, score, t)
                if old_val:
                    per_check[r.check]["before"] += 1
                if new_val:
                    per_check[r.check]["after"] += 1
                if old_val != new_val:
                    per_check[r.check]["changed"] += 1
                    row_flag_changed = True
                flag_updates[r.flag_key] = new_val
                threshold_updates[r.setting_key] = t

            if not flag_updates:
                continue

            new_flags, new_thresholds = merge_flags_and_thresholds(
                old_flags, old_thresholds, flag_updates, threshold_updates,
            )
            if new_flags != old_flags or new_thresholds != (row.flag_thresholds or None):
                updates.append({
                    "id": row.id,
                    "quality_flags": new_flags,
                    "flag_thresholds": new_thresholds,
                })
                updated_images += 1
                if row_flag_changed:
                    changed_images += 1

        if updates:
            await db.execute(update(Image), updates)
            await db.commit()

        done += len(chunk_ids)
        if job_id:
            await broadcaster.emit(job_id, {
                "type": "progress",
                "job_id": job_id,
                "job_type": "quality_reflag",
                "status": "running",
                "done": done,
                "total": max(total, 1),
                "percent": round(done / max(total, 1) * 100, 1),
                "message": f"Re-flagging {done:,}/{total:,} images",
            })
            job_queue.raise_if_cancelled(job_id)

    return {
        "dataset_id": dataset_id,
        "updated_images": updated_images,
        "changed_images": changed_images,
        "skipped_stale_count": skipped_stale,
        "per_check": per_check,
    }


async def start_reflag(
    db: AsyncSession,
    dataset_id: str,
    *,
    checks: list[str] | None = None,
    expected_thresholds: dict[str, float] | None = None,
    take_snapshot: bool | None = None,
) -> dict:
    """Re-flag one dataset from stored scores, optionally taking a snapshot first.

    `take_snapshot`:
      - `None`: defaults to True when versioning is enabled ("auto"/"manual"), False when "off".
      - `True`: takes a pre-reflag snapshot (`require_complete=True`); refuses with 400 if
        versioning is "off" so the API never silently skips a requested snapshot.
      - `False`: skips taking a snapshot even when versioning is enabled (user's choice).
    """
    ds = await db.get(Dataset, dataset_id)
    if ds is None:
        raise HTTPException(404, "Dataset not found")
    rules = _resolve_rules(checks)

    ensure_not_busy(dataset_id)
    if await _active_scoring_job(db, dataset_id):
        raise HTTPException(
            409, "A scoring or re-flag job is already running on this dataset. Try again when it finishes."
        )

    thresholds = await get_thresholds(db)
    mode = thresholds.versioning_mode

    if expected_thresholds is not None:
        for key, expected_val in expected_thresholds.items():
            if key not in RULE_BY_SETTING:
                raise HTTPException(422, f"Unknown threshold setting '{key}'.")
            live_val = float(getattr(thresholds, key))
            if abs(live_val - float(expected_val)) > THRESHOLD_EPS:
                raise HTTPException(
                    409,
                    "Quality thresholds changed since this preview was loaded. "
                    "Reload the preview and confirm again.",
                )

    if take_snapshot is True and mode == "off":
        raise HTTPException(
            400,
            "Versioning is off, so a snapshot cannot be taken. Enable versioning in Settings, "
            "or turn off \"Take a snapshot first\".",
        )
    do_snapshot = (mode != "off") if take_snapshot is None else take_snapshot

    check_names = ", ".join(r.label.lower() for r in rules)
    snap_desc = f"Taken before re-flagging from stored scores ({check_names})."

    # Large dataset with snapshot enabled (auto or manual): snapshot creation + chunked
    # updates can take tens of seconds at scale, so run them in a background job to avoid
    # HTTP timeouts and show progress (matches routers/versioning.py::_SNAPSHOT_INLINE_LIMIT).
    if do_snapshot:
        image_count = int((await db.execute(
            select(func.count(Image.id)).where(Image.dataset_id == dataset_id)
        )).scalar() or 0)
        if image_count > REFLAG_SNAPSHOT_INLINE_LIMIT:
            job = BackgroundJob(
                job_type="quality_reflag",
                label=f"Re-flag ({check_names}) — {image_count:,} images",
                dataset_id=dataset_id,
                total_items=image_count,
                config={
                    "dataset_id": dataset_id,
                    "checks": [r.check for r in rules],
                    "take_snapshot": True,
                },
            )
            db.add(job)
            await db.commit()

            selected_checks = [r.check for r in rules]
            pinned_thresholds = SimpleNamespace(**{
                r.setting_key: float(getattr(thresholds, r.setting_key)) for r in rules
            })

            async def _run(job_id: str) -> None:
                from backend.database import AsyncSessionLocal

                async with AsyncSessionLocal() as session, busy(dataset_id, "re-flagging"):
                    snap = await version_service.create_snapshot(
                        session, dataset_id, name=None,
                        description=snap_desc, job_id=job_id,
                        source="reflag", require_complete=True,
                    )
                    job_queue.raise_if_cancelled(job_id)
                    result = await reflag_dataset_rows(
                        session, dataset_id,
                        [RULE_BY_CHECK[c] for c in selected_checks],
                        pinned_thresholds, job_id=job_id,
                    )
                    result["version_id"] = snap.id
                    result["version_name"] = snap.name
                    result["snapshot_taken"] = True
                    job_row = await session.get(BackgroundJob, job_id)
                    if job_row is not None:
                        job_row.result_data = result
                        await session.commit()

            await job_queue.enqueue(job, _run)
            return {
                "dataset_id": dataset_id,
                "job_id": job.id,
                "snapshot_taken": True,
                "version_id": None,
                "version_name": None,
                "updated_images": 0,
                "changed_images": 0,
                "skipped_stale_count": 0,
                "per_check": {},
            }

    async with busy(dataset_id, "re-flagging"):
        version_id: str | None = None
        version_name: str | None = None
        if do_snapshot:
            try:
                snap = await version_service.create_snapshot(
                    db, dataset_id, name=None,
                    description=snap_desc,
                    source="reflag", require_complete=True,
                )
            except version_service.SnapshotIncomplete as exc:
                raise HTTPException(
                    500, f"Pre-reflag snapshot failed ({exc}); no flags were changed."
                ) from exc
            version_id = snap.id
            version_name = snap.name

        result = await reflag_dataset_rows(db, dataset_id, rules, thresholds)
        return {
            **result,
            "job_id": None,
            "snapshot_taken": do_snapshot,
            "version_id": version_id,
            "version_name": version_name,
        }
