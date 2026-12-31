"""Starting an interactive chat send: refusal checks, row creation, and task registration."""
import asyncio

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import utcnow
from backend.models import Chat, ChatMessage, OpenAIProvider
from backend.schemas.chat import CategoryManifest
from backend.schemas.openai_provider import (
    provider_is_billed,
    provider_sends_images,
    vision_probe_capped_px,
)
from backend.services import (
    analyst_images,
    analyst_refs,
    context_window,
    llm_server,
)
from backend.services.analyst_context import build_context
from backend.services.chat_runner.budgets import budget_status, send_estimate
from backend.services.chat_runner.execution import _execute
from backend.services.chat_runner.state import (
    DELETING_MSG,
    TITLE_MAX,
    _deleting_chats,
    _deleting_datasets,
    _facade_attr,
    _held_words,
    _hold,
    _release,
    _Run,
    _runs,
    _Starting,
    _starting,
    active_for_chat,
    provider_snapshot,
)


async def start(
    db: AsyncSession, chat: Chat, content: str, image_ids: list[str] = (), filter_spec=None,
) -> _Run:
    """Store the user's message, with the images and optional gallery filter attached to
    it, and the reply's row, then start the call. Raises an HTTPException, having stored
    nothing, when the send is refused."""
    provider = await db.get(OpenAIProvider, chat.provider_id) if chat.provider_id else None
    if provider is None:
        raise HTTPException(422, "Choose a provider for this chat first.")
    model = chat.model or provider.default_model
    if not model:
        raise HTTPException(422, "Choose a model for this chat, or set the provider's default model.")
    gpu_busy = await llm_server.active_exclusive_gpu_reason_if_enabled(provider.base_url, db)
    if gpu_busy is not None:
        raise HTTPException(
            409,
            f"{provider.name} is temporarily unloaded while {gpu_busy} is using the GPU. "
            "Wait for it to finish, or switch this chat to another provider.",
            headers={"X-Crucible-Error-Code": "gpu_busy"},
        )
    if chat.id in _deleting_chats or chat.dataset_id in _deleting_datasets:
        raise HTTPException(409, DELETING_MSG)
    if chat.id in _starting or active_for_chat(chat.id) is not None:
        raise HTTPException(409, "A reply is still being written in this chat. Wait for it or stop it first.")
    # No await between the checks above and this line, so two sends cannot both pass
    # them, and a delete that begins after it finds this send in `_starting`.
    marker = _starting[chat.id] = _Starting(chat.dataset_id)
    try:
        return await _start(db, chat, content, provider, model, list(image_ids), filter_spec)
    finally:
        _starting.pop(chat.id, None)
        marker.done.set()


async def _start(
    db: AsyncSession, chat: Chat, content: str, provider: OpenAIProvider, model: str, image_ids: list[str],
    filter_spec=None,
) -> _Run:
    # Cached, and never raises. It sizes the history and tool results, so it is asked
    # first, as the preview asks it, and both builds below use it. Asked before anything
    # is stored, too: an await between storing the reply row and registering its run would
    # let a chat delete find no run to stop (cancel_chat).
    window = (await _facade_attr("context_window", context_window).detect(provider, model)).tokens
    # Every attached image and filter ref must be in the chat's dataset; refused before
    # anything is stored.
    image_ids, _gone = await analyst_images.check_attachable(db, chat.dataset_id, image_ids)
    canon_filter, _dropped = await analyst_refs.check_attachable_filter(
        db, chat.dataset_id, filter_spec, strict=True,
    )
    preview = await build_context(
        db, chat, draft=content, window=window, draft_images=image_ids,
        draft_filter=canon_filter, assign_numbers=False,
    )
    estimate = send_estimate(preview.manifest.estimated_tokens, provider)
    # Held before the check, with no await between: of two sends at once, the second
    # sees the first's hold whichever way their checks interleave (`_hold`).
    hold = _hold(estimate) if provider_is_billed(provider) else None
    try:
        budget = await budget_status(db, chat, provider, estimate, own_hold=hold)
        if budget.would_exceed:
            raise HTTPException(409, (
                f"This message could use up to about {budget.estimate:,} tokens, which would pass a budget: "
                f"this chat has used {budget.chat_used:,} of {budget.chat_budget:,}, and today's chats "
                f"{budget.day_used:,} of {budget.day_budget:,}{_held_words(budget.day_held)}. Raise the "
                f"budgets in Settings → Analyst, or use a provider that is not billed."
            ))
        return await _begin(db, chat, content, provider, model, image_ids, canon_filter, window, hold, preview)
    except BaseException:
        # Nothing was sent: the run that would have released the hold never started.
        _release(hold)
        raise


