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

from backend.ml.chat_stream import stream_chat as stream_chat
from backend.services import context_window as context_window
from backend.services.chat_runner.budgets import (
    _append_wrapup_notice as _append_wrapup_notice,
    _budget_stop as _budget_stop,
    _effective_prompt_tokens as _effective_prompt_tokens,
    _record_round as _record_round,
    _request_chars as _request_chars,
    _wrapup_notice as _wrapup_notice,
    billed_used,
    billed_used_for_plan,
    budget_status,
    context_status,
    effective_tool_turn_chars,
    first_token_limit,
    idle_limit,
    images_fitting_window,
    length_ending,
    live_provider_id,
    overflow_detail,
    record_llm_usage,
    result_cap,
    send_estimate,
)
from backend.services.chat_runner.execution import (
    _execute as _execute,
    _run_tools as _run_tools,
)
from backend.services.chat_runner.lifecycle import (
    _starts_settled as _starts_settled,
    _stop as _stop,
    _wait_for_chat_idle as _wait_for_chat_idle,
    cancel,
    cancel_chat,
    cancel_dataset,
    deleting,
    listen,
    stop_all,
    stop_listening,
)
from backend.services.chat_runner.persistence import (
    _finish as _finish,
    _finish_failed as _finish_failed,
    _flush_loop as _flush_loop,
    _record_ref_state as _record_ref_state,
    _related as _related,
    _write_deterministic_wakeup_message as _write_deterministic_wakeup_message,
    mark_interrupted,
)
from backend.services.chat_runner.plan_wakeup import (
    _build_wakeup_prompt as _build_wakeup_prompt,
    _shield_cleanup as _shield_cleanup,
    run_plan_wakeup,
)
from backend.services.chat_runner.send import (
    _begin as _begin,
    _start as _start,
    start,
)
from backend.services.chat_runner.state import (
    _DEFAULT_IDLE_S as _DEFAULT_IDLE_S,
    _SUGGESTION_BLOCKS_RE as _SUGGESTION_BLOCKS_RE,
    ARGUMENTS_MAX_CHARS,
    DELETING_MSG,
    DOC_REF_RE,
    FINDING_REF_RE,
    FIRST_TOKEN_S,
    FLUSH_EVERY_S,
    IDLE_S,
    IMAGE_WINDOW_OUTPUT_RESERVE_MAX,
    INTERRUPTED_DETAIL,
    MAX_INVALID_REFS,
    MAX_TOKENS_SHARE,
    NUMBER_REF_RE,
    RELATED_MAX,
    RELATED_MIN,
    TERMINAL_EVENTS,
    TITLE_MAX,
    WAKEUP_MAX_TOOL_ROUNDS,
    WAKEUP_PROMPT_MAX_BYTES,
    WAKEUP_WAIT_S,
    WRAPUP_REFUSAL,
    _deleting_chats as _deleting_chats,
    _deleting_datasets as _deleting_datasets,
    _held_words as _held_words,
    _hold as _hold,
    _hold_ids as _hold_ids,
    _holds as _holds,
    _Provider as _Provider,
    _release as _release,
    _Run as _Run,
    _runs as _runs,
    _Starting as _Starting,
    _starting as _starting,
    active_for_chat,
    estimate_tokens,
    get_run,
    held,
    local_day,
    provider_snapshot,
    scrub,
)

__all__ = [
    "ARGUMENTS_MAX_CHARS",
    "DELETING_MSG",
    "DOC_REF_RE",
    "FINDING_REF_RE",
    "FIRST_TOKEN_S",
    "FLUSH_EVERY_S",
    "IDLE_S",
    "IMAGE_WINDOW_OUTPUT_RESERVE_MAX",
    "INTERRUPTED_DETAIL",
    "MAX_INVALID_REFS",
    "MAX_TOKENS_SHARE",
    "NUMBER_REF_RE",
    "RELATED_MAX",
    "RELATED_MIN",
    "TERMINAL_EVENTS",
    "TITLE_MAX",
    "WAKEUP_MAX_TOOL_ROUNDS",
    "WAKEUP_PROMPT_MAX_BYTES",
    "WAKEUP_WAIT_S",
    "WRAPUP_REFUSAL",
    "active_for_chat",
    "billed_used",
    "billed_used_for_plan",
    "budget_status",
    "cancel",
    "cancel_chat",
    "cancel_dataset",
    "context_status",
    "deleting",
    "effective_tool_turn_chars",
    "estimate_tokens",
    "first_token_limit",
    "get_run",
    "held",
    "idle_limit",
    "images_fitting_window",
    "length_ending",
    "listen",
    "live_provider_id",
    "local_day",
    "mark_interrupted",
    "overflow_detail",
    "provider_snapshot",
    "record_llm_usage",
    "result_cap",
    "run_plan_wakeup",
    "scrub",
    "send_estimate",
    "start",
    "stop_all",
    "stop_listening",
]
