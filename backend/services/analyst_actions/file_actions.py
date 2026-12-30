"""File/folder analyst actions: `move_to_rejects` and `move_to_folder`."""
from __future__ import annotations

import json

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import Chat, ChatAction, ChatActionChange, Image
from backend.services import health_service
from backend.services.analyst_actions.contracts import (
    Outcome,
    Scope,
    _changed,
    _filter_ids,
    _ids_key,
    _plural,
    _scope_note,
    _spec,
    logger,
)
from backend.services.gate_flags import REJECTS_FOLDER
from backend.utils import chunked, join_subfolder

# --- move_to_rejects -------------------------------------------------------------------
# The user's rulings 7 and 8 of 2026-12-06: an image is filed under `rejects/<its own
# folder>`, the shape the run gate files under, and flagged `gate_rejected` as the gate
# flags its rejects, so an export and a folder's kept count leave it out. Subfolders are
# database labels, so no file moves and nothing is deleted.

# Explicit `gate_reasons` entry when `move_to_rejects` runs on a filter, set, or image
# list with no Health finding (Decision 25 Step 10). Privacy-safe (no dataset text) and
# cleared with `gate_rejected` when an image leaves `rejects/`.
ANALYST_REJECT_REASON = "analyst_rejected"

# The card's words for each flag finding: (one, many).
_REJECT_WORDS: dict[str, tuple[str, str]] = {
    "blurry": ("blurry image", "blurry images"),
    "noisy": ("noisy image", "noisy images"),
    "uniform": ("near-uniform image", "near-uniform images"),
    "watermarked": ("watermarked image", "watermarked images"),
    "nsfw": ("image flagged NSFW", "images flagged NSFW"),
    "ai_artifacts": ("image with AI artifacts", "images with AI artifacts"),
}


def _rejects_title(s: Scope, n: int) -> str:
    if s.kind != "finding":
        return f"Move {_plural(n)} to {REJECTS_FOLDER}/"
    one, many = _REJECT_WORDS.get(s.finding_id or "", ("flagged image", "flagged images"))
    return f"Move {n} {one if n == 1 else many} to {REJECTS_FOLDER}/"


async def _rejects_scope_data(db: AsyncSession, dataset_id: str, s: Scope) -> tuple[list[str], int]:
    """Eligible image ids (never those already under `rejects/`) and how many were skipped.
    Cached on `s.cache` for one request."""
    cached = s.cache.get("rejects")
    if cached is not None:
        return cached
    raw_ids = await _filter_ids(db, dataset_id, s)
    if s.kind == "finding" or not raw_ids:
        res = (raw_ids, 0)
    else:
        from backend.services.gate_flags import under_rejects

        eligible: set[str] = set()
        # Look up by PK `Image.id IN (...)` alone: adding `dataset_id = ?` makes SQLite
        # (without ANALYZE) walk the whole dataset per chunk instead of probing PKs.
        # `raw_ids` already came from `_filter_ids` limited to `dataset_id`.
        for chunk in chunked(raw_ids, 900):
            eligible.update((await db.execute(
                select(Image.id).where(Image.id.in_(chunk), ~under_rejects())
            )).scalars().all())
        kept = [i for i in raw_ids if i in eligible]
        res = (kept, len(raw_ids) - len(kept))
    s.cache["rejects"] = res
    return res


async def _rejects_ids(db: AsyncSession, dataset_id: str, s: Scope) -> list[str]:
    return (await _rejects_scope_data(db, dataset_id, s))[0]


async def _rejects_count(db: AsyncSession, dataset_id: str, s: Scope) -> int:
    return len(await _rejects_ids(db, dataset_id, s))


def _rejects_preview_filter(s: Scope) -> dict:
    spec = _spec(s)
    if s.kind == "filter" and "in_rejects" not in spec:
        return {**spec, "in_rejects": False}
    return spec


