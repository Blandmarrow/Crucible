"""Note proposals (M12 phase 2d): the `crucible-notes` block at the end of a reply,
parsed into changes the user accepts or rejects one by one. See
docs/dev/analyst/proposals.md.

The block is written by a model that may be small, so parsing is forgiving about
form and strict about meaning:

- **Forgiving**: case, a list marker before a line, a colon or none after the section,
  `#` before a number, plural or spaced section names, and a block whose closing fence
  never came (a reply cut off, or a model that forgot it).
- **Strict**: an unknown op or section, a number that is not digits, a number outside
  the numbering the reply's own context showed, or an op with no text is dropped. A
  line that does not parse is never guessed at.

Numbers are resolved against the reply's own `context_manifest.note_numbers`, the
numbering the model was shown, never against the notes as they are now. An item gone
by the time the user accepts makes the proposal `stale`.

The same block also carries `set` (the dataset's goal, target resolution, caption token
limit or default licence) and `dismiss` (a health finding, with a reason). A model may propose a change
only to what its context showed it: `store` drops the line otherwise.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.licenses import LICENSE_IDS, normalize_license
from backend.models import Dataset, Image
from backend.models.chat import Chat, ChatMessage, ChatProposal
from backend.models.notes import AppNoteItem, DatasetNoteItem
from backend.schemas.dataset import (
    CAPTION_TOKEN_LIMIT_MAX,
    CAPTION_TOKEN_LIMIT_MIN,
    GOAL_MAX_LEN,
    TARGET_RESOLUTION_MAX,
    TARGET_RESOLUTION_MIN,
)
from backend.services import health_service, notes_service

# The block: the fence's info string, then everything to a closing fence at the start of
# a line, or the end. A ``` inside a line does not close it.
BLOCK_RE = re.compile(
    r"```[ \t]*crucible-notes[ \t]*\r?\n(.*?)(?:^[ \t]*```|\Z)",
    re.DOTALL | re.IGNORECASE | re.MULTILINE,
)

# Keyed on the name lower-cased, with runs of spaces, `_` and `-` read as one space.
SECTION_ALIASES = {
    "preference": "preference", "preferences": "preference",
    "decision": "decision", "decisions": "decision",
    "open item": "open_item", "open items": "open_item",
    "about me": "about_me",
}
# The section ends at a word boundary ("preferenceful" is not a section), the number is
# all of its digits ("23" is never item 2 with text "3"), and the text needs a separator
# before it and cannot be a bare colon.
_SECTION = r"(?P<section>open[ _-]+items?|about[ _-]+me|preferences?|decisions?)\b"
_NUMBER = r"#?(?P<n>\d{1,4})(?!\d)"
_TEXT = r"(?:\s*:\s*|\s+)(?P<text>[^\s:](?:.*\S)?)"
_LINE_RES = {
    "add": re.compile(rf"^add\s+{_SECTION}{_TEXT}$", re.IGNORECASE),
    "edit": re.compile(rf"^edit\s+{_SECTION}\s+{_NUMBER}{_TEXT}$", re.IGNORECASE),
    "remove": re.compile(rf"^remove\s+{_SECTION}\s+{_NUMBER}\s*\.?$", re.IGNORECASE),
}
# `set FIELD value` and `dismiss FINDING reason`. ASCII, as the actions' lines: under
# IGNORECASE alone `ſ` matches `s`, and such a name is in no list.
_FIELD = (
    r"(?P<field>target[ _-]+resolution|(?:caption[ _-]+)?token[ _-]+limit"
    r"|(?:default[ _-]+)?licen[cs]e|goal)\b"
)
# The spoken field name (lower-cased, runs of spaces, `_` and `-` as one space) → the
# field; any other name `_FIELD` takes is the licence.
_FIELD_NAMES = {
    "target resolution": "target_resolution",
    "caption token limit": "caption_token_limit",
    "token limit": "caption_token_limit",
    "goal": "goal",
}
_SET_RE = re.compile(rf"^set\s+{_FIELD}{_TEXT}$", re.IGNORECASE | re.ASCII)
# A finding written as `[[finding:id]]` or `finding:id` may be followed by a space or a
# colon; a bare id needs the colon, or "dismiss duplicates found: ok" would read as the
# finding `duplicates` with the reason "found: ok".
# The two named forms are `analyst_actions._FINDING`'s first two.
_NAMED_FINDING = r"(?:\[\[\s*finding\s*:\s*(?P<a>[a-z0-9_]+)\s*\]\]|finding\s*:\s*(?P<b>[a-z0-9_]+))"
_DISMISS_RE = re.compile(
    rf"^dismiss\s+(?:{_NAMED_FINDING}{_TEXT}|(?P<c>[a-z0-9_]+)\s*:\s*(?P<text2>[^\s:](?:.*\S)?))$",
    re.IGNORECASE | re.ASCII,
)
_RESOLUTION_RE = re.compile(r"(?P<n>\d{1,6})\s*(?:px)?\.?", re.IGNORECASE)
_TOKENS_RE = re.compile(r"(?P<n>\d{1,5})\s*(?:tokens?)?\.?", re.IGNORECASE)
_LIST_MARKER = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+")
# The longest reason the dismiss route takes (`schemas.health.DismissRequest`).
DISMISS_REASON_MAX = 500

# One reply's block is a handful of changes, not a rewrite of the notes. A note has no
# length limit of its own beyond its scope's cap, which accept enforces (a 422 that leaves
# the proposal pending), so the text is cut only at the ceiling a cap can be set to.
MAX_PROPOSALS = 20
MAX_TEXT_CHARS = notes_service.NOTES_CAP_MAX


@dataclass
class ParsedOp:
    op: str
    # A note section; for `set`, the field; for `dismiss`, `dismissal`.
    section: str
    number: int | None = None
    text: str | None = None
    finding_id: str | None = None


def _set_value(field: str, raw: str) -> str | None:
    """A `set` line's value as the field stores it, or None when it is not one the field
    takes: a resolution or token limit out of range, a goal past its cap (dropped, never cut, since a cut
    goal says something else), a licence outside the vocabulary. Free text is never a
    licence here: a model would invent one."""
    if field == "target_resolution":
        m = _RESOLUTION_RE.fullmatch(raw)
        if not m or not TARGET_RESOLUTION_MIN <= int(m.group("n")) <= TARGET_RESOLUTION_MAX:
            return None
        return str(int(m.group("n")))
    if field == "caption_token_limit":
        m = _TOKENS_RE.fullmatch(raw)
        if not m or not CAPTION_TOKEN_LIMIT_MIN <= int(m.group("n")) <= CAPTION_TOKEN_LIMIT_MAX:
            return None
        return str(int(m.group("n")))
    if field == "goal":
        return raw if len(raw) <= GOAL_MAX_LEN else None
    for candidate in (raw, raw.rstrip(".")):
        value = normalize_license(candidate.strip("`"))
        if value in LICENSE_IDS:
            return value
    return None


def _parse_line(line: str) -> ParsedOp | None:
    for op, pattern in _LINE_RES.items():
        m = pattern.match(line)
        if not m:
            continue
        section = SECTION_ALIASES[re.sub(r"[ _-]+", " ", m.group("section").lower())]
        groups = m.groupdict()
        number = int(groups["n"]) if groups.get("n") else None
        body = groups["text"].strip() if groups.get("text") else None
        if body is not None:
            body = body[:MAX_TEXT_CHARS]
        return ParsedOp(op=op, section=section, number=number, text=body)
    if m := _SET_RE.match(line):
        name = re.sub(r"[ _-]+", " ", m.group("field").lower())
        field = _FIELD_NAMES.get(name, "license")
        value = _set_value(field, m.group("text").strip())
        return None if value is None else ParsedOp(op="set", section=field, text=value)
    if m := _DISMISS_RE.match(line):
        reason = (m.group("text") or m.group("text2")).strip()
        if len(reason) > DISMISS_REASON_MAX:
            return None
        fid = (m.group("a") or m.group("b") or m.group("c")).lower()
        return ParsedOp(op="dismiss", section="dismissal", text=reason, finding_id=fid)
    return None


def parse(text: str) -> list[ParsedOp]:
    """Every well-formed line of every `crucible-notes` block, in order."""
    out: list[ParsedOp] = []
    for block in BLOCK_RE.findall(text):
        for raw in block.splitlines():
            line = _LIST_MARKER.sub("", raw).strip()
            if not line:
                continue
            parsed = _parse_line(line)
            if parsed is not None:
                out.append(parsed)
            if len(out) >= MAX_PROPOSALS:
                return out
    return out


def _field_value(ds: Dataset, field: str) -> str:
    """A `set` field's value as the proposals compare it: a string, "" when unset."""
    if field == "target_resolution":
        return str(ds.target_resolution) if ds.target_resolution else ""
    if field == "caption_token_limit":
        return str(ds.caption_token_limit) if ds.caption_token_limit else ""
    return (ds.goal if field == "goal" else ds.license) or ""


