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

import asyncio
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import Chat, ChatAction, ChatActionChange, Image
from backend.services.caption_service import (
    _is_tag_like,
    _word_pattern,
    add_trigger,
    apply_caption_edits,
    merge_tag,
    remove_trigger,
    replace_words,
)
from backend.utils import caption_hash, chunked

if TYPE_CHECKING:
    from backend.services.analyst_actions import Outcome, Scope

# The card's before and after examples (ruling 9): the first few changes, each cut to a
# window around the change. They are for the user and never reach the model.
EXAMPLES = 3
EXAMPLE_CHARS = 400
_LEAD = 120

Transform = Callable[[str], str]
# Builds an edit's transform for a scope, and the text a caption must contain for the edit
# to change it (None when any caption might change), so SQL can skip the rest.
Make = Callable[["Scope"], Transform]
Needle = Callable[["Scope"], "str | None"]
# The card's notes for an edit, beside the scope's own words.
Notes = Callable[[AsyncSession, str, "Scope"], Awaitable[list[str]]]


def _plural(n: int, word: str = "caption") -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


# --- What an edit would change -----------------------------------------------------------


async def _captions(db: AsyncSession, dataset_id: str, s: Scope, needle: str | None) -> list[tuple[str, str]]:
    """`(image id, caption)` for the scope's images, in the gallery's order, narrowed in
    SQL to captions containing `needle` where there is one. `instr` is case-sensitive, as
    the edit is (a `LIKE` is not)."""
    from backend.services.analyst_actions import _params
    from backend.services.image_filters import _ordered_ids_query

    narrow = func.instr(Image.caption_text, needle) > 0 if needle else None
    if s.kind == "images":
        ids = list(s.image_ids or [])
        found: dict[str, str] = {}
        for chunk in chunked(ids, 900):
            q = select(Image.id, Image.caption_text).where(Image.id.in_(chunk), Image.dataset_id == dataset_id)
            rows = await db.execute(q if narrow is None else q.where(narrow))
            found.update((i, t or "") for i, t in rows.all())
        return [(i, found[i]) for i in ids if i in found]
    q = _ordered_ids_query(_params(dataset_id, s)).add_columns(Image.caption_text)
    rows = await db.execute(q if narrow is None else q.where(narrow))
    return [(i, t or "") for i, t in rows.all()]


async def _changes(db: AsyncSession, dataset_id: str, s: Scope, make: Make,
                   needle: Needle) -> list[tuple[str, str, str]]:
    """`(image id, before, after)` for each caption in the scope the edit would change.

    Worked out once per request: a preview asks for the count, the detail, the ids and
    the thumbnails, and confirm for most of them again, all on the one resolved `Scope`,
    which carries the result (`Scope.cache`). The text work runs on the default pool, off
    the event loop, since an edit with no needle reads every caption in scope."""
    if make in s.cache:
        return s.cache[make]
    rows = await _captions(db, dataset_id, s, needle(s))
    tf = make(s)

    def work() -> list[tuple[str, str, str]]:
        out = []
        for image_id, before in rows:
            after = tf(before)
            if after != before:
                out.append((image_id, before, after))
        return out

    s.cache[make] = out = await asyncio.get_running_loop().run_in_executor(None, work)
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


async def _scope_note(db: AsyncSession, dataset_id: str, s: Scope) -> list[str]:
    if s.kind == "filter":
        from backend.services import analyst_refs

        desc = await analyst_refs.describe_filter_for_db(db, dataset_id, s.spec or {}, chat_id=s.chat_id)
        return [f"The images: {s.words()}, {desc}."]
    if s.kind == "images":
        return [f"The images: {s.words()}."]
    if s.kind == "all":
        return ["The images: every image in the dataset."]
    return []


# --- The action's callables, built per edit ----------------------------------------------


def _no_needle(_s: Scope) -> None:
    return None


def counter(make: Make, needle: Needle = _no_needle):
    async def count(db: AsyncSession, dataset_id: str, s: Scope) -> int:
        return len(await _changes(db, dataset_id, s, make, needle))
    return count


def ids_of(make: Make, needle: Needle = _no_needle):
    async def ids(db: AsyncSession, dataset_id: str, s: Scope) -> list[str]:
        return [i for i, _b, _a in await _changes(db, dataset_id, s, make, needle)]
    return ids


def detailer(make: Make, notes: Notes, needle: Needle = _no_needle):
    async def detail(db: AsyncSession, dataset_id: str, s: Scope) -> dict:
        changes = await _changes(db, dataset_id, s, make, needle)
        return {"notes": await _scope_note(db, dataset_id, s) + await notes(db, dataset_id, s),
                "examples": [_clip(b, a) for _i, b, a in changes[:EXAMPLES]]}
    return detail


def executor(make: Make, summary: Callable[[Scope, int], str]):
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
                       sidecars=[(img.file_path, after) for img, _b, after in changes],
                       sidecars_before=[(img.file_path, before) for img, before, _a in changes])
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
            "_sidecars": [(img.file_path, after) for img, _b, after in changes],
            "_sidecars_before": [(img.file_path, b) for img, b, _a in changes]}