async def _rejects_folders(db: AsyncSession, dataset_id: str, ids: list[str]) -> dict[str, int]:
    """Where `ids` would be filed, with how many go to each."""
    out: dict[str, int] = {}
    # PK-only lookup (`ids` are already limited to `dataset_id`); see `_rejects_scope_data`.
    for chunk in chunked(ids, 900):
        rows = (await db.execute(
            select(Image.subfolder, func.count(Image.id))
            .where(Image.id.in_(chunk))
            .group_by(Image.subfolder)
        )).all()
        for sub, n in rows:
            target = join_subfolder(REJECTS_FOLDER, sub or "")
            out[target] = out.get(target, 0) + int(n)
    return dict(sorted(out.items()))


async def _rejects_detail(db: AsyncSession, dataset_id: str, s: Scope) -> dict:
    ids, skipped = await _rejects_scope_data(db, dataset_id, s)
    folders = await _rejects_folders(db, dataset_id, ids)
    shown = ", ".join(f"{t}/" for t in list(folders)[:3]) + (", …" if len(folders) > 3 else "")
    where = (f"Files them in {shown}" if len(folders) <= 1
             else f"Files them in {len(folders)} folders ({shown})")
    notes = await _scope_note(db, dataset_id, s)
    if skipped:
        notes.append(f"{_plural(skipped)} already in {REJECTS_FOLDER}/ {'is' if skipped == 1 else 'are'} left out.")
    if folders:
        notes.append(
            f"{where}, so each image keeps its own folder inside {REJECTS_FOLDER}/, and flags them so an "
            "export and a folder's kept count leave them out. No file is moved or deleted."
        )
    return {
        "folders": folders,
        "ids_key": _ids_key(ids),
        "notes": notes,
    }


async def _rejects_execute(
    db: AsyncSession, dataset_id: str, s: Scope, ids: list[str], choice: dict, *,
    action_id: int, confirmed: dict,
) -> Outcome:
    """Flag and file `ids` as the gate files its rejects (`run_gate.apply_gate`): every
    move staged with `commit=False`, then one commit, so the action moves all of them or
    none. `clear_gate_flags=False`, as the gate passes it: the flags just set are on
    images still outside `rejects/` until the last move is staged."""
    from backend.services.dataset_service import refresh_stats
    from backend.services.image_move import move_to_subfolder

    # Compare destination folders and `ids_key` only (ignoring `notes`, which carry label
    # or filter descriptions, and `scope_key`, already verified by `_attempt`).
    now = await _rejects_detail(db, dataset_id, s)
    if any(now[k] != confirmed.get(k) for k in ("folders", "ids_key")):
        return _changed("moved")
    reason = health_service.FLAG_FINDING_KEYS[s.finding.id] if s.kind == "finding" else ANALYST_REJECT_REASON
    by_target: dict[str, list[str]] = {}
    for chunk in chunked(ids):
        # PK-only lookup (filter `dataset_id` in Python) so SQLite never scans the dataset.
        images = (await db.execute(
            select(Image).where(Image.id.in_(chunk))
        )).scalars().all()
        for img in images:
            if img.dataset_id != dataset_id:
                continue
            flags = dict(img.quality_flags or {})
            reasons = [r for r in (flags.get("gate_reasons") or []) if r != reason] + [reason]
            # Copied and reassigned: an in-place edit of a loaded JSON value is not seen
            # as a change, and the UPDATE would be skipped (CLAUDE.md).
            img.quality_flags = {**flags, "gate_rejected": True, "gate_reasons": reasons}
            by_target.setdefault(join_subfolder(REJECTS_FOLDER, img.subfolder or ""), []).append(img.id)
    moved = 0
    for target, target_ids in sorted(by_target.items()):
        res = await move_to_subfolder(db, target_ids, target, rename_on_move=False, commit=False,
                                      clear_gate_flags=False)
        moved += res["moved"]
    await db.commit()
    try:
        # `move_to_subfolder` leaves the stats to its caller.
        await refresh_stats(db, dataset_id)
    except Exception:
        logger.warning("analyst action %s: refreshing stats after the move failed", action_id, exc_info=True)
    if not moved:
        return Outcome("stale", error="None of the images was left to move by the time the action ran.")
    return Outcome("done", result={
        "moved": moved, "folders": sorted(by_target),
        "summary": f"Moved {_plural(moved, 'image')} to {REJECTS_FOLDER}/ and flagged them.",
    })


