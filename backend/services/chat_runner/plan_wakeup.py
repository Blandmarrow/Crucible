"""Plan-and-Run asynchronous LLM wakeups (M13 Phase 4)."""
import asyncio
import logging

from sqlalchemy import func, select

from backend.ml import openai_compat_captioner
from backend.ml.chat_stream import ChatStreamError, stream_chat
from backend.models import Chat, ChatMessage, OpenAIProvider
from backend.services import (
    analyst_actions,
    analyst_images,
    context_window,
    llm_limiter,
    llm_server,
    note_proposals,
)
from backend.services.analyst_context import build_context, default_sizing
from backend.services.chat_runner.budgets import (
    _append_wrapup_notice,
    _request_chars,
    _wrapup_notice,
    billed_used,
    billed_used_for_plan,
    first_token_limit,
    idle_limit,
    record_llm_usage,
)
from backend.services.chat_runner.execution import _run_tools
from backend.services.chat_runner.lifecycle import _wait_for_chat_idle
from backend.services.chat_runner.persistence import (
    _record_ref_state,
    _related,
    _write_deterministic_wakeup_message,
)
from backend.services.chat_runner.state import (
    WAKEUP_MAX_TOOL_ROUNDS,
    WAKEUP_PROMPT_MAX_BYTES,
    WAKEUP_WAIT_S,
    _deleting_chats,
    _deleting_datasets,
    _facade_attr,
    _Provider,
    _Run,
    _Starting,
    _starting,
    active_for_chat,
    estimate_tokens,
    provider_snapshot,
)
from backend.services.threshold_service import get_thresholds
from backend.services.tool_leak_guard import ToolCallLeakFilter

logger = logging.getLogger("backend.services.chat_runner")


def _build_wakeup_prompt(reason: str, summary_lines: list[str]) -> str:
    header = (
        f"[Crucible Plan Update: {reason}]\n"
        "Summarize the plan results concisely for the user using the exact [[filter:N]] references below. "
        "Do not call view_images during this automatic wakeup; summarize from the step results. "
        "If destructive or generative follow-up actions (such as move_to_rejects, delete_duplicate_copies, "
        "upscale, or recaption) are warranted, you may propose them as normal manual crucible-actions cards.\n"
    )
    body = "\n".join(summary_lines)
    full = header + body
    encoded = full.encode("utf-8")
    if len(encoded) <= WAKEUP_PROMPT_MAX_BYTES:
        return full
    return encoded[:WAKEUP_PROMPT_MAX_BYTES].decode("utf-8", errors="ignore").rstrip() + "…"


async def _shield_cleanup(coro) -> None:
    """Run a cleanup coroutine to completion even if the enclosing task is cancelled again."""
    task = asyncio.ensure_future(coro)
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.wait({task})
        if not task.cancelled() and task.exception() is not None:
            raise task.exception()


