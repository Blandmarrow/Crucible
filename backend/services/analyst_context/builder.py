"""Top-level context assembly (`build_context`) for
`backend/services/analyst_context/`."""
import json
import math
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import (
    Chat,
    ChatMessage,
    Dataset,
    Image,
    OpenAIProvider,
    StyleSimilarityRun,
    TrainingRun,
)
from backend.schemas.chat import (
    PRIVACY_CATEGORIES,
    CategoryManifest,
    ContextManifest,
    ContextMessage,
    ImagePart,
    TextPart,
)
from backend.schemas.openai_provider import provider_is_billed
from backend.services import health_service
from backend.services.analyst_context.activity_sections import (
    _look_for_lines,
    _other_look_for_count,
    _past_actions_section,
    _plans_section,
)
from backend.services.analyst_context.contracts import (
    ATTACHMENTS_PROMPT,
    CHARS_PER_TOKEN,
    DATA_CLOSE,
    DATA_OPEN,
    DOCS_AND_ATTACHMENTS_TOOLS_PROMPT,
    DOCS_TOOLS_PROMPT,
    HISTORY_FLOOR_MESSAGES,
    HISTORY_STEP_SHARE,
    IMAGE_WINDOW_OUTPUT_RESERVE_MAX,
    SYSTEM_PROMPT,
    TOOL_RESULT_MIN_CHARS,
    TOOLS_PROMPT,
    USABLE_WINDOW_SHARE,
    VIEW_PROMPT,
    ContextBuild,
    _ATTACHMENT_TOOLS,
    _DOC_ONLY_TOOLS,
    _Parts,
    _Section,
    _facade_attr,
    _n_word,
    default_sizing,
    effective_privacy,
    resolve_loop_limits,
    settings_prompt,
    size_budgets,
)
from backend.services.analyst_context.dataset_sections import (
    _delta_text,
    _field_values,
    _identity_section,
    _notes_section,
    _numbers_section,
    _sample,
    _sample_section,
    _style_run_label,
    _tags_section,
    _thresholds_line,
    _versioning_summary,
    summary_of,
)
from backend.services.analyst_context.history import (
    _attachments,
    _filter_attachments,
    _history,
)
from backend.services.dataset_service import get_dataset_stats
from backend.services.threshold_service import get_thresholds


