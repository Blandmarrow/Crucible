"""Chat-scoped operational history sections (past actions, active/recent plans,
and look-for runs) for `backend/services/analyst_context/`."""
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import AnalystPlan, BackgroundJob, Chat, ChatAction, ChatMessage
from backend.services.analyst_context.contracts import (
    _Section,
    _clean,
    _n_word,
    _sent_then,
)
from backend.services.threshold_service import format_threshold_value

# How many of the chat's look-for runs and past actions the context lists, newest first.
LOOK_FOR_RUNS_SHOWN = 10
PAST_ACTIONS_SHOWN = 20
RECENT_PLANS_SHOWN = 5

_HANDED_ON_JOB_KEYS = (
    "rest_job_id",
    "score_job_id",
    "caption_job_id",
    "check_job_id",
    "upscale_job_id",
    "look_for_job_id",
)


def _action_scope_text(a: ChatAction) -> str:
    kind = a.scope_kind or "finding"
    refs = a.scope_refs or {}
    if kind == "finding":
        return a.finding_id or "finding"
    if kind == "filter":
        return f"[[filter:{refs.get('filter')}]]"
    if kind == "images":
        ns = [int(n) for n in (refs.get("images") or []) if isinstance(n, int)]
        if len(ns) <= 3 and ns:
            return ", ".join(f"[[image:{n}]]" for n in ns)
        return _n_word(len(ns), "image")
    if kind == "all":
        return "all images"
    if kind == "content_groups":
        return "content groups"
    if kind == "threshold":
        return "all datasets"
    return kind


