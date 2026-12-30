"""Interactive action lifecycle: preview, confirm, reject, inline execution, and undo."""
from __future__ import annotations

import asyncio

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import utcnow
from backend.models import BackgroundJob, Chat, ChatAction, ChatMessage
from backend.schemas.chat import ActionConfirm, ChoiceOut
from backend.services import analyst_content_groups as content_group_actions
from backend.services.analyst_actions.contracts import (
    CHANGED_MSG,
    IN_FLIGHT_MSG,
    JOB_TYPE,
    SAMPLE_IDS,
    SNAPSHOT_CHANGED_MSG,
    Action,
    Scope,
    _cap,
    _facade_attr,
    _params,
    _parse_multi_choice,
    logger,
)
from backend.services.analyst_actions.jobs import (
    _claim,
    _gone_msg,
    _in_flight,
    _job,
    _snapshot_options,
    _snapshot_plan,
    _versioning_mode,
    _versioning_off_msg,
)
from backend.services.analyst_actions.parser import _resolve
from backend.services.analyst_actions.quality_actions import _one_scan
from backend.services.analyst_actions.registry import ACTIONS, action_title
from backend.services.dataset_busy import ensure_not_busy


async def preview(db: AsyncSession, chat: Chat, a: ChatAction) -> dict:
    """What confirming would do now, for the card. Changes nothing."""
    with _one_scan():
        return await _preview(db, chat, a)


async def _sample_ids(db: AsyncSession, dataset_id: str, action: Action, s: Scope, n: int) -> list[str]:
    """A pending card's thumbnails, without the full id list a preview would otherwise
    read every time any job ends (up to the id cap, for 12 pictures): every image of an
    image scope (at most `MAX_SCOPE_IMAGES`), else the first `SAMPLE_IDS` of the filter,
    shown even past the cap. An action with its own `scope_ids` (`move_to_rejects`,
    `check_captions`, `upscale`, `remove_label`, the caption edits) reads its own list,
    except on a finding scope whose `finding_sample_from_filter` keeps the `LIMIT` query."""
    if n <= 0:
        return []
    if s.kind == "images":
        return await action.ids(db, dataset_id, s)
    if action.scope_ids is None or (s.kind == "finding" and action.finding_sample_from_filter):
        from backend.services.image_filters import _ordered_ids_query

        q = _ordered_ids_query(_params(dataset_id, action._x(s))).limit(SAMPLE_IDS)
        return list((await db.execute(q)).scalars().all())
    return (await action.ids(db, dataset_id, s))[:SAMPLE_IDS] if n <= _cap() else []


