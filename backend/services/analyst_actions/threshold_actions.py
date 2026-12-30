"""Threshold analyst action: `set_threshold`."""
from __future__ import annotations

import json
import math
import re

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import Chat, ChatAction, ChatActionChange
from backend.services.analyst_actions.contracts import Outcome, Scope
from backend.services.gate_flags import REJECTS_FOLDER

# --- set_threshold (Decision 25 Step 16) ------------------------------------------------
# Suggests a global score-derived quality flag threshold (blur, noise, uniformity,
# watermark, NSFW), previewing the exact before/after count in the current dataset via
# `reflag_service.preview_reflag(..., threshold_overrides=...)`, running inline at Confirm
# with one-click Undo, and letting the finished card open Step 15's ReflagModal.

_THRESHOLD_ALIASES: dict[str, str] = {
    "blur": "blur_threshold",
    "blur_threshold": "blur_threshold",
    "blurry": "blur_threshold",
    "is_blurry": "blur_threshold",
    "noise": "noise_threshold",
    "noise_threshold": "noise_threshold",
    "noisy": "noise_threshold",
    "is_noisy": "noise_threshold",
    "uniformity": "uniformity_threshold",
    "uniformity_threshold": "uniformity_threshold",
    "uniform": "uniformity_threshold",
    "is_uniform": "uniformity_threshold",
    "watermark": "watermark_threshold",
    "watermark_threshold": "watermark_threshold",
    "watermarked": "watermark_threshold",
    "has_watermark": "watermark_threshold",
    "nsfw": "nsfw_threshold",
    "nsfw_threshold": "nsfw_threshold",
    "is_nsfw": "nsfw_threshold",
}
_DUPLICATE_THRESHOLD_ALIASES = frozenset({
    "duplicate", "duplicates", "duplicate_threshold", "is_duplicate",
})
_THRESHOLD_MAX: dict[str, float] = {
    "blur_threshold": 1_000_000.0,
    "noise_threshold": 1_000_000.0,
    "uniformity_threshold": 1_000_000.0,
    "watermark_threshold": 1.0,
    "nsfw_threshold": 1.0,
}
_THRESHOLD_OP_SYMBOL: dict[str, str] = {"lt": "<", "gt": ">", "ge": ">="}

# Linear-time matcher for `set_threshold <name> <number>` inside `crucible-actions`:
# forgiving about colon/equals/quotes and short names (`blur` or `blur_threshold`),
# never putting two whitespace quantifiers side by side.
_THRESHOLD_RE = re.compile(
    r"^set[ _-]+threshold\b(?:\s*:\s*|\s+)"
    r"[\"\u201c]?(?P<key>[a-z][a-z0-9_]{0,31})[\"\u201d]?"
    r"(?:\s*[:=]\s*|\s+)"
    r"[\"\u201c]?(?P<val>\d{1,7}(?:\.\d{1,6})?)[\"\u201d]?\s*\.?$",
    re.IGNORECASE | re.ASCII,
)
_THRESHOLD_HEAD_RE = re.compile(r"^set[ _-]+threshold\b", re.IGNORECASE | re.ASCII)


def _format_threshold_val(val: float) -> str:
    from backend.services.threshold_service import format_threshold_value

    return format_threshold_value(val)


def _parse_threshold_spec(raw_key: str, raw_val: str) -> tuple[str | None, float | None, str]:
    """Validate `(raw_key, raw_val)` against `reflag_service.FLAG_RULES` and
    `ThresholdsUpdate` bounds. Returns `(setting_key, value, formatted)` on success or
    `(None, None, privacy_safe_reason)` on failure."""
    norm = raw_key.strip().lower()
    if norm in _DUPLICATE_THRESHOLD_ALIASES:
        return (
            None,
            None,
            "duplicate_threshold cannot be previewed or re-flagged from stored scores; "
            "change it in Settings -> Quality and re-run Technical scoring",
        )
    setting_key = _THRESHOLD_ALIASES.get(norm)
    if setting_key is None:
        return None, None, "unknown threshold name for set_threshold"
    try:
        val = float(raw_val.strip())
    except ValueError:
        return None, None, "threshold value out of range for set_threshold"
    if not math.isfinite(val) or val <= 0.0 or val > _THRESHOLD_MAX[setting_key]:
        return None, None, "threshold value out of range for set_threshold"
    return setting_key, val, _format_threshold_val(val)


def _threshold_display_label(rule) -> str:
    return "NSFW" if rule.check == "nsfw" else rule.label.lower()


