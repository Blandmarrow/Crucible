"""Shared action preconditions, background job execution, and settlement."""
from __future__ import annotations

import asyncio

from fastapi import HTTPException
from sqlalchemy import and_, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import utcnow
from backend.models import BackgroundJob, Chat, ChatAction, ChatMessage
from backend.services.analyst_actions.contracts import (
    CHANGED_MSG,
    INTERRUPTED_EARLY_MSG,
    INTERRUPTED_NO_SNAPSHOT_MSG,
    JOB_TYPE,
    STOPPED_EARLY_MSG,
    STOPPED_MSG,
    STOPPED_NO_SNAPSHOT_MSG,
    VERSIONING_OFF_ALWAYS_MSG,
    VERSIONING_OFF_MSG,
    Action,
    Outcome,
    Scope,
    _cap,
    _facade_attr,
    _ids_key,
    logger,
)
from backend.services.analyst_actions.parser import _resolve
from backend.services.analyst_actions.registry import ACTIONS
from backend.services.dataset_busy import busy


async def _claim(db: AsyncSession, a: ChatAction, from_status: str, to_status: str) -> None:
    """Move the action's status with a conditional UPDATE, as `note_proposals._claim`
    does: two requests at once (a double click, two panes) are serialised by SQLite's
    write lock, and the second finds the status already moved and gets a 409."""
    res = await db.execute(
        update(ChatAction)
        .where(ChatAction.id == a.id, ChatAction.status == from_status)
        .values(status=to_status, updated_at=utcnow())
        .execution_options(synchronize_session=False)
    )
    if res.rowcount != 1:
        await db.rollback()
        raise HTTPException(409, CHANGED_MSG)
    a.status = to_status


async def _versioning_mode(db: AsyncSession) -> str:
    from backend.services.threshold_service import get_thresholds

    return (await get_thresholds(db)).versioning_mode


async def _snapshot_options(db: AsyncSession, action: Action, choice: dict | None) -> list[bool]:
    """The snapshot plans Confirm may send for `action` with `choice`: one, or two when the
    card must ask (batch D's ruling 7). Always for the action that deletes files, never for
    one with its own Undo, else the user's setting (Settings -> Analyst, on by default).
    An `asks` action whose choice overwrites the originals (an in-place upscale) asks
    instead when the setting is off: both buttons, neither a default, so a snapshot the
    user does not want never fills the Versions page, and none is skipped by a quick click.
    With versioning off only "without" is left, and the card warns."""
    from backend.services.threshold_service import get_thresholds

    if action.snapshot == "always":
        return [True]
    if action.snapshot == "never":
        return [False]
    setting = bool((await get_thresholds(db)).analyst_snapshot_before_action)
    if action.asks is True and not setting:
        return [True, False] if await _versioning_mode(db) != "off" else [False]
    if isinstance(action.asks, tuple) and not setting and (choice or {}).get(action.asks[0]) == action.asks[1]:
        return [True, False] if await _versioning_mode(db) != "off" else [False]
    return [setting]


async def _snapshot_plan(db: AsyncSession, action: Action) -> bool:
    """The plan when there is no choice to ask about: the one option."""
    return (await _snapshot_options(db, action, None))[0]


def _versioning_off_msg(action: Action) -> str:
    return VERSIONING_OFF_ALWAYS_MSG if action.snapshot == "always" else VERSIONING_OFF_MSG