async def _preview(db: AsyncSession, chat: Chat, a: ChatAction) -> dict:
    from backend.schemas.chat import ActionOut

    action = ACTIONS.get(a.action)
    mode = await _versioning_mode(db)
    s = await _resolve(db, chat, a) if action else None
    base = {"action": ActionOut.model_validate(a), "versioning_mode": mode,
            "undo": bool(action and action.undo),
            "changes_images": bool(action is None or action.changes_images)}
    if action is None or s is None:
        return {**base, "title": action_title(a.action, a.finding_id, a.count_at_proposal, Scope.from_row(a)),
                "count": 0, "stale": True,
                "snapshot": await _snapshot_plan(db, action) if action else True,
                "refusals": [_gone_msg(a)]}
    n = await action.count(db, chat.dataset_id, s)
    snapshot = await _snapshot_plan(db, action)
    choices = await action.choices_for(db, chat.dataset_id, s)
    # An action that asks has a plan per value of its choice (upscale) or unconditional
    # snapshot options (recaption): the card shows two buttons where there are two plans,
    # and the versioning refusal only when the one plan is a snapshot.
    plans = None
    snap_options = None
    asks_always = action.asks is True
    if isinstance(action.asks, tuple):
        key = action.asks[0]
        c = next((c for c in choices if c.key == key), None)
        plans = {o.value: await _snapshot_options(db, action, {key: o.value}) for o in c.options} if c else {}
    elif asks_always:
        snap_options = await _snapshot_options(db, action, None)
    refusals = []
    if snapshot and mode == "off" and plans is None and not asks_always:
        refusals.append(_versioning_off_msg(action))
    try:
        ensure_not_busy(chat.dataset_id)
    except HTTPException as e:
        refusals.append(e.detail)
    if action.queues_job and await _facade_attr("_in_flight", _in_flight)(db, chat.dataset_id, a):
        refusals.append(IN_FLIGHT_MSG)
    if s.kind != "threshold" and n > _cap():
        refusals.append(f"{n} images is more than one action can take ({_cap()}).")
    if s.kind == "content_groups":
        own_refusals = await action.refusals_for(db, chat.dataset_id, s)
        refusals += own_refusals
        if n == 0 and not own_refusals:
            refusals.append("Nothing in this update would change your current content groups.")
    elif s.kind == "threshold":
        refusals += await action.refusals_for(db, chat.dataset_id, s)
    elif n == 0:
        refusals.append("No images match any more, so there is nothing to do.")
    else:
        refusals += await action.refusals_for(db, chat.dataset_id, s)
    return {
        **base,
        "title": action.title_for(s, n),
        "count": n,
        # "Show images": a finding's or a filter's own spec (narrowed to eligible rows
        # where the action defines `preview_filter`); an image scope is shown by its
        # thumbnails, all of them (at most MAX_SCOPE_IMAGES).
        "filter_spec": action.preview_spec(s) if s.kind not in ("images", "content_groups", "threshold") else None,
        "sample_ids": await _sample_ids(db, chat.dataset_id, action, s, n),
        "scope_words": None if s.kind in ("finding", "threshold") else s.words(),
        "choices": choices,
        "detail": await action.detail_for(db, chat.dataset_id, s),
        "snapshot": snapshot,
        "snapshot_key": action.asks[0] if isinstance(action.asks, tuple) else None,
        "snapshot_asks": action.asks[1] if isinstance(action.asks, tuple) else None,
        "snapshot_plans": plans,
        "snapshot_asks_always": asks_always,
        "snapshot_options": snap_options,
        "snapshot_refusal": _versioning_off_msg(action) if (plans is not None or asks_always) and mode == "off" else None,
        "refusals": refusals,
    }


def _check_choice(choices: list[ChoiceOut], given: dict[str, str]) -> dict[str, str]:
    """The choice to store: every applicable key the card asked for, each value one the
    server offered, a missing one filled from its default. Anything else is a 422."""
    keys = {c.key for c in choices}
    extra = set(given) - keys
    if extra:
        raise HTTPException(422, f"This action takes no choice named {', '.join(sorted(extra))}.")
    by_key = {c.key: c for c in choices}
    out: dict[str, str] = {}
    for c in choices:
        if c.when_key is not None and c.when_value is not None:
            parent = by_key.get(c.when_key)
            parent_val = out.get(c.when_key)
            active_vals = _parse_multi_choice(parent_val) if (parent and parent.multiple) else (
                [parent_val] if parent_val is not None else []
            )
            if c.when_value not in active_vals:
                continue
        valid = [o.value for o in c.options]
        valid_set = set(valid)
        if c.multiple:
            raw = given.get(c.key, c.default)
            picked = _parse_multi_choice(raw)
            if not picked:
                raise HTTPException(422, f"Pick at least one value for {c.label}.")
            bad = [v for v in picked if v not in valid_set]
            if bad:
                raise HTTPException(422, f"{bad[0]!r} is not one of the choices for {c.label}.")
            picked_set = set(picked)
            out[c.key] = ",".join(v for v in valid if v in picked_set)
        else:
            value = given.get(c.key, c.default)
            if value is None:
                raise HTTPException(422, f"Pick a value for {c.label}.")
            if value not in valid_set:
                raise HTTPException(422, f"{value!r} is not one of the choices for {c.label}.")
            out[c.key] = value
    return out


