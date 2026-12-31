# Chat history, memory feedback, and sizing to the window

**Status: living.** How the analyst chat assembles conversation history (withholding,
step-based trimming, tool-call digests, reply feedback, and past-actions context) and sizes
history and tool-result budgets to the model's context window (`size_budgets`). Split from
[chat.md](chat.md) on 2026-12-25; see [chat.md](chat.md) for the chat tables, three-layer
privacy rules, `build_context`'s categories, and the chat routes, [context-window.md](context-window.md)
for context-window detection, [request-cost.md](request-cost.md) for prompt-cache ordering
and stepped history drops, and [../analyst.md](../analyst.md) for the family hub.

## History

The history keeps the newest messages within the send's history budget (§ Sizing to the
window), and always its newest `HISTORY_FLOOR_MESSAGES` (5: the new question and the two
exchanges before it) whatever their size. What does not fit goes a block at a time, not a
message per send, so the history starts on the same message for many sends in a row
([request-cost.md](request-cost.md) § History in steps). Stored assistant replies are cleaned
with `tool_leak_guard.strip_leaked_tool_calls` before the non-empty check (no migration), so
older tags-only rows are skipped and prose-plus-tag rows carry only their prose. It skips
failed and empty replies, never opens on an assistant turn, and merges two same-role turns
in a row (a user message whose reply failed sits next to the next one, which strict
templates refuse). The preview's draft is the send's newest stored message, so it counts
against the budget and the floor there too.

**An earlier reply written while a category now off was shared is withheld**: its text is
replaced by `WITHHELD_REPLY` and counted in the manifest's `history_withheld`. A reply quotes
captions and names freely, so without this, turning captions off, or switching a chat to a
billed provider, would still send them through the history. The test is the reply's own
`context_manifest`: if any category it sent is off now, it is withheld. A reply with no
manifest is treated as having seen every category but `images`, which no reply could see
before batch F (`_sent_then`). The user's own turns are kept as typed.