def _format_past_action(
    a: ChatAction, privacy: dict[str, bool], jobs: dict[str, tuple[str, dict | None]],
    *, parent_withheld: bool = False,
) -> tuple[str, set[str], bool]:
    """One privacy-safe line for a past `ChatAction` in this chat (Decision 25 Step 3).

    **Safeguard:** label names require `tags`, subfolder names require `file_names`,
    caption edit texts require `captions`, and content-group details require `identity`.
    When `parent_withheld` is True, every model-written argument and summary is hidden
    regardless of its own category toggle, since it may derive from a category that is
    now off. Raw `result["summary"]` is never emitted without gating on its category.
    Returns `(line, used_categories, exposed_model_text)`."""
    used: set[str] = set()
    exposed_model_text = False
    r = a.result if isinstance(a.result, dict) else {}
    scope = _action_scope_text(a)

    # Action head + privacy-gated arguments.
    arg_part = ""
    if a.action in ("add_label", "remove_label"):
        label = str(r.get("label") or a.arg or "").strip()
        if label and privacy.get("tags") and not parent_withheld:
            arg_part = f' "{_clean(label, 64)}"'
            used.add("tags")
            exposed_model_text = True
        else:
            arg_part = " (label not shared)"
    elif a.action == "merge_tags":
        if a.arg and privacy.get("tags") and not parent_withheld:
            arg_part = f' "{_clean(a.arg, 64)}" -> "{_clean(a.arg2 or "", 64)}"'
            used.add("tags")
            exposed_model_text = True
        else:
            arg_part = " (tags not shared)"
    elif a.action == "replace_text":
        if a.arg and privacy.get("captions") and not parent_withheld:
            arg_part = f' "{_clean(a.arg, 64)}" -> "{_clean(a.arg2 or "", 64)}"'
            used.add("captions")
            exposed_model_text = True
        else:
            arg_part = " (text not shared)"
    elif a.action in ("add_trigger_word", "remove_trigger_word"):
        if a.arg and privacy.get("captions") and not parent_withheld:
            arg_part = f' "{_clean(a.arg, 64)}"'
            used.add("captions")
            exposed_model_text = True
        else:
            arg_part = " (word not shared)"
    elif a.action == "move_to_folder" and a.arg is not None:
        if privacy.get("file_names") and not parent_withheld:
            shown = "/" if a.arg == "" else _clean(a.arg, 64)
            arg_part = f' "{shown}"'
            used.add("file_names")
            exposed_model_text = True
        else:
            arg_part = " (folder not shared)"
    elif a.action == "look_for" and a.arg:
        if parent_withheld:
            arg_part = " (phrase not shared)"
        else:
            arg_part = f' "{_clean(a.arg, 64)}"'
            if a.arg2:
                arg_part += f' (not "{_clean(a.arg2, 64)}")'
            exposed_model_text = True
    elif a.action == "recaption":
        prompt_text = str((a.scope_refs or {}).get("prompt") or "").strip()
        if prompt_text:
            if parent_withheld:
                arg_part = " (prompt not shared)"
            else:
                arg_part = f' "{_clean(prompt_text, 80)}"'
                exposed_model_text = True
    elif a.action == "set_threshold" and a.arg and a.arg2 is not None:
        # Allowlisted threshold setting name + numeric value only (safe under `numbers`).
        arg_part = f" {a.arg}={a.arg2}"

    # Status + counts.
    status = a.status or "pending"
    detail_parts: list[str] = []
    if status == "pending":
        if a.action == "set_threshold":
            detail_parts.append(f"pending ({_n_word(int(a.count_at_proposal or 0), 'image')} would be flagged at proposal)")
        else:
            unit = "change" if a.action == "update_content_groups" else "image"
            detail_parts.append(f"pending ({_n_word(int(a.count_at_proposal or 0), unit)} at proposal)")
    elif status == "rejected":
        detail_parts.append("rejected by user")
    elif status == "running":
        detail_parts.append("running")
    elif status == "stale":
        detail_parts.append("out of date, nothing done")
    elif status == "failed":
        # Never echo raw `a.error`: unhandled job exceptions can carry host OS paths or
        # filenames, violating `file_names=False` and the no-absolute-path invariant.
        detail_parts.append("failed")
    else:
        # `done`, `partial`, or `undone`
        detail_parts.append(status)
        if a.action == "move_to_rejects":
            moved = r.get("moved")
            if moved is not None:
                where = "to rejects/"
                folders = [str(f) for f in (r.get("folders") or []) if f]
                if folders and privacy.get("file_names"):
                    shown = ", ".join(f"{_clean(f, 80)}/" for f in folders[:3])
                    if len(folders) > 3:
                        shown += f" (+{len(folders) - 3} more)"
                    where = f"to {shown}"
                    used.add("file_names")
                detail_parts.append(f"moved {_n_word(int(moved), 'image')} {where}")
        elif a.action == "move_to_folder":
            if r.get("moved") is not None:
                detail_parts.append(f"moved {_n_word(int(r['moved']), 'image')}")
            if status == "undone" and r.get("undo_restored") is not None:
                detail_parts.append(f"moved {_n_word(int(r['undo_restored']), 'image')} back")
        elif a.action == "delete_duplicate_copies":
            deleted = r.get("deleted")
            groups = r.get("groups")
            if deleted is not None:
                s = f"deleted {_n_word(int(deleted), 'image')}"
                if groups is not None:
                    s += f" in {_n_word(int(groups), 'group')}"
                detail_parts.append(s)
        elif a.action == "add_label":
            if r.get("added") is not None:
                detail_parts.append(f"labeled {_n_word(int(r['added']), 'image')}")
        elif a.action == "remove_label":
            if r.get("removed") is not None:
                detail_parts.append(f"unlabeled {_n_word(int(r['removed']), 'image')}")
        elif a.action in ("replace_text", "add_trigger_word", "remove_trigger_word", "merge_tags"):
            if r.get("changed") is not None:
                detail_parts.append(f"changed {_n_word(int(r['changed']), 'caption')}")
            if status == "undone" and r.get("undo_restored") is not None:
                detail_parts.append(f"restored {_n_word(int(r['undo_restored']), 'caption')}")
        elif a.action == "update_content_groups":
            if privacy.get("identity") and r.get("summary") and not parent_withheld:
                detail_parts.append(_clean(str(r["summary"]), 160))
                used.add("identity")
                exposed_model_text = True
            else:
                mode_note = "regrouped" if r.get("did_regroup") else "saved"
                detail_parts.append(f"{_n_word(int(a.count_at_proposal or 0), 'change')} ({mode_note})")
        elif a.action == "set_threshold":
            if r.get("before") is not None and r.get("after") is not None:
                detail_parts.append(
                    f"{format_threshold_value(r['before'])} -> {format_threshold_value(r['after'])}"
                )
            if status == "undone" and r.get("undo_restored_value") is not None:
                detail_parts.append(f"restored to {format_threshold_value(r['undo_restored_value'])}")
        elif a.action == "recaption":
            if r.get("rest_job_id") and r.get("rest_images") is not None:
                detail_parts.append(
                    f"{_n_word(int(r.get('images') or 0), 'trial image')} + "
                    f"{_n_word(int(r['rest_images']), 'remaining image')}"
                )
            elif r.get("trial"):
                rem = int(r.get("remaining_count") or 0)
                s = _n_word(int(r.get("images") or 0), "trial image")
                if rem > 0:
                    s += f" ({rem} remaining)"
                detail_parts.append(s)
            elif r.get("images") is not None:
                detail_parts.append(_n_word(int(r["images"]), "image"))
        elif r.get("images") is not None:
            s = _n_word(int(r["images"]), "image")
            if a.action == "score" and r.get("checks"):
                s += " (" + ", ".join(str(c) for c in r["checks"]) + ")"
            detail_parts.append(s)
        # Handed-on job state when available.
        for jkey in _HANDED_ON_JOB_KEYS:
            jid = r.get(jkey)
            if isinstance(jid, str) and jid in jobs:
                jstatus, jdata = jobs[jid]
                failed_n = int((jdata or {}).get("failed_count") or 0)
                not_sent_n = int((jdata or {}).get("not_sent") or 0)
                budget_stopped = bool((jdata or {}).get("budget_stopped"))
                if jstatus == "completed" and (budget_stopped or not_sent_n > 0):
                    parts = [f"job stopped at daily budget ({not_sent_n} not sent)" if not_sent_n > 0 else "job stopped at daily budget"]
                    if failed_n > 0:
                        parts.append(f"{failed_n} failed")
                    detail_parts.append(", ".join(parts))
                elif jstatus == "completed" and failed_n > 0:
                    detail_parts.append(f"job completed with {failed_n} failed")
                else:
                    detail_parts.append(f"job {jstatus}")
                break

    return f"- {a.action}{arg_part} ({scope}): {'; '.join(detail_parts)}.", used, exposed_model_text


