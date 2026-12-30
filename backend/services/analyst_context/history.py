"""Chat history selection, privacy withholding, and image/filter attachment
formatting for `backend/services/analyst_context/`."""
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import Chat, ChatMessage, Image
from backend.schemas.chat import ContextMessage
from backend.services.analyst_context.contracts import (
    HISTORY_FLOOR_MESSAGES,
    WITHHELD_REPLY,
    _clean,
    _sent_then,
)
from backend.services.analyst_context.tool_rendering import (
    _format_reply_feedback,
    format_tool_digest,
)
from backend.services.tool_leak_guard import strip_leaked_tool_calls


def _step_start(usable: list[ChatMessage], lo: int, step: int) -> int:
    """The first message at or after `lo` that opens a block of `step` characters, or
    `lo` when none does. Blocks are counted over the messages' stored text from the
    chat's first message, so where one opens depends only on what came before it: a new
    message never moves an earlier block, and neither does a privacy toggle or an
    attachment line, which change what is sent but not what is stored."""
    before = 0  # stored characters ahead of message i
    for i, m in enumerate(usable):
        if i >= lo and i > 0 and before // step != (before - len(usable[i - 1].content)) // step:
            return i
        before += len(m.content)
    return lo


def _history(
    messages: list[ChatMessage], budget: int, privacy: dict[str, bool], floor: int = HISTORY_FLOOR_MESSAGES,
    lines: dict[int, str] | None = None, carried: set[str] | None = None, step: int = 0,
    trailing_notes: list[str] | None = None,
) -> tuple[list[ContextMessage], int, int, int]:
    """The conversation, newest first within `budget` characters, the newest `floor`
    usable messages whatever their size, then put back in order with same-role
    neighbours merged (a user turn whose reply failed would
    otherwise sit next to the following one, which strict chat templates refuse).

    **With `step`, what does not fit is dropped a block at a time** (`HISTORY_STEP_SHARE`):
    the kept history starts at the first block of `step` characters that opens at or
    after the oldest message that fits (`_step_start`), so it starts at the same message
    send after send until a whole block has to go. The start of the request then matches
    the last one, which is what a server's prompt cache needs. The floor wins: a start
    that would leave fewer than `floor` messages is not taken, and neither is one when
    no block opens in time (messages larger than the budget), so both fall back to the
    oldest message that fits. The floor is counted from the first user turn at or after
    the block's opening, since a history never opens on a reply: counted before that, a
    block opening on a reply left one message too few (the review of 2026-12-17; it takes
    two user turns in a row, which a failed reply leaves).

    **An assistant reply written while a category now off was shared is withheld**,
    its text replaced by `WITHHELD_REPLY`: it may quote captions or names, and history
    would otherwise carry them past the toggle, or past a switch to a billed provider.
    The user's own turns are kept as typed, with `lines[id]` added under a message that
    has one: Crucible's line naming its attached images (batch F2).
    Returns (messages, kept, dropped, withheld). `carried`, when given, is filled with
    the categories of every reply that went out as written (`_sent_then`), for the new
    reply's manifest: an argument, not a fifth value, so no caller's unpacking changes.
    Each kept, non-withheld assistant reply's tool digest (`format_tool_digest`) and reply
    feedback (`_format_reply_feedback`) are prepended to the top of the next `user` turn
    rather than appended to the `assistant` turn (so models do not mimic them in their own
    output). When `kept` ends on an assistant turn and `trailing_notes` is given, any
    unconsumed notes are appended to it for `build_context` to prepend onto `draft`.
    """
    now_off = {c for c, on in privacy.items() if not on}
    # Clean leaked raw tool-call blocks from stored assistant rows before the "has content"
    # test, so older chats from before Step 2 stay clean without a migration.
    cleaned = {id(m): strip_leaked_tool_calls(m.content) for m in messages if m.role == "assistant"}

    def clean_content(m: ChatMessage) -> str:
        return cleaned[id(m)] if m.role == "assistant" else m.content

    usable = [
        m for m in messages
        if m.role in ("user", "assistant")
        and clean_content(m).strip()
        and (m.role == "user" or m.status in ("complete", "partial", "cancelled"))
    ]
    withheld_ids = {id(m) for m in usable if m.role == "assistant" and _sent_then(m) & now_off}

    notes_by_id: dict[int, list[str]] = {}

    def notes_of(m: ChatMessage) -> list[str]:
        key = id(m)
        if key not in notes_by_id:
            if m.role != "assistant" or key in withheld_ids:
                notes_by_id[key] = []
            else:
                notes: list[str] = []
                digest = format_tool_digest(getattr(m, "tool_calls", None))
                if digest:
                    notes.append(digest)
                feedback = _format_reply_feedback(m)
                if feedback:
                    notes.append(feedback)
                notes_by_id[key] = notes
        return notes_by_id[key]

    def text_of(m: ChatMessage) -> str:
        if id(m) in withheld_ids:
            return WITHHELD_REPLY
        body = clean_content(m)
        line = (lines or {}).get(m.id)
        return body + "\n\n" + line if line else body

    kept: list[ChatMessage] = []
    used = 0
    for m in reversed(usable):
        notes = notes_of(m)
        size = len(text_of(m)) + (len("\n".join(notes)) + 2 if notes else 0)
        if used + size > budget and len(kept) >= max(floor, 1):
            break
        kept.append(m)
        used += size
    kept.reverse()
    lo = len(usable) - len(kept)
    if step > 0 and lo > 0:
        start = _step_start(usable, lo, step)
        while start < len(usable) and usable[start].role == "assistant":
            start += 1
        if len(usable) - start >= max(floor, 1):
            kept = usable[start:]
    # Never open on an assistant turn.
    while kept and kept[0].role == "assistant":
        kept.pop(0)
    out: list[ContextMessage] = []
    pending_notes: list[str] = []
    for m in kept:
        text = text_of(m)
        if m.role == "assistant":
            pending_notes.extend(notes_of(m))
        elif pending_notes:
            text = "\n".join(pending_notes) + "\n\n" + text
            pending_notes.clear()
        if out and out[-1].role == m.role:
            out[-1] = ContextMessage(role=m.role, content=out[-1].content + "\n\n" + text)
        else:
            out.append(ContextMessage(role=m.role, content=text))
    if trailing_notes is not None and pending_notes:
        trailing_notes.extend(pending_notes)
    withheld = sum(1 for m in kept if id(m) in withheld_ids)
    if carried is not None:
        for m in kept:
            if m.role == "assistant" and id(m) not in withheld_ids:
                carried |= _sent_then(m)
    return out, len(kept), len(usable) - len(kept), withheld