async def _in_flight(db: AsyncSession, dataset_id: str, a: ChatAction, *, handed_on_only: bool = False) -> bool:
    """Whether another action of `a`'s kind on `a`'s scope still has work waiting or
    running on the dataset: its own `analyst_action` job, or the job that one handed the
    work to (`extra_config={"analyst_action_id": ...}`, which a retry of that job carries
    on: `job_retry._carried`).

    A `queues_job` action is done once its job is queued, and the images go on matching
    the finding until that job reaches them. A second action run in between takes the
    same ids: every caption written twice, every call paid twice. The queue has one
    worker and runs in order, so the gap is real only while the first action's own job
    has not run; the handed-on job is counted too, so the rule is one sentence.

    `handed_on_only` is the job's own check: another action's `analyst_action` job
    waiting behind this one is no reason to stop, only work already handed on is."""
    # The two keys only, never the whole config: a score job's holds its image ids, up to
    # the id cap, and every pending card's preview asks this each time a job ends.
    rows = (await db.execute(
        select(BackgroundJob.job_type,
               func.json_extract(BackgroundJob.config, "$.action_id"),
               func.json_extract(BackgroundJob.config, "$.analyst_action_id"))
        .where(BackgroundJob.dataset_id == dataset_id, BackgroundJob.status.in_(("pending", "running")))
    )).all()
    others: set[int] = set()
    for job_type, own, handed_on in rows:
        other = (None if handed_on_only else own) if job_type == JOB_TYPE else handed_on
        if isinstance(other, int) and other != a.id:
            others.add(other)
    if not others:
        return False
    # The same action on the same scope: compared here, since a scope's numbers are JSON.
    # Filter and image numbers are per-chat, so another chat's filter:1 never blocks this one.
    mine = Scope.from_row(a)
    rows = (await db.execute(
        select(ChatAction, ChatMessage.chat_id)
        .join(ChatMessage, ChatMessage.id == ChatAction.message_id)
        .where(ChatAction.id.in_(others), ChatAction.action == a.action)
    )).all()
    chat_id = await db.scalar(select(ChatMessage.chat_id).where(ChatMessage.id == a.message_id))
    return any(mine.same_target(r) and (mine.kind not in ("filter", "images") or c == chat_id) for r, c in rows)


def _gone_msg(a: ChatAction) -> str:
    """Why a card is out of date, by what it named."""
    kind = a.scope_kind or "finding"
    if kind == "content_groups":
        return "This content-group update has no valid changes left, so there is nothing to do."
    if kind == "threshold":
        return "This threshold suggestion is no longer valid, so there is nothing to do."
    if kind == "filter":
        return "The filter this names is gone from the chat, so there is nothing to do."
    if kind == "images":
        return "None of the images this names is in the dataset any more, so there is nothing to do."
    if kind == "all":
        return "The dataset has no images, so there is nothing to do."
    return "The finding is gone since this reply, so there is nothing to do."


# --- The job -----------------------------------------------------------------------------


async def _end(action_id: int, job_id: str, status: str, *, result: dict | None = None,
               error: str | None = None) -> None:
    """Record the action's outcome from a fresh session, whatever the job's session
    went through. Only on the row this job was confirmed for (`_is_this_jobs`): an id
    alone may by now name another chat's card."""
    from backend.database import AsyncSessionLocal

    async with AsyncSessionLocal() as s:
        values: dict = {"status": status, "updated_at": utcnow()}
        if result is not None:
            values["result"] = result
        if error is not None:
            values["error"] = error[:500]
        await s.execute(update(ChatAction).where(*_is_this_jobs(action_id, job_id)).values(**values))
        await s.commit()


def _is_this_jobs(action_id: int, job_id: str) -> tuple:
    """The row `job_id` was confirmed for, and no other. `chat_actions.id` is a plain
    integer key, and SQLite gives the highest freed id to the next row: a chat deleted
    while its action's job waited frees its ids, and the next reply's actions take them. The
    id alone then names a card nobody confirmed, in whatever chat got it (the final review
    of 2026-12-16). Confirm writes `job_id` in the commit that queues the job, so the pair
    names one confirm."""
    return (ChatAction.id == action_id, ChatAction.job_id == job_id)


