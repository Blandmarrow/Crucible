# The tool loop in the send path

**Status: living.** M12 phase 3d: how a reply uses tools. A chat whose model passed the
tool-call probe ([tools.md](tools.md)) is offered the tools its privacy allows
([tool-registry.md](tool-registry.md)), and a reply may then take several calls to the
model. The send path it extends, with its order of a send and time limits, is
[sending.md](sending.md); the budgets are [budgets.md](budgets.md); the context and its
manifest are [chat.md](chat.md).

## Where things live

- `backend/services/chat_runner/execution.py::_execute`: the loop, `_run_tools`, and
  wrap-up/single-refusal fallback, with `_record_round`, `_budget_stop`,
  `images_fitting_window`, `effective_tool_turn_chars`, `first_token_limit`, `result_cap`,
  and wrap-up helpers in `backend/services/chat_runner/budgets.py`.
- `backend/services/tool_leak_guard.py`: `ToolCallLeakFilter` (streaming) and
  `strip_leaked_tool_calls` (history cleanup).
- `backend/services/analyst_context/builder.py::build_context`: which tools a request offers, the
  `TOOLS_PROMPT` paragraph, and the manifest's `tools_offered`.
- `backend/models/chat.py::ChatToolCall`, table `chat_tool_calls` (migration
  `6c65a3a41ae0`), returned as `ChatMessageOut.tool_calls`.

## Who gets tools

`build_context` offers tools when the chat's model (the chat's own, else the provider's
default) passed the probe, `tools_ok`, and then only those `analyst_tools.offered(privacy)`
allows. It adds `TOOLS_PROMPT` to the system prompt, counts the schemas toward the
context's estimate (they travel with every request that offers them) and names them in
the manifest's `tools_offered`, which the preview shows. With no tools offered, the
request carries no tools and the prompt no `TOOLS_PROMPT`, and the action section offers
findings alone, since nothing can give out a filter or image number
([actions.md](actions.md) § The block).

The privacy a reply's tools run under is the one its context was built with, at the
send, and so is the image gate (`ContextBuild.images_ok`), which decides whether
`view_images` is offered and may run. A toggle changed while the reply is being written
applies from the next send.

## One turn, several calls

The reply row is stored before the first call, as in phase 2, and stays the turn's one
reply row (the user's ruling, decision 21's amendment of 2026-11-19). Each call to
the model is a **round**:

1. **Before every round after the first, the budget is checked again** (`_budget_stop`),
   with the grown request and a full-length reply, for a billed provider only. A round that
   could pass a budget does not run: the reply ends with `error_kind="budget"`, keeping its
   text (so `complete` when it has some, as a `length` ending does).
2. **The round streams** with the tools, always under `tool_choice="auto"`: past the caps a
   notice tells the model to stop, not the request (below). Its text streams into the reply as before; the text of a round after a tool round
   starts after a blank line.
3. **A round that ends in tool calls is a tool round.** Its usage is committed at once
   (`_record_round`), before any tool runs, so a crash or a Stop later in the turn cannot
   lose a call that may have been billed. Then `_run_tools` runs each call through
   `analyst_tools.run_tool`, stores it as a `ChatToolCall` row, and emits `tool_call` and
   `tool_result`. The next request carries the round's assistant message (its text and
   its calls, through `ToolCallOut.as_message_call`, so a Gemini thought signature goes
   back) and one `tool` message per call. When a call showed images (`view_images` or
   `view_training_samples`), one user message with their pixels follows the `tool` messages:
   many servers take only text in a tool message ([images-chat.md](images-chat.md) § view_images). It stays for the turn's later
   rounds.
4. **Any other ending ends the turn** (but for the one refusal on the wrap-up round, below), and the last call's usage and the reply are stored
   by `_finish`, as in phase 2. The message's tokens are the sum of every round. The
   endings read the last call's text, not the turn's: an earlier round's "Let me look."
   followed by an empty answer is `error: empty`, its text kept.

**The caps and wrap-up (Decision 25 Steps 2 & 4).** Per-reply loop limits live on
`ThresholdSettings` (bounds `1` to `10,000`, separate for local/free and billed providers:
local defaults `12` steps / `10` calls per step / `16` images per reply; billed defaults
unchanged at `4` / `5` / `8`), resolved once per send into `Sizing`
(`analyst_context.resolve_loop_limits`, also recorded on `ContextManifest` as
`max_tool_rounds`, `max_calls_per_round`, and `max_images_per_reply`).