async def _mark_stale(db: AsyncSession, action_id: int) -> None:
    await db.execute(
        update(ChatAction).where(ChatAction.id == action_id, ChatAction.status == "pending")
        .values(status="stale", updated_at=utcnow())
        .execution_options(synchronize_session=False)
    )
    await db.commit()


async def confirm(db: AsyncSession, chat: Chat, a: ChatAction, body: ActionConfirm) -> ChatAction:
    """Run a pending action, in this order: check the choice and the snapshot plan,
    refuse when the plan takes a snapshot and versioning is off, the dataset is busy or
    an earlier action like it is in flight, recount, claim the row, queue the job.
    Every refusal leaves the row `pending`, but a finding gone since makes it `stale`."""
    with _one_scan():
        return await _confirm(db, chat, a, body)


async def _confirm(db: AsyncSession, chat: Chat, a: ChatAction, body: ActionConfirm) -> ChatAction:
    from backend.workers.job_queue import job_queue

    if a.status != "pending":
        raise HTTPException(409, CHANGED_MSG)
    action = ACTIONS.get(a.action)
    f = await _resolve(db, chat, a) if action else None
    if action is None or f is None:
        await _mark_stale(db, a.id)
        raise HTTPException(409, _gone_msg(a).replace(", so there is nothing to do.", "; this suggestion is out of date."))
    if f.kind == "content_groups" and body.detail is not None:
        # Check pinned config fingerprint before `_check_choice` so a manual edit that
        # removed available choices answers 409 (stale preview) rather than 422.
        live_detail = await action.detail_for(db, chat.dataset_id, f)
        if body.detail != live_detail:
            raise HTTPException(409, "Your custom content groups changed since the card was shown. "
                                     "Check the updated preview and confirm again.")
    choice = _check_choice(await action.choices_for(db, chat.dataset_id, f), body.choice)
    # The plan the card showed, or none: an action never runs with or without a snapshot
    # the card did not say. Where the card asks, the user's button is the plan.
    options = await _snapshot_options(db, action, choice)
    if body.snapshot is None:
        if len(options) > 1:
            raise HTTPException(409, "Pick whether to take a snapshot first.")
        snapshot = options[0]
    elif body.snapshot not in options:
        raise HTTPException(409, SNAPSHOT_CHANGED_MSG)
    else:
        snapshot = body.snapshot
    if snapshot and await _versioning_mode(db) == "off":
        raise HTTPException(409, _versioning_off_msg(action))
    ensure_not_busy(chat.dataset_id)
    # Before the recount: the earlier action's job changes the count as it works, and
    # "the images changed" would send the user to confirm again into the same race.
    if action.queues_job and await _facade_attr("_in_flight", _in_flight)(db, chat.dataset_id, a):
        raise HTTPException(409, IN_FLIGHT_MSG)
    n = await action.count(db, chat.dataset_id, f)
    if f.kind == "content_groups":
        own = await action.refusals_for(db, chat.dataset_id, f)
        if own:
            raise HTTPException(409, own[0])
        if n == 0:
            raise HTTPException(409, "Nothing in this update would change your current content groups.")
    elif f.kind == "threshold":
        own = await action.refusals_for(db, chat.dataset_id, f)
        if own:
            raise HTTPException(409, own[0])
    elif n == 0:
        await _mark_stale(db, a.id)
        raise HTTPException(409, "No images match any more, so there is nothing to do.")
    if f.kind != "threshold" and n > _cap():
        raise HTTPException(409, f"{n} images is more than one action can take ({_cap()}).")
    if n != body.expected_count:
        raise HTTPException(409, f"The images changed since the card was shown: {n} now, not "
                                 f"{body.expected_count}. Check them and confirm again.")
    if f.kind not in ("content_groups", "threshold"):
        own = await action.refusals_for(db, chat.dataset_id, f)
        if own:
            raise HTTPException(409, own[0])
    # What the card showed, pinned in the job: the job refuses to run anything else.
    detail = await action.detail_for(db, chat.dataset_id, f)
    if body.detail is not None and body.detail != detail:
        raise HTTPException(409, "What this action would run has changed since the card was shown. "
                                 "Check it and confirm again.")
    await _claim(db, a, "pending", "running")
    a.choice = choice or None
    a.snapshot = snapshot
    title = action.title_for(f, n)
    if action.inline:
        return await _run_inline(db, chat, a, action, f, choice, detail)
    job = BackgroundJob(
        job_type=JOB_TYPE, label=(body.label or f"Analyst: {title}")[:200], dataset_id=chat.dataset_id,
        total_items=n,
        config={"action_id": a.id, "chat_id": chat.id, "action": a.action, "finding_id": a.finding_id,
                "scope_kind": a.scope_kind, "choice": choice, "detail": detail, "snapshot": snapshot},
    )
    db.add(job)
    await db.flush()
    a.job_id = job.id
    await db.commit()
    await job_queue.enqueue(job, _job(a.id, title, snapshot=snapshot))
    return a