def _job(action_id: int, title: str, *, snapshot: bool = True):
    """The `analyst_action` job: inside `busy`, the snapshot (when confirm planned one)
    and then the ids, so the scope is what the snapshot saw; then, with `busy` released
    (holds stack, but `ensure_not_busy` still refuses inside a non-plan hold), the action,
    through a service that checks `busy` for itself.

    A failure before the action ran (a snapshot with a hole, a locked file) fails it
    with nothing done. A refusal from the service the action calls (an `HTTPException`)
    fails it with the snapshot kept. The job fails with it, so the job list agrees.
    A stop asked for before the action ran (`_Stopped`) fails it with nothing done, and
    the job ends `cancelled`, as any job stopped by its own check does.
    The outcome is written by `_end` once the job's own session has closed; a job that
    ends without one (cancelled while queued) is settled by `settle_after_job`."""

    async def _run(job_id: str) -> None:
        try:
            outcome = await _attempt(action_id, title, job_id, snapshot)
        except (HTTPException, _Refused) as e:
            message = str(e.detail) if isinstance(e, HTTPException) else str(e)
            await _end(action_id, job_id, "failed", error=message)
            raise RuntimeError(message) from e
        except _Stopped as e:
            await _end(action_id, job_id, "failed", error=str(e))
            # The queue's own word for a job that stopped when asked: it records
            # `cancelled`, or `failed` with its interrupted message at shutdown.
            raise asyncio.CancelledError() from e
        except BaseException as e:
            # Shielded: a forced stop must still leave the row saying so, rather than
            # `running` until the next startup's sweep.
            stopped = STOPPED_MSG if snapshot else STOPPED_NO_SNAPSHOT_MSG
            message = stopped if isinstance(e, asyncio.CancelledError) else (str(e) or type(e).__name__)
            await asyncio.shield(_end(action_id, job_id, "failed", error=message))
            raise
        if outcome is None:
            return  # the chat was deleted while the job waited, or its card is not this job's
        await _end(action_id, job_id, outcome.status, result=outcome.result, error=outcome.error)
        if outcome.status == "partial":
            await _note_partial(job_id, outcome)
        if outcome.status == "failed":
            raise RuntimeError(outcome.error or "The action failed.")

    return _run


async def _note_partial(job_id: str, outcome: Outcome) -> None:
    """A `partial` action returns normally, so its job ends `completed`; without
    `result_data` the Logs page showed a clean success for a delete that left files behind
    (PM-023). The two keys its amber line reads go on the job's row.

    After `_end`, and unable to change the outcome: the action's row already says
    `partial`, and a job failed here would say the action did nothing."""
    from backend.database import AsyncSessionLocal

    try:
        async with AsyncSessionLocal() as s:
            job = await s.get(BackgroundJob, job_id)
            if job is not None:
                job.result_data = {
                    **outcome.result,
                    "failed_count": max(outcome.not_done, 1),
                    "failure_summary": (outcome.error or "The action left some images undone.")[:300],
                }
                await s.commit()
    except Exception:
        logger.warning("analyst action job %s: could not record its partial outcome", job_id, exc_info=True)