After `sizing.max_tool_rounds` rounds, or once the turn's tool results leave less than `TOOL_RESULT_MIN_CHARS` inside
`Sizing.tool_turn_chars` (24,000 with the window unknown, otherwise sized to it,
[chat-history.md](chat-history.md) § Sizing to the window), `_execute` appends a wrap-up notice naming which
limit was reached to the trailing `tool` message — keeping strict `assistant → tool → assistant`
role order for servers such as Mistral — or merges it into `view_images` / `view_training_samples`'s trailing `user`
message when the last round sent pictures (so strict templates never see consecutive `user`
turns), and keeps `tool_choice="auto"`: Strata (Qwen 4) and LM Studio (Gemma 4) both disable
tool-call parsing under `tool_choice="none"` and leak raw tags instead
([trial-runs-2026-12.md](trial-runs-2026-12.md) § Wrap-up probe). If the model still makes structured tool
calls on that wrap-up round **and writes no answer text**, `_execute` records that round's
usage, refuses the calls once with `WRAPUP_REFUSAL` (never running them or storing
`ChatToolCall` rows), and allows one final call under `tool_choice="auto"`. If the wrap-up
round already wrote an answer alongside a tool call, the turn ends cleanly with that answer.
A model that asks for tools again — or emits only leaked tags — and writes nothing ends with
`error_kind="tools"` (naming the limit only when `wrapup_notified` is true).

In one round, calls past `sizing.max_calls_per_round` are answered with an error saying they
did not run, never dropped, since a request must answer every call it carries; `result_cap`
shares remaining turn characters across `min(calls, sizing.max_calls_per_round)`. After a
completed tool round, `_effective_prompt_tokens` anchors later input estimates upward to the
server's real `tokens_in` plus characters added since (never lowering below the character
estimate). Billed `_budget_stop` always uses that anchored count (whether or not the context
window is known).

On a **known** context window, once viewed images pass the upfront `view_images` reserve
(`viewed * image_tokens > VIEW_RESERVE_MAX_IMAGES * min(image_tokens, IMAGE_TOKENS)` —
identical to `viewed > 8` for models at `<= 1,000` tokens/image) — or whenever
`_effective_prompt_tokens` exceeded our character estimate — `effective_tool_turn_chars`
lowers the turn's text cap to what `USABLE_WINDOW_SHARE` (85%) still leaves (reserving at
most `IMAGE_WINDOW_OUTPUT_RESERVE_MAX`, 4,000 tokens, of `max_tokens`), keeping the
`TOOL_TURN_MIN_CHARS` (`6,000`) floor when only the server's count triggered the cut and the
prompt, remaining floor, and output reserve still fit the whole window; when neither fires
or the window is unknown, `effective_tool_turn_chars` leaves `Sizing.tool_turn_chars`
unchanged. Inside `_run_tools`, each call updates both the effective turn cap and
`images_fitting_window` (using `cfg.image_tokens`) against the prompt grown by earlier calls
in the same round (including images just materialized), and stops running further calls once
less than `TOOL_RESULT_MIN_CHARS` remains, so mixed `view_images` and text calls in one
round cannot bypass either check (`ToolCtx.images_window_capped` tells `view_images` to
explain the context-window cap honestly rather than blaming `max_images_per_reply`). A round
cut off at Max tokens (`finish_reason: "length"`) ends the turn even with calls in it: their
arguments may be cut too.

