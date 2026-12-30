"""Label analyst actions: `add_label` and `remove_label`."""
from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import Chat, ChatAction, ChatActionChange, Image
from backend.services.analyst_actions.contracts import (
    Outcome,
    Scope,
    _filter_ids,
    _plural,
    _scope_note,
)
from backend.utils import chunked

# --- add_label and remove_label (batch D2) ----------------------------------------------
# Rulings 2 and 3 of 2026-12-10 and the batch D amendment: on a finding, a filter or
# images the chat numbered; run at confirm with no job and no snapshot; their own Undo,
# from `chat_action_changes`. Through `label_service`, the code `POST /labels/assign` runs.


_LABEL_HINT = 'Syntax: {action} "needs review" {scope}.'


def _add_label_title(s: Scope, n: int) -> str:
    return f'Add the label "{s.arg}" to {_plural(n)}'


def _remove_label_title(s: Scope, n: int) -> str:
    return f'Remove the label "{s.arg}" from {_plural(n)}'


async def _clean_new_label(db: AsyncSession, name: str) -> str | None:
    """A name the label rules accept, existing or not: blank or too long drops the line.
    An existing label is named in its own spelling, as labels match case-insensitively."""
    from backend.services import label_service

    try:
        clean = label_service.clean_label_name(name)
    except HTTPException:
        return None
    label = await label_service.label_by_name(db, clean)
    return label.name if label is not None else clean


async def _clean_existing_label(db: AsyncSession, name: str) -> str | None:
    """An existing label's own spelling; a name no label has drops the line."""
    from backend.services import label_service

    label = await label_service.label_by_name(db, name)
    return label.name if label is not None else None


async def _with_label(db: AsyncSession, ids: list[str], label_id: str) -> set[str]:
    """Which of `ids` carry the label."""
    from backend.models.label import ImageLabel

    out: set[str] = set()
    for chunk in chunked(ids, 900):
        out.update((await db.execute(select(ImageLabel.image_id).where(
            ImageLabel.image_id.in_(chunk), ImageLabel.label_id == label_id))).scalars().all())
    return out


async def _remove_label_ids(db: AsyncSession, dataset_id: str, s: Scope) -> list[str]:
    """The scope's images that carry the label: only those can lose it."""
    from backend.services import label_service

    ids = await _filter_ids(db, dataset_id, s)
    label = await label_service.label_by_name(db, s.arg or "")
    if label is None or not ids:
        return []
    have = await _with_label(db, ids, label.id)
    return [i for i in ids if i in have]


async def _remove_label_count(db: AsyncSession, dataset_id: str, s: Scope) -> int:
    return len(await _remove_label_ids(db, dataset_id, s))


async def _add_label_detail(db: AsyncSession, dataset_id: str, s: Scope) -> dict:
    from backend.services import label_service

    label = await label_service.label_by_name(db, s.arg or "")
    notes = await _scope_note(db, dataset_id, s)
    if label is None:
        notes.append(f'Creates the new label "{s.arg}". Labels are shared by all datasets.')
    else:
        already = len(await _with_label(db, await _filter_ids(db, dataset_id, s), label.id))
        if already:
            notes.append(f"{_plural(already)} already {'has' if already == 1 else 'have'} it, and "
                         f"{'is' if already == 1 else 'are'} left as {'it is' if already == 1 else 'they are'}.")
    return {"label_id": label.id if label is not None else "new", "notes": notes}


async def _remove_label_detail(db: AsyncSession, dataset_id: str, s: Scope) -> dict:
    from backend.services import label_service

    label = await label_service.label_by_name(db, s.arg or "")
    return {"label_id": label.id if label is not None else None, "notes": await _scope_note(db, dataset_id, s)}


def _label_changed(confirmed: dict, label_id: str) -> bool:
    return confirmed.get("label_id") not in (None, label_id)


