"""Analyst chats (M12 phase 2): a dataset's conversations, the "what gets sent" preview,
and sending a message with its streamed reply. See docs/dev/analyst/chat.md and
docs/dev/analyst/sending.md.
"""
import json
import re
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sse_starlette.sse import EventSourceResponse

from backend.database import get_db
from backend.models import (
    Chat,
    ChatAction,
    ChatImageSetMember,
    ChatMessage,
    ChatProposal,
    Dataset,
    Image,
    OpenAIProvider,
)
from backend.schemas.chat import (
    ActionConfirm,
    ActionContinue,
    ActionOut,
    ActionPreviewOut,
    ChatCreate,
    ChatDetail,
    ChatRefsOut,
    ChatMessageOut,
    ChatOut,
    ChatUpdate,
    ImageSetInfoOut,
    ImagesOut,
    PreviewOut,
    PreviewRequest,
    ProposalOut,
    RecaptionContinuePreviewOut,
    SaveSetAsLabelOut,
    SaveSetAsLabelRequest,
    SendRequest,
)
from backend.services import (
    analyst_actions,
    analyst_images,
    analyst_refs,
    chat_runner,
    context_window,
    image_set_service,
    label_service,
    model_probes,
    note_proposals,
)
from backend.services.analyst_context import build_context
from backend.services.dataset_busy import ensure_not_busy

_LABEL_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{3,8}$")

router = APIRouter(tags=["chats"])


async def _get_chat(db: AsyncSession, chat_id: str) -> Chat:
    chat = await db.get(Chat, chat_id)
    if chat is None:
        raise HTTPException(404, "Chat not found")
    return chat


async def _check_provider(db: AsyncSession, provider_id: str | None) -> None:
    if provider_id is not None and await db.get(OpenAIProvider, provider_id) is None:
        raise HTTPException(404, "Provider not found")


async def _message_counts(db: AsyncSession, chat_ids: list[str]) -> dict[str, int]:
    if not chat_ids:
        return {}
    rows = await db.execute(
        select(ChatMessage.chat_id, func.count())
        .where(ChatMessage.chat_id.in_(chat_ids))
        .group_by(ChatMessage.chat_id)
    )
    return dict(rows.all())


def _out(chat: Chat, count: int) -> ChatOut:
    out = ChatOut.model_validate(chat)
    out.message_count = count
    return out


def _serialize_message(
    m: ChatMessage,
    tokens_by_plan_id: dict[str, int] | None = None,
    providers_by_id: dict[str, Any] | None = None,
) -> ChatMessageOut:
    out = ChatMessageOut.model_validate(m)
    if out.plans and getattr(m, "plans", None):
        from backend.services import analyst_plan_service

        plans_by_id = {p.id: p for p in m.plans}
        for plan_out in out.plans:
            orm_plan = plans_by_id.get(plan_out.id)
            if orm_plan is not None:
                tok = tokens_by_plan_id.get(plan_out.id) if tokens_by_plan_id is not None else None
                prov = providers_by_id.get(orm_plan.provider_id) if (providers_by_id and orm_plan.provider_id) else None
                analyst_plan_service.enrich_plan_out(orm_plan, plan_out, tokens_used=tok, provider=prov)
    return out


async def _plan_tokens_for_messages(
    db: AsyncSession, messages: list[ChatMessage]
) -> tuple[dict[str, int], dict[str, Any]]:
    plans = [p for m in messages for p in (getattr(m, "plans", None) or ())]
    if not plans:
        return {}, {}
    from backend.services import analyst_plan_service

    prov_ids = {p.provider_id for p in plans if p.provider_id}
    provs_by_id: dict[str, Any] = {}
    if prov_ids:
        rows = (await db.execute(select(OpenAIProvider).where(OpenAIProvider.id.in_(prov_ids)))).scalars().all()
        provs_by_id = {pr.id: pr for pr in rows}
    tokens = await analyst_plan_service.plan_tokens_used(db, plans, providers_by_id=provs_by_id)
    return tokens, provs_by_id


@router.get("/datasets/{dataset_id}/chats", response_model=list[ChatOut])
async def list_chats(dataset_id: str, db: AsyncSession = Depends(get_db)):
    if await db.get(Dataset, dataset_id) is None:
        raise HTTPException(404, "Dataset not found")
    chats = list((await db.execute(
        select(Chat).where(Chat.dataset_id == dataset_id).order_by(Chat.updated_at.desc(), Chat.id)
    )).scalars().all())
    counts = await _message_counts(db, [c.id for c in chats])
    return [_out(c, counts.get(c.id, 0)) for c in chats]


