"""Sending an analyst chat message and streaming the reply (M12 phase 2b).

The order of a send, each step for a reason:

1. **Refusals first, before anything is stored**: no provider or model, a reply still
   being written for this chat, or a billed provider's token budget that the estimate
   would pass (the 409 names the numbers).
2. **Both rows are stored before the call**: the user's message, then an assistant row
   with `status="partial"` carrying the manifest of what its context sent. A reload
   during the stream finds the reply so far; a crash leaves a `partial` row that the
   startup sweep (`mark_interrupted`) turns into `error: interrupted`.
3. **A background task owns the call**, not the request handler, so a closed tab or a
   dropped connection lets the reply finish. It holds one of the provider's shared slots
   (`llm_limiter`), streams through `ml.chat_stream`, and writes the text so far about
   once a second.
4. **Usage is committed before the reply**: the `llm_usage` row first, in its own
   commit, then the message. A failed or cancelled call that reached the server still
   records what it used (the paid-call cap's rule, `docs/dev/comfyui/run-budgets.md`),
   estimated from characters when the server reported nothing.

**Tools (M12 phase 3d).** When the chat's model passed the tool-call probe, a reply may
take several calls to the model: each round that ends in tool calls has its usage
committed at once, its calls run through `analyst_tools.run_tool` and stored as
`ChatToolCall` rows, and the results go back in the next call. A cap on rounds and on
result characters injects a wrap-up notice and keeps `tool_choice="auto"`, refusing a
further tool call at most once; the budget is checked again before every round. See
docs/dev/analyst/tool-loop.md.

Live events go to whoever is listening, through one queue per listener: `start` (with
the text so far, and the tool calls so far, so a reconnect resumes), `delta`,
`tool_call`, `tool_result`, `usage`, then `done` or `error`. The
API key is loaded from the provider row at send time and never enters a log line, an
event or a stored row; an error message is scrubbed of it. See docs/dev/analyst/sending.md.
"""
import asyncio
import contextlib
import itertools
import json
import logging
import math
import re
from dataclasses import dataclass, field
from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import utcnow
from backend.ml import openai_compat_captioner
from backend.ml.chat_stream import ChatStreamError, stream_chat
from backend.models import Chat, ChatMessage, ChatRef, ChatToolCall, Dataset, LlmUsage, OpenAIProvider
from backend.schemas.chat import (
    BudgetOut,
    CategoryManifest,
    ChatMessageOut,
    ContextOut,
    ImagePart,
    TextPart,
    ToolCallOut,
)
from backend.schemas.openai_provider import provider_is_billed
from backend.services import (
    analyst_actions,
    analyst_images,
    analyst_refs,
    analyst_tools,
    context_window,
    health_service,
    llm_limiter,
    llm_server,
    note_proposals,
    user_docs_service,
)
from backend.services.analyst_context import (
    CHARS_PER_TOKEN,
    TOOL_RESULT_MIN_CHARS,
    TOOL_TURN_MIN_CHARS,
    USABLE_WINDOW_SHARE,
    Sizing,
    build_context,
    default_sizing,
    render_tool_result,
)
from backend.services.threshold_service import get_thresholds
from backend.services.tool_leak_guard import ToolCallLeakFilter

logger = logging.getLogger(__name__)

# How long the first text may take when a provider has no positive `timeout_s`, and how
# long the stream may then go quiet by default. Module constants so a test can shorten them.
FIRST_TOKEN_S = 180.0
_DEFAULT_IDLE_S = 60.0
IDLE_S = _DEFAULT_IDLE_S
# How often the reply so far is written to its row while it streams.
FLUSH_EVERY_S = 1.0
# The Related findings strip: the model's valid references first, then the most severe
# open findings until there are this many, never more than `RELATED_MAX`.
RELATED_MIN = 3
RELATED_MAX = 6
TITLE_MAX = 60
# The tool loop (phase 3d, Decision 25 Steps 2 & 4). Active limits (`max_tool_rounds`,
# `max_calls_per_round`, `max_images_per_reply`) come from `Sizing` (resolved per send from
# `ThresholdSettings`). Rounds that may call tools run until a cap is hit, then a wrap-up
# round tells the model which limit was reached (still under `tool_choice="auto"`, with a
# single tool-refusal fallback so local servers do not disable tool-call parsing and leak
# raw tags). Calls past `sizing.max_calls_per_round` in one round are answered with an
# error, not run.
WRAPUP_REFUSAL = (
    "Tool limit reached for this turn. Do not call any more tools; "
    "write your final answer now from the results above."
)
# The most of a call's raw arguments stored on its row.
ARGUMENTS_MAX_CHARS = 20_000

# Fixed patterns, so stdlib `re` is safe (CLAUDE.md § client-supplied regex).
FINDING_REF_RE = re.compile(r"\[\[finding:([a-z0-9_]+)\]\]")
NUMBER_REF_RE = re.compile(r"\[\[(image|filter):(\d{1,7})\]\]")
DOC_REF_RE = re.compile(
    r"\[\[doc:([a-z0-9-]+(?:\.md)?)(?:#([a-z0-9-]+))?\]\]",
    re.IGNORECASE,
)
_SUGGESTION_BLOCKS_RE = re.compile(
    r"```[ \t]*crucible-(?:notes|actions|content-groups|recaption)[ \t]*\r?\n.*?(?:^[ \t]*```|\Z)",
    re.DOTALL | re.IGNORECASE | re.MULTILINE,
)
MAX_INVALID_REFS = 20

INTERRUPTED_DETAIL = "Crucible stopped before the reply finished."
TERMINAL_EVENTS = ("done", "error")


@dataclass
class _Provider:
    """What the call needs from the provider row, read once at send time."""
    id: str
    base_url: str
    api_key: str = field(repr=False)  # never in a repr, a log line or a traceback's locals
    timeout_s: float = 0.0
    max_tokens: int = 0
    max_concurrent: int = 1
    billed: bool = False
    # The long side `view_images` sends an image at (batch F3, ruling 9).
    max_image_px: int = 0
    # Resolved per-image input token budget for this provider/model (measured in Check vision
    # when `max_image_px` matches, else fallback).
    image_tokens: int = analyst_images.IMAGE_TOKENS
    name: str = ""


def provider_snapshot(provider: OpenAIProvider, model: str | None = None) -> _Provider:
    """What a call needs from the provider row, read once before it starts. The probes
    (`tool_probe.py`, `vision_probe.py`, `logprobs_probe.py`) take the same snapshot."""
    resolved_model = model or getattr(provider, "default_model", None)
    return _Provider(
        id=provider.id, base_url=provider.base_url, api_key=provider.api_key or "",
        timeout_s=float(provider.timeout_s), max_tokens=int(provider.max_tokens),
        max_concurrent=int(provider.max_concurrent), billed=provider_is_billed(provider),
        max_image_px=int(provider.max_image_px or 0),
        image_tokens=analyst_images.image_tokens_for(provider, resolved_model),
        name=getattr(provider, "name", "") or "",
    )


@dataclass
class _Run:
    chat_id: str
    dataset_id: str
    message_id: int
    user_message_id: int
    parts: list[str] = field(default_factory=list)
    listeners: set[asyncio.Queue] = field(default_factory=set)
    task: asyncio.Task | None = None
    user_cancelled: bool = False
    # Set once the call is over and the reply is being stored: from then on a Stop, a
    # delete or a shutdown waits for the store instead of cancelling it.
    ending: bool = False
    final: tuple[str, dict] | None = None
    # The stored tool calls so far, as `ToolCallOut` payloads, for a listener that joins
    # mid-reply.
    tool_calls: list[dict] = field(default_factory=list)
    # This send's hold on the daily budget (`_hold`), None for a provider that is not billed.
    hold: int | None = None
    # Input tokens read from the server's prompt cache, summed over the turn's recorded
    # calls that said (`chat_stream.cached_tokens`); None while none has.
    tokens_cached: int | None = None
    # Active queue-wait notice (`waiting_for_slot`), replayed in `start` on page reload.
    waiting_reason: str = ""
    # Staged `propose_plan` draft from this reply's tool loop; persisted only on clean complete.
    staged_plan: dict | None = None

    def add_cached(self, cached: int | None) -> None:
        if cached is not None:
            self.tokens_cached = (self.tokens_cached or 0) + cached

    @property
    def text(self) -> str:
        return "".join(self.parts)

    def start_event(self) -> tuple[str, dict]:
        return "start", {
            "chat_id": self.chat_id,
            "message_id": self.message_id,
            "user_message_id": self.user_message_id,
            "content": self.text,
            "tool_calls": list(self.tool_calls),
            "waiting_reason": self.waiting_reason,
        }

    def emit(self, event: str, data: dict) -> None:
        for q in list(self.listeners):
            q.put_nowait((event, data))