async def run_plan_wakeup(
    plan_id: str,
    *,
    reason: str,
    summary_lines: list[str],
    next_status: str = "completed",
    expect_waking: bool = True,
    wakeup_token: int | None = None,
) -> None:
    """Concurrency-safe, KV-cache-preserving async wakeup turn for an `AnalystPlan`.

    Uses `build_context(..., draft=wakeup_prompt)` with the receiving provider and
    intersected privacy so private context never leaks across providers while staying
    byte-identical to interactive turns when provider/model/privacy match. Runs on
    `llm_limiter.BACKGROUND`, records usage (including partial/failed/cancelled rounds)
    under `LlmUsage(source="plan_job", plan_id=plan_id)`, and transitions the plan out of
    `waking` via `analyst_plan_service.finish_wakeup` only when `expect_waking=True`."""
    from backend.database import AsyncSessionLocal
    from backend.models import AnalystPlan
    from backend.schemas.chat import PRIVACY_CATEGORIES
    from backend.services import analyst_plan_service
    from backend.services.analyst_context import effective_privacy

    chat_id: str | None = None
    dataset_id: str | None = None
    provider_id: str | None = None
    pinned_model: str | None = None
    plan_budget: int | None = None

    marker: _Starting | None = None
    holding_starting = False
    final_next_status = next_status
    final_pause_reason: str | None = None
    should_finish_wakeup = expect_waking
    was_cancelled = False

    # Created partial reply + usage totals (visible to `finally` on cancellation/failure).
    reply_id: int | None = None
    finalized_reply = False
    cfg: _Provider | None = None
    run_parts: list[str] = []
    total_in = 0
    total_out = 0
    total_est = False
    total_cached: int | None = None

    # Per-round state for partial/failed/cancelled usage accounting.
    round_opened = False
    round_sent = False
    round_refused = False
    round_parts: list[str] = []
    round_leak_guard: ToolCallLeakFilter | None = None
    round_prompt_chars = 0
    round_recorded = True

    async def _record_partial_round_usage() -> None:
        nonlocal round_recorded, total_in, total_out, total_est
        if round_recorded or cfg is None:
            return
        round_text = "".join(round_parts)
        raw_chars = round_leak_guard.raw_chars if round_leak_guard is not None else len(round_text)
        if round_opened or round_text or raw_chars > 0 or (cfg.billed and round_sent and not round_refused):
            rec_in = estimate_tokens(round_prompt_chars)
            rec_out = estimate_tokens(max(len(round_text), raw_chars))
            await _shield_cleanup(record_llm_usage(
                provider_id=cfg.id,
                tokens_in=rec_in,
                tokens_out=rec_out,
                estimated=True,
                billed=cfg.billed,
                source="plan_job",
                chat_id=chat_id,
                message_id=reply_id,
                plan_id=plan_id,
            ))
            total_in += rec_in
            total_out += rec_out
            total_est = True
        round_recorded = True

    async def _close_partial_reply() -> None:
        if reply_id is None:
            return
        partial_text = "".join(run_parts)
        if round_parts:
            rt = "".join(round_parts)
            if rt:
                partial_text = (partial_text + "\n\n" + rt) if partial_text.strip() else rt
        partial_text = partial_text.strip()
        async with AsyncSessionLocal() as s:
            msg = await s.get(ChatMessage, reply_id)
            if msg is not None and msg.status == "partial":
                msg.status = "cancelled"
                msg.content = partial_text
                if total_in or total_out:
                    msg.tokens_in = total_in
                    msg.tokens_out = total_out
                    msg.tokens_estimated = total_est
                    msg.tokens_cached = total_cached
                if partial_text and dataset_id is not None:
                    try:
                        msg.related_findings = await _facade_attr("_related", _related)(s, dataset_id, partial_text)
                    except Exception:  # noqa: BLE001
                        pass
                try:
                    await _facade_attr("_record_ref_state", _record_ref_state)(s, msg, partial_text)
                except Exception:  # noqa: BLE001
                    pass
                await s.commit()

    try:
        async with AsyncSessionLocal() as s:
            plan = await s.get(AnalystPlan, plan_id)
            if plan is None:
                should_finish_wakeup = False
                return
            chat_id = plan.chat_id
            dataset_id = plan.dataset_id
            provider_id = plan.provider_id
            pinned_model = plan.model
            plan_budget = plan.max_tokens_budget

        if chat_id in _deleting_chats or dataset_id in _deleting_datasets:
            should_finish_wakeup = False
            return

        idle = await _wait_for_chat_idle(chat_id, _facade_attr("WAKEUP_WAIT_S", WAKEUP_WAIT_S), dataset_id=dataset_id)
        if chat_id in _deleting_chats or dataset_id in _deleting_datasets:
            should_finish_wakeup = False
            return
        if wakeup_token is not None and not analyst_plan_service.is_wakeup_token_current(
            plan_id, wakeup_token
        ):
            should_finish_wakeup = False
            return

        # If the chat stayed busy past WAKEUP_WAIT_S (Finding 15a & Decision C), wait until
        # the active interactive reply finishes, write the deterministic plain summary, and
        # let `finally` carry on (`running` for shortfall) or complete (`completed`).
        if not idle or chat_id in _starting or active_for_chat(chat_id) is not None:
            idle_after = await _wait_for_chat_idle(chat_id, None, dataset_id=dataset_id)
            if not idle_after or chat_id in _deleting_chats or dataset_id in _deleting_datasets:
                should_finish_wakeup = False
                return
            if wakeup_token is not None and not analyst_plan_service.is_wakeup_token_current(
                plan_id, wakeup_token
            ):
                should_finish_wakeup = False
                return
            if next_status == "running" and expect_waking:
                async with AsyncSessionLocal() as s:
                    cur_plan = await s.get(AnalystPlan, plan_id)
                    if cur_plan is None or cur_plan.status != "waking":
                        should_finish_wakeup = False
                        return
            while chat_id in _starting or active_for_chat(chat_id) is not None:
                idle_again = await _wait_for_chat_idle(chat_id, None, dataset_id=dataset_id)
                if not idle_again or chat_id in _deleting_chats or dataset_id in _deleting_datasets:
                    should_finish_wakeup = False
                    return
            if wakeup_token is not None and not analyst_plan_service.is_wakeup_token_current(
                plan_id, wakeup_token
            ):
                should_finish_wakeup = False
                return
            marker = _Starting(dataset_id=dataset_id)
            _starting[chat_id] = marker
            holding_starting = True
            try:
                await _write_deterministic_wakeup_message(chat_id, dataset_id, summary_lines)
            finally:
                if _starting.get(chat_id) is marker:
                    _starting.pop(chat_id, None)
                marker.done.set()
                holding_starting = False
            return

        marker = _Starting(dataset_id=dataset_id)
        _starting[chat_id] = marker
        holding_starting = True

        async with AsyncSessionLocal() as s:
            chat = await s.get(Chat, chat_id)
            plan = await s.get(AnalystPlan, plan_id)
            if chat is None or plan is None:
                return
            prov_id = provider_id or chat.provider_id
            provider = await s.get(OpenAIProvider, prov_id) if prov_id else None
            model = (
                (pinned_model or "").strip()
                or ((chat.model or "").strip() if provider is not None and provider.id == chat.provider_id else "")
                or ((provider.default_model or "").strip() if provider is not None else "")
            )
            if provider is None or not model:
                await _write_deterministic_wakeup_message(chat_id, dataset_id, summary_lines)
                return

            cfg = provider_snapshot(provider, model)
            thresholds = await get_thresholds(s)

            # Budget check before calling the LLM.
            if plan_budget is not None:
                plan_used = await billed_used_for_plan(s, plan_id, include_free=not cfg.billed)
                if plan_used >= plan_budget:
                    await _write_deterministic_wakeup_message(chat_id, dataset_id, summary_lines)
                    if next_status == "running":
                        final_next_status = "paused_budget"
                        final_pause_reason = (
                            f"Plan token budget reached before wakeup ({plan_used:,} / {plan_budget:,})."
                        )
                    return
            if cfg.billed:
                day_used = await billed_used(s)
                if day_used >= int(thresholds.analyst_daily_budget_tokens):
                    await _write_deterministic_wakeup_message(chat_id, dataset_id, summary_lines)
                    if next_status == "running":
                        final_next_status = "paused_budget"
                        final_pause_reason = "Daily billed token budget reached before wakeup."
                    return

            # Exclusive GPU guard: avoid triggering local server auto_load over ComfyUI/etc.
            gpu_busy = await llm_server.active_exclusive_gpu_reason_if_enabled(cfg.base_url)
            if gpu_busy is not None:
                await _write_deterministic_wakeup_message(
                    chat_id,
                    dataset_id,
                    [*summary_lines, f"(Summary written directly because {gpu_busy} is using the GPU.)"],
                )
                return

            # Privacy intersection (Finding 7): never share wider than either the receiving
            # provider's privacy or the chat's current provider privacy.
            chat_provider = (
                provider
                if chat.provider_id == provider.id
                else (await s.get(OpenAIProvider, chat.provider_id) if chat.provider_id else None)
            )
            prov_privacy, _ = effective_privacy(provider, chat)
            chat_privacy, _ = effective_privacy(chat_provider, chat)
            eff_privacy = {
                c: bool(prov_privacy.get(c) and chat_privacy.get(c))
                for c in PRIVACY_CATEGORIES
            }
            if not eff_privacy.get("numbers"):
                await _write_deterministic_wakeup_message(chat_id, dataset_id, summary_lines)
                return

            window_res = await _facade_attr("context_window", context_window).detect(provider, model)
            window = window_res.tokens if window_res else None
            llm_lines = analyst_plan_service.build_wakeup_prompt_lines(
                plan, reason, summary_lines, eff_privacy
            )
            wakeup_prompt = _build_wakeup_prompt(reason, llm_lines)
            built = await build_context(
                db=s,
                chat=chat,
                draft=wakeup_prompt,
                window=window,
                provider_override=provider,
                model_override=model,
                privacy_override=eff_privacy,
            )
            messages, _unread = await analyst_images.materialize(
                s, [m.model_dump() for m in built.messages], provider
            )

            next_seq = int(
                await s.scalar(
                    select(func.coalesce(func.max(ChatMessage.seq), -1)).where(ChatMessage.chat_id == chat_id)
                )
            ) + 1
            reply = ChatMessage(
                chat_id=chat_id,
                seq=next_seq,
                role="assistant",
                content="",
                status="partial",
                model=model,
                context_manifest=built.manifest.model_dump(),
                findings_summary=built.findings_summary,
                image_count=built.image_count,
            )
            s.add(reply)
            await s.commit()
            reply_id = reply.id

        # Run the LLM wakeup outside the DB session (same prompt/tools prefix, BACKGROUND priority).
        rnd = 0
        status = "complete"
        error_kind: str | None = None
        error_detail: str | None = None
        sizing = built.sizing or default_sizing()
        tools = built.tools
        privacy = built.privacy

        try:
            await llm_server.prepare_gpu_for_local_llm(cfg.base_url)
            while True:
                round_prompt_chars = _request_chars(messages, tools, image_tokens=cfg.image_tokens)
                offer = bool(tools) and rnd < WAKEUP_MAX_TOOL_ROUNDS
                if bool(tools) and rnd > 0 and not offer:
                    _append_wrapup_notice(messages, _wrapup_notice(True, WAKEUP_MAX_TOOL_ROUNDS))
                    round_prompt_chars = _request_chars(messages, tools, image_tokens=cfg.image_tokens)
                round_parts = []
                round_leak_guard = ToolCallLeakFilter(round_parts.append)
                round_opened = False
                round_sent = False
                round_refused = False
                round_recorded = False

                def _on_open() -> None:
                    nonlocal round_opened
                    round_opened = True

                def _on_send() -> None:
                    nonlocal round_sent
                    round_sent = True

                wait_s = _facade_attr("first_token_limit", first_token_limit)(cfg)
                async with llm_limiter.slot(
                    cfg.id,
                    cfg.max_concurrent,
                    base_url=cfg.base_url,
                    priority=llm_limiter.BACKGROUND,
                ):
                    gpu_busy_now = await llm_server.active_exclusive_gpu_reason_if_enabled(cfg.base_url)
                    if gpu_busy_now is not None:
                        raise ChatStreamError("gpu_busy", f"GPU busy ({gpu_busy_now})", opened=False, refused=True)
                    client = openai_compat_captioner.make_client(cfg.base_url, cfg.api_key, wait_s)
                    if client is None:
                        raise ChatStreamError("fatal", "The openai package is not installed.", opened=False)
                    try:
                        result = await _facade_attr("stream_chat", stream_chat)(
                            client,
                            model=model,
                            messages=messages,
                            max_tokens=cfg.max_tokens,
                            first_token_s=wait_s,
                            idle_s=_facade_attr("idle_limit", idle_limit)(cfg),
                            on_text=round_leak_guard.feed,
                            on_open=_on_open,
                            on_send=_on_send,
                            tools=tools or None,
                            tool_choice="auto",
                        )
                    finally:
                        await client.close()
                round_leak_guard.flush()
                round_text = "".join(round_parts)
                calls = [c for c in result.tool_calls if c.name]
                raw_chars = round_leak_guard.raw_chars

                rec_in = result.tokens_in if result.tokens_in is not None else estimate_tokens(round_prompt_chars)
                rec_out = (
                    result.tokens_out
                    if result.tokens_out is not None
                    else estimate_tokens(max(len(round_text), raw_chars) + sum(len(c.arguments) for c in calls))
                )
                rec_est = result.tokens_in is None or result.tokens_out is None
                if round_opened or round_text or raw_chars > 0 or calls or (cfg.billed and round_sent and not round_refused):
                    recording = asyncio.ensure_future(record_llm_usage(
                        provider_id=cfg.id,
                        tokens_in=rec_in,
                        tokens_out=rec_out,
                        tokens_cached=result.tokens_cached,
                        estimated=rec_est,
                        billed=cfg.billed,
                        source="plan_job",
                        chat_id=chat_id,
                        message_id=reply_id,
                        plan_id=plan_id,
                    ))
                    try:
                        await asyncio.shield(recording)
                    except asyncio.CancelledError:
                        await asyncio.wait({recording})
                        if not recording.cancelled() and recording.exception() is None:
                            round_recorded = True
                            total_in += rec_in
                            total_out += rec_out
                            total_est = total_est or rec_est
                            if result.tokens_cached is not None:
                                total_cached = (total_cached or 0) + result.tokens_cached
                        raise
                    round_recorded = True
                    total_in += rec_in
                    total_out += rec_out
                    total_est = total_est or rec_est
                    if result.tokens_cached is not None:
                        total_cached = (total_cached or 0) + result.tokens_cached
                else:
                    round_recorded = True

                if round_text:
                    if run_parts and run_parts[-1].strip():
                        run_parts.append("\n\n")
                    run_parts.append(round_text)
                round_parts = []
                round_leak_guard = None

                if offer and calls and result.finish_reason != "length":
                    dummy_run = _Run(
                        chat_id=chat_id,
                        dataset_id=dataset_id,
                        message_id=reply_id,
                        user_message_id=0,
                    )
                    answers = await _facade_attr("_run_tools", _run_tools)(
                        dummy_run,
                        rnd,
                        calls,
                        privacy,
                        cfg=cfg,
                        images_ok=built.images_ok,
                        images_left=0,
                        sizing=sizing,
                        has_attributes=built.has_attributes,
                        has_training_runs=built.has_training_runs,
                        has_attachments=built.has_attachments,
                        in_wakeup=True,
                    )
                    messages.append({
                        "role": "assistant",
                        "content": round_text.strip() or None,
                        "tool_calls": [c.as_message_call() for c in calls],
                    })
                    for call, text_res, _parts in answers:
                        messages.append({"role": "tool", "tool_call_id": call.id, "content": text_res})
                    rnd += 1
                    continue
                break
        except ChatStreamError as exc:
            round_opened = round_opened or exc.opened
            round_refused = exc.refused
            try:
                await _record_partial_round_usage()
            except Exception:  # noqa: BLE001
                logger.warning("Plan %s: could not record failed wakeup usage", plan_id, exc_info=True)
            logger.warning("Plan %s wakeup LLM call failed (%s); falling back to structured summary", plan_id, exc)
            if not "".join(run_parts).strip():
                run_parts = ["\n".join(summary_lines)]
            if exc.kind == "budget" and next_status == "running":
                final_next_status = "paused_budget"
                final_pause_reason = str(exc)[:500]
        except Exception as exc:  # noqa: BLE001
            try:
                await _record_partial_round_usage()
            except Exception:  # noqa: BLE001
                logger.warning("Plan %s: could not record failed wakeup usage", plan_id, exc_info=True)
            logger.warning("Plan %s wakeup LLM call failed (%s); falling back to structured summary", plan_id, exc)
            if not "".join(run_parts).strip():
                run_parts = ["\n".join(summary_lines)]

        final_text = "".join(run_parts).strip() or "\n".join(summary_lines)
        async with AsyncSessionLocal() as s:
            msg = await s.get(ChatMessage, reply_id)
            if msg is not None:
                msg.content = final_text
                msg.status = status
                msg.error_kind = error_kind
                msg.error_detail = error_detail
                if total_in or total_out:
                    msg.tokens_in = total_in
                    msg.tokens_out = total_out
                    msg.tokens_estimated = total_est
                    msg.tokens_cached = total_cached
                try:
                    msg.related_findings = await _facade_attr("_related", _related)(s, dataset_id, final_text)
                except Exception:  # noqa: BLE001
                    pass
                try:
                    await _facade_attr("_record_ref_state", _record_ref_state)(s, msg, final_text)
                except Exception:  # noqa: BLE001
                    pass
                if status == "complete" and error_kind is None:
                    try:
                        await note_proposals.store(s, msg, dataset_id)
                    except Exception:  # noqa: BLE001
                        msg.proposals.clear()
                    try:
                        await analyst_actions.store(s, msg, dataset_id)
                    except Exception:  # noqa: BLE001
                        msg.actions.clear()
                        msg.dropped_actions = None
                await s.commit()
        finalized_reply = True
    except asyncio.CancelledError:
        was_cancelled = True
        raise
    finally:
        if holding_starting and chat_id is not None:
            if _starting.get(chat_id) is marker:
                _starting.pop(chat_id, None)
            if marker is not None:
                marker.done.set()
            holding_starting = False

        if not round_recorded and cfg is not None:
            try:
                await _record_partial_round_usage()
            except Exception:  # noqa: BLE001
                logger.warning("Plan %s: could not record partial wakeup usage", plan_id, exc_info=True)

        if reply_id is not None and not finalized_reply:
            try:
                await _shield_cleanup(_close_partial_reply())
            except Exception:  # noqa: BLE001
                logger.warning(
                    "Plan %s: could not close partial wakeup message %s",
                    plan_id, reply_id, exc_info=True,
                )

        is_deleting = (
            (chat_id is not None and chat_id in _deleting_chats)
            or (dataset_id is not None and dataset_id in _deleting_datasets)
        )
        if should_finish_wakeup and not (was_cancelled and is_deleting):
            settle_status = final_next_status
            settle_reason = final_pause_reason
            if was_cancelled and settle_status == "running":
                settle_status = "paused"
                settle_reason = settle_reason or "Plan wakeup interrupted."
            try:
                await _shield_cleanup(analyst_plan_service.finish_wakeup(
                    plan_id,
                    next_status=settle_status,
                    pause_reason=settle_reason,
                    wakeup_token=wakeup_token,
                ))
            except Exception:  # noqa: BLE001
                logger.warning("Plan %s: finish_wakeup failed during cleanup", plan_id, exc_info=True)