# --- Attached images -----------------------------------------------------------------


async def _attachments(
    db: AsyncSession, chat: Chat, gate: str | None, rows: list[ChatMessage], draft_images: list[str],
    *, can_view: bool = False,
) -> tuple[dict[int, str], list[tuple[int, str]], str]:
    """What the attached images add (batch F2): the line under each user message that has
    some (by row id), the images whose pixels go as `(number, image id)`, and the draft's
    line. **Pending** images are those on user messages after the newest reply the model
    wrote (a failed reply leaves them pending, so a resend shows them again) and the
    draft's: only they may go, once (ruling 10), only past `image_gate` (ruling 1), and at
    most `MAX_ATTACHED_IMAGES` in one send. Each line says what is true of each image:
    shown below; not shown, and why (ruling 3: the number still works); shown with its
    message before, read from the answering reply's `images_sent`, or never shown; or no
    longer in the dataset. `gate` is `image_gate`'s answer for this send; with
    `can_view` (`view_images` offered), an earlier message's line says the model can look
    again (ruling 10)."""
    from backend.schemas.chat import MAX_ATTACHED_IMAGES
    from backend.services import analyst_refs
    from backend.services.analyst_images import NOT_SHOWN

    with_images = [m for m in rows if m.role == "user" and m.attachments]
    if not with_images and not draft_images:
        return {}, [], ""
    replies = [m for m in rows if m.role == "assistant" and strip_leaked_tool_calls(m.content).strip()
               and m.status in ("complete", "partial", "cancelled")]
    answered = max((m.seq for m in replies), default=-1)
    numbers = sorted({n for m in with_images for n in m.attachments if isinstance(n, int)})
    live = dict(await analyst_refs.resolve_images(db, chat.id, chat.dataset_id, numbers))
    draft_numbers = await analyst_refs.peek_numbers(db, chat.id, list(draft_images))
    live.update({n: i for i, n in draft_numbers.items()})

    def ns_of(m: ChatMessage) -> list[int]:
        return [n for n in m.attachments if isinstance(n, int)]

    pending = [n for m in with_images if m.seq > answered for n in ns_of(m)]
    draft_ns = [draft_numbers[i] for i in dict.fromkeys(draft_images)]
    pending += draft_ns
    pixels: list[tuple[int, str]] = []
    if gate is None:
        go = [n for n in dict.fromkeys(pending) if n in live]
        pixels = [(n, live[n]) for n in go[-MAX_ATTACHED_IMAGES:]]
    going = {n for n, _ in pixels}

    def line(ns: list[int], status) -> str:
        # Images that share a status share a clause, in the order attached.
        groups: dict[str, list[int]] = {}
        for n in ns:
            groups.setdefault(status(n), []).append(n)
        clauses = [", ".join(f"[[image:{n}]]" for n in group) + f" ({why})" for why, group in groups.items()]
        return "; ".join(clauses) + "."

    def pending_status(n: int) -> str:
        if n not in live:
            return "no longer in the dataset"
        if gate is not None:
            return f"not shown to you: {NOT_SHOWN[gate]}"
        if n in going:
            return "shown below"
        return f"not shown: past the limit of {MAX_ATTACHED_IMAGES} images in one message"

    lines: dict[int, str] = {}
    for m in with_images:
        if m.seq > answered:
            lines[m.id] = "Attached: " + line(ns_of(m), pending_status)
            continue
        reply = next((r for r in replies if r.seq > m.seq), None)
        shown = set(((reply.context_manifest or {}).get("images_sent") or []) if reply else [])

        def earlier_status(n: int, shown=shown) -> str:
            if n not in live:
                return "no longer in the dataset"
            return "shown with that message, not sent again" if n in shown else "never shown to you"

        lines[m.id] = "Attached earlier: " + line(ns_of(m), earlier_status)
        if can_view and any(n in live for n in ns_of(m)):
            lines[m.id] += " Call view_images to look again."
    draft_line = "Attached: " + line(draft_ns, pending_status) if draft_ns else ""
    return lines, pixels, draft_line