async def _attempt(action_id: int, title: str, job_id: str, snapshot: bool) -> Outcome | None:
    """The job's work in one session. Returns the outcome to record, None when the chat
    is gone, or raises a refusal (`_Refused`, `HTTPException`)."""
    from backend.database import AsyncSessionLocal
    from backend.services import version_service

    async with AsyncSessionLocal() as s:
        a = await s.get(ChatAction, action_id)
        # Not `a is None` alone: a deleted chat's ids are given out again, so the row
        # under this id may be another chat's card, pending and never confirmed
        # (`_is_this_jobs`). Only the row confirm claimed for this job runs.
        if a is None or a.status != "running" or a.job_id != job_id:
            return None
        msg = await s.get(ChatMessage, a.message_id)
        chat = await s.get(Chat, msg.chat_id) if msg is not None else None
        if chat is None:
            return None
        dataset_id, choice = chat.dataset_id, dict(a.choice or {})
        job = await s.get(BackgroundJob, job_id)
        config = (job.config or {}) if job is not None else {}
        confirmed = dict(config.get("detail") or {})
        # `snapshot` is the plan confirm pinned (also in the job's config, for the record): a
        # setting changed while the job waited changes nothing.
        action = ACTIONS[a.action]
        if snapshot and await _versioning_mode(s) == "off":
            way_out = ("" if action.snapshot == "always" else
                       " Turn it back on and ask again." if action.asks else
                       " Turn it back on, or turn off \"Take a snapshot before each action\" in "
                       "Settings \u2192 Analyst, and ask again.")
            raise _Refused("Versioning was turned off before the action ran. Nothing was done." + way_out)
        f = await _resolve(s, chat, a)
        if f is None:
            return Outcome("stale", error=_gone_msg(a).replace(", so there is nothing to do.", " by the time the "
                                                                "action ran. Nothing was done."))
        if action.queues_job and await _facade_attr("_in_flight", _in_flight)(s, dataset_id, a, handed_on_only=True):
            # Confirm refuses this, but two confirms at once can both pass its check.
            raise _Refused("An earlier action like this one had handed the same images to a job that has not "
                           "finished, so this one would have repeated its work. Nothing was done.")
        _raise_if_stopped(job_id, snapshot=False)
        async with busy(dataset_id, "analyst action"):
            if not snapshot:
                # The snapshot path learns from its conditional UPDATE that the chat was
                # deleted while the job got going; with no snapshot, the same probe, so a
                # card that no longer exists runs nothing (no paid caption run, no move).
                alive = await s.execute(
                    update(ChatAction).where(*_is_this_jobs(action_id, job_id)).values(updated_at=utcnow())
                    .execution_options(synchronize_session=False)
                )
                await s.commit()
                if alive.rowcount != 1:
                    return None
                ids = await action.ids(s, dataset_id, f)
            else:
                try:
                    version = await version_service.create_snapshot(
                        s, dataset_id, name=None,
                        description=f"Taken by the analyst before: {title}.",
                        job_id=job_id, source="analyst_action", require_complete=True,
                    )
                except version_service.SnapshotIncomplete as e:
                    raise _Refused(f"The snapshot could not save every file ({e}). Nothing was done.") from e
                # A conditional UPDATE, not `a.version_id = ...`: a chat deleted since the row
                # was loaded took the row with it, and the ORM's flush would fail the job on
                # "0 rows matched". It ends as a chat deleted while the job waited does,
                # quietly and with nothing done; the snapshot it already took stays.
                stored = await s.execute(
                    update(ChatAction).where(*_is_this_jobs(action_id, job_id)).values(version_id=version.id)
                    .execution_options(synchronize_session=False)
                )
                await s.commit()
                if stored.rowcount != 1:
                    return None
                a.version_id = version.id
                ids = await action.ids(s, dataset_id, f)
        # The Stop button only raises a flag (`jobs.cancel_job`), and nothing below reads
        # it: an action that deletes would still delete, and one that queues a job would
        # still queue a paid run. The snapshot cannot be interrupted, so this is the
        # first moment a stop pressed during it can be honoured.
        _raise_if_stopped(job_id, snapshot=snapshot)
        if not ids:
            return Outcome("stale", error="No images matched by the time the action ran. Nothing was done.")
        if action.scoped and confirmed.get("scope_key") not in (None, _ids_key(ids)):
            # A filter's or a finding's images changed between confirm and the job: the
            # work is on the images the card showed, or none.
            raise _Refused("The images changed between confirming and the job running. Nothing was done; "
                           "ask again.")
        if len(ids) > _cap():
            raise _Refused(f"{len(ids)} images is more than one action can take ({_cap()}). Nothing was done.")
        # `busy` is released before the action: holds stack, but `ensure_not_busy` still
        # refuses inside a non-plan hold and the service the action calls checks it. If an
        # unrelated active plan holds the dataset, that check refuses the action cleanly.
        return await action.execute(s, dataset_id, action._x(f), ids, choice, action_id=action_id,
                                    confirmed=confirmed)