@router.post("/datasets/{dataset_id}/chats", response_model=ChatOut, status_code=201)
async def create_chat(dataset_id: str, body: ChatCreate, db: AsyncSession = Depends(get_db)):
    if await db.get(Dataset, dataset_id) is None:
        raise HTTPException(404, "Dataset not found")
    await _check_provider(db, body.provider_id)
    chat = Chat(dataset_id=dataset_id, title=body.title.strip(), provider_id=body.provider_id, model=body.model)
    db.add(chat)
    await db.commit()
    await db.refresh(chat)
    return _out(chat, 0)


@router.get("/chats/{chat_id}", response_model=ChatDetail)
async def get_chat(chat_id: str, db: AsyncSession = Depends(get_db)):
    chat = await _get_chat(db, chat_id)
    messages = list((await db.execute(
        select(ChatMessage).where(ChatMessage.chat_id == chat_id).order_by(ChatMessage.seq)
    )).scalars().all())
    base = _out(chat, len(messages))
    refs = await analyst_refs.chat_refs(db, chat.id, chat.dataset_id)
    tokens_by_plan_id, provs_by_id = await _plan_tokens_for_messages(db, messages)
    return ChatDetail(**base.model_dump(),
                      messages=[_serialize_message(m, tokens_by_plan_id, provs_by_id) for m in messages],
                      refs=ChatRefsOut.model_validate(refs))


@router.patch("/chats/{chat_id}", response_model=ChatOut)
async def update_chat(chat_id: str, body: ChatUpdate, db: AsyncSession = Depends(get_db)):
    """Rename, switch provider or model, or set the chat's privacy override. A provider
    change clears the override: toggles chosen for one server must not follow the chat
    to another (a local server's "everything" to a billed one)."""
    chat = await _get_chat(db, chat_id)
    fields = body.model_fields_set
    provider_change = "provider_id" in fields and body.provider_id != chat.provider_id
    if provider_change and "privacy" in fields:
        raise HTTPException(
            422, "Change the provider first, then the privacy settings: a provider change resets them"
        )
    if provider_change:
        await _check_provider(db, body.provider_id)
    if "title" in fields and body.title is not None:
        chat.title = body.title.strip()
    if "model" in fields and body.model is not None:
        chat.model = body.model
    if provider_change:
        chat.provider_id = body.provider_id
        chat.privacy = None
    if "privacy" in fields:
        chat.privacy = body.privacy or None
    await db.commit()
    await db.refresh(chat)
    return _out(chat, (await _message_counts(db, [chat.id])).get(chat.id, 0))


@router.delete("/chats/{chat_id}", status_code=204)
async def delete_chat(chat_id: str, db: AsyncSession = Depends(get_db)):
    chat = await _get_chat(db, chat_id)
    # A reply still streaming would otherwise write to rows the delete just removed, and
    # so would a send that began while this route was stopping it. Also collect any
    # active analyst plans owned by this chat so their busy holds and running child jobs
    # are cleaned up once the chat is removed.
    from backend.services import analyst_plan_service

    async with chat_runner.deleting(chat_id=chat_id):
        cleanup = await analyst_plan_service.collect_chat_plan_cleanup(db, chat_id)
        await db.delete(chat)
        await db.commit()
        analyst_plan_service.finish_plan_cleanup(cleanup)