async def _filter_attachments(
    db: AsyncSession, chat: Chat, rows: list[ChatMessage], draft_filter: dict | None,
    privacy: dict[str, bool], *, draft_n: int | None = None, is_live_send: bool = False,
) -> tuple[dict[int, str], str, list[str], set[str]]:
    """What attached gallery filters add to user messages: `[[filter:N]]`, Crucible's
    description of the filter, and for the current send / draft attachment the live
    matching count. Only the current send's own attachment (or the preview's `draft_filter`)
    carries its full description like user-typed text (with `warnings` flagging disabled
    categories and `exposed_cats` recorded on the manifest so `_history` withholds later
    replies if privacy tightens). Every earlier turn — including a prior failed turn —
    redacts disabled categories via `describe_filter_for_privacy` so tightening privacy or
    switching to a billed provider never leaks DB-resolved dataset text."""
    from backend.schemas.image import ImageFilterParams
    from backend.services import analyst_refs
    from backend.services.image_filters import _apply_image_filters

    with_filter = [m for m in rows if m.role == "user" and m.attached_filter is not None]
    if not with_filter and not draft_filter:
        return {}, "", [], set()
    finished = max((m.seq for m in rows if m.role == "assistant" and m.status != "streaming"), default=-1)
    latest_user = max((m.seq for m in rows if m.role == "user"), default=-1)

    async def _count(spec: dict) -> int:
        params = ImageFilterParams(dataset_id=chat.dataset_id, **spec)
        return int(await db.scalar(_apply_image_filters(select(func.count()).select_from(Image), params)) or 0)

    lines: dict[int, str] = {}
    exposed_cats: set[str] = set()
    for m in with_filter:
        n = int(m.attached_filter)
        spec = await analyst_refs.resolve_filter(db, chat.id, n)
        if spec is None:
            continue
        if is_live_send and m.seq == latest_user and m.seq > finished:
            desc = _clean(await analyst_refs.describe_filter_for_db(
                db, chat.dataset_id, spec, chat_id=chat.id), 300)
            cnt = await _count(spec)
            lines[m.id] = f"Attached filter: [[filter:{n}]] ({desc}; {cnt} matching images)."
            exposed_cats |= await analyst_refs.attached_filter_categories(db, chat.id, chat.dataset_id, spec)
        else:
            desc = _clean(await analyst_refs.describe_filter_for_privacy(
                db, chat.id, chat.dataset_id, spec, privacy), 300)
            lines[m.id] = f"Attached filter earlier: [[filter:{n}]] ({desc})."

    draft_line = ""
    warnings: list[str] = []
    if draft_filter:
        n = draft_n if draft_n is not None else (await analyst_refs.peek_filter(db, chat.id, draft_filter))[0]
        desc = _clean(await analyst_refs.describe_filter_for_db(
            db, chat.dataset_id, draft_filter, chat_id=chat.id), 300)
        cnt = await _count(draft_filter)
        draft_line = f"Attached filter: [[filter:{n}]] ({desc}; {cnt} matching images)."
        draft_cats = await analyst_refs.attached_filter_categories(db, chat.id, chat.dataset_id, draft_filter)
        exposed_cats |= draft_cats
        warnings = sorted(c for c in draft_cats if not privacy.get(c))
    return lines, draft_line, warnings, exposed_cats