async def build_context(
    db: AsyncSession, chat: Chat, *, draft: str = "", window: int | None = None,
    draft_images: list[str] = (), draft_filter: dict | None = None, assign_numbers: bool = True,
    provider_override: OpenAIProvider | None = None,
    model_override: str | None = None,
    privacy_override: dict[str, bool] | None = None,
    exclude_message_id: int | None = None,
    allow_tools: bool = True,
    tools_omitted_reason: Literal["context_window"] | None = None,
) -> ContextBuild:
    """The messages the next send for `chat` would use, and the manifest of what they
    carry. `draft` is a message not yet stored (the preview's), with `draft_images` the
    ids attached to it, already checked as in the dataset; the send path stores the
    user's message first and passes neither. `window` is the model's context size,
    which sizes history and tool results (`size_budgets`); the preview and the send
    detect it before calling, the same way. Optional `provider_override`, `model_override`,
    and `privacy_override` let plan wakeups build context for the receiving provider and
    intersected privacy without affecting interactive chat or preview."""
    ds = await db.get(Dataset, chat.dataset_id)
    provider = (
        provider_override
        if provider_override is not None
        else (await db.get(OpenAIProvider, chat.provider_id) if chat.provider_id else None)
    )
    privacy, source = effective_privacy(provider, chat)
    if privacy_override is not None:
        privacy = {c: bool(privacy_override.get(c)) for c in PRIVACY_CATEGORIES}

    report = await health_service.get_health(db, ds.id, write_back=False)
    stats = await get_dataset_stats(db, ds.id)
    image_count = int(stats.get("image_count") or 0)
    summary = summary_of(report)

    history_rows = list((await db.execute(
        select(ChatMessage).where(ChatMessage.chat_id == chat.id).order_by(ChatMessage.seq)
    )).scalars().all())
    if exclude_message_id is not None:
        history_rows = [m for m in history_rows if m.id != exclude_message_id]
    # The newest reply the model actually wrote. Its summary is None when its context
    # carried no numbers, and then there is no delta: never one against an older reply.
    prev_reply = next(
        (m for m in reversed(history_rows) if m.role == "assistant" and m.status != "error"),
        None,
    )

    # Ordered by how often a section changes, the steadiest first (the user's call of
    # 2026-12-17): the name and goal, then the notes, then the counts and findings, which
    # move with every edit to the dataset, then the data. A server's prompt cache matches
    # a request only up to its first changed character, so what a caption job changes
    # should not sit ahead of notes it left alone.
    thresholds = await get_thresholds(db)
    versioning_line, active_branch = await _versioning_summary(db, ds, thresholds.versioning_mode)
    parts = _Parts()
    note_numbers: dict[str, list[str]] = {}
    if privacy["identity"]:
        parts.sections.append(_identity_section(ds, active_branch=active_branch))
    if privacy["notes"]:
        section, note_numbers = await _notes_section(db, ds)
        parts.sections.append(section)
    # On a real send, `chat_runner._begin` numbers an attached filter *before*
    # `build_context` runs `_look_for_lines`. Peek `draft_filter` first here too so
    # preview numbers match send order and deduplicate identically.
    draft_filter_n: int | None = None
    peeked_filters: dict[str, int] = {}
    peek_ahead = 0
    if draft_filter and not assign_numbers:
        from backend.services import analyst_refs

        draft_filter_n, is_new = await analyst_refs.peek_filter(db, chat.id, draft_filter)
        peeked_filters[analyst_refs.filter_key(draft_filter)] = draft_filter_n
        peek_ahead = int(is_new)

    training_run_count = int(
        await db.scalar(
            select(func.count(TrainingRun.id)).where(TrainingRun.dataset_id == ds.id)
        ) or 0
    )
    has_training_runs = training_run_count > 0

    action_cats: set[str] = set()
    action_carried: set[str] = set()
    plan_cats: set[str] = set()
    plan_carried: set[str] = set()
    lf_carried: set[str] = set()
    lf_lines: list[str] = []
    actions_sec: _Section | None = None
    plans_sec: _Section | None = None
    if privacy["numbers"]:
        # Late: `analyst_breakdown` builds its items from this module.
        from backend.services.analyst_breakdown import summary_line

        lf_lines, lf_carried = await _look_for_lines(
            db, chat, privacy, assign_numbers, peeked=peeked_filters, ahead=peek_ahead,
        )
        extras = await summary_line(db, ds)
        other_lf = await _other_look_for_count(db, chat)
        if other_lf:
            cue = f"{_n_word(other_lf, 'look-for run')} outside this chat"
            extras = f"{extras[:-1]}, {cue}." if extras and extras.endswith(".") else (
                f"{extras}, {cue}." if extras else f"Also here: {cue}."
            )
        if training_run_count > 0:
            cue = _n_word(training_run_count, "training run")
            extras = f"{extras[:-1]}, {cue}." if extras and extras.endswith(".") else (
                f"{extras}, {cue}." if extras else f"Also here: {cue}."
            )
        style_run = await db.scalar(
            select(StyleSimilarityRun).where(StyleSimilarityRun.dataset_id == ds.id)
        )
        parts.sections.append(_numbers_section(
            ds, report, stats, extras,
            versioning_line=versioning_line,
            thresholds_line=_thresholds_line(thresholds),
            style_run_label=_style_run_label(style_run),
        ))
        actions_sec, action_cats, action_carried = await _past_actions_section(db, chat, privacy)
        plans_sec, plan_cats, plan_carried = await _plans_section(db, chat, privacy)
        # Last of all: it is there on the send after a change and gone on the next, so
        # anywhere earlier it would move everything behind it both times.
        delta = _delta_text(prev_reply, summary, image_count)
        if delta:
            parts.tail.append(_Section("numbers", delta))
    if privacy["tags"]:
        section = await _tags_section(db, ds)
        if section is not None:
            parts.data.append(section)
    if privacy["captions"] or privacy["file_names"]:
        rows = await _sample(db, ds, privacy["captions"], stats)
        parts.data += _sample_section(rows, privacy["captions"], privacy["file_names"])
    # Look-for runs and past actions carry model-written arguments, phrases, and subfolder
    # names, so they sit inside `<dataset-data>` at the end of `parts.data` — after the
    # steadier tag/caption samples for prompt-cache stability, and emitted even when
    # `tags`, `captions`, and `file_names` are all off.
    if lf_lines:
        parts.data.append(_Section(
            "numbers",
            "## Look-for runs in this chat (newest first)\n" + "\n".join(lf_lines),
            items=len(lf_lines),
        ))
    if actions_sec is not None:
        parts.data.append(actions_sec)
    if plans_sec is not None:
        parts.data.append(plans_sec)

    # Tools, only for a model that passed the probe. Imported here: analyst_tools builds
    # on this module.
    from backend.schemas.openai_provider import tools_ok, tools_verdict
    from backend.services import analyst_tools
    from backend.services.analyst_images import (
        IMAGE_CHARS,
        VIEW_RESERVE_MAX_IMAGES,
        image_gate,
        image_tokens_for,
        image_tokens_for_size,
    )

    model = (
        model_override
        if model_override is not None
        else (chat.model or (provider.default_model if provider is not None else ""))
    ).strip()
    billed = provider is None or provider_is_billed(provider)
    max_rounds, max_calls, max_images = resolve_loop_limits(thresholds, billed=billed)
    loop_limits = dict(
        max_tool_rounds=max_rounds,
        max_calls_per_round=max_calls,
        max_images_per_reply=max_images,
    )
    # The image gates, read once: they decide the attachments' pixels and whether
    # `view_images` is offered (batch F3, ruling 6).
    from backend.models import AttributeAxis
    from backend.services import note_attachments_service

    has_attributes = bool(await db.scalar(
        select(AttributeAxis.id).where(AttributeAxis.dataset_id == ds.id).limit(1)
    ))
    has_attachments = await note_attachments_service.has_dataset_attachments(db, ds.id)
    gate = image_gate(provider, model, privacy)
    tools_passed = provider is not None and tools_ok(provider, model)
    tools_unchecked = provider is not None and tools_verdict(provider, model) is None
    candidate_tools = (
        analyst_tools.tool_specs(
            privacy,
            vision=gate is None,
            max_images=max_images,
            has_attributes=has_attributes,
            has_training_runs=has_training_runs,
            has_attachments=has_attachments,
        )
        if allow_tools and provider is not None and (tools_passed or (tools_unchecked and window and window > 0))
        else []
    )

    blocks = [s.text for s in parts.sections]
    data_text = "\n\n".join(s.text for s in parts.data if s.text)
    if data_text:
        blocks.append(f"## Data from the dataset\n{DATA_OPEN}\n{data_text}\n{DATA_CLOSE}")
    blocks += [s.text for s in parts.tail]
    if not blocks:
        blocks.append("Nothing about the dataset is shared with you in this chat; the user can change that.")
    # Actions (phase 4) act on findings, so they are offered only when the model is
    # shown the findings. Imported here, as analyst_tools is.
    from backend.services import analyst_actions

    # The label actions need Tags as well: a label name is a tag (batch D, ruling 3).
    actions = analyst_actions.offered(privacy) if privacy["numbers"] else []
    context_body = "\n\n# Context\n\n" + "\n\n".join(blocks)
    settings_text = settings_prompt(privacy)

    def _build_system(tool_list: list[dict], allow_view: bool) -> str:
        prompt = SYSTEM_PROMPT
        if settings_text:
            prompt += "\n\n" + settings_text
        if tool_list:
            tool_names = {t["function"]["name"] for t in tool_list}
            has_attachment_tools = bool(tool_names & _ATTACHMENT_TOOLS)
            has_dataset_tools = any(
                n not in (_DOC_ONLY_TOOLS | _ATTACHMENT_TOOLS) for n in tool_names
            )
            if has_dataset_tools:
                prompt += "\n\n" + TOOLS_PROMPT
                if allow_view:
                    prompt += "\n\n" + VIEW_PROMPT
            elif has_attachment_tools:
                prompt += "\n\n" + DOCS_AND_ATTACHMENTS_TOOLS_PROMPT
            else:
                prompt += "\n\n" + DOCS_TOOLS_PROMPT
            if has_attachment_tools:
                prompt += "\n\n" + ATTACHMENTS_PROMPT
        if actions:
            prompt += "\n\n" + analyst_actions.prompt_section(
                actions, tools=bool(tool_list), privacy=privacy, has_training_runs=has_training_runs,
            )
        return prompt + context_body

    lines, pixels, draft_line = await _attachments(db, chat, gate, history_rows, draft_images, can_view=False)
    per_image_tokens = image_tokens_for(provider, model)
    per_image_chars = per_image_tokens * CHARS_PER_TOKEN
    attached_image_tokens = 0
    if pixels:
        dim_rows = (await db.execute(
            select(Image.id, Image.width, Image.height).where(Image.id.in_([iid for _, iid in pixels]))
        )).all()
        dims = {iid: (w, h) for iid, w, h in dim_rows}
        attached_image_tokens = sum(
            image_tokens_for_size(provider, model, *dims.get(iid, (None, None)))
            for _, iid in pixels
        )

    omitted_reason: Literal["context_window"] | None = tools_omitted_reason
    if provider is not None and window and window > 0 and candidate_tools:
        candidate_can_view = any(t["function"]["name"] == "view_images" for t in candidate_tools)
        system_with_tools = _build_system(candidate_tools, candidate_can_view)
        newest_user_chars = (
            len(draft)
            if draft
            else (len(history_rows[-1].content) if history_rows and history_rows[-1].role == "user" else 0)
        )
        fixed_chars = len(system_with_tools) + len(json.dumps(candidate_tools)) + newest_user_chars
        fixed_tokens = math.ceil(fixed_chars / CHARS_PER_TOKEN) + attached_image_tokens
        output_reserve = min(int(provider.max_tokens), IMAGE_WINDOW_OUTPUT_RESERVE_MAX)
        min_tool_result_tokens = math.ceil(TOOL_RESULT_MIN_CHARS / CHARS_PER_TOKEN)
        if fixed_tokens + output_reserve + min_tool_result_tokens > int(window * USABLE_WINDOW_SHARE):
            candidate_tools = []
            omitted_reason = "context_window"

    tools = candidate_tools if tools_passed else []
    can_view = any(t["function"]["name"] == "view_images" for t in tools)
    system = _build_system(tools, can_view)
    if can_view and lines:
        lines, pixels, draft_line = await _attachments(db, chat, gate, history_rows, draft_images, can_view=True)

    is_live_send = assign_numbers and not draft.strip() and draft_filter is None
    filter_lines, draft_filter_line, filter_warnings, filter_cats = await _filter_attachments(
        db, chat, history_rows, draft_filter, privacy, draft_n=draft_filter_n,
        is_live_send=is_live_send,
    )
    for mid, fline in filter_lines.items():
        lines[mid] = f"{lines[mid]}\n{fline}" if mid in lines else fline
    if draft_filter_line:
        draft_line = f"{draft_line}\n{draft_filter_line}" if draft_line else draft_filter_line
    if provider is None:
        sizing = default_sizing(**loop_limits)
        step_basis = sizing.history_chars
    else:
        # Room for the images `view_images` may add during the reply, which stay for its
        # later rounds (the F3 review): history and tool text are sized around them, capped
        # at `VIEW_RESERVE_MAX_IMAGES` (8) images and at `IMAGE_CHARS` (1,000 tokens) per
        # image up front so efficient models gain history room while large `max_image_px`
        # settings never starve chat history (Decision 25 Step 4; runtime
        # `images_fitting_window` caps further images per round at full `per_image_tokens`).
        viewable = min(max_images, VIEW_RESERVE_MAX_IMAGES) if can_view else 0
        steady = (
            len(system)
            + (len(json.dumps(tools)) if tools else 0)
            + viewable * min(per_image_chars, IMAGE_CHARS)
        )
        sized = dict(
            max_tokens=provider.max_tokens, tools_offered=bool(tools), billed=billed,
            billed_cap=thresholds.analyst_billed_history_chars, local_cap=thresholds.analyst_local_history_chars,
            **loop_limits,
        )
        sizing = size_budgets(window, fixed_chars=steady + attached_image_tokens * CHARS_PER_TOKEN, **sized)
        # The history's step is sized without this send's attached images. They take room
        # from a window-sized budget on the one send that carries them, and a step that
        # shrank with it would move every block on that send and back on the next, with
        # the system message unchanged both times (the review of 2026-12-17).
        step_basis = size_budgets(window, fixed_chars=steady, **sized).history_chars if pixels else sizing.history_chars
    # The preview's draft is the send's newest stored message, stored as typed: it counts
    # against the history and its floor here as it will there.
    # Images attached before any text is typed still show in the preview.
    if draft_line:
        draft = draft + "\n\n" + draft_line if draft.strip() else draft_line
    pending = bool(draft.strip())
    carried: set[str] = set()
    trailing_notes: list[str] = []
    # The step comes from the whole budget, not from what the draft leaves of it, so the
    # preview's blocks are the send's; and not from what attached images leave of it.
    history_fn = _facade_attr("_history", _history)
    history, kept, dropped, withheld = history_fn(
        history_rows, sizing.history_chars - (len(draft) if pending else 0), privacy,
        floor=HISTORY_FLOOR_MESSAGES - (1 if pending else 0), lines=lines, carried=carried,
        step=int(step_basis * HISTORY_STEP_SHARE), trailing_notes=trailing_notes,
    )
    # Record the source replies' categories for any echoed past-action arguments or
    # look-for phrases so transitive withholding still fires even after the originating
    # reply drops out of the history budget.
    carried |= action_carried | lf_carried | plan_carried
    messages = [ContextMessage(role="system", content=system), *history]
    if draft.strip():
        if messages[-1].role == "user":
            messages[-1] = ContextMessage(role="user", content=messages[-1].content + "\n\n" + draft)
        else:
            draft_text = "\n".join(trailing_notes) + "\n\n" + draft if trailing_notes else draft
            messages.append(ContextMessage(role="user", content=draft_text))
    # The images whose pixels go ride on the newest user message, where the pending ones
    # are: its text, then each image under its number, so the model can tell them apart.
    if pixels and messages[-1].role == "user":
        with_images: list = [TextPart(text=messages[-1].content)]
        for n, image_id in pixels:
            with_images += [TextPart(text=f"[[image:{n}]]"), ImagePart(number=n, image_id=image_id)]
        messages[-1] = ContextMessage(role="user", content=with_images)
    else:
        pixels = []

    categories = {c: CategoryManifest(sent=False) for c in PRIVACY_CATEGORIES}
    for s in (*parts.sections, *parts.data, *parts.tail):
        entry = categories[s.category]
        entry.sent = True
        entry.chars += len(s.text)
        entry.items += s.items
    if pixels:
        categories["images"] = CategoryManifest(sent=True, items=len(pixels))
    # Any category exposed by a pending/draft attached gallery filter or past action
    # summary is marked sent so `_sent_then` properly withholds the reply if privacy
    # is tightened later.
    for cat in filter_cats | action_cats | plan_cats:
        if cat in categories:
            categories[cat].sent = True
    # The tool schemas travel with every request that offers them, so they count. Attached
    # images count at their size-adjusted per-image tokens (`image_tokens_for_size`).
    total_chars = sum(len(m.text()) for m in messages) + (len(json.dumps(tools)) if tools else 0)
    manifest = ContextManifest(
        categories=categories,
        privacy_source=source,
        history_messages=kept,
        history_dropped=dropped,
        history_withheld=withheld,
        history_categories=sorted(carried),
        total_chars=total_chars,
        estimated_tokens=math.ceil(total_chars / CHARS_PER_TOKEN) + (attached_image_tokens if pixels else 0),
        history_budget_chars=sizing.history_chars,
        tool_turn_chars=sizing.tool_turn_chars if tools else None,
        tool_result_chars=sizing.tool_result_chars if tools else None,
        max_tool_rounds=sizing.max_tool_rounds if tools else None,
        max_calls_per_round=sizing.max_calls_per_round if tools else None,
        max_images_per_reply=sizing.max_images_per_reply if can_view else None,
        sizing=sizing.source,
        note_numbers=note_numbers,
        field_values=_field_values(ds, privacy),
        tools_offered=[t["function"]["name"] for t in tools],
        tools_omitted_reason=omitted_reason,
        actions_offered=actions,
        images_sent=[n for n, _ in pixels],
    )
    return ContextBuild(
        messages=messages,
        manifest=manifest,
        privacy=privacy,
        findings_summary=summary if privacy["numbers"] else None,
        image_count=image_count if privacy["numbers"] else None,
        tools=tools,
        sizing=sizing,
        images_ok=gate is None,
        has_attributes=has_attributes,
        has_training_runs=has_training_runs,
        has_attachments=has_attachments,
        filter_privacy_warnings=filter_warnings,
    )