@router.post("/chats/{chat_id}/preview-context", response_model=PreviewOut)
async def preview_context(chat_id: str, body: PreviewRequest, db: AsyncSession = Depends(get_db)):
    """Exactly what the next send would use (the same `build_context` call), where the
    budgets stand for it, and how it sits in the model's context window."""
    chat = await _get_chat(db, chat_id)
    provider = await db.get(OpenAIProvider, chat.provider_id) if chat.provider_id else None
    clean_model = (chat.model or (provider.default_model if provider else "") or "").strip()
    # Before the build, as the send asks it: the window sizes the history the build keeps.
    window = await context_window.detect(provider, clean_model or None) if provider else None
    draft_images, gone = await analyst_images.check_attachable(db, chat.dataset_id, body.image_ids, strict=False)
    draft_filter, dropped_filter = await analyst_refs.check_attachable_filter(
        db, chat.dataset_id, body.filter_spec, strict=False,
    )
    # The preview never commits: it peeks at numbers a send would give, writing none.
    built = await build_context(db, chat, draft=body.draft, window=window.tokens if window else None,
                                assign_numbers=False,
                                draft_images=draft_images, draft_filter=draft_filter)
    estimate = chat_runner.send_estimate(built.manifest.estimated_tokens, provider)
    budget = await chat_runner.budget_status(db, chat, provider, estimate)
    context = None
    if provider is not None:
        context = chat_runner.context_status(
            built.manifest.estimated_tokens, provider, window, tools_offered=bool(built.tools),
            tool_turn_chars=built.manifest.tool_turn_chars)
    reason = analyst_images.image_gate(provider, clean_model or None, built.privacy)
    max_images = built.sizing.max_images_per_reply if built.sizing is not None else analyst_images.VIEW_PER_REPLY
    tools_held_off = bool(
        provider and clean_model and model_probes.is_chat_probe_held_off(provider.id, clean_model, "tools")
    )
    vision_held_off = bool(
        provider and clean_model and model_probes.is_chat_probe_held_off(provider.id, clean_model, "vision")
    )
    return PreviewOut(messages=built.messages, manifest=built.manifest, privacy=built.privacy, budget=budget,
                      context=context, images=ImagesOut(sendable=reason is None, reason=reason,
                                       view_per_call=max_images,
                                       view_per_reply=max_images),
                      tools_probe_held_off=tools_held_off,
                      vision_probe_held_off=vision_held_off,
                      dropped_images=gone, dropped_filter=dropped_filter,
                      filter_privacy_warnings=built.filter_privacy_warnings)


def _event_stream(run: "chat_runner._Run") -> EventSourceResponse:
    """The run's events as SSE. Leaving (a closed tab) only stops listening: the reply
    keeps being written by its task. The listener is added inside the generator, so a
    client that leaves before the first event never leaves one behind; its `start`
    carries the text so far, so nothing streamed before then is lost."""

    async def generate():
        queue = chat_runner.listen(run)
        try:
            while True:
                event, data = await queue.get()
                yield {"event": event, "data": json.dumps(data)}
                if event in chat_runner.TERMINAL_EVENTS:
                    break
        finally:
            chat_runner.stop_listening(run, queue)

    return EventSourceResponse(generate())


@router.post("/chats/{chat_id}/messages")
async def send_message(chat_id: str, body: SendRequest, db: AsyncSession = Depends(get_db)):
    """Send a message and stream the reply: `start`, `delta`…, `usage`, then `done` or
    `error` carrying the stored reply. Refusals (no provider or model, a reply already
    running, a budget) are plain HTTP errors and store nothing."""
    chat = await _get_chat(db, chat_id)
    run = await chat_runner.start(db, chat, body.content, body.image_ids, body.filter_spec)
    return _event_stream(run)


async def _get_message(db: AsyncSession, chat_id: str, message_id: int) -> ChatMessage:
    msg = await db.get(ChatMessage, message_id)
    if msg is None or msg.chat_id != chat_id:
        raise HTTPException(404, "Message not found")
    return msg


@router.get("/chats/{chat_id}/messages/{message_id}/stream")
async def resume_stream(chat_id: str, message_id: int, db: AsyncSession = Depends(get_db)):
    """Pick a reply back up after a reload: the text so far, then the rest live. A reply
    that already ended answers with its `start` and its final event at once."""
    await _get_message(db, chat_id, message_id)
    run = chat_runner.get_run(message_id)
    if run is not None:
        return _event_stream(run)
    # The run may have ended during the read above: read the row again, as it is now.
    db.expire_all()
    msg = await _get_message(db, chat_id, message_id)
    tokens_by_plan_id, provs_by_id = await _plan_tokens_for_messages(db, [msg])
    final = _serialize_message(msg, tokens_by_plan_id, provs_by_id).model_dump(mode="json")
    start = {"chat_id": chat_id, "message_id": msg.id, "user_message_id": None, "content": msg.content,
             "tool_calls": final["tool_calls"]}

    async def generate():
        yield {"event": "start", "data": json.dumps(start)}
        yield {"event": "error" if msg.status == "error" else "done", "data": json.dumps(final)}

    return EventSourceResponse(generate())