**The rule follows a quote through a later reply.** A reply's manifest also lists
`history_categories`: every category of the earlier replies its context carried as written
(`_history`'s `carried`), and `_sent_then` counts them with its own. Without that, a reply
that restates what an earlier one quoted from a tool was marked clean: `prompts` and
`sources` have no context section, and neither has an image seen through `view_images`,
`view_training_samples`, or an attachment, so the reply after a `get_image`, asked to "say that again", carried the
prompt with no `prompts` of its own, and went out after Prompts was turned off while the
reply it copied was withheld (the final review of 2026-12-16). A withheld reply is not
carried, so it passes nothing on, and a reply stored before this has no list and is read as
before.

**Decision 25 Step 3 (memory and feedback).** After each kept, non-withheld assistant reply,
`_history` prepends two pure, prompt-cache-stable lines to the top of the next `user` turn
(and onto the preview's `draft` when present, leaving `assistant` turns pure model output so
models do not mimic them): a one-line
`[Tools used: ...]` digest (`format_tool_digest`, tool names, filter/image numbers, counts,
and for `propose_plan` the cleaned plan title and step count from rendered facts — never
reading `ChatToolCall.arguments`, and reading `<dataset-data>` lines only through strictly
anchored `[[image:N]]`/`[[filter:N]]` patterns for `get_image` and `breakdown`) and a
`[Crucible note: ...]` line naming any dropped or partially adjusted action suggestions
(`dropped_actions`) or unissued ref citations (`invalid_refs`). A withheld or trimmed reply
emits neither.

At the end of `parts.data` (inside `<dataset-data>`, still emitted when Tags, Captions and
File names are off, and behind the steadier sections for prompt caching), `build_context` adds
`## Look-for runs in this chat (newest first)`, `## Actions in this chat` (newest 20
`ChatAction` rows with their current status, counts, and handed-on job status), and
`## Active / recent plans` (`_plans_section`, newest 5 `AnalystPlan` rows with status,
completed/total step counts, and plan-created `[[filter:N]]` sets under `numbers`, plus the
cleaned plan title under `identity` when the drafting reply is not withheld). Label/tag names
gate on `tags`, subfolder paths on `file_names`, caption edit texts on `captions`, and
content-group details on `identity` (marking each exposed category `sent=True` in
`manifest.categories`); `set_threshold` emits only its allowlisted setting name, numeric
value, and before/after values under `numbers`. A withheld parent reply hides every
model-written argument, look-for phrase, plan title, and content-group summary across these
sections; whenever any is shown, `_sent_then(msg)` is merged into
`manifest.history_categories` (`carried`) so transitive withholding survives once that reply
leaves the history budget.

**"Since your last reply"** diffs the newest reply the model wrote (an `error` row is
skipped) against now: "images 130 → 100; blurry 30 → 0 (resolved)". It reads that reply's
`findings_summary` and `image_count`. They are a `numbers` fact, so a reply sent without
numbers stores none, and the next context shows no delta rather than one against an older
reply.

The manifest records each category's `sent`, `chars` and `items`, where the privacy came from
(`chat`, `provider` or `none`), how much history was kept and dropped, a character estimate of
the tokens (`CHARS_PER_TOKEN`, 4), and `note_numbers`: per section, the note ids in the order
the context numbered them. Phase 3 adds `tools_offered`, the tools the request offered, and
`tool_calls`, how many the reply made; a reply's tools merge the categories they sent into
its `categories` as they run ([tool-loop.md](tool-loop.md)). Phase 4 adds `actions_offered`,
the actions the prompt offered, empty with `numbers` off ([actions.md](actions.md)). Batch C
adds `field_values`, the goal, target resolution and default licence as the context showed
them, which a `set` proposal's accept compares against
([proposals.md](proposals.md) § Settings and dismissals). A proposal's "remove open_item 3"
is resolved against the manifest of the reply that made it (phase 2d), not against the notes
as they are later.

## Sizing to the window

Follow-up batch A; rulings in decision 21's batch A amendment. `size_budgets` decides how
much history, and with tools a turn's tool results, one send carries, from the model's
context window (`context_window.detect`, [context-window.md](context-window.md)).
The preview and the send both detect the window **before** `build_context` and pass it in,
so the two size alike; the window is cached for 30 s, and if it changed between them, the
stored manifest says what the send used.

- **Unknown window**: a free provider uses `default_sizing` (`HISTORY_MAX_CHARS` and
  `TOOL_TURN_MAX_CHARS` = 24,000, `TOOL_RESULT_MAX_CHARS` = 6,000) when
  `analyst_local_history_chars >= 24_000`; when the user sets `analyst_local_history_chars`
  below `24_000`, `size_budgets` caps `history` to `local_cap` (reporting `sizing = "local ceiling"`)
  and, when tools are offered, caps `tool_turn_chars` to `max(min(TOOL_TURN_MAX_CHARS, local_cap), TOOL_TURN_MIN_CHARS)`
  and `tool_result_chars` to `max(turn // 4, TOOL_RESULT_MIN_CHARS)`. A billed provider takes
  the billed setting for history and the tool turn: most remote APIs report no window, and
  the setting would otherwise do nothing for them.
- **Known window**: `USABLE_WINDOW_SHARE` (85%) of it is planned for, since the estimate
  is characters ÷ 4 and runs low on tag-style text. The room is what is left once the system
  prompt and context, the tool schemas and the reply's Max tokens are taken. With tools
  offered, history and the tool turn split it evenly, as the two fixed sizes were equal; one
  tool result is a quarter of the turn, as before. Without tools, history takes it all.
  Because `search_docs` and `read_doc` have `needs=frozenset()`, a tool-capable model still
  splits remaining window room evenly even when every dataset privacy box is off (while
  swapping `TOOLS_PROMPT` for the shorter `DOCS_TOOLS_PROMPT` so no unoffered dataset tools
  are named); models without tool support still give history the full room.
- **Caps**: two settings in Settings → Analyst, both 6,000 to 4,000,000 characters
  (`HISTORY_SETTING_MIN_CHARS`/`HISTORY_SETTING_MAX_CHARS`). The maximum, a million tokens,
  is the largest window offered rather than a guard: a known window holds history lower
  anyway, and a billed send with no window meets the token budgets (2026-12-18, raised
  from 400,000 at the owner's request). A billed provider
  (`provider_is_billed`) is held at `ThresholdSettings.analyst_billed_history_chars` (24,000
  by default), since every character is paid for on every turn; a free one at
  `analyst_local_history_chars` (`LOCAL_HISTORY_DEFAULT_CHARS`, 96,000), since a long prompt
  costs a local model time on every turn. That default was a fixed constant until the
  owner asked for a setting (2026-12-18); the trials script's `--history-chars` mode chose
  it on 2026-12-11 on two local models ([trials.md](trials.md) § History recall). Both are
  stored in characters, the unit sizing works in, and shown in tokens, characters ÷ 4: the
  panel's field and "What gets sent" (`ContextDialog`'s `historySize`) both divide, and
  the bounds are multiples of 4 so a typed figure round-trips exactly. The `local ceiling`
  value of `sizing` keeps its old name, since stored manifests hold it.
- **Floors**: the tool turn keeps `TOOL_TURN_MIN_CHARS` (6,000) and a result
  `TOOL_RESULT_MIN_CHARS` (1,500) however small the room, and history its floor of five
  messages, whatever their size: three long questions can carry a billed send past its
  setting. A small window can therefore still overflow: sizing never refuses a send, and
  the overflow wording names it ([context-window.md](context-window.md)).
- **What the turn can add**: the turn's cap is checked before each round and before each
  call inside `_run_tools`, sharing what the turn has left (`chat_runner.result_cap`): each
  result gets the smaller of its cap and its share, never under the floor, and `_run_tools`
  refuses further calls in a round once less than `TOOL_RESULT_MIN_CHARS` remains so
  executed tool results never pass `Sizing.tool_turn_chars`.

The manifest records `history_budget_chars`, `tool_turn_chars`, `tool_result_chars` (null
without tools) and `sizing`: `default`, `window`, `billed cap` or `local ceiling`. "What gets
sent" names which one held the history. A `window` history also names the window (the
preview's `context.window`) and, with tools offered, says it is half the room: a figure far
below the Settings limit read as a fixed cap until it did (2026-12-18). `_execute` takes the
turn's cap from the send's `Sizing`, and `render_tool_result` a result's, through
`analyst_tools.run_tool(max_chars=)`.

## Tests

- `backend/tests/test_context_sizing.py`: `size_budgets` across unknown/known windows, local
  vs. billed caps, floors, and per-call tool-result caps; `frontend/e2e/chat-history-size.spec.ts`
  exercises Settings → Analyst history size limits and "What gets sent" sizing labels.
- `backend/tests/test_analyst_memory_feedback.py`: the `[Tools used: ...]` digest and spoof
  guards, `[Crucible note: ...]` feedback, `## Actions in this chat` and `## Look-for runs in
  this chat` privacy/withholding/`<dataset-data>`/`history_categories` rules, `dropped_actions`
  (including partial image-number adjustments), and `refs_ceiling` / `invalid_refs` (including
  `mark_interrupted` and `_finish_failed`).