async def _begin(
    db: AsyncSession, chat: Chat, content: str, provider: OpenAIProvider, model: str, image_ids: list[str],
    canon_filter: dict | None, window: int | None, hold: int | None, preview=None,
) -> _Run:
    """Store both rows and start the call, once `_start` has let the send through."""
    from backend.services import model_probes

    next_seq = int(await db.scalar(
        select(func.coalesce(func.max(ChatMessage.seq), -1)).where(ChatMessage.chat_id == chat.id)
    )) + 1
    user_msg = ChatMessage(chat_id=chat.id, seq=next_seq, role="user", content=content)
    if image_ids:
        # Numbered with the message, in one commit, so the reply's build below finds them.
        numbers = await analyst_refs.number_images(db, chat.id, image_ids)
        user_msg.attachments = [numbers[i] for i in image_ids]
    if canon_filter:
        user_msg.attached_filter = await analyst_refs.number_filter(db, chat.id, canon_filter)
    db.add(user_msg)
    if not chat.title:
        line = " ".join(content.split())
        chat.title = line if len(line) <= TITLE_MAX else line[: TITLE_MAX - 1].rstrip() + "…"
    chat.updated_at = utcnow()
    await db.commit()

    privacy_now = preview.privacy if preview is not None else {}
    need_tools = model_probes.needs_tools(provider, model)
    need_vision = (
        provider_sends_images(provider)
        and bool(privacy_now.get("images"))
        and model_probes.needs_vision(provider, model, include_stale_px=False)
        and vision_probe_capped_px(provider, model) is None
    )
    auto_probe = (need_tools, need_vision) if (need_tools or need_vision) else None

    if auto_probe is not None and preview is not None:
        # Defer final `build_context` and `materialize` into `_execute` so missing probes
        # run inside the cancellable SSE task with live status updates before building the
        # turn's prompt and image parts. Seed `reply` with `preview`'s manifest so a cancel
        # during probing never leaves a NULL manifest.
        messages: list[dict] = []
        built = preview
    else:
        built = await build_context(db, chat, window=window)
        # An image part becomes its pixels only now (`analyst_images.materialize`), so the
        # preview never carries them; before the reply row, so no await sits between
        # registering the run and starting its task, and so the manifest records only the
        # images that really went: a later turn tells the model it saw those.
        messages, unread = await analyst_images.materialize(db, [m.model_dump() for m in built.messages], provider)
        if unread:
            sent = [n for n in built.manifest.images_sent if n not in unread]
            built.manifest.images_sent = sent
            built.manifest.categories["images"] = CategoryManifest(sent=bool(sent), items=len(sent))
    reply = ChatMessage(
        chat_id=chat.id, seq=next_seq + 1, role="assistant", content="", status="partial", model=model,
        context_manifest=built.manifest.model_dump(),
        findings_summary=built.findings_summary, image_count=built.image_count,
    )
    db.add(reply)
    await db.commit()

    cfg = provider_snapshot(provider, model)
    run = _Run(chat_id=chat.id, dataset_id=chat.dataset_id, message_id=reply.id, user_message_id=user_msg.id,
               hold=hold)
    _runs[reply.id] = run
    extra_kw = {"auto_probe": auto_probe} if auto_probe is not None else {}
    run.task = asyncio.create_task(
        _facade_attr("_execute", _execute)(
            run, cfg, model, messages, built.tools, built.privacy, window, built.sizing,
            images_ok=built.images_ok, has_attributes=built.has_attributes,
            has_training_runs=built.has_training_runs, **extra_kw))
    # However the task ends, and after its usage is recorded: the rows speak for it then.
    run.task.add_done_callback(lambda _task: _release(hold))
    return run