async def _past_actions_section(
    db: AsyncSession, chat: Chat, privacy: dict[str, bool],
) -> tuple[_Section | None, set[str], set[str]]:
    """Past actions proposed in this chat, with their current state and counts,
    privacy-filtered per action category and parent-reply withholding. Returns
    `(section, used_cats, carried_cats)` where `carried_cats` holds `_sent_then(msg)` for
    every reply whose model-written argument or summary was emitted."""
    rows = list((await db.execute(
        select(ChatAction, ChatMessage)
        .join(ChatMessage, ChatMessage.id == ChatAction.message_id)
        .where(ChatMessage.chat_id == chat.id)
        .order_by(ChatMessage.seq.desc(), ChatAction.seq.desc())
        .limit(PAST_ACTIONS_SHOWN)
    )).all())
    if not rows:
        return None, set(), set()
    rows.reverse()

    job_ids: set[str] = set()
    for a, _msg in rows:
        if isinstance(a.result, dict):
            for jkey in _HANDED_ON_JOB_KEYS:
                jid = a.result.get(jkey)
                if isinstance(jid, str) and jid:
                    job_ids.add(jid)
    jobs: dict[str, tuple[str, dict | None]] = {}
    if job_ids:
        job_rows = (await db.execute(
            select(BackgroundJob.id, BackgroundJob.status, BackgroundJob.result_data)
            .where(BackgroundJob.id.in_(job_ids))
        )).all()
        jobs = {jid: (jstatus, jdata) for jid, jstatus, jdata in job_rows}

    now_off = {c for c, on in privacy.items() if not on}
    lines = ["## Actions in this chat"]
    used_cats: set[str] = set()
    carried_cats: set[str] = set()
    for a, msg in rows:
        sent_then = _sent_then(msg)
        withheld = bool(sent_then & now_off)
        line, cats, exposed = _format_past_action(a, privacy, jobs, parent_withheld=withheld)
        lines.append(line)
        used_cats |= cats
        if exposed:
            carried_cats |= sent_then
    return _Section("numbers", "\n".join(lines), items=len(rows)), used_cats, carried_cats