# message id -> its run, while the reply is being written.
_runs: dict[int, _Run] = {}
@dataclass
class _Starting:
    dataset_id: str
    # Set when `start` has left: its run is registered by then, or the send was refused.
    done: asyncio.Event = field(default_factory=asyncio.Event)


# Chats with a send between its refusal checks and its run being registered: `start`
# awaits several times in that window, and a double-click must not slip a second send in.
# A delete waits for it too (`_starts_settled`).
_starting: dict[str, _Starting] = {}
# Chats and datasets a delete route is working on (`deleting`): `start` refuses them.
_deleting_chats: set[str] = set()
_deleting_datasets: set[str] = set()
DELETING_MSG = "This chat is being deleted."


def active_for_chat(chat_id: str) -> _Run | None:
    return next((r for r in _runs.values() if r.chat_id == chat_id), None)


def get_run(message_id: int) -> _Run | None:
    return _runs.get(message_id)


def local_day() -> str:
    """The daily budget's key: the machine's local calendar date."""
    return datetime.now().strftime("%Y-%m-%d")


def scrub(text: str, secret: str) -> str:
    """An error message fit to store and show: without the key, at most 500 chars."""
    if secret and len(secret) >= 4:
        text = text.replace(secret, "***")
    return text[:500]


def estimate_tokens(chars: int) -> int:
    return math.ceil(chars / CHARS_PER_TOKEN)


# --- Budgets -------------------------------------------------------------------------


async def billed_used(db: AsyncSession, *, chat_id: str | None = None) -> int:
    """Billed tokens used by one interactive chat (`source == "chat"`), or across all
    billed calls today (`local_day`) when `chat_id` is None. Summed from `llm_usage` rows
    each time so there is no counter to drift: batch/plan jobs never eat into a chat's
    per-chat cap, while the daily total sums every billed source."""
    total = func.coalesce(func.sum(LlmUsage.tokens_in + LlmUsage.tokens_out), 0)
    if chat_id is not None:
        clauses = (
            LlmUsage.chat_id == chat_id,
            LlmUsage.source == "chat",
            LlmUsage.billed.is_(True),
        )
    else:
        clauses = (LlmUsage.day == local_day(), LlmUsage.billed.is_(True))
    return int(await db.scalar(select(total).where(*clauses)) or 0)


async def billed_used_for_plan(
    db: AsyncSession, plan_id: str, *, include_free: bool = False
) -> int:
    """Tokens recorded against one `AnalystPlan` (`LlmUsage.plan_id == plan_id`).

    By default sums billed rows only; pass `include_free=True` when enforcing an
    explicit per-plan token cap on a local/free provider.
    """
    total = func.coalesce(func.sum(LlmUsage.tokens_in + LlmUsage.tokens_out), 0)
    clauses = [LlmUsage.plan_id == plan_id]
    if not include_free:
        clauses.append(LlmUsage.billed.is_(True))
    return int(await db.scalar(select(total).where(*clauses)) or 0)


async def record_llm_usage(
    *,
    provider_id: str | None,
    tokens_in: int,
    tokens_out: int,
    billed: bool,
    source: str = "chat",
    chat_id: str | None = None,
    message_id: int | None = None,
    tokens_cached: int | None = None,
    estimated: bool = False,
    job_id: str | None = None,
    plan_id: str | None = None,
    session: AsyncSession | None = None,
) -> None:
    """Persist one `llm_usage` row through the single shared ledger writer.

    When `session` is provided, adds the row to that session (caller commits); otherwise
    opens its own `AsyncSessionLocal()` and commits immediately."""
    from backend.database import AsyncSessionLocal

    async def _write(s: AsyncSession) -> None:
        s.add(LlmUsage(
            day=local_day(),
            chat_id=chat_id,
            message_id=message_id,
            provider_id=await live_provider_id(s, provider_id),
            tokens_in=max(0, int(tokens_in)),
            tokens_out=max(0, int(tokens_out)),
            tokens_cached=tokens_cached,
            estimated=estimated,
            billed=billed,
            source=source,
            job_id=job_id,
            plan_id=plan_id,
        ))

    if session is not None:
        await _write(session)
        return
    async with AsyncSessionLocal() as s:
        await _write(s)
        await s.commit()


# The estimates of billed sends still in flight. A reply records its usage only when its
# call ends, so until then the rows say nothing of it: two chats on one billed provider,
# sent together, each passed the daily budget's check on the same room and went past it
# between them (the final review of 2026-12-16). A send holds its estimate from before
# its check until its task is done, and every other check counts the holds. In memory
# only: a restart ends the replies in flight with it. The chat's own budget needs none,
# since a chat writes one reply at a time. A caption check or look-for job is not held:
# it records each call as it ends, so only its calls in flight are unseen.
_holds: dict[int, int] = {}
_hold_ids = itertools.count(1)


def _hold(estimate: int) -> int:
    key = next(_hold_ids)
    _holds[key] = estimate
    return key


def _release(key: int | None) -> None:
    if key is not None:
        _holds.pop(key, None)


def held(own: int | None = None) -> int:
    """Tokens held for billed replies still being written, `own`'s aside."""
    return sum(estimate for key, estimate in _holds.items() if key != own)


async def budget_status(
    db: AsyncSession, chat: Chat, provider: OpenAIProvider | None, estimate: int, *, own_hold: int | None = None,
) -> BudgetOut:
    """Where this chat and today stand against the budgets, for a send of about
    `estimate` tokens. Only billed providers meet them; billed usage alone counts, with
    what other sends in flight hold (`_hold`) beside the day's."""
    settings = await get_thresholds(db)
    billed = provider is not None and provider_is_billed(provider)
    chat_used = await billed_used(db, chat_id=chat.id)
    day_used = await billed_used(db)
    day_held = held(own_hold)
    over = billed and (
        chat_used + estimate > settings.analyst_chat_budget_tokens
        or day_used + day_held + estimate > settings.analyst_daily_budget_tokens
    )
    return BudgetOut(
        billed=billed,
        estimate=estimate,
        chat_used=chat_used,
        chat_budget=settings.analyst_chat_budget_tokens,
        day_used=day_used,
        day_held=day_held,
        day_budget=settings.analyst_daily_budget_tokens,
        would_exceed=over,
    )


def _held_words(day_held: int) -> str:
    return f" (and {day_held:,} more held for replies still being written)" if day_held else ""


async def live_provider_id(s: AsyncSession, provider_id: str | None) -> str | None:
    """`provider_id` for an `llm_usage` row: None once the provider is gone.

    The column is a foreign key and foreign keys are enforced, so a provider deleted
    while its call ran failed the insert: the call was billed, no row recorded it, the
    budgets under-counted, and the chat stored a reply that had arrived whole as "could
    not save this reply" (the final review of 2026-12-16). `billed` is on the row itself,
    so one with no provider still counts."""
    if provider_id is None:
        return None
    return await s.scalar(select(OpenAIProvider.id).where(OpenAIProvider.id == provider_id))


def send_estimate(input_tokens: int, provider: OpenAIProvider | None) -> int:
    """The tokens a send could cost at most: its context plus a full-length reply."""
    return input_tokens + (provider.max_tokens if provider is not None else 0)


# --- The context window ------------------------------------------------------------------

# A reply that ended at `finish_reason: "length"` having written less than this share of
# Max tokens was not stopped by Max tokens: the model's context filled up first.
MAX_TOKENS_SHARE = 0.95


def context_status(prompt: int, provider: OpenAIProvider, window: "context_window.ContextWindow",
                   tools_offered: bool, tool_turn_chars: int | None = None) -> ContextOut:
    """How a send of about `prompt` tokens sits in the window, for the composer's meter.

    `tight` reads the reply's own room, Max tokens, alone. The tool results a reply that
    uses tools may add to its later requests (up to `tool_turn_chars`, the send's
    `Sizing.tool_turn_chars`) are reported as
    `tool_reserve` and not counted: on an 8k model they would make every chat `tight`
    from its first message, and a warning that never clears is one nobody reads."""
    reserve = int(provider.max_tokens)
    tool_reserve = estimate_tokens(tool_turn_chars or default_sizing().tool_turn_chars) if tools_offered else 0
    if window.tokens is None:
        state = "unknown"
    elif prompt > window.tokens:
        state = "over"
    elif prompt + reserve > window.tokens:
        state = "tight"
    else:
        state = "ok"
    return ContextOut(window=window.tokens, source=window.source, detail=window.detail,
                      prompt=prompt, reply_reserve=reserve, tool_reserve=tool_reserve, state=state)


def overflow_detail(prompt: int, window: int | None, server_text: str) -> str:
    """The stored message of a request the server refused as too big for its context."""
    size = f"the model's context of {window:,} tokens" if window else "the model's context"
    return (f"This chat's request, about {prompt:,} tokens, is too big for {size}. Start a new chat, "
            f"or send less: turn categories off under What gets sent. The server said: {server_text}")