async def reject(db: AsyncSession, a: ChatAction) -> ChatAction:
    await _claim(db, a, "pending", "rejected")
    await db.commit()
    return a


def _owned_action_where(action_id: int, message_id: int, chat_id: str, expected_status: str):
    """PM-039 guard for updates after a `committed_claim`: SQLite can reuse a freed
    `chat_actions.id` if a chat is deleted mid-flight, so gate every post-claim update
    on `(id, message_id, chat_id, status)` (`chat_id` is a UUID and never reused)."""
    return (
        ChatAction.id == action_id,
        ChatAction.message_id == message_id,
        ChatAction.message_id.in_(select(ChatMessage.id).where(ChatMessage.chat_id == chat_id)),
        ChatAction.status == expected_status,
    )


async def _run_inline(db: AsyncSession, chat: Chat, a: ChatAction, action: Action, s: Scope,
                      choice: dict, detail: dict) -> ChatAction:
    """An `inline` action, inside confirm's request (batch D, ruling 3): the claim, the
    work and its `chat_action_changes` rows, and the outcome commit together, so a
    failure leaves the card pending with nothing done. No job and no snapshot: its
    `undo` is the way back.

    Caption sidecars (batch E) are written last, after every row is staged, so only the
    commit stands between the files and the rows that describe them, the order the Bulk
    Edit route keeps; a failed write rolls the rows back with the card pending, and the
    files already written go back to what they held (`_put_back`)."""
    outcome = None
    writing = False
    action_id = a.id
    message_id = a.message_id
    chat_id = chat.id
    committed_claim = s.kind == "content_groups"
    try:
        ids = await action.ids(db, chat.dataset_id, s)
        if not ids and s.kind not in ("content_groups", "threshold"):
            raise HTTPException(409, "No images match any more, so there is nothing to do.")
        if committed_claim:
            # Release SQLite's write lock before `execute` acquires
            # `content_groups_service.dataset_lock` or runs CLIP encoding (avoids AB-BA
            # deadlock with concurrent modal writes and long DB write-lock holds).
            await db.commit()
        outcome = await action.execute(db, chat.dataset_id, action._x(s), ids, choice, action_id=action_id,
                                       confirmed=detail)
        if outcome.status == "failed":
            if committed_claim:
                # Failed before mutating content_custom_configs: revert owned claim to pending.
                await db.execute(
                    update(ChatAction)
                    .where(*_owned_action_where(action_id, message_id, chat_id, "running"))
                    .values(status="pending", choice=None, snapshot=None, updated_at=utcnow())
                    .execution_options(synchronize_session=False)
                )
                await db.commit()
            raise HTTPException(409, outcome.error or "The action could not run.")
        if committed_claim:
            res = await db.execute(
                update(ChatAction)
                .where(*_owned_action_where(action_id, message_id, chat_id, "running"))
                .values(status=outcome.status, result=outcome.result or None, error=outcome.error,
                        updated_at=utcnow())
                .execution_options(synchronize_session=False)
            )
            if res.rowcount != 1:
                await db.rollback()
                raise HTTPException(404, "This chat or action was deleted while the action was running.")
            for ch in outcome.changes:
                db.add(ch)
        else:
            for ch in outcome.changes:
                db.add(ch)
            await db.execute(
                update(ChatAction).where(ChatAction.id == action_id)
                .values(status=outcome.status, result=outcome.result or None, error=outcome.error,
                        updated_at=utcnow())
                .execution_options(synchronize_session=False)
            )
        await db.flush()
        if outcome.sidecars:
            from backend.services.caption_service import _write_sidecars_async

            writing = True
            await _write_sidecars_async(outcome.sidecars)
        await db.commit()
    except BaseException as exc:
        await db.rollback()
        if writing and outcome is not None:
            await _put_back(outcome.sidecars_before)
        if committed_claim:
            # Never leave an inline action wedged at `running` after an error or disconnect.
            # On HTTPException (before mutation) or CancelledError (after `execute` handled
            # any save-first partial commit), revert `running -> pending`; on unexpected
            # runtime errors, mark `failed`.
            async def _cleanup_claim(err: BaseException) -> None:
                try:
                    if isinstance(err, (HTTPException, asyncio.CancelledError)):
                        await db.execute(
                            update(ChatAction)
                            .where(*_owned_action_where(action_id, message_id, chat_id, "running"))
                            .values(status="pending", choice=None, snapshot=None, updated_at=utcnow())
                            .execution_options(synchronize_session=False)
                        )
                    else:
                        msg = str(err) or type(err).__name__
                        await db.execute(
                            update(ChatAction)
                            .where(*_owned_action_where(action_id, message_id, chat_id, "running"))
                            .values(status="failed", error=msg[:500], updated_at=utcnow())
                            .execution_options(synchronize_session=False)
                        )
                    await db.commit()
                except Exception:
                    await db.rollback()

            try:
                await asyncio.shield(_cleanup_claim(exc))
            except BaseException:
                pass
        raise
    if committed_claim:
        await db.refresh(a)
    else:
        a.status, a.result, a.error = outcome.status, outcome.result or None, outcome.error
    await _after_inline(db, chat, action)
    return a