def _write_field(ds: Dataset, field: str, value: str) -> None:
    if field == "target_resolution":
        ds.target_resolution = int(value) if value else None
    elif field == "caption_token_limit":
        ds.caption_token_limit = int(value) if value else None
    elif field == "goal":
        ds.goal = value
    else:
        ds.license = value


async def inheriting_count(db: AsyncSession, dataset_id: str) -> int:
    """Images that take the dataset's default licence: no licence of their own."""
    return int(await db.scalar(
        select(func.count()).select_from(Image).where(
            Image.dataset_id == dataset_id, func.coalesce(Image.license, "") == "",
        )
    ) or 0)


async def store(db: AsyncSession, msg: ChatMessage, dataset_id: str) -> None:
    """Parse a finished reply's block into its pending proposals, resolving each number
    through the reply's own manifest. Lines whose numbers resolve to nothing are
    dropped, and so is a `set` or `dismiss` of something the reply's context did not
    show. Does not commit: the caller stores them with the reply."""
    ops = parse(msg.content or "")
    if not ops:
        return
    manifest = msg.context_manifest or {}
    numbering = manifest.get("note_numbers") or {}
    # The fields as the reply's context showed them, only those its privacy showed:
    # `analyst_context._field_values`.
    shown_fields = manifest.get("field_values") or {}
    active: set[str] | None = None
    seen_fields: set[str] = set()
    seen_findings: set[str] = set()
    seq = 0
    for p in ops:
        target_id = target_text = None
        count = None
        if p.op == "set":
            if p.section in seen_fields or p.section not in shown_fields:
                continue
            # The value the reply saw, not the value now: an edit by hand while the reply
            # was written then makes the proposal stale rather than its baseline.
            target_text = shown_fields[p.section]
            if target_text == p.text:
                continue
            seen_fields.add(p.section)
            if p.section == "license":
                count = await inheriting_count(db, dataset_id)
        elif p.op == "dismiss":
            shown = {s.get("id") for s in (msg.findings_summary or []) if isinstance(s, dict)}
            if active is None:
                report = await health_service.get_health(db, dataset_id, write_back=False)
                # A resurfaced finding is active again, so it can be dismissed again.
                active = {f.id for f in (report.findings if report else [])}
            if p.finding_id not in shown or p.finding_id not in active or p.finding_id in seen_findings:
                continue
            seen_findings.add(p.finding_id)
        elif p.op in ("edit", "remove"):
            ids = numbering.get(p.section) or []
            if not p.number or p.number > len(ids):
                continue
            target_id = ids[p.number - 1]
            model = AppNoteItem if p.section == "about_me" else DatasetNoteItem
            item = await db.get(model, target_id)
            target_text = item.text if item is not None else None
        msg.proposals.append(ChatProposal(
            seq=seq, op=p.op, section=p.section, target_item_id=target_id,
            target_text=target_text, new_text=p.text if p.op != "remove" else None,
            finding_id=p.finding_id, count_at_proposal=count,
        ))
        seq += 1


