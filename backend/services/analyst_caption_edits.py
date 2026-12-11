"""The analyst's caption-edit actions (M12 follow-up batch E, decision 21's batch E
amendment): their counts, card details, work and shared Undo. Registered in
`analyst_actions.ACTIONS`, whose machinery runs them inline at Confirm with no job and no
snapshot (docs/dev/analyst/caption-edits.md).

Every edit is a pure text transform from `caption_service` (`replace_words`, ...), run
through `caption_service.apply_caption_edits`, the writer the Bulk Edit route uses too. An
action counts only the captions it would change, so the card's count, its pinned
`scope_key` and its examples all describe exactly the edit that runs.

`analyst_actions` imports this module, so this one imports from it only inside functions.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import Chat, ChatAction, ChatActionChange, Image
from backend.services.caption_service import apply_caption_edits, replace_words
from backend.utils import caption_hash, chunked

if TYPE_CHECKING:
    from backend.services.analyst_actions import Outcome, Scope

# The card's before and after examples (ruling 9): the first few changes, each cut to a
# window around the change. They are for the user and never reach the model.
EXAMPLES = 3
EXAMPLE_CHARS = 400
_LEAD = 120

Transform = Callable[[str], str]


def _plural(n: int, word: str = "caption") -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


# --- What an edit would change -----------------------------------------------------------


async def _captions(db: AsyncSession, dataset_id: str, s: Scope) -> list[tuple[str, str]]:
    """`(image id, caption)` for the scope's images, in the gallery's order."""
    from backend.services.analyst_actions import _filter_ids

    ids = await _filter_ids(db, dataset_id, s)
    found: dict[str, str] = {}
    for chunk in chunked(ids, 900):
        rows = await db.execute(select(Image.id, Image.caption_text).where(
            Image.id.in_(chunk), Image.dataset_id == dataset_id))
        found.update((i, t or "") for i, t in rows.all())
    return [(i, found[i]) for i in ids if i in found]


async def _changes(db: AsyncSession, dataset_id: str, s: Scope, tf: Transform) -> list[tuple[str, str, str]]:
    """`(image id, before, after)` for each caption in the scope the edit would change."""
    out = []
    for image_id, before in await _captions(db, dataset_id, s):
        after = tf(before)
        if after != before:
            out.append((image_id, before, after))
    return out


def _clip(before: str, after: str) -> dict:
    """An example pair, cut to a window starting a little before the first change, so a
    long caption still shows what moved. The card marks the changed middle itself."""
    if len(before) <= EXAMPLE_CHARS and len(after) <= EXAMPLE_CHARS:
        return {"before": before, "after": after}
    p = 0
    while p < min(len(before), len(after)) and before[p] == after[p]:
        p += 1
    start = max(0, p - _LEAD)

    def cut(t: str) -> str:
        w = t[start:start + EXAMPLE_CHARS]
        return ("…" if start else "") + w + ("…" if start + EXAMPLE_CHARS < len(t) else "")

    return {"before": cut(before), "after": cut(after)}


def _scope_note(s: Scope) -> list[str]:
    if s.kind == "filter":
        from backend.services import analyst_refs

        return [f"The images: {s.words()}, {analyst_refs.describe_filter(s.spec or {})}."]
    if s.kind == "images":
        return [f"The images: {s.words()}."]
    if s.kind == "all":
        return ["The images: every image in the dataset."]
    return []


# --- The action's callables, built per edit ----------------------------------------------


def counter(make: Callable[[Scope], Transform]):
    async def count(db: AsyncSession, dataset_id: str, s: Scope) -> int:
        return len(await _changes(db, dataset_id, s, make(s)))
    return count


def ids_of(make: Callable[[Scope], Transform]):
    async def ids(db: AsyncSession, dataset_id: str, s: Scope) -> list[str]:
        return [i for i, _b, _a in await _changes(db, dataset_id, s, make(s))]
    return ids


def detailer(make: Callable[[Scope], Transform], notes: Callable[[Scope], list[str]]):
    async def detail(db: AsyncSession, dataset_id: str, s: Scope) -> dict:
        changes = await _changes(db, dataset_id, s, make(s))
        return {"notes": _scope_note(s) + notes(s),
                "examples": [_clip(b, a) for _i, b, a in changes[:EXAMPLES]]}
    return detail


def executor(make: Callable[[Scope], Transform], summary: Callable[[Scope, int], str]):
    async def execute(db: AsyncSession, dataset_id: str, s: Scope, ids: list[str], choice: dict, *,
                      action_id: int, confirmed: dict) -> Outcome:
        """Write the edit to `ids`, the images confirm pinned, and record each change for
        the Undo (ruling 8): the caption before, and the hash of the one written. The
        sidecars go back to `_run_inline`, which writes them just before its commit."""
        from backend.services.analyst_actions import Outcome

        tf = make(s)
        images: list[Image] = []
        for chunk in chunked(ids, 900):
            images.extend((await db.execute(select(Image).where(
                Image.id.in_(chunk), Image.dataset_id == dataset_id))).scalars().all())
        changes = apply_caption_edits(images, lambda img: tf(img.caption_text or ""))
        db.add_all(ChatActionChange(action_id=action_id, kind="caption", image_id=img.id, before=before,
                                    after_hash=caption_hash(after))
                   for img, before, after in changes)
        if not changes:
            return Outcome("failed", error="No caption would change any more. Nothing was done.")
        return Outcome("done", result={"changed": len(changes), "summary": summary(s, len(changes))},
                       sidecars=[(img.file_path, after) for img, _b, after in changes])
    return execute


async def caption_undo(db: AsyncSession, chat: Chat, a: ChatAction) -> dict:
    """Ruling 8 of 2026-12-10, exactly: put each caption back only where its hash is still
    the one the action wrote. A caption edited since, by the user or any job, is left as
    it is and counted; so is an image gone from the chat's dataset. A caption-check
    answer the edit had made stale is current again once the old text is back, since it
    is read by the same hash."""
    rows = (await db.execute(select(ChatActionChange).where(
        ChatActionChange.action_id == a.id, ChatActionChange.kind == "caption"))).scalars().all()
    before = {r.image_id: (r.before or "", r.after_hash) for r in rows if r.image_id}
    images: list[Image] = []
    for chunk in chunked(list(before), 900):
        images.extend((await db.execute(select(Image).where(
            Image.id.in_(chunk), Image.dataset_id == chat.dataset_id))).scalars().all())
    ours = [img for img in images if img.caption_hash == before[img.id][1]]
    changes = apply_caption_edits(ours, lambda img: before[img.id][0])
    edited, gone = len(images) - len(ours), len(before) - len(images)
    if not before:
        summary = "There was nothing to take back."
    else:
        summary = f"Put back {_plural(len(changes))}"
        if edited:
            summary += f"; {edited} {'was' if edited == 1 else 'were'} edited since and left as " \
                       f"{'it is' if edited == 1 else 'they are'}"
        if gone:
            summary += f"; {_plural(gone, 'image')} {'is' if gone == 1 else 'are'} gone"
        summary += "."
    return {"undo_summary": summary, "undo_restored": len(changes), "undo_edited": edited, "undo_gone": gone,
            "_sidecars": [(img.file_path, after) for img, _b, after in changes]}


# --- replace_text --------------------------------------------------------------------------


def _replace_tf(s: Scope) -> Transform:
    old, new = s.arg or "", s.arg2 or ""
    return lambda text: replace_words(text, old, new)


def replace_title(s: Scope, n: int) -> str:
    if s.arg2:
        return f'Replace "{s.arg}" with "{s.arg2}" in {_plural(n)}'
    return f'Delete "{s.arg}" from {_plural(n)}'


def _replace_notes(s: Scope) -> list[str]:
    return ["Whole words only, and case matters: other spellings and longer words are left alone."]


def _replace_summary(s: Scope, n: int) -> str:
    if s.arg2:
        return f'Replaced "{s.arg}" with "{s.arg2}" in {_plural(n)}.'
    return f'Deleted "{s.arg}" from {_plural(n)}.'


async def clean_replace(db: AsyncSession, old: str, new: str | None) -> tuple[str, str] | None:
    """The text to find, stripped and not blank, and its replacement, which may be `""`
    (ruling 2); the same text twice is no edit, and a line with no replacement is
    dropped."""
    if new is None:
        return None
    old, new = old.strip(), new.strip()
    if not old or old == new:
        return None
    return old, new


replace_count = counter(_replace_tf)
replace_ids = ids_of(_replace_tf)
replace_detail = detailer(_replace_tf, _replace_notes)
replace_execute = executor(_replace_tf, _replace_summary)