def _is_recaption_continuation(a: ChatAction) -> bool:
    """True when `a` is a recaption trial currently running its continuation job (not the
    first trial job, whose `result` is still empty, and not already handed off to a rest job)."""
    return (
        a.action == "recaption"
        and isinstance(a.result, dict)
        and a.result.get("trial") is True
        and not a.result.get("rest_job_id")
    )


async def _revert_continue_recaption(action_id: int, job_id: str, error: str) -> bool:
    """When a recaption continuation fails, stops, or is refused before queuing a rest job,
    return the row to `done` with its trial record, `version_id`, and `snapshot` intact,
    and store the reason in `result["rest_error"]` so the card can show it and let the user
    try again. Every write goes through `_is_this_jobs` (PM-039)."""
    from backend.database import AsyncSessionLocal

    async with AsyncSessionLocal() as s:
        row = (await s.execute(
            select(ChatAction).where(*_is_this_jobs(action_id, job_id), ChatAction.status == "running")
        )).scalar_one_or_none()
        if row is None or not _is_recaption_continuation(row):
            return False
        restored = dict(row.result or {})
        restored["rest_error"] = error[:500]
        res = await s.execute(
            update(ChatAction)
            .where(*_is_this_jobs(action_id, job_id), ChatAction.status == "running")
            .values(
                status="done",
                version_id=restored.get("trial_version_id"),
                snapshot=restored.get("trial_snapshot"),
                result=restored,
                error=None,
                updated_at=utcnow(),
            )
            .execution_options(synchronize_session=False)
        )
        await s.commit()
        return (res.rowcount or 0) == 1


async def settle_after_job(job_id: str, job_status: str, job_error: str | None = None) -> int:
    """Settle an action whose `analyst_action` job ended without recording an outcome:
    cancelled while it waited in the queue (the worker then never calls the job), or a
    job that failed before or while writing one. Called by the cancel route and by the
    queue's post-terminal hook; a no-op for an action that recorded its own outcome.
    A recaption continuation whose rest job never started goes back to `done` with its
    trial intact and `rest_error` set, rather than becoming a failed dead end."""
    from backend.database import AsyncSessionLocal

    if job_status == "cancelled":
        cancelled = "The action was cancelled before it ran. Nothing was done."
        errors = {True: cancelled, False: cancelled}
    else:
        ended = f"The action's job ended without recording what it did ({job_error or job_status}). "
        errors = {True: ended + "Check its snapshot on the Versions page.",
                  False: ended + "It took no snapshot; check what it changed."}
    async with AsyncSessionLocal() as s:
        rows = (await s.execute(
            select(ChatAction).where(ChatAction.job_id == job_id, ChatAction.status == "running")
        )).scalars().all()
        total = 0
        now = utcnow()
        for row in rows:
            if _is_recaption_continuation(row):
                if job_status == "cancelled":
                    msg = "The remaining captions were cancelled before they started. Nothing else was captioned."
                else:
                    base = f"The job for the remaining captions ended without starting them ({job_error or job_status}). "
                    msg = base + ("Check its snapshot on the Versions page." if row.version_id else "Nothing else was captioned.")
                restored = dict(row.result or {})
                restored["rest_error"] = msg[:500]
                res = await s.execute(
                    update(ChatAction)
                    .where(*_is_this_jobs(row.id, job_id), ChatAction.status == "running")
                    .values(
                        status="done",
                        version_id=restored.get("trial_version_id"),
                        snapshot=restored.get("trial_snapshot"),
                        result=restored,
                        error=None,
                        updated_at=now,
                    )
                    .execution_options(synchronize_session=False)
                )
                total += res.rowcount or 0
            else:
                # A row confirmed before the setting existed has NULL here, and took a snapshot.
                took = row.snapshot is not False
                res = await s.execute(
                    update(ChatAction)
                    .where(*_is_this_jobs(row.id, job_id), ChatAction.status == "running")
                    .values(status="failed", error=errors[took][:500], updated_at=now)
                    .execution_options(synchronize_session=False)
                )
                total += res.rowcount or 0
        await s.commit()
        return total


class _Refused(Exception):
    """A refusal inside the job: the action fails with this message, nothing done."""