def _threshold_rule_and_value(s: Scope):
    from backend.services.reflag_service import RULE_BY_SETTING

    refs = s.refs or {}
    setting_key = refs.get("setting_key") or s.arg
    if not isinstance(setting_key, str):
        return None
    rule = RULE_BY_SETTING.get(setting_key)
    if rule is None:
        return None
    raw_val = refs.get("value")
    if raw_val is None and s.arg2 is not None:
        try:
            raw_val = float(s.arg2)
        except ValueError:
            return None
    if raw_val is None:
        return None
    try:
        val = float(raw_val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(val) or val <= 0.0 or val > _THRESHOLD_MAX[setting_key]:
        return None
    return rule, val


def _threshold_title(s: Scope, n: int) -> str:
    parsed = _threshold_rule_and_value(s)
    if parsed is None:
        return "Set quality threshold"
    rule, val = parsed
    return f"Set {_threshold_display_label(rule)} threshold to {_format_threshold_val(val)}"


async def _threshold_preview_data(db: AsyncSession, dataset_id: str, s: Scope) -> dict:
    """Compute live threshold + exact before/after flag counts in one pinned scan, cached
    on `s.cache` for this request."""
    cached = s.cache.get("threshold_preview")
    if cached is not None:
        return cached
    from backend.services.reflag_service import preview_reflag
    from backend.services.threshold_service import get_thresholds

    parsed = _threshold_rule_and_value(s)
    if parsed is None:
        raise HTTPException(409, "This threshold suggestion is no longer valid.")
    rule, proposed = parsed
    thresholds = await get_thresholds(db)
    live = float(getattr(thresholds, rule.setting_key))
    prev = await preview_reflag(
        db, dataset_id, checks=[rule.check], threshold_overrides={rule.setting_key: proposed},
    )
    data = {
        "rule": rule,
        "live": live,
        "proposed": proposed,
        "row": prev["checks"][0],
    }
    s.cache["threshold_preview"] = data
    return data


async def _threshold_count(db: AsyncSession, dataset_id: str, s: Scope) -> int:
    data = await _threshold_preview_data(db, dataset_id, s)
    return int(data["row"]["after_outside_rejects"])


async def _threshold_ids(db: AsyncSession, dataset_id: str, s: Scope) -> list[str]:
    return []


async def _threshold_refusals(db: AsyncSession, dataset_id: str, s: Scope) -> list[str]:
    from backend.services.reflag_service import THRESHOLD_EPS

    data = await _threshold_preview_data(db, dataset_id, s)
    if abs(data["live"] - data["proposed"]) <= THRESHOLD_EPS:
        return [f"{data['rule'].label} threshold is already {_format_threshold_val(data['proposed'])}."]
    return []


async def _threshold_detail(db: AsyncSession, dataset_id: str, s: Scope) -> dict:
    data = await _threshold_preview_data(db, dataset_id, s)
    rule = data["rule"]
    live = data["live"]
    proposed = data["proposed"]
    row = data["row"]
    display = _threshold_display_label(rule)
    op_sym = _THRESHOLD_OP_SYMBOL[rule.op]
    live_str = _format_threshold_val(live)
    prop_str = _format_threshold_val(proposed)

    eligible = int(row["eligible_count"])
    before_out = int(row["before_outside_rejects"])
    after_out = int(row["after_outside_rejects"])
    before_all = int(row["before_count"])
    after_all = int(row["after_count"])
    changed = int(row["changed_count"])
    stale = int(row["skipped_stale_count"])

    notes = [
        "Quality thresholds are shared by every dataset in Crucible.",
        f"Changes {display} threshold from {live_str} to {prop_str} ({rule.score_col} {op_sym} {prop_str}).",
    ]
    if eligible > 0:
        notes.append(
            f"In this dataset: would flag {after_out:,} {'image' if after_out == 1 else 'images'} "
            f"outside {REJECTS_FOLDER}/ (currently {before_out:,}; {changed:,} "
            f"{'change' if changed == 1 else 'changes'} across {eligible:,} scored "
            f"{'image' if eligible == 1 else 'images'})."
        )
        if before_all != before_out or after_all != after_out:
            notes.append(
                f"Counts match Health (excluding {REJECTS_FOLDER}/); flagged images inside "
                f"{REJECTS_FOLDER}/ are updated too if you re-flag."
            )
    elif stale > 0 or before_all > 0:
        if before_all > 0:
            if before_out == before_all:
                flagged_part = f"{before_out:,} {'image' if before_out == 1 else 'images'} outside {REJECTS_FOLDER}/"
                verb = "is" if before_out == 1 else "are"
            else:
                flagged_part = (
                    f"{before_all:,} {'image' if before_all == 1 else 'images'} "
                    f"({before_out:,} outside {REJECTS_FOLDER}/)"
                )
                verb = "is" if before_all == 1 else "are"
            notes.append(
                f"In this dataset: {flagged_part} {verb} currently flagged, but no stored scores can be "
                "re-flagged here — re-score this dataset to apply the new threshold."
            )
        else:
            notes.append(
                "No stored scores in this dataset can be re-flagged right now — re-score this dataset "
                "to apply the new threshold."
            )
    else:
        notes.append(
            "No eligible scored images in this dataset yet; the new threshold will apply on the next scoring run."
        )
    if stale > 0:
        notes.append(
            f"{stale:,} {'image' if stale == 1 else 'images'} with stale scores would be "
            "skipped until re-scored."
        )
    if eligible > 0:
        notes.append(
            "Saving updates the threshold only. Existing flags stay as they are until you re-flag "
            "this dataset (from this card or Health) or re-score."
        )
    else:
        notes.append(
            "Saving updates the threshold only. Existing flags stay as they are until you re-score."
        )
    return {
        "setting_key": rule.setting_key,
        "check": rule.check,
        "current_threshold": live,
        "proposed_threshold": proposed,
        "eligible_count": eligible,
        "before_outside_rejects": before_out,
        "after_outside_rejects": after_out,
        "before_count": before_all,
        "after_count": after_all,
        "changed_count": changed,
        "skipped_stale_count": stale,
        "notes": notes,
    }


async def _threshold_execute(
    db: AsyncSession, dataset_id: str, s: Scope, ids: list[str], choice: dict, *,
    action_id: int, confirmed: dict,
) -> Outcome:
    """Update the global quality threshold in `ThresholdSettings` inline at Confirm,
    recording the previous value in `chat_action_changes` for one-click Undo. Never
    modifies image flags directly — the user confirms re-flagging separately."""
    from backend.models.threshold_settings import ThresholdSettings
    from backend.services.reflag_service import THRESHOLD_EPS
    from backend.services.threshold_service import DEFAULTS

    parsed = _threshold_rule_and_value(s)
    if parsed is None:
        return Outcome("failed", error="This threshold suggestion is no longer valid.")
    rule, proposed = parsed
    row = await db.get(ThresholdSettings, 1)
    if row is None:
        row = ThresholdSettings(**DEFAULTS)
        db.add(row)
    live = float(getattr(row, rule.setting_key))
    expected_live = confirmed.get("current_threshold")
    if expected_live is None or abs(live - float(expected_live)) > THRESHOLD_EPS:
        return Outcome(
            "failed",
            error="Quality thresholds changed since the card was shown. Check the updated preview and confirm again.",
        )
    if abs(live - proposed) <= THRESHOLD_EPS:
        return Outcome(
            "failed",
            error=f"{rule.label} threshold is already {_format_threshold_val(proposed)}.",
        )
    setattr(row, rule.setting_key, proposed)
    prop_str = _format_threshold_val(proposed)
    live_str = _format_threshold_val(live)
    display = _threshold_display_label(rule)
    change = ChatActionChange(
        action_id=action_id,
        kind="threshold",
        image_id=None,
        before=json.dumps({"setting_key": rule.setting_key, "value": live}),
        after_hash=prop_str,
    )
    return Outcome(
        "done",
        result={
            "setting_key": rule.setting_key,
            "check": rule.check,
            "label": rule.label,
            "before": live,
            "after": proposed,
            "eligible_count": int(confirmed.get("eligible_count") or 0),
            "before_outside_rejects": int(confirmed.get("before_outside_rejects") or 0),
            "after_outside_rejects": int(confirmed.get("after_outside_rejects") or 0),
            "summary": f"Set {display} threshold from {live_str} to {prop_str} (shared by all datasets).",
        },
        changes=[change],
    )


async def _threshold_undo(db: AsyncSession, chat: Chat, a: ChatAction) -> dict:
    """Restore the previous threshold value recorded in `chat_action_changes`, refusing
    with 409 if that threshold has changed since Confirm."""
    from backend.models.threshold_settings import ThresholdSettings
    from backend.services.reflag_service import RULE_BY_SETTING, THRESHOLD_EPS
    from backend.services.threshold_service import DEFAULTS

    rows = (await db.execute(
        select(ChatActionChange).where(ChatActionChange.action_id == a.id, ChatActionChange.kind == "threshold")
    )).scalars().all()
    if not rows or not rows[0].before:
        return {"undo_summary": "There was nothing to take back."}
    change = rows[0]
    before_data = json.loads(change.before)
    setting_key = str(before_data.get("setting_key") or "")
    rule = RULE_BY_SETTING.get(setting_key)
    if rule is None:
        return {"undo_summary": "There was nothing to take back."}
    before_val = float(before_data["value"])
    after_val = float((a.result or {}).get("after") if (a.result or {}).get("after") is not None else change.after_hash)

    row = await db.get(ThresholdSettings, 1)
    if row is None:
        row = ThresholdSettings(**DEFAULTS)
        db.add(row)
    live = float(getattr(row, setting_key))
    if abs(live - after_val) > THRESHOLD_EPS:
        raise HTTPException(
            409,
            f"{rule.label} threshold was changed since this action ran "
            f"(now {_format_threshold_val(live)}, expected {_format_threshold_val(after_val)}); "
            "Undo will not overwrite it.",
        )
    setattr(row, setting_key, before_val)
    display = _threshold_display_label(rule)
    before_str = _format_threshold_val(before_val)
    return {
        "undo_summary": (
            f"Restored {display} threshold to {before_str} (shared by all datasets). "
            "Any dataset already re-flagged keeps its flags until re-flagged again."
        ),
        "undo_restored_value": before_val,
    }