def length_ending(tokens_in: int | None, tokens_out: int | None, max_tokens: int,
                  window: int | None) -> tuple[str, str]:
    """(error_kind, detail) for a reply that ended at `finish_reason: "length"`.

    Max tokens and a full context end a reply the same way, so the reply's own size tells
    them apart: one that wrote well under Max tokens was stopped by the context. With no
    usage from the server the sizes are guesses, and the message names both causes."""
    if tokens_in is None or tokens_out is None:
        return "length", ("The reply was cut off, by the provider's Max tokens or by the model's context "
                          "filling up (Settings → LLM Providers).")
    if tokens_out < MAX_TOKENS_SHARE * max_tokens:
        used = (f"the request took {tokens_in:,} tokens and the reply {tokens_out:,}, well under "
                f"Max tokens ({max_tokens:,})")
        if window and tokens_in + tokens_out >= MAX_TOKENS_SHARE * window:
            return "context_full", (f"The reply was cut off when the model's context of {window:,} tokens "
                                    f"filled up: {used}. Start a new chat, or send less.")
        if window:
            # A known window that was not reached: not the context. The likely cause is the
            # server's own output cap (llama.cpp's `-n`, a model's limit below Max tokens).
            return "length", (f"The reply was cut off before Max tokens and well inside the model's "
                              f"context of {window:,} tokens: {used}. The server's own limit on a reply "
                              "probably stopped it.")
        return "context_full", (f"The reply was cut off before Max tokens, so the model's context probably "
                                f"filled up: {used}. Start a new chat, or send less.")
    return "length", "The reply was cut off by the provider's Max tokens (Settings → LLM Providers)."


# --- Starting a send -------------------------------------------------------------------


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
    window = (await context_window.detect(provider, model)).tokens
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
        return await _begin(db, chat, content, provider, model, image_ids, canon_filter, window, hold)
    except BaseException:
        # Nothing was sent: the run that would have released the hold never started.
        _release(hold)
        raise


async def _begin(
    db: AsyncSession, chat: Chat, content: str, provider: OpenAIProvider, model: str, image_ids: list[str],
    canon_filter: dict | None, window: int | None, hold: int | None,
) -> _Run:
    """Store both rows and start the call, once `_start` has let the send through."""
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
    run.task = asyncio.create_task(
        _execute(run, cfg, model, messages, built.tools, built.privacy, window, built.sizing,
                 images_ok=built.images_ok, has_attributes=built.has_attributes))
    # However the task ends, and after its usage is recorded: the rows speak for it then.
    run.task.add_done_callback(lambda _task: _release(hold))
    return run


# --- The call --------------------------------------------------------------------------


async def _flush_loop(run: _Run) -> None:
    """Write the reply so far to its row about once a second."""
    from backend.database import AsyncSessionLocal

    written = 0
    while True:
        await asyncio.sleep(FLUSH_EVERY_S)
        text = run.text
        if len(text) == written:
            continue
        try:
            async with AsyncSessionLocal() as s:
                await s.execute(
                    update(ChatMessage).where(ChatMessage.id == run.message_id).values(content=text)
                )
                await s.commit()
            written = len(text)
        except Exception:  # noqa: BLE001 — the final write still lands
            logger.warning("Could not save the partial reply of chat message %s", run.message_id, exc_info=True)


def _request_chars(
    messages: list[dict], tools: list[dict], *, image_tokens: int = analyst_images.IMAGE_TOKENS,
) -> int:
    """A character count of a request, for a token estimate when the server reports none
    and for the budget check between rounds."""
    # `ensure_ascii=False`: a `\uXXXX` escape would count one character as six. An image
    # counts as `image_tokens * 4`, never its base64 (batch F2).
    return analyst_images.request_chars(messages, image_tokens=image_tokens) + (
        len(json.dumps(tools, ensure_ascii=False)) if tools else 0)


def _effective_prompt_tokens(
    prompt_chars: int, last_actual_in: int | None = None, last_prompt_chars: int = 0,
) -> int:
    """Input token estimate for the upcoming request, anchored upward to the server's real
    `tokens_in` from the last completed round when that exceeded our estimate. Never lowers
    below `estimate_tokens(prompt_chars)` so a server omitting tool or image tokens from
    `usage.prompt_tokens` cannot cause an under-estimate."""
    est = estimate_tokens(prompt_chars)
    if last_actual_in is None:
        return est
    anchored = last_actual_in + estimate_tokens(max(0, prompt_chars - last_prompt_chars))
    return max(est, anchored)


async def _budget_stop(
    run: _Run, cfg: _Provider, chars: int, *, prompt_tokens: int | None = None,
) -> str | None:
    """Before a round after the first: why it may not run, or None. Only a billed
    provider meets the budgets, as at the send."""
    from backend.database import AsyncSessionLocal

    if not cfg.billed:
        return None
    estimate = (estimate_tokens(chars) if prompt_tokens is None else prompt_tokens) + cfg.max_tokens
    async with AsyncSessionLocal() as s:
        settings = await get_thresholds(s)
        chat_used = await billed_used(s, chat_id=run.chat_id)
        day_used = await billed_used(s)
    # Other sends' holds count; this one's own covered its first call, now recorded.
    day_held = held(run.hold)
    if (chat_used + estimate <= settings.analyst_chat_budget_tokens
            and day_used + day_held + estimate <= settings.analyst_daily_budget_tokens):
        return None
    return (
        f"The reply stopped before its next step, which could use about {estimate:,} tokens: this chat "
        f"has used {chat_used:,} of {settings.analyst_chat_budget_tokens:,}, and today's chats {day_used:,} "
        f"of {settings.analyst_daily_budget_tokens:,}{_held_words(day_held)}. Raise the budgets in "
        f"Settings → Analyst."
    )


async def _record_round(
    run: _Run, cfg: _Provider, tokens: tuple[int, int, bool], totals: list, cached: int | None = None,
) -> None:
    """Commit one finished tool round's usage at once, before its tools run: a crash or
    a Stop later in the turn must not lose a call that may have been billed. `cached` is
    the part of the round's input the server read from its prompt cache, when it said."""
    tokens_in, tokens_out, estimated = tokens
    await record_llm_usage(
        provider_id=cfg.id,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        tokens_cached=cached,
        estimated=estimated,
        billed=cfg.billed,
        source="chat",
        chat_id=run.chat_id,
        message_id=run.message_id,
    )
    totals[0] += tokens_in
    totals[1] += tokens_out
    totals[2] = totals[2] or estimated
    totals[3] += 1
    run.add_cached(cached)
    run.emit("usage", {"tokens_in": totals[0], "tokens_out": totals[1], "estimated": totals[2],
                       "tokens_cached": run.tokens_cached})


def first_token_limit(cfg: _Provider) -> float:
    """How long the first text or tool-call piece may take: the provider's configured
    `timeout_s` directly when positive, falling back to `FIRST_TOKEN_S` otherwise."""
    timeout_s = float(getattr(cfg, "timeout_s", 0.0) or 0.0)
    return timeout_s if timeout_s > 0 else float(FIRST_TOKEN_S)


def idle_limit(cfg: _Provider) -> float:
    """How long an active stream may go quiet between chunks.

    Honors test monkeypatches of `IDLE_S` (anything != 60.0). Otherwise scales smoothly
    with `cfg.timeout_s`: capped at `timeout_s` for short timeouts (< 60 s), 60 s for
    60..120 s, and `timeout_s / 2` for long timeouts (> 120 s) so reasoning pauses do
    not time out prematurely."""
    if IDLE_S != _DEFAULT_IDLE_S:
        return float(IDLE_S)
    timeout_s = float(getattr(cfg, "timeout_s", 0.0) or 0.0)
    if timeout_s <= 0:
        return float(IDLE_S)
    return min(timeout_s, max(float(IDLE_S), timeout_s / 2.0))


# Cap the output-token reserve used when sizing remaining `view_images` room:
# reasoning models often configure `max_tokens` to 16,000+ as a ceiling for occasional
# long thinking, while `USABLE_WINDOW_SHARE` (0.85) already holds back 15% of the window.
IMAGE_WINDOW_OUTPUT_RESERVE_MAX = 4_000