async def _after_inline(db: AsyncSession, chat: Chat, action: Action) -> None:
    """After an inline action's or its Undo's commit: a caption edit moves caption stats
    and a subfolder move changes subfolder/reject-flag stats (via `Dataset.updated_at`),
    so refresh them. `refresh_stats` commits on its own, and the edit is already
    committed, so a failure here is logged and never changes the outcome (CLAUDE.md,
    nothing fallible before the commit)."""
    if action.invalidates not in ("captions", "subfolders"):
        return
    from backend.services.dataset_service import refresh_stats

    try:
        await refresh_stats(db, chat.dataset_id)
    except Exception:
        await db.rollback()
        logger.exception("Refreshing the stats after analyst action %s failed", action.name)


async def _put_back(pairs: list[tuple[str, str]]) -> None:
    """Best effort, after a failed write or commit: rewrite each sidecar with what it held
    before, so none is left ahead of the row that rolled back. A failure here is logged;
    the row is the record, and a rescan would otherwise read the edit back in."""
    if not pairs:
        return
    from backend.services.caption_service import _write_sidecars_async

    try:
        await _write_sidecars_async(pairs)
    except Exception:
        logger.exception("Putting back %d caption sidecars after a failed action failed", len(pairs))


async def undo(db: AsyncSession, chat: Chat, a: ChatAction) -> ChatAction:
    """Back to pending, from rejected. Or, for an action with its own `undo` (the label
    actions), from done to undone: it reverses exactly what `chat_action_changes`
    recorded, claimed with a conditional UPDATE so it runs once, and commits with it.
    Any other action that ran has no undo here: its snapshot on the Versions page is the
    undo, where it took one."""
    action = ACTIONS.get(a.action)
    if a.status in ("done", "partial") and action is not None and action.undo is not None:
        ensure_not_busy(chat.dataset_id)
        action_id = a.id
        message_id = a.message_id
        chat_id = chat.id
        dataset_id = chat.dataset_id
        prev_status = a.status
        prev_result = dict(a.result or {})
        await _claim(db, a, prev_status, "undone")
        committed_claim = a.scope_kind == "content_groups"
        if committed_claim:
            # Release SQLite's write lock before `undo` acquires `dataset_lock` or runs
            # regrouping. `analyst_content_groups.undo` raises `HTTPException` only before
            # mutating `content_custom_configs`, and catches Step 2 errors into a summary.
            await db.commit()
        writing, before = False, None
        try:
            undone = dict(await action.undo(db, chat, a))
            sidecars = undone.pop("_sidecars", None)
            before = undone.pop("_sidecars_before", None)
            result = {**prev_result, **undone}
            if committed_claim:
                res = await db.execute(
                    update(ChatAction)
                    .where(*_owned_action_where(action_id, message_id, chat_id, "undone"))
                    .values(result=result, updated_at=utcnow())
                    .execution_options(synchronize_session=False)
                )
                if res.rowcount != 1:
                    await db.rollback()
                    raise HTTPException(404, "This chat or action was deleted while Undo was running.")
            else:
                await db.execute(
                    update(ChatAction).where(ChatAction.id == action_id)
                    .values(result=result, updated_at=utcnow()).execution_options(synchronize_session=False)
                )
            await db.flush()
            if sidecars:
                from backend.services.caption_service import _write_sidecars_async

                writing = True
                await _write_sidecars_async(sidecars)
            await db.commit()
        except BaseException as exc:
            await db.rollback()
            if committed_claim:
                # Revert `undone -> prev_status` whenever Step 1 did not mutate
                # `content_custom_configs` (all 409 refusals, or a CancelledError/error
                # before Step 1 ran such as waiting on `dataset_lock`).
                async def _cleanup_undo(err: BaseException) -> None:
                    try:
                        is_404 = isinstance(err, HTTPException) and err.status_code == 404
                        should_revert = isinstance(err, HTTPException) and not is_404
                        if not should_revert and not is_404:
                            after_fp = prev_result.get("after_fingerprint")
                            if after_fp:
                                from backend.models import ContentCustomConfig

                                live_cfg = (await db.execute(
                                    select(ContentCustomConfig)
                                    .where(ContentCustomConfig.dataset_id == dataset_id)
                                    .execution_options(populate_existing=True)
                                )).scalar_one_or_none()
                                should_revert = content_group_actions.config_fingerprint(live_cfg) == after_fp
                        if should_revert:
                            await db.execute(
                                update(ChatAction)
                                .where(*_owned_action_where(action_id, message_id, chat_id, "undone"))
                                .values(status=prev_status, updated_at=utcnow())
                                .execution_options(synchronize_session=False)
                            )
                            await db.commit()
                        elif not is_404:
                            # Step 1 already restored config before a cancel/error in Step 2:
                            # persist a clear fallback `undo_summary` on the undone row.
                            fallback = {
                                **prev_result,
                                "undo_summary": "Reverted the saved custom content-group changes, "
                                                "but Undo was interrupted before restoring the active grouping.",
                                "undo_restored_grouping": False,
                            }
                            await db.execute(
                                update(ChatAction)
                                .where(*_owned_action_where(action_id, message_id, chat_id, "undone"))
                                .values(result=fallback, updated_at=utcnow())
                                .execution_options(synchronize_session=False)
                            )
                            await db.commit()
                    except Exception:
                        await db.rollback()

                try:
                    await asyncio.shield(_cleanup_undo(exc))
                except BaseException:
                    pass
            if writing:
                await _put_back(before or [])
            raise
        if committed_claim:
            await db.refresh(a)
        else:
            a.status, a.result = "undone", result
        await _after_inline(db, chat, action)
        return a
    if a.status != "rejected":
        raise HTTPException(409, "Only a rejected action can go back to pending. "
                                 "Restore the action's snapshot on the Versions page to undo one that ran, "
                                 "if it took one.")
    await _claim(db, a, "rejected", "pending")
    await db.commit()
    return a