async def _plans_section(
    db: AsyncSession, chat: Chat, privacy: dict[str, bool],
) -> tuple[_Section | None, set[str], set[str]]:
    """Compact summary of active and recent Plan-and-Run sessions in this chat (M13 Phase 4).

    Status, step counts, and `[[filter:N]]` refs go under `numbers`; plan title and goal
    require `identity` (and are redacted when the drafting reply's categories are now off)."""
    rows = list((await db.execute(
        select(AnalystPlan, ChatMessage)
        .outerjoin(ChatMessage, ChatMessage.id == AnalystPlan.message_id)
        .where(AnalystPlan.chat_id == chat.id, AnalystPlan.dataset_id == chat.dataset_id)
        .order_by(AnalystPlan.created_at.desc())
        .limit(RECENT_PLANS_SHOWN)
    )).all())
    if not rows:
        return None, set(), set()

    now_off = {c for c, on in privacy.items() if not on}
    lines = ["## Active / recent plans"]
    used_cats: set[str] = set()
    carried_cats: set[str] = set()
    for plan, msg in rows:
        sent_then = _sent_then(msg) if msg is not None else set()
        withheld = bool(sent_then & now_off)
        steps = list(plan.steps or [])
        done_n = sum(1 for s in steps if s.status in ("done", "skipped"))
        total_n = len(steps)
        refs: list[str] = []
        for s in steps:
            res = s.result_json if isinstance(s.result_json, dict) else {}
            for key in ("filter_ref", "runner_up_filter_ref"):
                val = res.get(key)
                if isinstance(val, int) and val > 0:
                    tag = f"[[filter:{val}]]"
                    if tag not in refs:
                        refs.append(tag)
        if privacy.get("identity") and not withheld and (plan.title or "").strip():
            head = f'"{_clean(plan.title, 80)}"'
            used_cats.add("identity")
            carried_cats |= sent_then
        else:
            head = f"Plan {plan.id[:8]}"
        bits = [f"status={plan.status}", f"steps={done_n}/{total_n}"]
        if refs:
            bits.append("sets=" + ", ".join(refs[:6]))
        lines.append(f"- {head}: {'; '.join(bits)}.")
    return _Section("numbers", "\n".join(lines), items=len(rows)), used_cats, carried_cats


