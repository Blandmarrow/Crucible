"""Plan-and-Run action execution helpers (M13 Phase 4, Decision 27)."""
from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import Chat, ChatAction
from backend.services.analyst_actions.contracts import _cap
from backend.services.analyst_actions.lifecycle import _run_inline
from backend.services.analyst_actions.parser import _scope_from
from backend.services.analyst_actions.registry import ACTIONS
from backend.services.analyst_actions.threshold_actions import _parse_threshold_spec

PLAN_TIER1_ACTIONS: frozenset[str] = frozenset({
    "add_label",
    "remove_label",
    "move_to_folder",
    "replace_text",
    "add_trigger_word",
    "remove_trigger_word",
    "merge_tags",
    "set_threshold",
})


async def start_plan_score_job(
    db: AsyncSession,
    dataset_id: str,
    *,
    checks: list[str],
    aesthetic_model: str = "laion",
    only_unscored: bool = True,
    image_ids: list[str] | None = None,
    extra_config: dict | None = None,
    label_prefix: str = "Plan: ",
) -> dict:
    """Queue a quality scoring job on behalf of an `AnalystPlan` `ensure_scores` step.

    Lives here so `analyst_plan_service.py` stays free of `backend.routers` imports
    (`test_router_import_guard.py`). Never passes `image_ids=[]` (which widens to the
    whole dataset in `start_score_job`).
    """
    from backend.routers.quality import ScoreRequest, start_score_job

    if image_ids is not None and len(image_ids) == 0:
        return {"job_id": None, "message": "Nothing left to score"}
    body = ScoreRequest(
        dataset_id=dataset_id,
        image_ids=image_ids if image_ids else None,
        only_unscored=only_unscored,
        run_technical="technical" in checks,
        run_aesthetic="aesthetic" in checks,
        aesthetic_model=aesthetic_model,
        run_watermark="watermark" in checks,
        run_nsfw="nsfw" in checks,
        run_embeddings="embeddings" in checks,
        run_dino="dino" in checks,
    )
    return await start_score_job(
        db,
        body,
        label_prefix=label_prefix,
        extra_config=extra_config,
    )


async def execute_plan_tier1_action(
    db: AsyncSession,
    chat: Chat,
    message_id: int,
    *,
    action_name: str,
    scope_kind: str,
    filter_number: int | None = None,
    arg: str | None = None,
    arg2: str | None = None,
    pre_plan_version_id: str | None = None,
) -> ChatAction:
    """Execute one opt-in Tier 1 inline undoable action on behalf of an approved
    `AnalystPlan` step (Decision 27).

    Creates a real `ChatAction` row linked to `message_id`, runs it through the exact
    same `_run_inline` + `ChatActionChange` path as interactive confirmation so standard
    per-step chat Undo works identically, and returns the committed `ChatAction` row.
    """
    if action_name not in PLAN_TIER1_ACTIONS:
        raise HTTPException(
            409,
            f"Action {action_name!r} is not an allowed Tier 1 plan action.",
        )
    action = ACTIONS.get(action_name)
    if action is None or not action.inline or action.undo is None:
        raise HTTPException(409, f"Action {action_name!r} is not available for inline plan execution.")

    # Clean arguments using the action's own cleaner before building the Scope.
    cleaned_arg = arg
    cleaned_arg2 = arg2
    if action_name == "set_threshold":
        setting_key, _val, formatted_val = _parse_threshold_spec(arg or "", str(arg2 if arg2 is not None else ""))
        if setting_key is None:
            raise HTTPException(400, f"Invalid threshold setting: {formatted_val}")
        cleaned_arg, cleaned_arg2 = setting_key, formatted_val
        scope_kind = "threshold"
    elif action.clean_args is not None:
        cleaned_pair = await action.clean_args(db, arg or "", arg2)
        if cleaned_pair is None:
            raise HTTPException(400, f"Invalid arguments for {action_name}.")
        cleaned_arg, cleaned_arg2 = cleaned_pair
    elif action.clean_arg is not None:
        cleaned_one = await action.clean_arg(db, arg or "")
        if cleaned_one is None:
            raise HTTPException(400, f"Invalid argument for {action_name}.")
        cleaned_arg = cleaned_one

    if scope_kind not in action.scopes:
        raise HTTPException(400, f"{action_name} does not support scope {scope_kind!r}.")

    numbers = [filter_number] if scope_kind == "filter" and filter_number is not None else []
    scope = await _scope_from(
        db,
        chat.id,
        chat.dataset_id,
        scope_kind,
        None,
        numbers,
        cleaned_arg,
        {},
        cleaned_arg2,
    )
    if scope is None:
        raise HTTPException(409, f"Could not resolve scope for {action_name}.")

    n = await action.count(db, chat.dataset_id, scope)
    if scope.kind != "threshold" and n > _cap():
        raise HTTPException(409, f"{n} images is more than one action can take ({_cap()}).")
    if scope.kind != "threshold" and n == 0:
        raise HTTPException(409, f"No images matched for {action_name}.")
    own_refusals = await action.refusals_for(db, chat.dataset_id, scope)
    if own_refusals:
        raise HTTPException(409, own_refusals[0])

    choices = await action.choices_for(db, chat.dataset_id, scope)
    if choices:
        raise HTTPException(409, f"{action_name} requires interactive choices and cannot auto-run in a plan.")

    detail = await action.detail_for(db, chat.dataset_id, scope)
    next_seq = int(await db.scalar(
        select(func.coalesce(func.max(ChatAction.seq), -1)).where(ChatAction.message_id == message_id)
    )) + 1

    action_row = ChatAction(
        message_id=message_id,
        seq=next_seq,
        action=action_name,
        scope_kind=scope.kind,
        finding_id=None,
        scope_refs=scope.refs,
        arg=cleaned_arg,
        arg2=cleaned_arg2,
        count_at_proposal=n,
        status="running",
        snapshot=bool(pre_plan_version_id),
        version_id=pre_plan_version_id,
    )
    db.add(action_row)
    await db.flush()
    return await _run_inline(db, chat, action_row, action, scope, {}, detail)
