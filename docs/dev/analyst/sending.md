# Sending a message and streaming the reply

Phase 2b of the analyst (M12): what happens between the user pressing Send and the reply
being stored. It covers budgets, the streamed call, cancel, the startup sweep, and the
provider limit shared with caption jobs. The context the call sends is
[chat.md](chat.md); the family hub is [../analyst.md](../analyst.md). A reply that uses
tools (phase 3) takes several calls, each run as this file describes; the loop between
them is [tool-loop.md](tool-loop.md).

## Where things live

- `backend/services/chat_runner.py`: the send, the background task, usage, the events,
  cancel and the sweeps.
- `backend/ml/chat_stream.py`: the one streamed chat completion, with its two time limits.
- `backend/services/llm_limiter.py`: the per-provider limit shared with captioning.
- `backend/services/context_window.py`: how many tokens one request may hold.
- `backend/routers/chats.py`: the routes below.

## The order of a send

`chat_runner.start`, then `_execute` in a task:

1. **Refusals first, storing nothing.** No provider (422), no model on the chat or as the
   provider's default (422), a reply already being written in this chat (409), or a budget
   the send could pass (409, below). The chat goes into `_starting` straight after its
   check, with no await between, and leaves it once its run is registered. A double-click
   gets a 409, never a second send whose rows collide on `seq`. A delete waits for it
   (§ Cancel, delete and shutdown).
2. **Both rows before the call.** The window is detected first, as the preview detects it,
   since it sizes the history and tool results ([chat.md](chat.md) § Sizing to the window).
   The user's message is stored, and the chat gets its title from it if it had none. Then
   `build_context` runs with that window, and the assistant row is stored with
   `status="partial"`, the reply's `model`, its `context_manifest`, and the
   `findings_summary`/`image_count` that the next reply's delta reads. The context is
   built after the user row is stored, so it is in the history; the preview passes it as
   the draft instead.
3. **A background task owns the call**, kept in `_runs` by message id. The request
   handler only listens, so closing the tab or dropping the connection leaves the reply to
   finish. The task holds a provider slot (below) and builds its client with `make_client`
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
and the message.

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

- **`FIRST_TOKEN_S`** (180 s): until the first text **or tool-call piece** arrives, covering
  a long prompt on a slow local model.
- **`IDLE_S`** (60 s): the longest the stream may then go quiet.

Each limit is an `asyncio.wait_for` around one step of the stream; a test shortens them by
monkeypatching `chat_runner`. The client still gets the provider's `timeout_s`, which the
SDK applies per read.

How a reply ends:

| Ending | `status` | `error_kind` |
|---|---|---|
| The stream finished with text | `complete` | none |
| `finish_reason: "length"`, having spent Max tokens | `complete`, or `error` with no text | `length`, with a pointer to Max tokens |
| `finish_reason: "length"` well under Max tokens | `complete`, or `error` with no text | `context_full` (§ The context window) |
| Finished with no text | `error` | `empty` |
| The server refused a request too big for its context | `error` | `context` (§ The context window) |
| A later tool round (after the first) whose next call could pass a budget is not started | `complete`, or `error` with no text yet | `budget`, with the stop message as the detail |
| The answer is empty and the model still asked for tool calls after the limit | `error` | `tools` ("The model kept asking for tools after its limit and wrote no answer.") |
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

## The context window

An attached image counts as `IMAGE_TOKENS` in every estimate here, never its base64: [images.md](images.md) § Attachments.

