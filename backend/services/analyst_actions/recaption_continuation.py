"""Recaption trial continuation (Decision 25 Step 12)."""
from __future__ import annotations

import asyncio

from fastapi import HTTPException
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import utcnow
from backend.models import BackgroundJob, Chat, ChatAction, ChatMessage
from backend.schemas.chat import ActionContinue
from backend.services import analyst_recaption as recaption_actions
from backend.services.analyst_actions.contracts import (
    CHANGED_MSG,
    CONTINUE_STOPPED_EARLY_MSG,
    CONTINUE_STOPPED_MSG,
    CONTINUE_STOPPED_NO_SNAPSHOT_MSG,
    IN_FLIGHT_MSG,
    JOB_TYPE,
    SNAPSHOT_CHANGED_MSG,
    Outcome,
    _cap,
    _facade_attr,
    _ids_key,
    _plural,
)
from backend.services.analyst_actions.jobs import (
    _claim,
    _end,
    _in_flight,
    _is_this_jobs,
    _raise_if_stopped,
    _Refused,
    _revert_continue_recaption,
    _snapshot_options,
    _Stopped,
    _versioning_mode,
    _versioning_off_msg,
)
from backend.services.analyst_actions.parser import _resolve
from backend.services.analyst_actions.registry import ACTIONS
from backend.services.dataset_busy import busy, ensure_not_busy


async def _resolve_trial_settings(
    db: AsyncSession,
    result: dict,
    trial_job: BackgroundJob | None,
    model_value: str,
    prompt: str,
    exp_style: str | None,
) -> dict:
    """Return the captioning settings the trial used, stored on `result` (falling back
    to the trial job's config for legacy rows, then live setup)."""
    from backend.services import caption_setup

    stored = result.get("trial_settings")
    if isinstance(stored, dict):
        return recaption_actions.trial_settings_from_fields(stored)
    if trial_job is not None and isinstance(trial_job.config, dict):
        return recaption_actions.trial_settings_from_fields(trial_job.config)
    setup = await caption_setup.read_setup(db)
    return recaption_actions.trial_settings_from_fields(
        recaption_actions.build_request_fields(setup, model_value, prompt, exp_style)
    )


async def _recaption_continue_state(db: AsyncSession, chat: Chat, a: ChatAction) -> dict:
    """Compute live trial samples, remaining scope ids, pinned detail, snapshot plans,
    and refusals for continuing a `recaption` 5-image trial onto the rest of its scope."""
    from backend.services import caption_setup

    if a.action != "recaption":
        raise HTTPException(409, "Only a recaption trial can be continued.")
    result = dict(a.result or {})
    if not result.get("trial"):
        raise HTTPException(409, "This recaption action was not a trial.")
    action = ACTIONS["recaption"]
    trial_ids = [str(i) for i in (result.get("trial_ids") or []) if i]
    trial_job_id = result.get("caption_job_id")
    trial_job: BackgroundJob | None = None
    trial_job_status: str | None = None
    if isinstance(trial_job_id, str) and trial_job_id:
        trial_job = await db.get(BackgroundJob, trial_job_id)
        if trial_job is not None:
            trial_job_status = trial_job.status
    since = recaption_actions.parse_trial_started_at(result.get("trial_started_at"))
    if since is None and trial_job is not None:
        since = recaption_actions.parse_trial_started_at(trial_job.created_at)

    trial_samples = await recaption_actions.load_trial_samples(db, chat.dataset_id, trial_ids, since=since)
    done_trial_ids = {sample["id"] for sample in trial_samples if sample["captioned"]}
    s = await _resolve(db, chat, a)
    if s is not None:
        all_ids = await action.ids(db, chat.dataset_id, s)
        remaining_ids = [i for i in all_ids if i not in done_trial_ids]
    else:
        remaining_ids = []

    model_value = str(result.get("model_value") or (a.choice or {}).get("model") or "")
    # Pass `setup=None` and `pinned_model=model_value` so `providers_key` and model
    # availability reflect live provider settings/warnings without drifting when the
    # user changes `selectedModel` on the Captioning page.
    prompt_options = await recaption_actions.prompt_model_options(db, None, pinned_model=model_value)
    picked = next((o for o in prompt_options if o.value == model_value), None)
    model_label = picked.label if picked is not None else str(result.get("model") or model_value)
    model_warning = (
        caption_setup.provider_warning(picked.is_remote, picked.is_billed, picked.host)
        if picked is not None else None
    )
    prompt = recaption_actions.prompt_of(s) if s is not None else str((a.scope_refs or {}).get("prompt") or "")
    exp_style = (
        recaption_actions.explicit_style_of(s)
        if s is not None else ((a.scope_refs or {}).get("style") or None)
    )
    trial_settings = await _resolve_trial_settings(db, result, trial_job, model_value, prompt, exp_style)
    detail = {
        "prompt": prompt,
        "style": trial_settings["style"],
        "trial_settings": trial_settings,
        "providers_key": caption_setup.providers_key(prompt_options),
        "model_value": model_value,
        "scope_key": _ids_key(remaining_ids),
    }

    mode = await _versioning_mode(db)
    snap_opts = await _snapshot_options(db, action, None)
    refusals: list[str] = []
    if result.get("rest_job_id"):
        refusals.append("The remaining images were already queued.")
    elif a.status != "done":
        refusals.append("This recaption trial is not ready to continue.")
    if trial_job_status in ("pending", "running"):
        refusals.append(
            f"Wait for the {recaption_actions.RECAPTION_TRIAL_SIZE}-image trial to finish before running the rest."
        )
    if s is None or not remaining_ids:
        refusals.append("No remaining images match any more, so there is nothing left to recaption.")
    elif len(remaining_ids) > _cap():
        refusals.append(f"{len(remaining_ids)} images is more than one action can take ({_cap()}).")
    if picked is None:
        refusals.append(
            "The model picked for the trial is no longer offered (Ollama stopped, or the provider changed). "
            "Ask again."
        )
    try:
        ensure_not_busy(chat.dataset_id)
    except HTTPException as e:
        refusals.append(e.detail)
    if await _facade_attr("_in_flight", _in_flight)(db, chat.dataset_id, a):
        refusals.append(IN_FLIGHT_MSG)

    return {
        "result": result,
        "scope": s,
        "trial_ids": trial_ids,
        "trial_started_at": since.isoformat() if since is not None else None,
        "trial_settings": trial_settings,
        "remaining_ids": remaining_ids,
        "picked": picked,
        "model_value": model_value,
        "model_label": model_label,
        "model_warning": model_warning,
        "detail": detail,
        "trial_samples": trial_samples,
        "trial_job_status": trial_job_status,
        "versioning_mode": mode,
        "snapshot": snap_opts[0],
        "snapshot_options": snap_opts,
        "snapshot_refusal": _versioning_off_msg(action) if mode == "off" else None,
        "refusals": refusals,
    }