# --- move_to_folder (Decision 25 Step 11) -----------------------------------------------
# Moves images to a virtual subfolder (or "/" for the top level) through
# `image_move.move_to_subfolder(..., rename_on_move=False)`, inline at Confirm with no
# snapshot and its own Undo in `chat_action_changes`. Requires `file_names` on, passes
# the route's own `normalize_subfolder` guard, and refuses `rejects` destinations so
# unflagged images are never filed under `rejects/` (use `move_to_rejects` for those).

_FOLDER_HINT = 'Syntax: move_to_folder "curated/best" {scope} ("/" = top level).'


def _normalize_folder_raw(raw: str) -> str | None:
    """Validate and normalize a folder path from a model line using the route's own
    `normalize_subfolder` guard. Returns None on blank/control chars, `..` segments, or
    paths past `ChatAction.arg`'s 64-char width."""
    from backend.utils import normalize_subfolder

    if not raw.strip() or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        return None
    try:
        clean = normalize_subfolder(raw)
    except HTTPException:
        return None
    if len(clean) > 64:
        return None
    return clean


def _is_rejects_folder_arg(raw: str) -> bool:
    from backend.services.gate_flags import is_under_rejects

    clean = _normalize_folder_raw(raw)
    return clean is not None and is_under_rejects(clean)


async def _clean_folder(db: AsyncSession, raw: str) -> str | None:
    from backend.services.gate_flags import is_under_rejects

    clean = _normalize_folder_raw(raw)
    if clean is None or is_under_rejects(clean):
        return None
    return clean


def _folder_where(target: str) -> str:
    return f'"{target}/"' if target else "the top level"


def _folder_title(s: Scope, n: int) -> str:
    target = s.arg or ""
    return f"Move {_plural(n)} to {_folder_where(target)}"


async def _folder_exists(db: AsyncSession, dataset_id: str, target: str) -> bool:
    if not target:
        return True
    from backend.models import Dataset

    ds = await db.get(Dataset, dataset_id)
    if ds is not None and target in (ds.declared_subfolders or []):
        return True
    found = await db.scalar(
        select(Image.id).where(Image.dataset_id == dataset_id, Image.subfolder == target).limit(1)
    )
    return found is not None


async def _folder_scope_data(db: AsyncSession, dataset_id: str, s: Scope) -> tuple[list[str], int, int]:
    """Eligible image ids (excluding images already in `target`, case-sensitive), how
    many were already there, and how many carry `gate_rejected` that will be cleared on
    move out of `rejects/`. Cached on `s.cache` for one request."""
    cached = s.cache.get("move_folder")
    if cached is not None:
        return cached
    target = s.arg or ""
    raw_ids = await _filter_ids(db, dataset_id, s)
    if not raw_ids:
        res = ([], 0, 0)
    else:
        from backend.services.gate_flags import is_under_rejects

        clears_rejects = not is_under_rejects(target)
        by_id: dict[str, tuple[str, bool]] = {}
        # PK-only lookup (`raw_ids` are already limited to `dataset_id`); see `_rejects_scope_data`.
        for chunk in chunked(raw_ids, 900):
            rows = (await db.execute(
                select(Image.id, Image.subfolder, Image.quality_flags).where(Image.id.in_(chunk))
            )).all()
            for img_id, sub, qflags in rows:
                by_id[img_id] = (sub or "", bool((qflags or {}).get("gate_rejected")))
        kept: list[str] = []
        rejects_leaving = 0
        for img_id in raw_ids:
            info = by_id.get(img_id)
            if info is None or info[0] == target:
                continue
            kept.append(img_id)
            if clears_rejects and info[1]:
                rejects_leaving += 1
        res = (kept, len(raw_ids) - len(kept), rejects_leaving)
    s.cache["move_folder"] = res
    return res