async def _get_proposal(db: AsyncSession, chat: Chat, proposal_id: int) -> ChatProposal:
    p = await db.get(ChatProposal, proposal_id)
    msg = await db.get(ChatMessage, p.message_id) if p is not None else None
    if p is None or msg is None or msg.chat_id != chat.id:
        raise HTTPException(404, "Suggestion not found")
    return p


@router.post("/chats/{chat_id}/proposals/{proposal_id}/{action}", response_model=ProposalOut)
async def act_on_proposal(
    chat_id: str, proposal_id: int, action: Literal["accept", "reject", "undo"],
    db: AsyncSession = Depends(get_db),
):
    """Accept a note proposal (apply it to the notes), reject it, or undo either. See
    docs/dev/analyst/proposals.md."""
    chat = await _get_chat(db, chat_id)
    p = await _get_proposal(db, chat, proposal_id)
    if action == "accept":
        p = await note_proposals.accept(db, chat, p)
    elif action == "reject":
        p = await note_proposals.reject(db, p)
    else:
        p = await note_proposals.undo(db, chat, p)
    return ProposalOut.model_validate(p)


@router.post("/chats/{chat_id}/messages/{message_id}/cancel", response_model=ChatMessageOut)
async def cancel_message(chat_id: str, message_id: int, db: AsyncSession = Depends(get_db)):
    """Stop a reply, keeping what arrived as `cancelled`. Cancelling one that already
    ended changes nothing and returns it as it is."""
    await _get_message(db, chat_id, message_id)
    await chat_runner.cancel(message_id)
    db.expire_all()
    msg = await _get_message(db, chat_id, message_id)
    tokens_by_plan_id, provs_by_id = await _plan_tokens_for_messages(db, [msg])
    return _serialize_message(msg, tokens_by_plan_id, provs_by_id)


async def _get_action(db: AsyncSession, chat: Chat, action_id: int) -> ChatAction:
    a = await db.get(ChatAction, action_id)
    msg = await db.get(ChatMessage, a.message_id) if a is not None else None
    if a is None or msg is None or msg.chat_id != chat.id:
        raise HTTPException(404, "Action not found")
    return a


@router.get("/chats/{chat_id}/actions/{action_id}/preview", response_model=ActionPreviewOut)
async def preview_action(chat_id: str, action_id: int, db: AsyncSession = Depends(get_db)):
    """What confirming an action would do now: its count, choices and refusals. Changes
    nothing. See docs/dev/analyst/action-lifecycle.md."""
    chat = await _get_chat(db, chat_id)
    a = await _get_action(db, chat, action_id)
    return ActionPreviewOut(**await analyst_actions.preview(db, chat, a))


@router.post("/chats/{chat_id}/actions/{action_id}/confirm", response_model=ActionOut)
async def confirm_action(chat_id: str, action_id: int, body: ActionConfirm, db: AsyncSession = Depends(get_db)):
    """Run an action the user confirmed, in an `analyst_action` job: a snapshot first
    when the plan takes one, then the action. Refused (409) when the plan changed since
    the card, a planned snapshot meets versioning off, the dataset is busy, or the images
    changed since the card's count."""
    chat = await _get_chat(db, chat_id)
    a = await _get_action(db, chat, action_id)
    return ActionOut.model_validate(await analyst_actions.confirm(db, chat, a, body))


@router.get("/chats/{chat_id}/actions/{action_id}/continue-preview", response_model=RecaptionContinuePreviewOut)
async def continue_action_preview(chat_id: str, action_id: int, db: AsyncSession = Depends(get_db)):
    """Inspect a completed `recaption` 5-image trial's captions and preview running the
    remaining images in scope. Read-only."""
    chat = await _get_chat(db, chat_id)
    a = await _get_action(db, chat, action_id)
    return RecaptionContinuePreviewOut(**await analyst_actions.continue_recaption_preview(db, chat, a))


@router.post("/chats/{chat_id}/actions/{action_id}/continue", response_model=ActionOut)
async def continue_action(chat_id: str, action_id: int, body: ActionContinue, db: AsyncSession = Depends(get_db)):
    """Continue a completed `recaption` 5-image trial onto the remaining images in scope."""
    chat = await _get_chat(db, chat_id)
    a = await _get_action(db, chat, action_id)
    return ActionOut.model_validate(await analyst_actions.continue_recaption(db, chat, a, body))


