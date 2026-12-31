# Sending a message and streaming the reply

Phase 2b of the analyst (M12): what happens between the user pressing Send and the reply
being stored. It covers the order of a send, the streamed call, events, cancel and the
startup sweep. The context the call sends is [chat.md](chat.md); the context window and
overflow endings are [context-window.md](context-window.md); budgets and the provider limit
shared with caption jobs are [budgets.md](budgets.md); the family hub is
[../analyst.md](../analyst.md). A reply that uses tools (phase 3) takes several calls, each
run as this file describes; the loop between them is [tool-loop.md](tool-loop.md).

## Where things live

- `backend/services/chat_runner/`: the send (`send.py`), background streaming/tool task
  (`execution.py`), flush/finish/sweeps (`persistence.py`), cancellation and listeners
  (`lifecycle.py`), usage/budgets (`budgets.py`), and shared run state (`state.py`).
- `backend/ml/chat_stream.py`: the one streamed chat completion, with its two time limits.
- `backend/routers/chats.py`: the routes below.

## The order of a send

`chat_runner.start`, then `_execute` in a task:

1. **Refusals first, storing nothing.** No provider (422), no model on the chat or as the
   provider's default (422), a local Strata server `unloading` or `unloaded` for an active
   exclusive GPU job (`llm_server.active_exclusive_gpu_reason_if_enabled`, 409 naming the
   job — checked *before* the sync `_deleting`/`_starting` checks so no `await` sits
   between those checks and `_starting[chat.id]`), a reply already being written in this
   chat (409), or a budget the send could pass ([budgets.md](budgets.md) § Budgets, 409).
   The chat goes into `_starting` straight after its sync checks, with no await between,
   and leaves it once its run is registered. A double-click gets a 409, never a second
   send whose rows collide on `seq`. Plan wakeups (`run_plan_wakeup`,
   [plan-and-run.md](plan-and-run.md)) also hold `_starting[chat_id]` for their entire turn
   without ever entering `_runs`, so interactive Send gets a 409 while a wakeup is writing
   and wakeups have no live SSE stream or Stop button. A delete waits for `_starting`
   (§ Cancel, delete and shutdown).
2. **Both rows before the call.** The window is detected first, as the preview detects it,
   since it sizes the history and tool results ([chat-history.md](chat-history.md) § Sizing to the window).
   The user's message is stored, and the chat gets its title from it if it had none. When no
   auto-probe is needed, `build_context` runs with that window and `analyst_images.materialize`
   encodes attached images before the assistant row is stored with `status="partial"`, the
   reply's `model`, its `context_manifest`, and the `findings_summary`/`image_count` that the
   next reply's delta reads (the user row is already committed, so it is in history; the
   preview passes it as `draft`). When `model_probes.chat_probes_needed` needs a tools and/or
   vision probe, `_begin` seeds the reply row with `preview`'s manifest (so a cancel during
   probing never leaves a NULL manifest) and defers final
   `build_context(..., exclude_message_id=run.message_id)` and `materialize` into `_execute`
   right after `model_probes.ensure_for_chat`, updating the reply row's manifest and
   re-checking round-0 billed budgets afterwards. An inconclusive (`HTTP 502`) chat auto-probe
   is recorded in memory (`model_probes._chat_inconclusive`) per `(provider_id, model, kind)`
   so subsequent messages skip re-probing and proceed without that capability until the
   provider is edited/deleted, a manual check / **Check all** runs, or the server restarts.
3. **A background task owns the call**, kept in `_runs` by message id. The request
   handler only listens, so closing the tab or dropping the connection leaves the reply to
   finish. The task evicts idle PyTorch models for local servers when GPU handoff is on
   (`llm_server.prepare_gpu_for_local_llm`), wraps its rounds in
   `llm_limiter.interactive_turn`, holds an `INTERACTIVE` provider slot ([budgets.md](budgets.md) § One limit per provider/server, 2-tier priority and KV-cache grace) and builds its client with `make_client`
   (`max_retries=0`, PM-023). A flush loop writes the text so far to the row every
   `FLUSH_EVERY_S` (1 s), so a reload mid-reply shows it.
4. **Usage before the reply.** When the call ends, however it ends, the `llm_usage` row is
   committed first, in its own commit, and only then the final message: text, status,
   tokens, `related_findings`. This is the paid-call cap's rule
   (`docs/dev/comfyui/run-budgets.md`): a failure writing the reply must not lose the
   record of a call that may have been billed.
5. **The store cannot be cut short.** Once the call is over the run is marked `ending`.
   From then on a Stop, a delete or a shutdown waits for the store instead of cancelling
   it, and `_finish` runs under `asyncio.shield`. If the store itself fails (a locked
   database, say), `_finish_failed` marks the row an error as best it can and still sends
   every listener a final `error`, so none waits forever.