async def _folder_ids(db: AsyncSession, dataset_id: str, s: Scope) -> list[str]:
    return (await _folder_scope_data(db, dataset_id, s))[0]


async def _folder_count(db: AsyncSession, dataset_id: str, s: Scope) -> int:
    return len(await _folder_ids(db, dataset_id, s))


async def _folder_detail(db: AsyncSession, dataset_id: str, s: Scope) -> dict:
    target = s.arg or ""
    ids, already, rejects_leaving = await _folder_scope_data(db, dataset_id, s)
    notes = await _scope_note(db, dataset_id, s)
    if target and not await _folder_exists(db, dataset_id, target):
        notes.append(f'Creates the new folder "{target}/".')
    if already:
        notes.append(
            f"{_plural(already)} already in {_folder_where(target)} "
            f"{'is' if already == 1 else 'are'} left as {'it is' if already == 1 else 'they are'}."
        )
    if rejects_leaving:
        notes.append(
            f"{_plural(rejects_leaving)} from {REJECTS_FOLDER}/ will have "
            f"{'its' if rejects_leaving == 1 else 'their'} reject flag cleared when moved out."
        )
    notes.append("Moves them in the gallery only; no file is moved or renamed on disk.")
    return {
        "subfolder": target,
        "ids_key": _ids_key(ids),
        "rejects_leaving": rejects_leaving,
        "notes": notes,
    }


async def _folder_execute(
    db: AsyncSession, dataset_id: str, s: Scope, ids: list[str], choice: dict, *,
    action_id: int, confirmed: dict,
) -> Outcome:
    """Move `ids` to `s.arg` through `image_move.move_to_subfolder(..., rename_on_move=False,
    commit=False)` and record each image's old folder (plus any cleared reject flags) in
    `chat_action_changes`. `_run_inline` commits claim, move, changes and outcome together."""
    from backend.services.gate_flags import is_under_rejects
    from backend.services.image_move import move_to_subfolder
    from backend.utils import normalize_subfolder

    target = normalize_subfolder(s.arg or "")
    if is_under_rejects(target):
        return Outcome("failed", error=f"Use move_to_rejects to file images under {REJECTS_FOLDER}/. Nothing was moved.")
    loaded: dict[str, Image] = {}
    for chunk in chunked(ids, 900):
        rows = (await db.execute(select(Image).where(Image.id.in_(chunk)))).scalars().all()
        for img in rows:
            if img.dataset_id == dataset_id:
                loaded[img.id] = img
    to_move = [loaded[i] for i in ids if i in loaded and (loaded[i].subfolder or "") != target]
    if not to_move:
        return Outcome("failed", error="No images needed moving any more. Nothing was done.")
    moved_ids = [img.id for img in to_move]
    rejects_leaving = sum(1 for img in to_move if bool((img.quality_flags or {}).get("gate_rejected")))
    if (
        target != confirmed.get("subfolder")
        or _ids_key(moved_ids) != confirmed.get("ids_key")
        or rejects_leaving != confirmed.get("rejects_leaving")
    ):
        return _changed("moved")
    changes: list[ChatActionChange] = []
    for img in to_move:
        changes.append(ChatActionChange(
            action_id=action_id, kind="subfolder", image_id=img.id,
            before=(img.subfolder or ""), after_hash=target,
        ))
        qflags = img.quality_flags or {}
        if qflags.get("gate_rejected"):
            changes.append(ChatActionChange(
                action_id=action_id, kind="gate_flags", image_id=img.id,
                before=json.dumps({
                    "gate_rejected": True,
                    "gate_reasons": list(qflags.get("gate_reasons") or []),
                }),
            ))
    res = await move_to_subfolder(
        db, moved_ids, target, rename_on_move=False, commit=False, clear_gate_flags=True,
    )
    return Outcome(
        "done",
        result={
            "moved": res["moved"],
            "subfolder": target,
            "summary": f"Moved {_plural(res['moved'])} to {_folder_where(target)}.",
        },
        changes=changes,
    )