class _Stopped(Exception):
    """The user stopped the job before the action ran: the action fails with this
    message, nothing done, and the job ends `cancelled`."""


def _raise_if_stopped(job_id: str, *, snapshot: bool, early_msg: str = STOPPED_EARLY_MSG) -> None:
    from backend.workers.job_queue import job_queue

    if job_queue.cancel_requested(job_id):
        raise _Stopped(early_msg + (" The snapshot it took is kept." if snapshot else ""))


async def mark_interrupted() -> int:
    """At startup: an action left `running` by a crash or a forced stop becomes
    `failed` (or, for a recaption continuation that never started its rest job, returns
    to `done` with its trial record intact and `rest_error` recorded). Its job did not
    survive the restart, and the queue has no other way to say so. A snapshot it took
    is kept and still linked."""
    from backend.database import AsyncSessionLocal

    async with AsyncSessionLocal() as s:
        total = 0
        now = utcnow()
        # Handle running recaption continuations first so they return to `done` with the
        # trial intact and honest wording rather than being marked `failed`.
        cont_rows = (await s.execute(
            select(ChatAction).where(ChatAction.status == "running", ChatAction.action == "recaption")
        )).scalars().all()
        for row in cont_rows:
            if not _is_recaption_continuation(row):
                continue
            planned_snap = row.snapshot is not False
            if planned_snap and row.version_id is not None:
                msg = ("Crucible stopped while preparing the remaining captions. "
                       "The snapshot it took is kept on the Versions page; check it or try again.")
            elif planned_snap:
                msg = "Crucible stopped before the remaining captions started. Nothing else was captioned."
            else:
                started_at = (
                    await s.scalar(select(BackgroundJob.started_at).where(BackgroundJob.id == row.job_id))
                    if row.job_id else None
                )
                if row.job_id and started_at is None:
                    msg = "Crucible stopped before the remaining captions started. Nothing else was captioned."
                else:
                    msg = ("Crucible stopped while starting the remaining captions, and they took no snapshot. "
                           "Check what changed before trying again.")
            restored = dict(row.result or {})
            restored["rest_error"] = msg[:500]
            where_owner = (
                _is_this_jobs(row.id, row.job_id)
                if row.job_id is not None
                else (ChatAction.id == row.id, ChatAction.job_id.is_(None))
            )
            res = await s.execute(
                update(ChatAction)
                .where(*where_owner, ChatAction.status == "running")
                .values(
                    status="done",
                    version_id=restored.get("trial_version_id"),
                    snapshot=restored.get("trial_snapshot"),
                    result=restored,
                    error=None,
                    updated_at=now,
                )
                .execution_options(synchronize_session=False)
            )
            total += res.rowcount or 0

        # With no snapshot stored, an action that planned one had not started its work: the
        # snapshot's id is committed before `execute` runs. So there is no snapshot to send
        # the user to. One that planned none leaves no such mark, so it may have begun.
        # Its job's `started_at` is the mark instead: one still queued at the restart did
        # nothing. A job row pruned since (`job_id` NULL) may have started.
        planned = ChatAction.snapshot.is_not(False)
        unplanned = ChatAction.snapshot.is_(False)
        queued = ChatAction.job_id.in_(select(BackgroundJob.id).where(BackgroundJob.started_at.is_(None)))
        for taken, error in (
            (and_(planned, ChatAction.version_id.is_not(None)),
             "Crucible stopped before this action finished. Check its snapshot on the Versions page."),
            (and_(planned, ChatAction.version_id.is_(None)), INTERRUPTED_EARLY_MSG),
            (and_(unplanned, queued), INTERRUPTED_EARLY_MSG),
            (unplanned, INTERRUPTED_NO_SNAPSHOT_MSG),
        ):
            res = await s.execute(
                update(ChatAction).where(ChatAction.status == "running", taken)
                .values(status="failed", updated_at=now, error=error)
            )
            total += res.rowcount or 0
        await s.commit()
        return total