def _model(section: str):
    return AppNoteItem if section == "about_me" else DatasetNoteItem


async def _target(db: AsyncSession, chat: Chat, p: ChatProposal):
    """The item an edit or removal points at, if it is live, in this chat's dataset, and
    still reads as the reply saw it. Otherwise None: the suggestion is out of date, and
    accepting it would overwrite or remove something the user has not reviewed."""
    item = await db.get(_model(p.section), p.target_item_id) if p.target_item_id else None
    if item is None or item.deleted_at is not None:
        return None
    if isinstance(item, DatasetNoteItem) and item.dataset_id != chat.dataset_id:
        return None
    if item.text != p.target_text:
        return None
    return item


async def _claim(db: AsyncSession, p: ChatProposal, from_status: str, to_status: str) -> None:
    """Move the proposal's status with a conditional UPDATE, so two requests at once (two
    panes, a retry) cannot both act on it: SQLite's write lock serialises them, and the
    second finds the status already moved. Its change follows in the same transaction."""
    res = await db.execute(
        update(ChatProposal)
        .where(ChatProposal.id == p.id, ChatProposal.status == from_status)
        .values(status=to_status, updated_at=datetime.utcnow())
        .execution_options(synchronize_session=False)
    )
    if res.rowcount != 1:
        await db.rollback()
        raise HTTPException(409, "This suggestion has changed since; reload the chat.")
    p.status = to_status