How many tokens one request may hold. The chat uses it for the composer's meter
([chat-stream.md](chat-stream.md) § The context meter), for the wording of a reply that
outgrew it, and to size the history and tool results ([chat.md](chat.md) § Sizing to the
window). Nothing refuses a send because of it: the estimate is characters ÷ 4, and a
typed size can be stale (the user's ruling of 2026-12-08).

**Where the size comes from: `services/context_window.detect(provider, model)`.** It never
raises, and asks only metadata routes, so nothing it does loads a model:

1. The provider's typed `context_tokens` (Settings → LLM Providers → Context size). NULL
   means detect; the API takes 0 for that, since PATCH drops a None. An address change
   clears it unless the same request sets one, as `send_images`.
2. LM Studio's `/api/v0/models` entry for the model: `loaded_context_length` while loaded,
   else `not_loaded`. Its `max_context_length` is the *trained* maximum (1,048,576 for a
   Qwen 4 on 2026-12-08), never what is loaded, and is never read.
3. The model's own `{base_url}/models` entry: `meta.n_ctx` (Strata; llama.cpp's own `meta`
   has only `n_ctx_train`, never read), `max_model_len` (vLLM), `context_length` (Strata, and
   remote catalogues in OpenRouter's style).
4. `/slots` (one slot's `n_ctx`), then `/props` (`default_generation_settings.n_ctx`), from
   llama.cpp or Strata. One request gets one slot, and llama.cpp splits `-c` across
   `--parallel` slots.

The per-model answers come before the server-wide ones: llama-swap in front of several
models reports in `/slots` whichever is loaded. **`/health` is never read.** Strata's
`max_context` there is a configured ceiling, and once said 65,536 where every other route
said 131,072. Most remote APIs answer none of these, so they are `unknown` until a size is
typed; the probes go to the provider's own host with its key, as its chat requests do.
Ollama is left to the typed size too: it was not running to check `/api/ps` against, and it
silently cuts a long prompt rather than refusing it, so the meter is its only warning.

The four probes run at once, 2 s each, through `run_service._LLM_TRANSPORT`. The answer is
cached per provider, address and model, since the preview asks on every settled keystroke:
30 s when found, 5 minutes when the server answered but gave no size, and 10 s when nothing
answered at all, since a server not running yet is not one that reports nothing. A
provider's PATCH drops its entries (`forget`). The send asks before it stores anything:
an await between storing the reply row and registering its run would let a chat delete
find no run to stop.

**`context`: a refused overflow.** `chat_stream.is_context_overflow` reads the error's
message, `code` and `type` for a fixed list of phrases (llama.cpp's
`exceed_context_size_error`, Strata's "exceeds the context window", OpenAI's
`context_length_exceeded` and "maximum context length", LM Studio's "greater than the
context length", Gemini's "input token count … exceeds the maximum"). The SDK's text is the
message alone, so the code and type must be read too. It is applied to a failure before the
stream opens and to one mid-stream, since LM Studio sends its overflow after accepting the
request. The stored detail names the request's estimate and the window when known, then
keeps the server's own words. `_classify` is unchanged for captioning.

**What the servers did, measured on 2026-12-08** (each guessed phrase for Strata and LM
Studio missed, which is why a new server's wording needs a live check):

| Server | Request over the window | Request that fits, reply that does not |
|---|---|---|
| Strata (Qwen 4 35B-A3B, window 32,768) | 400 before the stream: "request exceeds the context window: prompt (40026 tokens) leaves no room to answer in the context (32768); requests are never truncated", type `invalid_request_error`, no code | Streams, then `length` at 31,044 in + 1,716 out = 32,760, under Max tokens 4,096 |
| LM Studio (Gemma 4 E4B loaded at 4,096, `parallel: 4`) | An error mid-stream with no status: "The number of tokens to keep from the initial prompt is greater than the context length (n_keep: 6020>= n_ctx: 4096)…" | `length` at 3,039 + 1,057 = 4,096: one request gets the whole window despite the parallel slots |

Strata's window had moved from 131,072 to 32,768 between two checks that day, every route
agreeing each time, which is why a found size is cached for 30 s only.

**`context_full`: a reply the context cut off.** Max tokens and a full context both end a
reply at `finish_reason: "length"`. `chat_runner.length_ending` tells them apart by the
reply's own size: one that wrote under 95% of Max tokens (`MAX_TOKENS_SHARE`) did not
spend it. With the window known, the request and reply reaching the same 95% of it is `context_full`, said
for certain; falling well short of it is `length` again, blamed on the server's own cap on a
reply (llama.cpp's `-n`, a model's limit below Max tokens), since a new chat would not help.
With no window known it is `context_full`, hedged with "probably". With estimated usage it
stays `length`, naming both causes.

## Events

`POST /chats/{id}/messages` answers with server-sent events (sse-starlette, as the job
stream uses). The browser reads them with `fetch` and a stream reader, since `EventSource`
cannot send a body:

- `start`: `chat_id`, `message_id`, `user_message_id`, `content`, the text so far, and
  `tool_calls`, the stored tool calls so far.
- `delta`: `text`, one piece.
- `tool_call` and `tool_result`: a reply that uses tools ([tool-loop.md](tool-loop.md)
  § Events).
- `usage`: `tokens_in`, `tokens_out`, `estimated`, when a call was recorded: the turn's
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

## Budgets

`chat_runner.budget_status` sums `llm_usage` rows; it keeps no counter. **Only billed usage
counts, and only a billed provider is refused.** Billed means `provider_is_billed` at call
time, recorded on the row. For each send the chat's billed total and today's billed total
(`local_day`, the machine's calendar date) are compared with the two settings. The
comparison uses the most the send could use: the context's estimate plus the provider's
`max_tokens` for the reply. A send that would pass either budget is a 409 whose message names
both numbers and where to raise them. `POST /chats/{id}/preview-context` returns the same
figures as `budget`, so the composer can warn before Send.

**A send in flight holds its estimate against the day** (`_hold`, `held`). A reply records
its usage only when its call ends, so the rows say nothing of it until then: two chats on
one billed provider, sent together, each passed the daily check on the same room, and the
day ended at 3,136 tokens against a budget of 2,623 (the final review of 2026-12-16). The
hold is taken before the check with no await between, so of two sends at once the second
sees the first's however their checks interleave; it is released by the run's task ending,
after its usage is recorded, or at once when the send is refused. `budget_status` adds the
other sends' holds to the day's total (`BudgetOut.day_held`, named in the 409), and so does
`_budget_stop` between tool rounds. It is in memory only, since a restart ends the replies
with it. The chat's own budget needs none: a chat writes one reply at a time. **Known
limit:** a caption check or look-for job on the same billed provider is not held. It
records each call as it ends, so only its calls in flight are unseen.

**A usage row outlives its provider** (`live_provider_id`). `llm_usage.provider_id` is an
enforced foreign key, so a provider deleted while its call ran failed the insert: the call
was billed and no row recorded it, and the chat stored a reply that had arrived whole as
"could not save this reply". The row now goes in with no provider, and still counts, since
`billed` is on the row. The probes and the yes/no calls (`probe_round.py`,
`yes_no_call.py`) write theirs the same way.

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
  dataset before its first await, stops the replies, and keeps the mark until the route has
  committed. `start` refuses a marked chat with a 409 (`DELETING_MSG`). Stopping alone left
  a gap: a send that began after the stop and before the commit either failed on its INSERT
  or ran a billed call against rows the cascade was about to remove. The page can cause it,
  since Send comes back on as soon as the delete is asked for. `delete_dataset` also calls
  `ensure_not_busy` a second time inside the block, because the stop can now wait on a
  starting send and a versioning job may have taken the dataset meanwhile.
- At shutdown, `lifespan` calls `stop_all`: each reply ends `error: interrupted`, with what
  it used recorded. At startup, `mark_interrupted` turns any `partial` row a crash left into
  the same, beside the job queue's own sweep.

## One limit per provider, shared with captioning

A provider's `max_concurrent` is how many requests its server takes at once. By the user's
ruling of 2026-11-18, a request now holds one slot of `llm_limiter.slot(provider_id, ...)`
while it is in flight. That covers the chat's whole stream and each caption request in
`/captioning/run` and `/captioning/pipeline`, so a caption job and the chats on one provider
no longer exceed it together. The job queue runs one job at a time, so two caption jobs never
overlapped anyway. A job's `InOrderCalls` bound is unchanged and still sets its own window
(`docs/dev/captioning/jobs.md` § Requests in flight).

- **One limit per provider and event loop, resized in place.** The `size` a caller passes
  only sizes a limit when it is first made. A changed `max_concurrent` reaches it only
  through `resize`, which the providers route calls after the update. A caption job keeps
  the setting it read at its start, and that stale copy must not split the limit in two.
  A shrink takes effect as slots come back.
- **First come, first served**, and a waiter cancelled while queued leaves without a slot.
- **A caption Stop drops requests still waiting for a slot.** The caption calls pass the
  job's cancel flag as `stop`. A request still queued when Stop comes raises `SlotSkipped`
  and is never sent, and both finish loops skip it without counting a failure. Without
  this, Stop would be followed, minutes later, by requests queued behind a chat. **Each
  loop notes the skip** (`stop_skipped`) and ends the job `cancelled` on it, as
  `caption_check` does. `InOrderCalls.stopped` alone misses the case where every request
  had already started and the last ones were waiting for a slot: the job then ended
  `completed` with those images skipped and uncounted, and an automated run moved on to its
  next stage.
- **Not covered:** Ollama, which has no provider row and keeps its own per-job bound, and
  ComfyUI prompt generation (`prompt_generator`), which builds its own client.
- **Paid-call counting.** A caption request waiting for a slot has already been started as
  far as `InOrderCalls` is concerned. If the job then ends early, `_record_calls_started`
  counts it as sent, and a skipped request still advances `done_items` past it. For an
  automated run's paid-call cap that over-counts, which is the safe direction.

## Tests

`backend/tests/test_chat_send.py`, against `fake_llm`, covers:

- the stream and what is stored, the history on a second send, references and the strip;
- hidden reasoning counted as output, never below 0 (`usage_tokens`);
- an estimated usage, `length`, a 429 recording nothing, and a 401 whose key never reaches
  a row, an event or Crucible's log;
- an idle timeout keeping its text and usage, and the refusals storing nothing;
- budgets refusing a billed send, counting a failed billed call and leaving a free provider
  alone;
- cancel, a second send refused while a reply runs, and two sends at once;
- a Stop while the reply is being stored, and a store that fails;
- a billed request cut short before any answer recorded, a free one not;
- a reply finishing with nobody listening, and a late listener resuming mid-reply;
- the startup sweep, a dataset deleted mid-reply, a chat or a dataset deleted while a send
  is still starting, a send refused while its chat or dataset is being deleted, and shutdown;
- a restricted chat's request to the provider carrying no disabled category;
- a chat and a caption job queuing on one provider slot, a caption Stop dropping the
  requests still queued, and one with every request already waiting still ending `cancelled`.

`backend/tests/test_context_window.py` covers the context window: the detection order,
LM Studio's loaded and trained sizes, `/health` never read, the cache and `forget`, the
typed size's 0 rule and address reset, the preview's states, and the two endings against
the fake's `[[fake:overflow]]` and `[[fake:context-full]]`.

`backend/tests/test_llm_limiter.py` covers the limiter on its own: order, resize in place,
a waiter giving up on `stop`, and a fresh limit per event loop.