async def _folder_undo(db: AsyncSession, chat: Chat, a: ChatAction) -> dict:
    """Move back only images that are still in the folder this action moved them to; an
    image moved again since by the user is left where it is and counted. Restores cleared
    `gate_rejected`/`gate_reasons` flags when returning an image back under `rejects/`."""
    from backend.services.gate_flags import clear_gate_flags_outside_rejects, is_under_rejects
    from backend.services.image_move import move_to_subfolder

    rows = (await db.execute(select(ChatActionChange).where(ChatActionChange.action_id == a.id))).scalars().all()
    sub_rows = [r for r in rows if r.kind == "subfolder" and r.image_id]
    gate_rows = {r.image_id: r.before for r in rows if r.kind == "gate_flags" and r.image_id and r.before}
    if not sub_rows:
        return {"undo_summary": "There was nothing to take back.",
                "undo_restored": 0, "undo_moved_since": 0, "undo_gone": 0}
    fallback_after = (a.result or {}).get("subfolder") or ""
    by_id = {
        r.image_id: (r.before or "", r.after_hash if r.after_hash is not None else fallback_after)
        for r in sub_rows
    }
    images: list[Image] = []
    for chunk in chunked(list(by_id), 900):
        chunk_rows = (await db.execute(select(Image).where(Image.id.in_(chunk)))).scalars().all()
        images.extend(img for img in chunk_rows if img.dataset_id == chat.dataset_id)
    by_old: dict[str, list[str]] = {}
    restored_imgs: list[tuple[Image, str]] = []
    moved_since = 0
    for img in images:
        old_sub, expected_after = by_id[img.id]
        if (img.subfolder or "") != expected_after:
            moved_since += 1
            continue
        by_old.setdefault(old_sub, []).append(img.id)
        restored_imgs.append((img, old_sub))
    gone = len(by_id) - len(images)

    # Restore saved reject flags before staging subfolder UPDATEs so ORM flush never
    # races with `move_to_subfolder`'s bulk `sa_update`, then clear any flags outside
    # `rejects/` once at the end.
    restored_flags = False
    for img, old_sub in restored_imgs:
        raw_gate = gate_rows.get(img.id)
        if raw_gate and is_under_rejects(old_sub):
            saved = json.loads(raw_gate)
            flags = dict(img.quality_flags or {})
            flags["gate_rejected"] = True
            if saved.get("gate_reasons"):
                flags["gate_reasons"] = list(saved["gate_reasons"])
            img.quality_flags = flags
            restored_flags = True
    if restored_flags:
        await db.flush()
    for old_sub, group_ids in sorted(by_old.items()):
        await move_to_subfolder(
            db, group_ids, old_sub, rename_on_move=False, commit=False, clear_gate_flags=False,
        )
    if by_old:
        await clear_gate_flags_outside_rejects(db, chat.dataset_id)

    restored = len(restored_imgs)
    if restored:
        noun = "its previous folder" if restored == 1 else "their previous folders"
        summary = f"Moved {_plural(restored)} back to {noun}"
    else:
        summary = "Nothing was moved back"
    if moved_since:
        summary += (f"; {moved_since} {'was' if moved_since == 1 else 'were'} moved since and left "
                    f"where {'it is' if moved_since == 1 else 'they are'}")
    if gone:
        summary += f"; {_plural(gone)} {'is' if gone == 1 else 'are'} gone"
    summary += "."
    return {
        "undo_summary": summary,
        "undo_restored": restored,
        "undo_moved_since": moved_since,
        "undo_gone": gone,
    }