# --- replace_text --------------------------------------------------------------------------


def _replace_tf(s: Scope) -> Transform:
    old, new = s.arg or "", s.arg2 or ""
    return lambda text: replace_words(text, old, new)


def _replace_needle(s: Scope) -> str | None:
    return s.arg or None


def replace_title(s: Scope, n: int) -> str:
    if s.arg2:
        return f'Replace "{s.arg}" with "{s.arg2}" in {_plural(n)}'
    return f'Delete "{s.arg}" from {_plural(n)}'


_WHOLE_WORDS = "Whole words only, and case matters: other spellings and longer words are left alone."


async def _replace_notes(db: AsyncSession, dataset_id: str, s: Scope) -> list[str]:
    return [_WHOLE_WORDS]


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


replace_count = counter(_replace_tf, _replace_needle)
replace_ids = ids_of(_replace_tf, _replace_needle)
replace_detail = detailer(_replace_tf, _replace_notes, _replace_needle)
replace_execute = executor(_replace_tf, _replace_summary)


# --- Trigger words and tag merges (E2) -------------------------------------------------------


async def clean_word(db: AsyncSession, word: str) -> str | None:
    """A trigger word: stripped, not blank, and no comma, which would split it into two
    tags."""
    word = word.strip()
    return word if word and "," not in word else None


async def clean_merge(db: AsyncSession, old: str, new: str | None) -> tuple[str, str] | None:
    """Two tags, each stripped, not blank and without a comma, and not the same tag."""
    if new is None:
        return None
    old, new = old.strip(), new.strip()
    if not old or not new or "," in old or "," in new or old == new:
        return None
    return old, new


def _add_tf(s: Scope) -> Transform:
    word = s.arg or ""
    return lambda text: add_trigger(text, word)


def _remove_tf(s: Scope) -> Transform:
    word = s.arg or ""
    return lambda text: remove_trigger(text, word)


def _merge_tf(s: Scope) -> Transform:
    old, new = s.arg or "", s.arg2 or ""
    return lambda text: merge_tag(text, old, new)


def _first_arg(s: Scope) -> str | None:
    return s.arg or None


async def _uncaptioned(db: AsyncSession, dataset_id: str, s: Scope) -> int:
    """The scope's uncaptioned images, as the Health page counts them (`caption_text` is
    ""); a caption of spaces alone is skipped too, but is no image the page counts."""
    return sum(1 for _i, t in await _captions(db, dataset_id, s, None) if t == "")


async def _add_notes(db: AsyncSession, dataset_id: str, s: Scope) -> list[str]:
    notes = ["It goes first. A caption that has it further back has it moved to the front, not doubled. "
             "Case matters."]
    n = await _uncaptioned(db, dataset_id, s)
    if n:
        notes.append(f"{_plural(n, 'uncaptioned image')} {'is' if n == 1 else 'are'} skipped, "
                     "so the Health page still counts them.")
    return notes


async def _remove_notes(db: AsyncSession, dataset_id: str, s: Scope) -> list[str]:
    return ["It goes wherever it stands, as a whole tag or a whole word, and the commas are tidied. "
            "Case matters."]


async def _merge_notes(db: AsyncSession, dataset_id: str, s: Scope) -> list[str]:
    notes = ["Tag-style captions only, whole tags, and case matters; a caption that already has both "
             "keeps one, and any other tag it repeats is kept once too."]
    old = s.arg or ""
    if old:
        pattern = _word_pattern(old)
        prose = sum(1 for _i, t in await _captions(db, dataset_id, s, old)
                    if not _is_tag_like(t) and pattern.search(t))
        if prose:
            notes.append(f"{_plural(prose, 'prose caption')} {'mentions' if prose == 1 else 'mention'} "
                         f'"{old}" and {"is" if prose == 1 else "are"} left alone.')
    return notes


def add_title(s: Scope, n: int) -> str:
    return f'Add the trigger word "{s.arg}" to {_plural(n)}'


def remove_title(s: Scope, n: int) -> str:
    return f'Remove the trigger word "{s.arg}" from {_plural(n)}'


def merge_title(s: Scope, n: int) -> str:
    return f'Merge the tag "{s.arg}" into "{s.arg2}" in {_plural(n)}'


add_count = counter(_add_tf)
add_ids = ids_of(_add_tf)
add_detail = detailer(_add_tf, _add_notes)
add_execute = executor(_add_tf, lambda s, n: f'Added the trigger word "{s.arg}" to {_plural(n)}.')

remove_count = counter(_remove_tf, _first_arg)
remove_ids = ids_of(_remove_tf, _first_arg)
remove_detail = detailer(_remove_tf, _remove_notes, _first_arg)
remove_execute = executor(_remove_tf, lambda s, n: f'Removed the trigger word "{s.arg}" from {_plural(n)}.')

merge_count = counter(_merge_tf, _first_arg)
merge_ids = ids_of(_merge_tf, _first_arg)
merge_detail = detailer(_merge_tf, _merge_notes, _first_arg)
merge_execute = executor(_merge_tf, lambda s, n: f'Merged the tag "{s.arg}" into "{s.arg2}" in {_plural(n)}.')