def images_fitting_window(
    window: int | None, prompt_chars: int, max_tokens: int, remaining_limit: int, *,
    image_tokens: int = analyst_images.IMAGE_TOKENS,
    prompt_tokens: int | None = None,
) -> int:
    """How many more images `view_images` may add in the upcoming round without pushing
    the grown request past `USABLE_WINDOW_SHARE` of a known context window (reserving at
    most `IMAGE_WINDOW_OUTPUT_RESERVE_MAX` of `max_tokens`). Never raises
    `remaining_limit`; when `window` is unknown, returns `remaining_limit` unchanged."""
    if remaining_limit <= 0 or not window or window <= 0:
        return max(0, remaining_limit)
    usable_tokens = int(window * USABLE_WINDOW_SHARE)
    output_reserve = min(int(max_tokens), IMAGE_WINDOW_OUTPUT_RESERVE_MAX)
    used_tokens = (estimate_tokens(prompt_chars) if prompt_tokens is None else prompt_tokens) + output_reserve
    room_tokens = usable_tokens - used_tokens
    if room_tokens <= 0:
        return 0
    return min(remaining_limit, room_tokens // max(1, image_tokens))


def effective_tool_turn_chars(
    window: int | None, prompt_chars: int, max_tokens: int,
    sizing: Sizing, tool_chars: int, viewed: int, *,
    prompt_tokens: int | None = None,
    image_tokens: int = analyst_images.IMAGE_TOKENS,
) -> int:
    """Effective turn cap on tool-result characters for the upcoming round or call.

    Once viewed images exceed the upfront `view_images` reserve on a known context window
    (`VIEW_RESERVE_MAX_IMAGES * min(image_tokens, IMAGE_TOKENS)` — identical to `viewed > 8`
    for models at `<= 1,000` tokens/image) — or when real server `tokens_in` (`prompt_tokens`)
    exceeded our character estimate — hold remaining tool text to what `USABLE_WINDOW_SHARE`
    leaves (reserving at most `IMAGE_WINDOW_OUTPUT_RESERVE_MAX` of `max_tokens`, matching
    `images_fitting_window`). When only the server's count triggered the cut (viewed images
    still inside the upfront reserve), keep the `TOOL_TURN_MIN_CHARS` (6,000) floor as long
    as the prompt, the remaining floor, and the output reserve fit the whole window. When
    neither condition fired, or `window` is unknown, returns `sizing.tool_turn_chars`."""
    if not window or window <= 0:
        return sizing.tool_turn_chars
    est_tokens = estimate_tokens(prompt_chars)
    used_tokens = est_tokens if prompt_tokens is None else prompt_tokens
    per_img = max(1, int(image_tokens))
    reserved_img_tokens = (
        analyst_images.VIEW_RESERVE_MAX_IMAGES
        * min(per_img, analyst_images.IMAGE_TOKENS)
    )
    over_image_reserve = viewed * per_img > reserved_img_tokens
    server_overshoot = used_tokens > est_tokens
    if not over_image_reserve and not server_overshoot:
        return sizing.tool_turn_chars
    usable_tokens = int(window * USABLE_WINDOW_SHARE)
    output_reserve = min(int(max_tokens), IMAGE_WINDOW_OUTPUT_RESERVE_MAX)
    room_tokens = usable_tokens - used_tokens - output_reserve
    cap = min(sizing.tool_turn_chars, tool_chars + max(0, room_tokens) * CHARS_PER_TOKEN)
    if not over_image_reserve:
        floor = min(sizing.tool_turn_chars, TOOL_TURN_MIN_CHARS)
        floor_rem_tokens = estimate_tokens(max(0, floor - tool_chars))
        if used_tokens + floor_rem_tokens + output_reserve <= window:
            cap = max(cap, floor)
    return cap


def _wrapup_notice(hit_rounds: bool, max_rounds: int) -> str:
    if hit_rounds:
        limit_words = f"the tool-step limit ({max_rounds} step{'s' if max_rounds != 1 else ''})"
    else:
        limit_words = "the tool-result size limit"
    return (
        f"You have reached {limit_words} for this reply. "
        "Do not call any more tools; answer the user now from the results you already have."
    )


def _append_wrapup_notice(messages: list[dict], notice: str) -> None:
    """Add the wrap-up notice without breaking strict role order:
    - Merge into a trailing `user` message (e.g. when `view_images` just sent pictures)
      so strict chat templates never see consecutive `user` turns.
    - Append to a trailing `tool` message so strict servers (e.g. Mistral) never see a
      `user` message straight after a `tool` message.
    - Otherwise append a new `user` message."""
    if messages and messages[-1].get("role") in ("user", "tool"):
        content = messages[-1].get("content")
        if isinstance(content, list):
            content.append({"type": "text", "text": notice})
        else:
            messages[-1]["content"] = f"{content}\n\n{notice}" if content else notice
    else:
        messages.append({"role": "user", "content": notice})


def result_cap(sizing: Sizing, tool_chars: int, calls: int, *, turn_cap: int | None = None) -> int:
    """One result's cap in a round of `calls`: at most its share of what the turn has left,
    so a round of several calls cannot carry the turn far past its cap. `_run_tools` also
    stops running calls in a round once less than `TOOL_RESULT_MIN_CHARS` remains."""
    cap = sizing.tool_turn_chars if turn_cap is None else turn_cap
    share = (cap - tool_chars) // max(1, min(calls, sizing.max_calls_per_round))
    return max(min(sizing.tool_result_chars, share), TOOL_RESULT_MIN_CHARS)


async def _run_tools(run: _Run, rnd: int, calls: list, privacy: dict[str, bool],
                     max_chars: int | None = None, *, cfg: _Provider | None = None,
                     images_ok: bool = False, images_left: int = 0,
                     images_window_capped: bool = False, sizing: Sizing | None = None,
                     tool_chars: int = 0, first_round: bool = False,
                     window: int | None = None, prompt_chars: int | None = None,
                     viewed: int = 0,
                     last_actual_in: int | None = None, last_prompt_chars: int = 0,
                     has_attributes: bool = False, in_wakeup: bool = False) -> list[tuple]:
    """Run one round's calls, store each as a `ChatToolCall` row, and merge the
    categories their results carried into the reply's manifest in the same commit, so
    the history rule withholds this reply once one of them is turned off. Returns
    (call, result text, image parts) triples, in order, for the next request.

    **A result's images become pixels here** (batch F3), before the rows are stored, so a
    row's `images` and the manifest record only the images that really go: each is its
    `[[image:N]]` and its pixels at `cfg.max_image_px` (`analyst_images.materialize`), or a
    line saying it could not be read. `images_left` is the reply's remaining allowance;
    each call lowers it by the images it sent. When `sizing` is given, each call is capped
    against the turn's remaining characters (trimmed to what a known window leaves once more
    than `VIEW_RESERVE_MAX_IMAGES` images have been viewed) and stops once under
    `TOOL_RESULT_MIN_CHARS`, so `TOOL_RESULT_MIN_CHARS` times a round's calls never passes
    the effective turn cap. When `window` and `prompt_chars` are given, both remaining image
    room and remaining text room update after each call so mixed image and text calls in one
    round cannot bypass either check."""
    from backend.database import AsyncSessionLocal

    out: list[tuple] = []
    rows: list[ChatToolCall] = []
    sent: dict[str, int] = {}
    round_chars = 0
    round_viewed = 0
    reply_images_left = images_left
    fallback = default_sizing() if sizing is None else sizing
    max_calls = fallback.max_calls_per_round
    max_images = fallback.max_images_per_reply
    per_image_tokens = cfg.image_tokens if cfg is not None else analyst_images.IMAGE_TOKENS
    per_image_chars = per_image_tokens * CHARS_PER_TOKEN
    async with AsyncSessionLocal() as s:
        ds = await s.get(Dataset, run.dataset_id)
        for i, call in enumerate(calls):
            run.emit("tool_call", {"round": rnd, "call_id": call.id, "name": call.name, "arguments": call.arguments})
            title = f"Result of {call.name}"
            if i >= max_calls:
                render = render_tool_result(title, [], privacy, error=(
                    f"Only {max_calls} tool call{'s' if max_calls != 1 else ''} run in one step; this one did not. "
                    "Call it again if you still need it."))
            elif ds is None:
                render = render_tool_result(title, [], privacy, error="The dataset no longer exists.")
            else:
                cur_prompt_chars = (
                    prompt_chars + round_chars + round_viewed * per_image_chars
                    if prompt_chars is not None else None
                )
                cur_prompt_tokens = (
                    _effective_prompt_tokens(cur_prompt_chars, last_actual_in, last_prompt_chars)
                    if cur_prompt_chars is not None else None
                )
                call_cap = max_chars
                over_budget = False
                if sizing is not None:
                    used = tool_chars + round_chars
                    turn_cap = (
                        effective_tool_turn_chars(
                            window, cur_prompt_chars, cfg.max_tokens, sizing, used, viewed + round_viewed,
                            prompt_tokens=cur_prompt_tokens, image_tokens=per_image_tokens,
                        )
                        if cur_prompt_chars is not None and cfg is not None
                        else sizing.tool_turn_chars
                    )
                    left = turn_cap - used
                    if left < TOOL_RESULT_MIN_CHARS and not (first_round and i == 0 and used == 0):
                        over_budget = True
                    else:
                        rem_calls = min(len(calls), max_calls) - i
                        call_cap = result_cap(sizing, used, rem_calls, turn_cap=turn_cap)
                        if left >= TOOL_RESULT_MIN_CHARS:
                            call_cap = min(call_cap, left)
                if over_budget:
                    render = render_tool_result(title, [], privacy, error=(
                        "This reply reached its tool-result size limit; this call did not run."))
                else:
                    if cur_prompt_chars is not None and cfg is not None:
                        call_images_left = images_fitting_window(
                            window, cur_prompt_chars, cfg.max_tokens, reply_images_left,
                            image_tokens=per_image_tokens, prompt_tokens=cur_prompt_tokens,
                        )
                        call_images_capped = images_window_capped or (call_images_left < reply_images_left)
                    else:
                        call_images_left = reply_images_left
                        call_images_capped = images_window_capped
                    render = await analyst_tools.run_tool(
                        s, ds, call.name, call.arguments, privacy, call_cap, chat_id=run.chat_id,
                        vision=images_ok, images_left=call_images_left,
                        images_window_capped=call_images_capped,
                        max_images=max_images,
                        has_attributes=has_attributes, in_wakeup=in_wakeup)
                    if render.staged_plan is not None:
                        run.staged_plan = render.staged_plan
                    round_chars += len(render.text)
                    # The numbers a call gave out (`analyst_refs`), committed now rather than
                    # with the round's rows: a flush holds SQLite's write lock, and a slower
                    # call later in the round would keep every job waiting on it. A commit
                    # that fails (a chat deleted mid-turn, or a handler that broke the
                    # session) is rolled back and loses only those numbers; a cited number
                    # nobody has resolves to plain text.
                    try:
                        await s.commit()
                    except Exception:  # noqa: BLE001 — the round goes on without the numbers
                        logger.warning("Chat %s: the numbers from %s were not stored", run.chat_id, call.name,
                                       exc_info=True)
                        await s.rollback()
                        ds = await s.get(Dataset, run.dataset_id)
            parts: list[dict] = []
            went: list[int] = []
            categories = list(render.categories)
            if render.images and cfg is None:
                categories.remove("images")  # nothing to encode them with: none go
            elif render.images:
                for n, image_id in render.images:
                    parts += [TextPart(text=f"[[image:{n}]]").model_dump(),
                              ImagePart(number=n, image_id=image_id).model_dump()]
                [msg_parts], unread = await analyst_images.materialize(s, [{"content": parts}], cfg)
                parts = msg_parts["content"]
                went = [n for n, _ in render.images if n not in unread]
                reply_images_left -= len(went)
                round_viewed += len(went)
                if not went:
                    categories.remove("images")
            for c in categories:
                if c != "images":  # counted by the image, below
                    sent[c] = sent.get(c, 0) + render.chars
            rows.append(ChatToolCall(
                message_id=run.message_id, round=rnd, call_id=call.id[:128], name=call.name[:64],
                arguments=call.arguments[:ARGUMENTS_MAX_CHARS], status="error" if render.error else "ok",
                result_text=render.text, categories=categories, chars=render.chars, images=went or None,
            ))
            out.append((call, render.text, parts))
        msg = await s.get(ChatMessage, run.message_id)
        if msg is not None:
            s.add_all(rows)
            # A copy: an in-place edit of a loaded JSON column is not seen as a change.
            manifest = dict(msg.context_manifest or {})
            categories = {k: dict(v) for k, v in (manifest.get("categories") or {}).items()}
            for c, chars in sent.items():
                entry = categories.setdefault(c, {"sent": False, "chars": 0, "items": 0})
                entry["sent"] = True
                entry["chars"] = int(entry.get("chars") or 0) + chars
                entry["items"] = int(entry.get("items") or 0) + 1
            round_images = sum(len(r.images or []) for r in rows)
            if round_images:
                # Images count by the image, and carry no characters.
                entry = categories.setdefault("images", {"sent": False, "chars": 0, "items": 0})
                entry["sent"] = True
                entry["items"] = int(entry.get("items") or 0) + round_images
            manifest["categories"] = categories
            manifest["tool_calls"] = int(manifest.get("tool_calls") or 0) + len(rows)
            msg.context_manifest = manifest
            await s.commit()
            for row in rows:
                payload = ToolCallOut.model_validate(row).model_dump(mode="json")
                run.tool_calls.append(payload)
                run.emit("tool_result", payload)
    return out


async def _execute(
    run: _Run, cfg: _Provider, model: str, messages: list[dict], tools: list[dict], privacy: dict[str, bool],
    window: int | None = None, sizing: Sizing | None = None, *, images_ok: bool = False,
    has_attributes: bool = False,
) -> None:
    """`window` is the model's context size when known, for the wording of a reply that
    outgrew it (`overflow_detail`, `length_ending`). `sizing` is what `build_context`
    sized this send to: the tool turn's cap and one result's. `images_ok` is whether
    every image gate was open at the send, so `view_images` may run (batch F3)."""
    sizing = sizing or default_sizing()
    status, error_kind, detail = "complete", None, None
    # The current call's state, reset when a tool round's usage is recorded.
    opened = sent = refused = False
    result = None
    round_start = 0  # len(run.parts) when the current call began
    prompt_chars = _request_chars(messages, tools, image_tokens=cfg.image_tokens)
    last_actual_in: int | None = None
    last_prompt_chars = 0
    # The tool rounds already recorded: tokens in, tokens out, any estimated, how many.
    totals: list = [0, 0, False, 0]
    rnd = 0
    tool_chars = 0
    viewed = 0  # images `view_images` sent this reply (up to `sizing.max_images_per_reply`)
    gap = False  # the next text starts a new round's: separate it from the last
    wrapup_notified = False
    wrapup_refused = False
    round_leaked = False
    leak_guard: ToolCallLeakFilter | None = None

    def on_send() -> None:
        nonlocal sent
        sent = True

    def on_open() -> None:
        nonlocal opened
        opened = True

    def on_text(piece: str) -> None:
        nonlocal gap
        if gap:
            gap = False
            if run.text.strip():
                run.parts.append("\n\n")
                run.emit("delta", {"text": "\n\n"})
        run.parts.append(piece)
        run.emit("delta", {"text": piece})

    flusher = asyncio.create_task(_flush_loop(run))
    try:
        await llm_server.prepare_gpu_for_local_llm(cfg.base_url)
        max_rounds = sizing.max_tool_rounds
        max_images = sizing.max_images_per_reply
        async with llm_limiter.interactive_turn(cfg.id, cfg.base_url, size=cfg.max_concurrent):
            while True:
                prompt_chars = _request_chars(messages, tools, image_tokens=cfg.image_tokens)
                prompt_tokens = _effective_prompt_tokens(prompt_chars, last_actual_in, last_prompt_chars)
                turn_cap = effective_tool_turn_chars(
                    window, prompt_chars, cfg.max_tokens, sizing, tool_chars, viewed,
                    prompt_tokens=prompt_tokens, image_tokens=cfg.image_tokens,
                )
                has_result_room = (rnd == 0) or (turn_cap - tool_chars >= TOOL_RESULT_MIN_CHARS)
                offer = bool(tools) and rnd < max_rounds and tool_chars < turn_cap and has_result_room
                if bool(tools) and rnd > 0 and not offer and not wrapup_notified:
                    _append_wrapup_notice(messages, _wrapup_notice(rnd >= max_rounds, max_rounds))
                    wrapup_notified = True
                    prompt_chars = _request_chars(messages, tools, image_tokens=cfg.image_tokens)
                    prompt_tokens = _effective_prompt_tokens(prompt_chars, last_actual_in, last_prompt_chars)
                if rnd:
                    stop = await _budget_stop(run, cfg, prompt_chars, prompt_tokens=prompt_tokens)
                    if stop is not None:
                        error_kind, detail = "budget", stop
                        if not run.text.strip():
                            status = "error"
                        break
                reply_images_left = max(0, max_images - viewed)
                opened = sent = refused = False
                result = None
                round_start = len(run.parts)
                round_leaked = False
                leak_guard = ToolCallLeakFilter(on_text)
                wait_s = first_token_limit(cfg)
                waited = False

                def _on_wait() -> None:
                    nonlocal waited
                    waited = True
                    run.waiting_reason = "Waiting for another LLM request to finish…"
                    run.emit(
                        "waiting_for_slot",
                        {"reason": run.waiting_reason},
                    )

                try:
                    async with llm_limiter.slot(
                        cfg.id,
                        cfg.max_concurrent,
                        base_url=cfg.base_url,
                        priority=llm_limiter.INTERACTIVE,
                        on_wait=_on_wait,
                    ):
                        if waited:
                            run.waiting_reason = ""
                            run.emit("waiting_for_slot", {"reason": ""})
                        # Re-check after acquiring the slot: an exclusive GPU job (ComfyUI,
                        # JoyCaption, SAM 3) may have started and unloaded Strata between
                        # tool rounds. Fail fast rather than triggering Strata `auto_load`.
                        gpu_busy = await llm_server.active_exclusive_gpu_reason_if_enabled(cfg.base_url)
                        if gpu_busy is not None:
                            provider_label = cfg.name or "The local LLM server"
                            raise ChatStreamError(
                                "gpu_busy",
                                f"{provider_label} was unloaded while {gpu_busy} is using the GPU. "
                                "Wait for it to finish and try again.",
                                opened=False,
                                refused=True,
                            )
                        client = openai_compat_captioner.make_client(cfg.base_url, cfg.api_key, wait_s)
                        if client is None:
                            raise ChatStreamError("fatal", "The openai package is not installed on this server.", opened=False)
                        try:
                            # Keep `tool_choice="auto"` on the wrap-up round too: local servers
                            # (Strata/Qwen, LM Studio/Gemma) disable tool-call parsing under "none"
                            # and leak raw tags instead (Decision 25 Step 1 `--probe-wrapup`).
                            result = await stream_chat(
                                client, model=model, messages=messages, max_tokens=cfg.max_tokens,
                                first_token_s=wait_s, idle_s=idle_limit(cfg), on_text=leak_guard.feed, on_open=on_open,
                                on_send=on_send, tools=tools or None, tool_choice="auto",
                            )
                        finally:
                            await client.close()
                finally:
                    run.waiting_reason = ""
                leak_guard.flush()
                round_leaked = leak_guard.stripped > 0
                if round_leaked:
                    logger.warning(
                        "Analyst chat %s: stripped %d leaked raw tool-call block(s) (model=%s, round=%d)",
                        run.chat_id, leak_guard.stripped, model, rnd,
                    )
                calls = [c for c in result.tool_calls if c.name]
                round_text = "".join(run.parts[round_start:])
                is_tool_round = offer and calls and result.finish_reason != "length"
                is_wrapup_retry = (
                    bool(tools)
                    and (not offer)
                    and (not wrapup_refused)
                    and bool(calls)
                    and result.finish_reason != "length"
                    and not round_text.strip()
                )
                if not (is_tool_round or is_wrapup_retry):
                    break
                # Record this round's usage first (shielded so a Stop cannot cut it short).
                round_raw = max(len(round_text), leak_guard.raw_chars)
                round_actual_in = result.tokens_in
                tokens = (
                    round_actual_in if round_actual_in is not None else prompt_tokens,
                    result.tokens_out if result.tokens_out is not None
                    else estimate_tokens(round_raw + sum(len(c.arguments) for c in calls)),
                    round_actual_in is None or result.tokens_out is None,
                )
                recording = asyncio.ensure_future(_record_round(run, cfg, tokens, totals, result.tokens_cached))
                try:
                    await asyncio.shield(recording)
                except asyncio.CancelledError:
                    await asyncio.wait({recording})
                    if not recording.cancelled() and recording.exception() is None:
                        opened = sent = refused = False
                        result = None
                        round_start = len(run.parts)
                        leak_guard = None
                    raise
                if round_actual_in is not None:
                    last_actual_in = round_actual_in
                    last_prompt_chars = prompt_chars
                opened = sent = refused = False
                result = None
                round_start = len(run.parts)
                leak_guard = None
                if is_wrapup_retry:
                    # Refuse stubborn wrap-up tool calls once without running or storing them.
                    messages.append({
                        "role": "assistant",
                        "content": round_text.strip() or None,
                        "tool_calls": [c.as_message_call() for c in calls],
                    })
                    for call in calls:
                        messages.append({"role": "tool", "tool_call_id": call.id, "content": WRAPUP_REFUSAL})
                    wrapup_refused = True
                    gap = True
                    continue
                assistant_msg = {
                    "role": "assistant",
                    "content": round_text.strip() or None,
                    "tool_calls": [c.as_message_call() for c in calls],
                }
                round_base_chars = prompt_chars + analyst_images.request_chars([assistant_msg], image_tokens=cfg.image_tokens)
                answers = await _run_tools(
                    run, rnd, calls, privacy, cfg=cfg,
                    images_ok=images_ok, images_left=reply_images_left,
                    window=window, prompt_chars=round_base_chars,
                    sizing=sizing, tool_chars=tool_chars, viewed=viewed, first_round=(rnd == 0),
                    last_actual_in=last_actual_in, last_prompt_chars=last_prompt_chars,
                    has_attributes=has_attributes)
                messages.append(assistant_msg)
                pictures: list[dict] = []
                for call, text, parts in answers:
                    messages.append({"role": "tool", "tool_call_id": call.id, "content": text})
                    tool_chars += len(text)
                    pictures += parts
                if pictures:
                    # Pixels go in a user message right after the results (ruling 7): many
                    # servers, Gemini's among them, take only text in a tool message. It stays
                    # in the request for the reply's later rounds (the user's choice of
                    # 2026-12-12), and `_request_chars` counts each image as `cfg.image_tokens * 4`.
                    # Only an image whose pixels went counts against the reply's allowance.
                    viewed += sum(1 for p in pictures if p.get("type") == "image_url")
                    messages.append({"role": "user", "content": [
                        {"type": "text", "text": "The images from view_images, as its result said:"}, *pictures]})
                rnd += 1
                gap = True
        if status == "complete" and error_kind is None and result is not None:
            # The last call's text: earlier rounds' "Let me look." is no answer.
            answer = "".join(run.parts[round_start:])
            if result.finish_reason == "length":
                error_kind, detail = length_ending(result.tokens_in, result.tokens_out, cfg.max_tokens, window)
                if not run.text.strip():
                    status = "error"
            elif not answer.strip() and (result.tool_calls or round_leaked):
                status, error_kind = "error", "tools"
                detail = (
                    "The model kept asking for tools after its limit and wrote no answer."
                    if wrapup_notified else
                    "The model wrote only a raw tool call and no answer."
                )
            elif not answer.strip():
                status, error_kind, detail = "error", "empty", "The model sent back an empty reply."
    except ChatStreamError as exc:
        status, error_kind, detail = "error", exc.kind, scrub(str(exc), cfg.api_key)
        if exc.kind == "context":
            est_in = _effective_prompt_tokens(prompt_chars, last_actual_in, last_prompt_chars)
            detail = scrub(overflow_detail(est_in, window, str(exc)), cfg.api_key)
        opened = opened or exc.opened
        refused = exc.refused
        logger.warning("Analyst chat %s: the call failed (%s)", run.chat_id, exc.kind)
    except asyncio.CancelledError:
        if run.user_cancelled:
            status = "cancelled"
        else:
            status, error_kind, detail = "error", "interrupted", INTERRUPTED_DETAIL
    except Exception as exc:  # noqa: BLE001 — never leave a row partial
        # The message only, scrubbed: an exception's text is the one place a key could ride.
        logger.error("Analyst chat %s: unexpected failure: %s: %s", run.chat_id,
                     type(exc).__name__, scrub(str(exc), cfg.api_key))
        status, error_kind, detail = "error", "fatal", "Something went wrong in Crucible; see the log."
    finally:
        # From here on, a Stop, a delete or a shutdown waits for the store (`_stop`).
        run.ending = True
        flusher.cancel()
        await asyncio.wait({flusher})

    # The last call: recorded once the server accepted it or text arrived, or, for a billed
    # provider, once it was sent and not refused (it may have been billed). Only an HTTP
    # refusal is known to have run nothing. Tool rounds were recorded as they ended.
    last_text = "".join(run.parts[round_start:])
    last_raw = leak_guard.raw_chars if leak_guard is not None else len(last_text)
    record = opened or bool(last_text) or last_raw > 0 or (cfg.billed and sent and not refused)
    tokens_in = result.tokens_in if result is not None else None
    tokens_out = result.tokens_out if result is not None else None
    cached = result.tokens_cached if result is not None else None
    estimated = tokens_in is None or tokens_out is None
    if record:
        fallback_in = _effective_prompt_tokens(prompt_chars, last_actual_in, last_prompt_chars)
        tokens_in = tokens_in if tokens_in is not None else fallback_in
        tokens_out = tokens_out if tokens_out is not None else estimate_tokens(max(len(last_text), last_raw))
    try:
        # Shielded: nothing that cancels this task can leave the row `partial` and the
        # listeners waiting. `_stop` no longer cancels once `ending` is set.
        await asyncio.shield(_finish(
            run, cfg, status, error_kind, detail, tokens_in, tokens_out, estimated, record, totals,
            cached=cached))
    except Exception:  # noqa: BLE001 — the store failed: still end the run for its listeners
        logger.error("Analyst chat %s: could not store the reply", run.chat_id, exc_info=True)
        await _finish_failed(run)
    finally:
        _runs.pop(run.message_id, None)


async def _finish_failed(run: _Run) -> None:
    """The reply could not be stored: mark the row an error if possible, record
    `refs_ceiling` / `invalid_refs` so flushed partial text cannot bind retroactively,
    and send every listener a final `error` so none waits forever."""
    from backend.database import AsyncSessionLocal

    detail = "Crucible could not save this reply; see the log."
    refs_ceiling: dict[str, int] | None = None
    invalid_refs: list[str] | None = None
    try:
        async with AsyncSessionLocal() as s:
            msg = await s.get(ChatMessage, run.message_id)
            if msg is not None:
                msg.status = "error"
                msg.error_kind = "fatal"
                msg.error_detail = detail
                msg.content = run.text
                try:
                    with s.no_autoflush:
                        await _record_ref_state(s, msg, run.text)
                    refs_ceiling = msg.refs_ceiling
                    invalid_refs = msg.invalid_refs
                except Exception:  # noqa: BLE001 — ref feedback must not block marking failed
                    logger.warning(
                        "Could not record ref state in _finish_failed for chat %s",
                        run.chat_id, exc_info=True,
                    )
                await s.commit()
    except Exception:  # noqa: BLE001 — the startup sweep catches a row left partial
        logger.error("Analyst chat %s: could not mark the reply failed", run.chat_id, exc_info=True)
    payload: dict = {
        "id": run.message_id, "status": "error", "error_kind": "fatal",
        "error_detail": detail, "content": run.text,
    }
    if refs_ceiling is not None:
        payload["refs_ceiling"] = refs_ceiling
    if invalid_refs is not None:
        payload["invalid_refs"] = invalid_refs
    run.final = ("error", payload)
    run.emit(*run.final)


async def _related(db: AsyncSession, dataset_id: str, text: str) -> list[str]:
    report = await health_service.get_health(db, dataset_id, write_back=False)
    if report is None:
        return []
    known = {f.id for f in (*report.findings, *report.dismissed)}
    out: list[str] = []
    for fid in FINDING_REF_RE.findall(text):
        if fid in known and fid not in out:
            out.append(fid)
    for f in report.findings:
        if len(out) >= RELATED_MIN:
            break
        if f.id not in out:
            out.append(f.id)
    return out[:RELATED_MAX]


async def _record_ref_state(db: AsyncSession, msg: ChatMessage, text: str) -> None:
    """Record the highest committed `ChatRef.n` per kind when `msg` finished, and any
    `[[image:N]]` / `[[filter:N]]` / `[[doc:...]]` citations in prose that had not been
    issued or do not resolve to a real user-doc page/section (Decision 25 Step 3). Chips
    on the frontend link only within `refs_ceiling`, so a made-up number never binds
    retroactively once a later turn issues it."""
    rows = (await db.execute(
        select(ChatRef.kind, ChatRef.n).where(ChatRef.chat_id == msg.chat_id)
    )).all()
    issued_images = {int(n) for kind, n in rows if kind == "image"}
    issued_filters = {int(n) for kind, n in rows if kind == "filter"}
    msg.refs_ceiling = {
        "image": max(issued_images, default=0),
        "filter": max(issued_filters, default=0),
    }
    prose = _SUGGESTION_BLOCKS_RE.sub("", text or "")
    invalid: list[str] = []
    for kind, raw_n in NUMBER_REF_RE.findall(prose):
        n = int(raw_n)
        ok = (n in issued_images) if kind == "image" else (n in issued_filters)
        if not ok:
            tag = f"{kind}:{n}"
            if tag not in invalid:
                invalid.append(tag)
                if len(invalid) >= MAX_INVALID_REFS:
                    break
    doc_matches = DOC_REF_RE.findall(prose)
    if doc_matches and len(invalid) < MAX_INVALID_REFS:
        docs_index = user_docs_service.get_index()
        seen_docs: set[tuple[str, str | None]] = set()
        for raw_slug, raw_anchor in doc_matches:
            if len(invalid) >= MAX_INVALID_REFS:
                break
            slug = raw_slug.lower()
            if slug.endswith(".md"):
                slug = slug[:-3]
            anchor = raw_anchor.lower() if raw_anchor else None
            key = (slug, anchor)
            if key in seen_docs:
                continue
            seen_docs.add(key)
            if user_docs_service.resolve_doc_ref(slug, anchor, index=docs_index) is None:
                tag = f"doc:{slug}#{anchor}" if anchor else f"doc:{slug}"
                if tag not in invalid:
                    invalid.append(tag)
    msg.invalid_refs = invalid or None


async def _finish(
    run: _Run, cfg: _Provider, status: str, error_kind: str | None, detail: str | None,
    tokens_in: int | None, tokens_out: int | None, estimated: bool, record: bool,
    totals: list | None = None, *, cached: int | None = None,
) -> None:
    """Store the last call's usage, then the reply. `totals` are the tool rounds' tokens,
    already recorded; the message carries the sum of every call in the turn. `cached` is
    the part of the last call's input read from the server's prompt cache, when it said;
    the rounds' are on `run.tokens_cached` already."""
    from backend.database import AsyncSessionLocal

    text = run.text
    prior_in, prior_out, prior_est, rounds_before = totals or (0, 0, False, 0)
    async with AsyncSessionLocal() as s:
        msg = await s.get(ChatMessage, run.message_id)
        if record:
            await record_llm_usage(
                provider_id=cfg.id,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                tokens_cached=cached,
                estimated=estimated,
                billed=cfg.billed,
                source="chat",
                chat_id=run.chat_id if msg is not None else None,
                message_id=run.message_id if msg is not None else None,
                session=s,
            )
            # Usage before the reply: a failure writing the reply must not lose it.
            await s.commit()
            run.add_cached(cached)
        if record or rounds_before:
            sum_in = prior_in + (tokens_in if record else 0)
            sum_out = prior_out + (tokens_out if record else 0)
            sum_est = bool(prior_est or (record and estimated))
        if record:
            run.emit("usage", {"tokens_in": sum_in, "tokens_out": sum_out, "estimated": sum_est,
                               "tokens_cached": run.tokens_cached})
        if msg is None:
            payload = {"message_id": run.message_id, "status": status}
        else:
            msg.content = text
            msg.status = status
            msg.error_kind = error_kind
            msg.error_detail = detail
            if record or rounds_before:
                msg.tokens_in, msg.tokens_out, msg.tokens_estimated = sum_in, sum_out, sum_est
                msg.tokens_cached = run.tokens_cached
            if status != "error" or text:
                try:
                    msg.related_findings = await _related(s, run.dataset_id, text)
                except Exception:  # noqa: BLE001 — the strip is a nicety
                    logger.warning("Could not pick related findings for chat %s", run.chat_id, exc_info=True)
                try:
                    await _record_ref_state(s, msg, text)
                except Exception:  # noqa: BLE001 — ref feedback must not lose the reply
                    logger.warning("Could not record ref state for chat %s", run.chat_id, exc_info=True)
            # Only a reply that finished: a stopped or cut-off one may hold half a block.
            if status == "complete" and error_kind is None:
                try:
                    await note_proposals.store(s, msg, run.dataset_id)
                except Exception:  # noqa: BLE001 — a reply without its proposals still stands
                    logger.warning("Could not read the note proposals of chat %s", run.chat_id, exc_info=True)
                    msg.proposals.clear()
                try:
                    await analyst_actions.store(s, msg, run.dataset_id)
                except Exception:  # noqa: BLE001 — a reply without its actions still stands
                    logger.warning("Could not read the actions of chat %s", run.chat_id, exc_info=True)
                    msg.actions.clear()
                    msg.dropped_actions = None
                if run.staged_plan is not None:
                    try:
                        from backend.services import analyst_plan_service

                        await analyst_plan_service.create_draft_plan(
                            s,
                            chat_id=run.chat_id,
                            message_id=msg.id,
                            dataset_id=run.dataset_id,
                            draft=run.staged_plan,
                        )
                    except Exception:  # noqa: BLE001 — a reply without its plan still stands
                        logger.warning("Could not persist drafted plan for chat %s", run.chat_id, exc_info=True)
            await s.commit()
            if run.staged_plan is not None:
                await s.refresh(msg, ["plans"])
            out_msg = ChatMessageOut.model_validate(msg)
            if out_msg.plans and getattr(msg, "plans", None):
                from backend.services import analyst_plan_service

                plans_by_id = {p.id: p for p in msg.plans}
                for plan_out in out_msg.plans:
                    orm_plan = plans_by_id.get(plan_out.id)
                    if orm_plan is not None:
                        plan_prov = await s.get(OpenAIProvider, orm_plan.provider_id) if orm_plan.provider_id else None
                        analyst_plan_service.enrich_plan_out(orm_plan, plan_out, provider=plan_prov)
            payload = out_msg.model_dump(mode="json")
    run.final = ("error" if status == "error" else "done", payload)
    run.emit(*run.final)


# --- Listening, cancelling, sweeping ------------------------------------------------------


def listen(run: _Run) -> asyncio.Queue:
    """A queue that gets the run's `start` (with the text so far) and every event after."""
    q: asyncio.Queue = asyncio.Queue()
    q.put_nowait(run.start_event())
    if run.final is not None:
        q.put_nowait(run.final)
    else:
        run.listeners.add(q)
    return q


def stop_listening(run: _Run, q: asyncio.Queue) -> None:
    run.listeners.discard(q)


async def _stop(run: _Run, *, by_user: bool) -> None:
    """Cancel the run's call, unless it is already storing its reply, and wait until it
    has ended. `asyncio.wait` neither passes a cancel of the caller into the task nor
    swallows one aimed at the caller (PM-027)."""
    run.user_cancelled = run.user_cancelled or (by_user and not run.ending)
    task = run.task
    if task is None or task.done():
        return
    if not run.ending:
        task.cancel()
    await asyncio.wait({task})


async def cancel(message_id: int) -> bool:
    """Stop one reply, keeping its text as `cancelled`. False when none is running."""
    run = _runs.get(message_id)
    if run is None:
        return False
    await _stop(run, by_user=True)
    return True


async def _starts_settled(markers: list[_Starting]) -> None:
    """Wait for sends that are still starting. A send inside `_start` has no run to stop
    yet, and a delete that went ahead took the chat from under it: the send then failed
    on its own INSERT, a 500. Once it has settled, its run is in `_runs` to be stopped,
    or it was refused and stored nothing."""
    for marker in markers:
        await marker.done.wait()


async def cancel_chat(chat_id: str) -> None:
    """Stop the chat's reply, one still starting included."""
    await _starts_settled([m for c, m in _starting.items() if c == chat_id])
    for run in [r for r in _runs.values() if r.chat_id == chat_id]:
        await _stop(run, by_user=True)


async def cancel_dataset(dataset_id: str) -> None:
    """Stop every reply in a dataset's chats, one still starting included."""
    await _starts_settled([m for m in _starting.values() if m.dataset_id == dataset_id])
    for run in [r for r in _runs.values() if r.dataset_id == dataset_id]:
        await _stop(run, by_user=True)


@contextlib.asynccontextmanager
async def deleting(*, chat_id: str | None = None, dataset_id: str | None = None):
    """Hold a chat, or every chat of a dataset, closed to new sends while a route deletes
    it: stop what is running or starting, then let the route delete and commit inside the
    block.

    Stopping alone leaves a gap. `cancel_chat` waits on the replies it found, and the
    route then awaits its own delete; a send that begins in between has nothing waiting
    for it, and either fails on its INSERT once the delete commits, or commits first and
    runs a billed call against rows the cascade is about to remove. The mark goes in
    before the first await, so a send has either reached `_starting` already, and is
    waited for, or is refused with a 409."""
    from backend.services import analyst_plan_service

    marks, key = (_deleting_chats, chat_id) if chat_id is not None else (_deleting_datasets, dataset_id)
    marks.add(key)
    try:
        await analyst_plan_service.cancel_wakeups(chat_id=chat_id, dataset_id=dataset_id)
        if chat_id is not None:
            await cancel_chat(chat_id)
        else:
            await cancel_dataset(dataset_id)
        yield
    finally:
        marks.discard(key)


# --- Plan-and-Run async wakeups (M13 Phase 4) ----------------------------------------

WAKEUP_WAIT_S = 10.0
WAKEUP_MAX_TOOL_ROUNDS = 2
WAKEUP_PROMPT_MAX_BYTES = 2048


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


async def _wait_for_chat_idle(
    chat_id: str, timeout_s: float | None, *, dataset_id: str | None = None
) -> bool:
    """Wait up to `timeout_s` (or until idle when `timeout_s is None`) for any
    interactive send on `chat_id` to finish. Returns `False` immediately if the chat or
    dataset enters `deleting`, or when `timeout_s` expires."""
    deadline = (
        None if timeout_s is None else asyncio.get_running_loop().time() + timeout_s
    )
    while True:
        if chat_id in _deleting_chats or (
            dataset_id is not None and dataset_id in _deleting_datasets
        ):
            return False
        marker = _starting.get(chat_id)
        active = active_for_chat(chat_id)
        if marker is None and active is None:
            return True
        if deadline is not None:
            rem = deadline - asyncio.get_running_loop().time()
            if rem <= 0:
                return False
            step = min(rem, 0.5)
        else:
            step = 0.5
        if marker is not None and not marker.done.is_set():
            try:
                await asyncio.wait_for(marker.done.wait(), timeout=step)
            except asyncio.TimeoutError:
                pass
        elif active is not None and active.task is not None and not active.task.done():
            await asyncio.wait({active.task}, timeout=step)
        else:
            await asyncio.sleep(min(step, 0.05))


async def _write_deterministic_wakeup_message(
    chat_id: str, dataset_id: str, summary_lines: list[str]
) -> None:
    """Fallback assistant message when an LLM wakeup cannot run (GPU busy, no provider,
    budget reached, or interactive send stayed busy)."""
    from backend.database import AsyncSessionLocal

    text = "\n".join(summary_lines).strip() or "Plan update recorded."
    async with AsyncSessionLocal() as s:
        if await s.get(Chat, chat_id) is None:
            return
        next_seq = int(
            await s.scalar(
                select(func.coalesce(func.max(ChatMessage.seq), -1)).where(ChatMessage.chat_id == chat_id)
            )
        ) + 1
        msg = ChatMessage(
            chat_id=chat_id,
            seq=next_seq,
            role="assistant",
            content=text,
            status="complete",
            model=None,
        )
        s.add(msg)
        await s.flush()
        try:
            msg.related_findings = await _related(s, dataset_id, text)
        except Exception:  # noqa: BLE001
            pass
        try:
            await _record_ref_state(s, msg, text)
        except Exception:  # noqa: BLE001
            pass
        await s.commit()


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
                        msg.related_findings = await _related(s, dataset_id, partial_text)
                    except Exception:  # noqa: BLE001
                        pass
                try:
                    await _record_ref_state(s, msg, partial_text)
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

        idle = await _wait_for_chat_idle(chat_id, WAKEUP_WAIT_S, dataset_id=dataset_id)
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

            window_res = await context_window.detect(provider, model)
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

                wait_s = first_token_limit(cfg)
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
                        result = await stream_chat(
                            client,
                            model=model,
                            messages=messages,
                            max_tokens=cfg.max_tokens,
                            first_token_s=wait_s,
                            idle_s=idle_limit(cfg),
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
                    answers = await _run_tools(
                        dummy_run,
                        rnd,
                        calls,
                        privacy,
                        cfg=cfg,
                        images_ok=built.images_ok,
                        images_left=0,
                        sizing=sizing,
                        has_attributes=built.has_attributes,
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
                    msg.related_findings = await _related(s, dataset_id, final_text)
                except Exception:  # noqa: BLE001
                    pass
                try:
                    await _record_ref_state(s, msg, final_text)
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


async def stop_all() -> None:
    """At shutdown: every reply in flight ends as `error: interrupted`."""
    from backend.services import analyst_plan_service

    tasks = list(analyst_plan_service._wakeup_tasks)
    for t in tasks:
        t.cancel()
    if tasks:
        await asyncio.wait(tasks)
    for run in list(_runs.values()):
        await _stop(run, by_user=False)


async def mark_interrupted() -> int:
    """At startup: a `partial` row left by a crash becomes `error: interrupted`, recording
    `refs_ceiling` / `invalid_refs` so flushed partial text citing unissued numbers cannot
    bind retroactively once a later turn issues them."""
    from backend.database import AsyncSessionLocal

    async with AsyncSessionLocal() as s:
        rows = list((await s.execute(
            select(ChatMessage).where(ChatMessage.status == "partial")
        )).scalars().all())
        if not rows:
            return 0
        for msg in rows:
            msg.status = "error"
            msg.error_kind = "interrupted"
            msg.error_detail = INTERRUPTED_DETAIL
            try:
                with s.no_autoflush:
                    await _record_ref_state(s, msg, msg.content or "")
            except Exception:  # noqa: BLE001 — ref feedback must not stop the startup sweep
                logger.warning(
                    "Could not record ref state while sweeping chat %s message %s",
                    msg.chat_id, msg.id, exc_info=True,
                )
        await s.commit()
        return len(rows)