@router.get("/datasets/{dataset_id}/image-sets/{set_id}", response_model=ImageSetInfoOut)
async def get_image_set_info(
    dataset_id: str,
    set_id: str,
    part: str | None = None,
    db: AsyncSession = Depends(get_db),
):
    """Lightweight lookup for a gallery image-set chip (Decision 25 Step 6).

    Returns `exists=False` (HTTP 200) when the set was deleted or belongs to another
    dataset so the gallery chip shows it as gone without noisy 404 console errors."""
    if part is not None and part not in image_set_service.IMAGE_SET_PARTS:
        raise HTTPException(400, f"Invalid image_set_part: {part}")
    img_set = await image_set_service.get_set(db, dataset_id, set_id)
    if img_set is None:
        return ImageSetInfoOut(
            id=set_id,
            exists=False,
            label=image_set_service.describe_set(None, part),
            part=part,
        )
    spec = {"image_set": set_id, **({"image_set_part": part} if part else {})}
    label = await analyst_refs.describe_filter_for_db(db, dataset_id, spec)
    part_rows = (await db.execute(
        select(ChatImageSetMember.part, func.count(ChatImageSetMember.image_id))
        .join(Image, Image.id == ChatImageSetMember.image_id)
        .where(
            ChatImageSetMember.set_id == img_set.id,
            Image.dataset_id == dataset_id,
            ChatImageSetMember.part.is_not(None),
        )
        .group_by(ChatImageSetMember.part)
    )).all()
    part_counts = {str(p): int(cnt) for p, cnt in part_rows if p}
    return ImageSetInfoOut(
        id=img_set.id,
        exists=True,
        kind=img_set.kind,
        label=label,
        part=part,
        member_count=img_set.member_count,
        part_counts=part_counts,
    )


@router.post(
    "/datasets/{dataset_id}/image-sets/{set_id}/save-as-label",
    response_model=SaveSetAsLabelOut,
)
async def save_image_set_as_label(
    dataset_id: str,
    set_id: str,
    body: SaveSetAsLabelRequest,
    db: AsyncSession = Depends(get_db),
):
    """Attach a global label (creating it if needed) to every live image in an image set."""
    if await db.get(Dataset, dataset_id) is None:
        raise HTTPException(404, "Dataset not found")
    ensure_not_busy(dataset_id)
    img_set = await image_set_service.get_set(db, dataset_id, set_id)
    if img_set is None:
        raise HTTPException(404, "Image set not found")

    name = label_service.clean_label_name(body.name)
    color = (body.color or "").strip() or label_service.DEFAULT_COLOR
    if not _LABEL_COLOR_RE.match(color):
        raise HTTPException(400, "color must be a hex value like #6b7280")

    stmt = (
        select(Image.id)
        .join(ChatImageSetMember, ChatImageSetMember.image_id == Image.id)
        .where(
            ChatImageSetMember.set_id == img_set.id,
            Image.dataset_id == dataset_id,
        )
        .order_by(ChatImageSetMember.rank)
    )
    if body.part is not None:
        stmt = stmt.where(ChatImageSetMember.part == body.part)
    image_ids = list((await db.scalars(stmt)).all())

    existing = await label_service.label_by_name(db, name)
    created = existing is None
    if existing is None:
        label = await label_service.create_label_row(db, name, color=color)
    else:
        label = existing

    assigned = 0
    if image_ids:
        res = await label_service.assign(db, image_ids, add=[label.id], remove=[])
        assigned = res.added
    await db.commit()

    return SaveSetAsLabelOut(
        label_id=label.id,
        label_name=label.name,
        created=created,
        assigned_count=assigned,
        total_in_set=len(image_ids),
    )


@router.post("/chats/{chat_id}/actions/{action_id}/{verb}", response_model=ActionOut)
async def act_on_action(
    chat_id: str, action_id: int, verb: Literal["reject", "undo"], db: AsyncSession = Depends(get_db),
):
    """Reject a pending action, or put a rejected one back to pending."""
    chat = await _get_chat(db, chat_id)
    a = await _get_action(db, chat, action_id)
    a = await (analyst_actions.reject(db, a) if verb == "reject" else analyst_actions.undo(db, chat, a))
    return ActionOut.model_validate(a)