async def _add_label_execute(db: AsyncSession, dataset_id: str, s: Scope, ids: list[str], choice: dict, *,
                             action_id: int, confirmed: dict) -> Outcome:
    from backend.services import label_service

    label = await label_service.label_by_name(db, s.arg or "")
    created = label is None
    if created:
        if confirmed.get("label_id") != "new":
            return Outcome("failed", error="The label was deleted since the card was shown. Nothing was done.")
        label = await label_service.create_label_row(db, label_service.clean_label_name(s.arg or ""))
        db.add(ChatActionChange(action_id=action_id, kind="label_created", label_id=label.id))
    elif _label_changed(confirmed, label.id):
        return Outcome("failed", error="The label changed since the card was shown. Nothing was done.")
    res = await label_service.assign(db, ids, [label.id], [], record=True)
    db.add_all(ChatActionChange(action_id=action_id, kind="label_added", image_id=i, label_id=lid)
               for i, lid in res.added_pairs)
    summary = f'Added the label "{label.name}" to {_plural(res.added)}'
    if len(res.images) > res.added:
        summary += f"; {len(res.images) - res.added} already had it"
    summary += "." + (f' The label "{label.name}" is new.' if created else "")
    return Outcome("done", result={"label_id": label.id, "label": label.name, "added": res.added,
                                   "created": created, "summary": summary})


async def _remove_label_execute(db: AsyncSession, dataset_id: str, s: Scope, ids: list[str], choice: dict, *,
                                action_id: int, confirmed: dict) -> Outcome:
    from backend.services import label_service

    label = await label_service.label_by_name(db, s.arg or "")
    if label is None or _label_changed(confirmed, label.id):
        return Outcome("failed", error="The label changed since the card was shown. Nothing was done.")
    res = await label_service.assign(db, ids, [], [label.id], record=True)
    db.add_all(ChatActionChange(action_id=action_id, kind="label_removed", image_id=i, label_id=lid)
               for i, lid in res.removed_pairs)
    return Outcome("done", result={"label_id": label.id, "label": label.name, "removed": res.removed,
                                   "summary": f'Removed the label "{label.name}" from {_plural(res.removed)}.'})


async def _label_undo(db: AsyncSession, chat: Chat, a: ChatAction) -> dict:
    """Ruling 3 of 2026-12-10, exactly: take the label off only the images the action
    put it on, put it back only on the images the action took it from (and still in this
    chat's dataset), and delete a label the action created only if nothing uses it by
    then. A label edited by hand since is left as it is: an image the user took it off
    is not touched, and nothing outside the record is."""
    from backend.models.label import Label
    from backend.services import label_service

    rows = (await db.execute(select(ChatActionChange).where(ChatActionChange.action_id == a.id))).scalars().all()
    # An add that found the label on every image recorded nothing, but its result still
    # names the label: "deleted since" would be false.
    label_id = next((r.label_id for r in rows if r.label_id), None) or (a.result or {}).get("label_id")
    label = await db.get(Label, label_id) if label_id else None
    if label is None:
        return {"undo_summary": "The label was deleted since, so there was nothing to take back."}
    added = [r.image_id for r in rows if r.kind == "label_added" and r.image_id]
    removed = [r.image_id for r in rows if r.kind == "label_removed" and r.image_id]
    taken = put = 0
    if added:
        taken = (await label_service.assign(db, added, [], [label.id])).removed
    if removed:
        here = list((await db.execute(select(Image.id).where(
            Image.id.in_(removed), Image.dataset_id == chat.dataset_id))).scalars().all())
        if here:
            put = (await label_service.assign(db, here, [label.id], [])).added
    deleted = False
    if any(r.kind == "label_created" for r in rows) and await label_service.usage_count(db, label.id) == 0:
        await db.delete(label)
        deleted = True
    parts = []
    if added:
        parts.append(f'Took the label "{label.name}" off {_plural(taken)}')
        if taken < len(added):
            parts[-1] += f" ({len(added) - taken} no longer had it)"
    if removed:
        parts.append(f'put it back on {_plural(put)}' if added else f'Put the label "{label.name}" back on {_plural(put)}')
        if put < len(removed):
            parts[-1] += f" ({len(removed) - put} had it again or are gone)"
    summary = "; ".join(parts) + "." if parts else "There was nothing to take back."
    if deleted:
        summary += " The label it created is deleted, since nothing else uses it."
    return {"undo_summary": summary, "undo_label_deleted": deleted}