async def _abandon(db: AsyncSession, pid: int, *, stale: bool, error: Exception) -> None:
    """Undo the claim and the half-made change, then re-raise. A rollback expires the
    session's objects, so nothing here reads the proposal's attributes again."""
    await db.rollback()
    if stale:
        await db.execute(
            update(ChatProposal).where(ChatProposal.id == pid, ChatProposal.status == "pending")
            .values(status="stale", updated_at=datetime.utcnow())
            .execution_options(synchronize_session=False)
        )
        await db.commit()
    raise error


class _Stale(HTTPException):
    def __init__(self, detail: str = "That note has been removed or changed since the reply; this suggestion is out of date.") -> None:
        super().__init__(409, detail)


FIELD_CHANGED_MSG = "That setting has been changed since the reply; this suggestion is out of date."
FINDING_GONE_MSG = "That finding is gone or has been dismissed since the reply; this suggestion is out of date."


async def _accept_set(db: AsyncSession, chat: Chat, p: ChatProposal, pid: int) -> None:
    ds = await db.get(Dataset, chat.dataset_id)
    current = _field_value(ds, p.section) if ds is not None else None
    if current is None or current != (p.target_text or ""):
        await _abandon(db, pid, stale=True, error=_Stale(FIELD_CHANGED_MSG))
    p.applied_before = current
    _write_field(ds, p.section, p.new_text or "")


async def _accept_dismiss(db: AsyncSession, chat: Chat, p: ChatProposal, pid: int) -> None:
    report = await health_service.get_health(db, chat.dataset_id, write_back=False)
    finding = next((f for f in (report.findings if report else []) if f.id == p.finding_id), None)
    if finding is None:
        await _abandon(db, pid, stale=True, error=_Stale(FINDING_GONE_MSG))
    old = (await notes_service.live_dismissals(db, chat.dataset_id)).get(finding.id)
    replaced = old.id if old is not None else None
    item = await notes_service.dismiss(
        db, chat.dataset_id, finding_id=finding.id, title=finding.title, reason=p.new_text or "",
        # Not permanent: it comes back if the count more than doubles. To keep it for
        # good, the user restores it on the Health page and dismisses it again for good.
        permanent=False, fingerprint=finding.fingerprint, actor="llm", chat_id=chat.id, commit=False,
    )
    p.applied_item_id, p.replaced_item_id = item.id, replaced


async def accept(db: AsyncSession, chat: Chat, p: ChatProposal) -> ChatProposal:
    """Apply a pending proposal to the notes, as the analyst (`actor="llm"`) on the
    user's say-so, in one commit with its new status. A refusal (the cap, a note gone or
    changed since) leaves it pending, or `stale` for the second."""
    pid = p.id
    await _claim(db, p, "pending", "accepted")
    model = _model(p.section)
    dataset_id = chat.dataset_id if model is DatasetNoteItem else None
    try:
        if p.op == "set":
            await _accept_set(db, chat, p, pid)
        elif p.op == "dismiss":
            await _accept_dismiss(db, chat, p, pid)
        elif p.op == "add":
            item = await notes_service.add_item(
                db, model, section=p.section, text=p.new_text or "", dataset_id=dataset_id,
                # A decision is dated when it is made, as the notes editor does.
                decided_at=datetime.utcnow() if p.section == "decision" else None,
                actor="llm", chat_id=chat.id, commit=False,
            )
            p.applied_item_id, p.applied_before = item.id, None
        else:
            item = await _target(db, chat, p)
            if item is None:
                await _abandon(db, pid, stale=True, error=_Stale())
            p.applied_item_id, p.applied_before = item.id, item.text
            if p.op == "edit":
                await notes_service.edit_item(db, item, text=p.new_text, actor="llm", chat_id=chat.id, commit=False)
            else:
                await notes_service.remove_item(db, item, actor="llm", chat_id=chat.id, commit=False)
    except HTTPException as e:
        if isinstance(e, _Stale):
            raise
        await _abandon(db, pid, stale=False, error=e)
    await db.commit()
    return p