**Stream leak guard (`tool_leak_guard.py`).** Every round wraps `on_text` in a fresh
`ToolCallLeakFilter`, which holds back and drops leaked `<tool_call>`, `<|tool_call>`, and
`<|call:` blocks (closed or unclosed at EOF) before they reach `run.parts`, SSE `delta`
events, or the DB. Each round that strips one or more blocks logs a `WARNING` with the chat
id, model, round, and block count (never the stripped text). Markdown fenced code blocks
(` ``` ` / `~~~`) and single-line inline backticks pass through untouched, and outside code
a tag is only confirmed as a leak when followed by a real call payload (`{`, `[`,
`<function=`, `call:`, immediate close, or an identifier after `<|call:`), so prose
discussing `<tool_call>` streams normally. A reply whose final round was only stripped tags
ends with `error_kind="tools"`.

## What is stored, and what history sends

`ChatToolCall` keeps a call's round, id, name, raw arguments (valid JSON or not, capped at
`ARGUMENTS_MAX_CHARS`), whether it ran (`ok` or `error`), the exact result text sent, the
privacy categories it carried, its length, and the numbers of the images whose pixels went
(`images`, batch F3). The rows cascade with their reply, and a
listener that joins mid-reply gets the calls so far in its `start` event.

**Why history carries a digest.** Before Step 3, history sent reply text alone with no
record of earlier lookups: across three real chats on ~10,000 video frames, 24 of 126 tool
calls exactly repeated an earlier call in the same chat, and one chat ended with the model
withdrawing true findings because it saw no results behind them.

**Later turns carry a one-line digest, not full results (Decision 25 Step 3).** Amending
decision 21's prose-only history ruling, `analyst_context._history` prepends a pure one-line
`[Tools used: ...]` summary (`format_tool_digest`, capped at 600 chars) to the top of the
next `user` turn (and onto the preview's `draft` when present) after each kept, non-withheld
assistant reply that made tool calls: each tool's name plus the filter/image numbers and
counts it returned, never its `arguments` (so a `count_images` label filter cannot leak once
Tags is off) and scanning `<dataset-data>` lines only through strictly anchored
`[[image:N]]`/`[[filter:N]]` patterns for `get_image` and `breakdown`, never echoing names
or captions. Keeping the digest and `[Crucible note: ...]` feedback out of `assistant` turns
prevents models from mimicking them in later replies. Full results are still not resent; the
model calls a tool again only when it needs data it does not have. `TOOLS_PROMPT` tells the
model where the summary appears without spelling out the literal bracket markers. The images
and filters a result showed keep their numbers, which `_run_tools` commits after each call,
so a later reply can still cite `[[image:12]]` ([refs.md](refs.md)).

**But the reply's manifest learns what its tools sent.** `_run_tools` merges each result's
categories into the reply's `context_manifest` (`sent`, `chars`, `items`, and the
`tool_calls` count) in the same commit as the rows, copying the dict first. Images count
by the image, with no characters. The history
rule ([chat-history.md](chat-history.md) § History) reads that manifest, so a reply that quoted captions a
tool fetched is withheld once captions are turned off, even when its context sent none.
A reply that failed is skipped by history anyway.

## Events

Beside phase 2's (`start`, `delta`, `usage`, `done`, `error`, [sending.md](sending.md)
§ Events):

- `tool_call`: `round`, `call_id`, `name`, `arguments`, as the model sent them, before the
  tool runs.
- `tool_result`: the stored call, a `ToolCallOut`, once the round's calls are committed.
- `usage` comes after each tool round as well as at the end, always the turn's running
  totals.
- `start` carries `tool_calls`, the stored calls so far, also when it is replayed for a
  reply that has ended.
- Key a call on its row `id`, not its `call_id`: a server that sends no ids gets
  `call_<n>`, which repeats across rounds.

## Cancel, shutdown and errors

A Stop or a shutdown during a round or while tools run ends the turn as in phase 2:
`cancelled` or `error: interrupted`, the text so far kept. The tool rounds already
recorded stay recorded; the cut-short call is recorded under phase 2's rule, counting only
its own text, so nothing is counted twice. **A Stop that lands while a tool round's usage
is being committed** waits for that commit, which is shielded, and when it landed marks
the round recorded; otherwise `_finish` would record the same call again (the review of
PR #192 caught this). A tool call cut off before its round committed
leaves no row. A tool's own failure is an error result for the model
([tool-registry.md](tool-registry.md) § The registry), never the reply's.

## Tests

`backend/tests/test_chat_tools.py`, against `fake_llm`, covers: a round trip (events, the
stored call, both requests' messages, one usage row per call, summed tokens,
`tools_offered`), only a probed model getting tools, privacy choosing the tools, the round
cap's wrap-up notice in the trailing `tool` message (`tool_choice="auto"`), single refusal
recovery and `tools` ending, keeping a wrap-up round's answer when paired with a tool call,
blank-line separation after refusal, `length` cutoff on wrap-up without retry, merging the
wrap-up notice into `view_images`'s user message, the result-size cap, early wrap-up under
`TOOL_RESULT_MIN_CHARS`, the per-call round turn-cap safeguard, the per-round call cap
answering every call, a bad call as an error row, the budget stopping between rounds,
pre-round `images_fitting_window` capping (including the 4,000-token output-reserve cap),
`effective_tool_turn_chars` trimming remaining tool text past 8 viewed images (multi-round,
mixed image+text calls in one round in both orders, and ≤ 8 images invariance),
stream leak-guard filtering on round 0 and wrap-up rounds, warning logs on stripped leaks,
estimated usage counting pre-strip characters, raw-tag error wording when no tools were
offered, `_history` cleaning stored leaked rows, local vs. billed default loop limits (12/10 vs. 4/5)
and custom `ThresholdSettings` loop limits, a reply withheld once a tool's category is
off, a Stop and a late listener in the second round, a Stop during a round's usage commit
recording it once, and an empty answer after a tool round.

`backend/tests/test_tool_leak_guard.py` unit-tests `ToolCallLeakFilter` and
`strip_leaked_tool_calls` across Qwen and Gemma 4 tag shapes, chunk splits (1 char up to
whole string), unclosed blocks, exact tag matching, prose mentions, inline backticks, and
fenced code blocks.