async def continue_recaption_preview(db: AsyncSession, chat: Chat, a: ChatAction) -> dict:
    """Read-only preview for continuing a `recaption` 5-image trial."""
    st = await _recaption_continue_state(db, chat, a)
    return {
        "trial_samples": st["trial_samples"],
        "remaining_count": len(st["remaining_ids"]),
        "model_label": st["model_label"],
        "model_warning": st["model_warning"],
        "detail": st["detail"],
        "versioning_mode": st["versioning_mode"],
        "snapshot": st["snapshot"],
        "snapshot_asks_always": True,
        "snapshot_options": st["snapshot_options"],
        "snapshot_refusal": st["snapshot_refusal"],
        "refusals": st["refusals"],
        "trial_job_status": st["trial_job_status"],
    }


async def continue_recaption(db: AsyncSession, chat: Chat, a: ChatAction, body: ActionContinue) -> ChatAction:
    """Queue the remaining images of a completed `recaption` 5-image trial inside a new
    `analyst_action` job (claiming `done -> running` atomically so double clicks cannot
    queue two full runs)."""
    from backend.workers.job_queue import job_queue

    st = await _recaption_continue_state(db, chat, a)
    result = st["result"]
    if result.get("rest_job_id"):
        raise HTTPException(409, "The remaining images were already queued.")
    if a.status != "done":
        raise HTTPException(409, CHANGED_MSG)
    if st["trial_job_status"] in ("pending", "running"):
        raise HTTPException(
            409,
            f"Wait for the {recaption_actions.RECAPTION_TRIAL_SIZE}-image trial to finish before running the rest.",
        )

    options = st["snapshot_options"]
    if body.snapshot is None:
        if len(options) > 1:
            raise HTTPException(409, "Pick whether to take a snapshot first.")
        snapshot = options[0]
    elif body.snapshot not in options:
        raise HTTPException(409, SNAPSHOT_CHANGED_MSG)
    else:
        snapshot = body.snapshot
    if snapshot and st["versioning_mode"] == "off":
        raise HTTPException(409, _versioning_off_msg(ACTIONS["recaption"]))
    ensure_not_busy(chat.dataset_id)
    if await _facade_attr("_in_flight", _in_flight)(db, chat.dataset_id, a):
        raise HTTPException(409, IN_FLIGHT_MSG)

    remaining_ids: list[str] = st["remaining_ids"]
    if st["scope"] is None or not remaining_ids:
        raise HTTPException(409, "No remaining images match any more, so there is nothing left to recaption.")
    if len(remaining_ids) > _cap():
        raise HTTPException(409, f"{len(remaining_ids)} images is more than one action can take ({_cap()}).")
    if len(remaining_ids) != body.expected_count:
        raise HTTPException(
            409,
            f"The remaining images changed since the card was shown: {len(remaining_ids)} now, not "
            f"{body.expected_count}. Check them and try again.",
        )
    if st["picked"] is None:
        raise HTTPException(
            409,
            "The model picked for the trial is no longer offered (Ollama stopped, or the provider changed). "
            "Ask again.",
        )
    if body.detail is not None and body.detail != st["detail"]:
        raise HTTPException(
            409,
            "A provider's settings or the remaining images changed since the card was shown. "
            "Check it and try again.",
        )

    await _claim(db, a, "done", "running")
    merged_result = dict(result)
    if "trial_version_id" not in merged_result:
        merged_result["trial_version_id"] = a.version_id
    if "trial_snapshot" not in merged_result:
        merged_result["trial_snapshot"] = a.snapshot
    if st["trial_started_at"] and "trial_started_at" not in merged_result:
        merged_result["trial_started_at"] = st["trial_started_at"]
    if "trial_settings" not in merged_result:
        merged_result["trial_settings"] = st["trial_settings"]
    merged_result.pop("rest_error", None)
    a.result = merged_result
    a.error = None
    # Clear `version_id` before the continuation snapshot runs so `mark_interrupted` knows
    # accurately whether the continuation snapshot was created before any crash.
    a.version_id = None
    a.snapshot = snapshot

    n = len(remaining_ids)
    title = f"Recaption remaining {_plural(n)}"
    job = BackgroundJob(
        job_type=JOB_TYPE,
        label=(body.label or f"Analyst: {title}")[:200],
        dataset_id=chat.dataset_id,
        total_items=n,
        config={
            "action_id": a.id,
            "chat_id": chat.id,
            "action": a.action,
            "scope_kind": a.scope_kind,
            "continue_recaption": True,
            "trial_ids": st["trial_ids"],
            "model_value": st["model_value"],
            "detail": st["detail"],
            "snapshot": snapshot,
        },
    )
    db.add(job)
    await db.flush()
    a.job_id = job.id
    await db.commit()
    await job_queue.enqueue(job, _job_continue_recaption(a.id, title, snapshot=snapshot))
    return a