async def reject(db: AsyncSession, p: ChatProposal) -> ChatProposal:
    await _claim(db, p, "pending", "rejected")
    await db.commit()
    return p


async def _undo_set(db: AsyncSession, chat: Chat, field: str, value: str, before: str | None) -> None:
    ds = await db.get(Dataset, chat.dataset_id)
    if ds is None or _field_value(ds, field) != value:
        raise HTTPException(409, "That setting has been changed since; change it by hand instead.")
    _write_field(ds, field, before or "")


async def _undo_dismiss(db: AsyncSession, chat: Chat, applied_id: str | None, reason: str, replaced_id: str | None) -> None:
    """Remove the dismissal the proposal added, then restore the one it replaced, which
    `restore_item` refuses while a newer one is live: hence the flush between."""
    item = await db.get(DatasetNoteItem, applied_id) if applied_id else None
    if item is None or item.deleted_at is not None or item.text != reason:
        raise HTTPException(409, "That dismissal has been edited or removed since; change it on the Health page instead.")
    await notes_service.remove_item(db, item, chat_id=chat.id, commit=False)
    old = await db.get(DatasetNoteItem, replaced_id) if replaced_id else None
    if old is not None and old.deleted_at is not None:
        await db.flush()
        await notes_service.restore_item(db, old, chat_id=chat.id, commit=False)


async def _undo_note(db: AsyncSession, chat: Chat, op: str, section: str, applied_id: str | None,
                     new_text: str, before: str | None) -> None:
    item = await db.get(_model(section), applied_id) if applied_id else None
    if op == "add":
        if item is not None and item.deleted_at is None:
            if item.text != new_text:
                raise HTTPException(409, "That note has been edited since; remove it by hand instead.")
            await notes_service.remove_item(db, item, chat_id=chat.id, commit=False)
    elif op == "edit":
        if item is None or item.deleted_at is not None or item.text != new_text:
            raise HTTPException(409, "That note has changed since; edit it by hand instead.")
        await notes_service.edit_item(db, item, text=before, chat_id=chat.id, commit=False)
    else:  # remove
        if item is None:
            raise HTTPException(409, "That note no longer exists.")
        if item.deleted_at is not None:
            await notes_service.restore_item(db, item, chat_id=chat.id, commit=False)


async def undo(db: AsyncSession, chat: Chat, p: ChatProposal) -> ChatProposal:
    """Back to pending. An accepted proposal's change is reversed first, as the user:
    an add is removed, an edit put back, a removal restored, a setting put back, a
    dismissal removed (and the one it replaced restored). Anything changed by hand
    since is left alone and the undo refused."""
    pid, was = p.id, p.status
    if was not in ("accepted", "rejected"):
        raise HTTPException(409, "Only an accepted or rejected suggestion can be undone.")
    op, section, applied_id = p.op, p.section, p.applied_item_id
    new_text, before, replaced_id = (p.new_text or "").strip(), p.applied_before, p.replaced_item_id
    await _claim(db, p, was, "pending")
    if was == "accepted":
        try:
            if op == "set":
                await _undo_set(db, chat, section, new_text, before)
            elif op == "dismiss":
                await _undo_dismiss(db, chat, applied_id, new_text, replaced_id)
            else:
                await _undo_note(db, chat, op, section, applied_id, new_text, before)
        except HTTPException as e:
            await _abandon(db, pid, stale=False, error=e)
    p.applied_item_id = p.applied_before = p.replaced_item_id = None
    await db.commit()
    return p