async def _look_for_lines(
    db: AsyncSession, chat: Chat, privacy: dict[str, bool], assign: bool = True, *,
    peeked: dict[str, int] | None = None, ahead: int = 0,
) -> tuple[list[str], set[str]]:
    """The look-for runs this chat's actions started (batch G2c), newest first, each with
    its counts and its yeses and noes as filter numbers the chat gives out here, so
    `add_label` or a tool can name them. Numbered in the build, as a tool numbers a filter: the send
    commits it with the reply; the preview (`assign` False) peeks at the number the send
    would give instead, and writes nothing. `peeked` carries any filter already peeked
    ahead of `_look_for_lines` (an attached `draft_filter`, which `_begin` numbers before
    `build_context` runs) so preview order and deduplication match send exactly.

    A run is this chat's when the action that started it is a `look_for` row of this chat
    whose result names the run: `chat_action_id` has no foreign key and outlives a deleted
    chat, and SQLite reuses the highest ids, so the id alone could name another chat's
    action (the G2c review).

    Privacy: when the proposing reply is withheld under `privacy`, the run's phrase and
    exclusion are redacted (`(phrase not shared)`), keeping counts and filter numbers.
    Whenever a phrase is emitted, the proposing reply's `_sent_then` categories are
    returned in `carried_cats` so the new reply records them in `history_categories`."""
    from backend.models import LookForRun
    from backend.services import analyst_refs
    from backend.services.look_for_service import runs_out

    pairs = list((await db.execute(
        select(LookForRun, ChatMessage)
        .join(ChatAction, ChatAction.id == LookForRun.chat_action_id)
        .join(ChatMessage, ChatMessage.id == ChatAction.message_id)
        .where(ChatMessage.chat_id == chat.id, LookForRun.dataset_id == chat.dataset_id,
               ChatAction.action == "look_for",
               func.json_extract(ChatAction.result, "$.look_for_run_id") == LookForRun.id)
        .order_by(LookForRun.created_at.desc())
        .limit(LOOK_FOR_RUNS_SHOWN)
    )).all())
    runs = [run for run, _msg in pairs]
    outs = await runs_out(db, runs, include_sample=False)
    now_off = {c for c, on in privacy.items() if not on}
    lines: list[str] = []
    carried_cats: set[str] = set()
    seen = dict(peeked) if peeked else {}
    for (run, msg), out in zip(pairs, outs):
        sent_then = _sent_then(msg)
        if sent_then & now_off:
            what = "(phrase not shared)"
        else:
            what = f'"{_clean(run.phrase, 64)}"'
            if run.exclude:
                what += f', not counting "{_clean(run.exclude, 64)}"'
            carried_cats |= sent_then
        counts = f"{out.yes} yes, {out.no} no of {out.total}"
        if out.running:
            counts += ", still running"
        elif out.unasked:
            counts += f", {out.unasked} not asked yet (the user can run the rest from its card)"
        line = f"- Look for {what}: {counts}."

        async def _num(spec: dict) -> int:
            nonlocal ahead
            if assign:
                return await analyst_refs.number_filter(db, chat.id, spec)
            key = analyst_refs.filter_key(spec)
            if key in seen:
                return seen[key]
            n, new = await analyst_refs.peek_filter(db, chat.id, spec, ahead)
            seen[key] = n
            ahead += new
            return n

        if out.yes:
            n = await _num({"look_for_run": run.id})
            line += f" Its yeses: [[filter:{n}]]."
        if out.no:
            n = await _num({"look_for_run": run.id, "look_for_answer": "no"})
            line += f" Its noes: [[filter:{n}]]."
        lines.append(line)
    return lines, carried_cats


async def _other_look_for_count(db: AsyncSession, chat: Chat) -> int:
    """Count Look-for runs on this dataset not started by this chat (gallery-started or
    from another chat), as a pure count so the model knows `breakdown(by="look_for")`
    has runs to show."""
    from backend.models import LookForRun

    this_chat = (
        select(LookForRun.id)
        .join(ChatAction, ChatAction.id == LookForRun.chat_action_id)
        .join(ChatMessage, ChatMessage.id == ChatAction.message_id)
        .where(
            ChatMessage.chat_id == chat.id,
            LookForRun.dataset_id == chat.dataset_id,
            ChatAction.action == "look_for",
            func.json_extract(ChatAction.result, "$.look_for_run_id") == LookForRun.id,
        )
    )
    return int(await db.scalar(
        select(func.count(LookForRun.id)).where(
            LookForRun.dataset_id == chat.dataset_id,
            ~LookForRun.id.in_(this_chat),
        )
    ) or 0)