def _job_continue_recaption(action_id: int, title: str, *, snapshot: bool = True):
    async def _run(job_id: str) -> None:
        try:
            outcome = await _attempt_continue_recaption(action_id, title, job_id, snapshot)
        except (HTTPException, _Refused) as e:
            message = str(e.detail) if isinstance(e, HTTPException) else str(e)
            await _revert_continue_recaption(action_id, job_id, message)
            raise RuntimeError(message) from e
        except _Stopped as e:
            await _revert_continue_recaption(action_id, job_id, str(e))
            raise asyncio.CancelledError() from e
        except BaseException as e:
            stopped = CONTINUE_STOPPED_MSG if snapshot else CONTINUE_STOPPED_NO_SNAPSHOT_MSG
            message = stopped if isinstance(e, asyncio.CancelledError) else (str(e) or type(e).__name__)
            await asyncio.shield(_revert_continue_recaption(action_id, job_id, message))
            raise
        if outcome is None:
            return
        if outcome.status == "failed":
            msg = outcome.error or "The remaining captions could not start."
            await _revert_continue_recaption(action_id, job_id, msg)
            raise RuntimeError(msg)
        await _end(action_id, job_id, outcome.status, result=outcome.result, error=outcome.error)

    return _run


async def _attempt_continue_recaption(
    action_id: int, title: str, job_id: str, snapshot: bool,
) -> Outcome | None:
    """Run the continuation `analyst_action` job: optional snapshot inside `busy`, then
    verify pinned scope/providers and queue `start_caption_job` on `remaining_ids` using
    the trial's stored settings."""
    from backend.database import AsyncSessionLocal
    from backend.routers.captioning import CaptionJobRequest, start_caption_job
    from backend.services import caption_setup, version_service

    async with AsyncSessionLocal() as s:
        a = await s.get(ChatAction, action_id)
        if a is None or a.status != "running" or a.job_id != job_id:
            return None
        msg = await s.get(ChatMessage, a.message_id)
        chat = await s.get(Chat, msg.chat_id) if msg is not None else None
        if chat is None:
            return None
        dataset_id = chat.dataset_id
        prev_result = dict(a.result or {})
        job = await s.get(BackgroundJob, job_id)
        config = (job.config or {}) if job is not None else {}
        confirmed = dict(config.get("detail") or {})
        trial_ids = [str(i) for i in (config.get("trial_ids") or prev_result.get("trial_ids") or []) if i]
        model_value = str(config.get("model_value") or prev_result.get("model_value") or "")
        action = ACTIONS["recaption"]

        trial_job_id = prev_result.get("caption_job_id")
        trial_job = (
            await s.get(BackgroundJob, trial_job_id)
            if isinstance(trial_job_id, str) and trial_job_id else None
        )
        since = recaption_actions.parse_trial_started_at(prev_result.get("trial_started_at"))
        if since is None and trial_job is not None:
            since = recaption_actions.parse_trial_started_at(trial_job.created_at)

        if snapshot and await _versioning_mode(s) == "off":
            raise _Refused("Versioning was turned off before the remaining captions ran. Nothing else was captioned. "
                           "Turn it back on and try again.")
        f = await _resolve(s, chat, a)
        if f is None:
            return Outcome("failed", error="The scope is gone by the time the remaining run started. "
                                           "Nothing else was captioned.")
        if await _facade_attr("_in_flight", _in_flight)(s, dataset_id, a, handed_on_only=True):
            raise _Refused("An earlier recaption action still has a job running on these images. "
                           "Nothing else was captioned.")
        _raise_if_stopped(job_id, snapshot=False, early_msg=CONTINUE_STOPPED_EARLY_MSG)
        async with busy(dataset_id, "analyst action"):
            if not snapshot:
                alive = await s.execute(
                    update(ChatAction).where(*_is_this_jobs(action_id, job_id)).values(updated_at=utcnow())
                    .execution_options(synchronize_session=False)
                )
                await s.commit()
                if alive.rowcount != 1:
                    return None
                all_ids = await action.ids(s, dataset_id, f)
            else:
                try:
                    version = await version_service.create_snapshot(
                        s, dataset_id, name=None,
                        description=f"Taken by the analyst before: {title}.",
                        job_id=job_id, source="analyst_action", require_complete=True,
                    )
                except version_service.SnapshotIncomplete as e:
                    raise _Refused(f"The snapshot could not save every file ({e}). Nothing else was captioned.") from e
                stored = await s.execute(
                    update(ChatAction).where(*_is_this_jobs(action_id, job_id)).values(version_id=version.id)
                    .execution_options(synchronize_session=False)
                )
                await s.commit()
                if stored.rowcount != 1:
                    return None
                a.version_id = version.id
                all_ids = await action.ids(s, dataset_id, f)
            done_trial_ids = set(await recaption_actions.trial_succeeded_ids(s, dataset_id, trial_ids, since))
            remaining_ids = [i for i in all_ids if i not in done_trial_ids]

        _raise_if_stopped(job_id, snapshot=snapshot, early_msg=CONTINUE_STOPPED_EARLY_MSG)
        if not remaining_ids:
            return Outcome("failed", error="No remaining images were left to recaption. Nothing else was captioned.")
        if confirmed.get("scope_key") not in (None, _ids_key(remaining_ids)):
            raise _Refused("The remaining images changed between confirming and the job running. "
                           "Nothing else was captioned; try again.")
        if len(remaining_ids) > _cap():
            raise _Refused(f"{len(remaining_ids)} images is more than one action can take ({_cap()}). "
                           "Nothing else was captioned.")

        prompt_options = await recaption_actions.prompt_model_options(s, None, pinned_model=model_value)
        options = {o.value: o for o in prompt_options}
        prompt = recaption_actions.prompt_of(f)
        exp_style = recaption_actions.explicit_style_of(f)
        trial_settings = await _resolve_trial_settings(s, prev_result, trial_job, model_value, prompt, exp_style)
        if (
            trial_settings != confirmed.get("trial_settings")
            or caption_setup.providers_key(prompt_options) != confirmed.get("providers_key")
            or prompt != confirmed.get("prompt")
            or trial_settings["style"] != confirmed.get("style")
        ):
            return Outcome("failed", error="A provider's settings changed after you pressed Run the rest. "
                                           "Nothing else was captioned; review the card and try again.")
        if not model_value or model_value not in options:
            return Outcome("failed", error="The model picked for the trial is no longer offered. "
                                           "Nothing else was captioned; try again.")

        fields = recaption_actions.request_fields_from_trial(trial_settings, model_value, prompt)
        body = CaptionJobRequest(
            dataset_id=dataset_id,
            image_ids=remaining_ids,
            label=f"Recaption rest ({_plural(len(remaining_ids))})",
            **fields,
        )
        res = await start_caption_job(
            s, body, label_prefix="Analyst: ", extra_config={"analyst_action_id": action_id}
        )
        if res.get("job_id") is None:
            return Outcome("failed", error="None of the remaining images was left to recaption.")
        done_result = {
            **prev_result,
            "rest_job_id": res["job_id"],
            "rest_images": len(remaining_ids),
            "remaining_count": 0,
        }
        done_result.pop("rest_error", None)
        return Outcome("done", result=done_result)
