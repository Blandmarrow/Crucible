"""Token budgets, LLM usage ledger writes, context-window sizing, timeouts, and tool-cap math."""
import json
from typing import TYPE_CHECKING

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import Chat, LlmUsage, OpenAIProvider
from backend.schemas.chat import BudgetOut, ContextOut
from backend.schemas.openai_provider import provider_is_billed
from backend.services import analyst_images
from backend.services.analyst_context import (
    CHARS_PER_TOKEN,
    TOOL_RESULT_MIN_CHARS,
    TOOL_TURN_MIN_CHARS,
    USABLE_WINDOW_SHARE,
    Sizing,
    default_sizing,
)
from backend.services.chat_runner.state import (
    _DEFAULT_IDLE_S,
    FIRST_TOKEN_S,
    IDLE_S,
    IMAGE_WINDOW_OUTPUT_RESERVE_MAX,
    MAX_TOKENS_SHARE,
    _facade_attr,
    _held_words,
    _Provider,
    _Run,
    estimate_tokens,
    held,
    local_day,
)
from backend.services.threshold_service import get_thresholds

if TYPE_CHECKING:
    from backend.services import context_window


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


# --- The context window ------------------------------------------------------------------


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
    if window:
        size = f"the model's context of {window:,} tokens"
        advice = (
            "Load the model with a larger context, start a new chat, or send less: "
            "turn categories off under What gets sent."
        )
    else:
        size = "the model's context"
        advice = (
            "Load the model with a larger context (and set Context size in Settings → LLM Providers "
            "if the server does not report it), start a new chat, or send less: "
            "turn categories off under What gets sent."
        )
    return f"This chat's request, about {prompt:,} tokens, is too big for {size}. {advice} The server said: {server_text}"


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


# --- Timeouts & tool-cap math ------------------------------------------------------------


def first_token_limit(cfg: _Provider) -> float:
    """How long the first text or tool-call piece may take: the provider's configured
    `timeout_s` directly when positive, falling back to `FIRST_TOKEN_S` otherwise."""
    timeout_s = float(getattr(cfg, "timeout_s", 0.0) or 0.0)
    return timeout_s if timeout_s > 0 else float(_facade_attr("FIRST_TOKEN_S", FIRST_TOKEN_S))


def idle_limit(cfg: _Provider) -> float:
    """How long an active stream may go quiet between chunks.

    Honors test monkeypatches of `IDLE_S` (anything != 60.0). Otherwise scales smoothly
    with `cfg.timeout_s`: capped at `timeout_s` for short timeouts (< 60 s), 60 s for
    60..120 s, and `timeout_s / 2` for long timeouts (> 120 s) so reasoning pauses do
    not time out prematurely."""
    idle_s = _facade_attr("IDLE_S", IDLE_S)
    if idle_s != _DEFAULT_IDLE_S:
        return float(idle_s)
    timeout_s = float(getattr(cfg, "timeout_s", 0.0) or 0.0)
    if timeout_s <= 0:
        return float(idle_s)
    return min(timeout_s, max(float(idle_s), timeout_s / 2.0))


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


def result_cap(sizing: Sizing, tool_chars: int, calls: int, *, turn_cap: int | None = None) -> int:
    """One result's cap in a round of `calls`: at most its share of what the turn has left,
    so a round of several calls cannot carry the turn far past its cap. `_run_tools` also
    stops running calls in a round once less than `TOOL_RESULT_MIN_CHARS` remains."""
    cap = sizing.tool_turn_chars if turn_cap is None else turn_cap
    share = (cap - tool_chars) // max(1, min(calls, sizing.max_calls_per_round))
    return max(min(sizing.tool_result_chars, share), TOOL_RESULT_MIN_CHARS)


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