**What is recorded.** A call is recorded once the server accepted it, or once any text
arrived. A request to a **billed** provider that was sent but cut short before any answer
(a Stop, or the first-token limit, while the server was still working) is recorded too, as
an estimate: it may have been billed. Only an HTTP refusal (a 429 or 401 before the stream
opened) is known to have run nothing, and records nothing; for a free provider, neither
case is recorded. A cancelled reply's estimate counts the visible text only: hidden
reasoning that never arrived cannot be seen. The tokens are the server's `usage` when it sent one
(`stream_options.include_usage` asks for it). Otherwise they are a character estimate
(`CHARS_PER_TOKEN`) of the prompt and the text, marked `estimated` on both the usage row
and the message. In a multi-round tool turn, `_effective_prompt_tokens` anchors later
rounds' input estimates upward to the server's last reported `tokens_in` plus what was added
since (never lowering below the character estimate).

**Hidden reasoning counts as output** (`chat_stream.usage_tokens`). Output is the larger of
`completion_tokens` and `total_tokens - prompt_tokens`. A reasoning model bills its thinking
as output, and not every server counts it in `completion_tokens`. Gemini 2.5 Flash, through
its OpenAI-compatible endpoint, reported 57 completion tokens with a total of 833 for a
16-token prompt (2026-11-19). Read alone, `completion_tokens` would have under-counted the
budget about tenfold. Neither number goes below 0: a server whose total is smaller than its
prompt count, or that reports a negative count, would otherwise lower the sum a billed
budget is held to.

**A reasoning model needs room in Max tokens.** The thinking comes out of the same
`max_tokens`. The live check (2026-11-19) shows it. With a limit of 1,024, Gemini 2.5 Flash
stopped after two sentences (`finish_reason: "length"`, 41 visible tokens). With 2,048 it
finished, 918 output tokens in all. The `length` ending's message points at the provider's
Max tokens.

## The call and its time limits

`chat_stream.stream_chat` sends `stream=True` with `max_tokens` from the provider. A
provider's `timeout_s` is tuned for one caption, and a healthy chat reply can stream for
minutes, so the chat has two limits of its own instead of one total:

- **`first_token_limit(cfg)`**: until the first text **or tool-call piece** arrives,
  respecting `cfg.timeout_s` directly (`float(cfg.timeout_s)` when positive, falling back to
  `FIRST_TOKEN_S = 180 s` only when unset/invalid) for both `make_client` and `stream_chat`.
- **`idle_limit(cfg)`**: the longest the stream may then go quiet —
  `min(first_token_limit(cfg), max(IDLE_S, first_token_limit(cfg) / 2.0))` (at least `IDLE_S = 60 s`,
  scaled with `timeout_s` so slow reasoning pauses do not time out early, never longer than
  `first_token_limit(cfg)`).

Each limit is an `asyncio.wait_for` around one step of the stream; a test shortens them by
monkeypatching `chat_runner`.

How a reply ends:

| Ending | `status` | `error_kind` |
|---|---|---|
| The stream finished with text | `complete` | none |
| `finish_reason: "length"`, having spent Max tokens | `complete`, or `error` with no text | `length`, with a pointer to Max tokens |
| `finish_reason: "length"` well under Max tokens | `complete`, or `error` with no text | `context_full` ([context-window.md](context-window.md)) |
| Finished with no text | `error` | `empty` |
| The server refused a request too big for its context | `error` | `context` ([context-window.md](context-window.md)) |
| A later tool round (after the first) whose next call could pass a budget is not started | `complete`, or `error` with no text yet | `budget`, with the stop message as the detail |
| The answer is empty and the model still asked for tool calls after the limit, or wrote only leaked raw tool-call tags | `error` | `tools` ("The model kept asking for tools after its limit and wrote no answer." / "The model wrote only a raw tool call and no answer.") |
| A local Strata server was unloaded by an exclusive GPU job between tool rounds | `error` | `gpu_busy`; earlier rounds' text and tool calls are kept |
| A failure | `error` | `prompt_generator._classify`'s `transient`, `rejected` or `fatal` |
| A time limit | `error` | `timeout`; the text so far is kept |
| The user's Stop | `cancelled` | none; the text so far is kept |
| Shutdown, or a crash found at startup | `error` | `interrupted` |

**A refusal is not stripped.** Captioning strips refusal sentences from a caption
(`docs/dev/captioning/failures.md`), but in a chat a refusal is an answer the user should
see.

**The key stays out.** It is read from the provider row when the send starts and lives only
in the task. An error message is passed through `scrub`, which replaces the key and cuts the
message to 500 characters, before it reaches the row or an event. Log lines name the chat
and the error kind; the one that logs an unexpected failure's message scrubs it first. The
provider snapshot `_Provider` keeps the key out of its `repr`.

## Events

`POST /chats/{id}/messages` answers with server-sent events (sse-starlette, as the job
stream uses). The browser reads them with `fetch` and a stream reader, since `EventSource`
cannot send a body:

- `start`: `chat_id`, `message_id`, `user_message_id`, `content`, the text so far,
  `tool_calls`, the stored tool calls so far, and `waiting_reason`, the active queue-wait
  message (if currently queued behind another request on reload).
- `waiting_for_slot`: `reason`, emitted during turn-start auto-probing (`"Checking tool
  support…"`, `"Checking vision support…"`, or `"Checking tool and vision support…"`), or
  after 500 ms if the reply is queued behind another request on the same provider/server, and
  emitted again with `reason: ""` as soon as probing finishes or the slot is acquired to clear
  the notice.
- `delta`: `text`, one piece.
- `tool_call` and `tool_result`: a reply that uses tools ([tool-loop.md](tool-loop.md)
  § Events).
- `usage`: `tokens_in`, `tokens_out`, `tokens_cached` (null when unreported,
  [request-cost.md](request-cost.md)), `estimated`, when a call was recorded: the turn's
  running totals.
- `done` or `error`: the stored assistant message (`ChatMessageOut`, with its
  `tool_calls`), the last event.

Each listener has its own queue (`chat_runner.listen`), added when the stream's generator
first runs, so a client gone before then leaves none behind. Leaving stops the listening,
never the task. `GET /chats/{id}/messages/{mid}/stream` resumes after a reload: while the reply
is running, a `start` with the text so far and then the rest live. Once it has ended, its
`start` and final event at once.

## Finding references and the strip

The reply may write `[[finding:id]]` (the system prompt asks it to). After the stream ends,
`_related` stores the strip shown under the reply. It takes the reply's references that name
a current finding, in order, then the most severe open findings until there are
`RELATED_MIN` (3), at most `RELATED_MAX` (6). An id the report does not know is never
stored, so the model cannot invent a button. How the page renders a reference and the strip
is [chat-ui.md](chat-ui.md) § Rendering a reply.

## Cancel, delete and shutdown

- `POST /chats/{id}/messages/{mid}/cancel` stops the task, waits for it to store the text so
  far as `cancelled` (with its usage), and returns the message. On a reply that already
  ended, or one already storing its reply, it waits and returns the reply as stored.
- `_stop` waits with `asyncio.wait`, which neither passes a cancel of the caller into the
  task nor swallows one aimed at the caller (PM-027).
- Deleting a chat (`DELETE /chats/{id}`) or a dataset (`DELETE /datasets/{id}`) first stops
  its replies, through `cancel_chat` and `cancel_dataset`. Otherwise the task would write
  to rows the delete removed. Their usage stays, with `chat_id` NULL. **Both wait for a send
  that is still starting** (`_starts_settled`): a send inside `_start` has no run to stop
  yet, and a delete that went ahead took the chat from under it, so the send failed on its
  own INSERT with a 500. Each `_starting` entry carries an event set when `start` leaves;
  by then the run is in `_runs` to be stopped, or the send was refused and stored nothing.
- **The two routes delete inside `chat_runner.deleting(...)`**, which marks the chat or the
  dataset before its first await, cancels active plan wakeups first
  (`analyst_plan_service.cancel_wakeups(chat_id=..., dataset_id=...)`), stops the replies,
  and keeps the mark until the route has committed. `start` refuses a marked chat with a
  409 (`DELETING_MSG`). Stopping alone left
  a gap: a send that began after the stop and before the commit either failed on its INSERT
  or ran a billed call against rows the cascade was about to remove. The page can cause it,
  since Send comes back on as soon as the delete is asked for. `delete_dataset` also calls
  `ensure_not_busy` a second time inside the block, because the stop can now wait on a
  starting send and a versioning job may have taken the dataset meanwhile.
- At shutdown, `lifespan` calls `stop_all`: active plan wakeups
  (`analyst_plan_service._wakeup_tasks`) are cancelled and awaited first, then each reply
  ends `error: interrupted`, with what it used recorded. At startup, `mark_interrupted`
  turns any `partial` row a crash left into the same, beside the job queue's own sweep.

## Tests

`backend/tests/test_chat_send.py`, against `fake_llm`, covers:

- the stream and what is stored, the history on a second send, references and the strip;
- hidden reasoning counted as output, never below 0 (`usage_tokens`);
- an estimated usage, `length`, a 429 recording nothing, and a 401 whose key never reaches
  a row, an event or Crucible's log;
- an idle timeout keeping its text and usage, and the refusals storing nothing;
- cancel, a second send refused while a reply runs, and two sends at once;
- a Stop while the reply is being stored, and a store that fails;
- a billed request cut short before any answer recorded, a free one not;
- a reply finishing with nobody listening, and a late listener resuming mid-reply;
- the startup sweep, a dataset deleted mid-reply, a chat or a dataset deleted while a send
  is still starting, a send refused while its chat or dataset is being deleted, and shutdown;
- a restricted chat's request to the provider carrying no disabled category.

Context-window tests are in [context-window.md](context-window.md) § Tests; budget and
provider-limiter tests are in [budgets.md](budgets.md) § Tests.
