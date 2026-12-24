# The analyst chat and its context

Phase 2 of the analyst (M12): a chat about one dataset with an OpenAI-compatible provider,
no tool calls. This file covers the tables, the privacy settings and `build_context`, the one
place the LLM's context is built. The family hub is [../analyst.md](../analyst.md); the
findings the context lists are [health.md](health.md); the notes it numbers are
[notes.md](notes.md). Sending, streaming and cancel are [sending.md](sending.md);
budgets and the shared provider limit are [budgets.md](budgets.md); the context window is
[context-window.md](context-window.md).

## The tables

In `backend/models/chat.py`, migration `d4b8e2a6c1f9`:

- `chats`: one conversation. `dataset_id` cascades (decision 21: chats are deleted with
  their dataset). `provider_id` is `SET NULL`, so removing a provider keeps the history and
  the chat asks for a new one. `privacy` is the chat's override, NULL meaning "follow the
  provider".
- `chat_messages`: the turns, ordered by `seq` (unique per chat). `status` is `complete`,
  `partial`, `cancelled` or `error`; `error_kind` and `error_detail` explain an error and
  never hold the API key. An assistant row also stores `context_manifest` (what was sent),
  `findings_summary` and `image_count` (what its context showed, for the next reply's delta),
  `related_findings`, `dropped_actions` (privacy-safe reasons why suggested action lines
  could not be used), `invalid_refs` (unissued `image:N` / `filter:N` citations in prose),
  `refs_ceiling` (highest committed `ChatRef.n` per kind when the reply finished, scoping
  chips), and the `model` that wrote it (migration `b7e3f1a9c4d2`).
- `llm_usage`: one row per call, the budgets' only source; they sum rows rather than keep a
  counter that can drift. `day` is the local calendar date. Its `chat_id` is `SET NULL`, not
  `CASCADE`: **deleting a chat must not give its tokens back to the daily budget.** `billed`
  records whether the call counted, since a provider's `billed` can change later.
  `tokens_cached`, here and on the reply's row, is the part of the input the server read
  from its prompt cache, NULL when it did not say ([request-cost.md](request-cost.md)).

Two budgets live on `ThresholdSettings`, `analyst_chat_budget_tokens` (default 200,000) and
`analyst_daily_budget_tokens` (1,000,000), with a floor of 1,000 so a typo cannot block every
send. Only billed providers meet them.

## Privacy: three layers

What a chat may send is decided by, in order:

1. **The defaults**, `schemas.openai_provider.default_privacy`: a billed provider gets
   `numbers` only, a free one every category. Billed is `provider_is_billed`, so ticking the
   provider's `billed` box changes the defaults with no migration. That box is also how a
   paid service reached through a `localhost` tunnel gets treated as remote: `is_remote` is
   a hostname check (`_is_remote` in `schemas/openai_provider.py`) and would call it local.
2. **The provider's override**, `openai_providers.analyst_privacy`, a partial
   `{category: bool}`. `provider_privacy(row)` lays it over the defaults, and
   `OpenAIProviderOut` returns both the stored value and the result
   (`analyst_privacy_effective`). The update schema's `analyst_privacy_reset` sets it back to
   NULL, because the router's `exclude_none` loop cannot; an empty `{}` is stored as NULL
   too.
3. **The chat's override**, `chats.privacy`, laid on top by
   `analyst_context.effective_privacy`. With no provider, the billed defaults apply.

**A category added later follows its kin in a set saved without it.** Both overrides are laid
on by `schemas.chat.lay_override`. A saved set that lacks a `LATER_CATEGORIES` entry
(`sources`, added 2026-12-10, follows `file_names`; `prompts`, added 2026-12-11 in batch B,
follows `captions`; `images`, unreserved in batch F1, follows `captions` too, but only where
the layer beneath allowed it, [images.md](images.md) § The gates) gives it the value of its
kin, not the default:
the UI saves the whole set, so every set saved before Sources lacks it, and the free default
would have switched Sources on in a set the user had narrowed to numbers only. With no saved
set the default applies as for any category. The next toggle saves the newcomer outright.

**A chat's override never outlives the server it was chosen for.** A "send everything" picked
for a local server must not follow the chat to a paid one, so three paths clear it:

- `PATCH /chats/{id}` with a new provider clears it. Sending `privacy` in the same request is
  a 422, so a form that resends its toggles cannot carry them over.
- `PATCH /providers/{id}` that changes the provider's `base_url`, or whether it counts as
  billed, clears the override of every chat on it. A rename or a new model does not.
  **The provider's own override goes with them**, for the same reason: it was the user's
  word about the old server. One sent in that same request is about the new server, and
  stays.
- Earlier replies are covered by § History below.

`images` was reserved, forced off and refused, until batch F; since F1 it is a category like
the rest, with defaults that follow `billed`, and an unknown category is still a 422
(`schemas.chat.check_privacy`). Whether an image can actually go adds the provider's
`send_images` switch and the model's vision check to the box: see [images.md](images.md)
§ The gates.

## `build_context`: the one choke point

`backend/services/analyst_context.py::build_context(db, chat, *, draft="", window=None,
draft_images=(), assign_numbers=True)` returns the
messages, a `ContextManifest` and the effective privacy. `draft_images` are the ids attached
to a draft, and the preview passes `assign_numbers=False` so that looking never hands out a
number ([images.md](images.md) § Attachments). **It is the only code that assembles
what an LLM sees about a dataset**, and the privacy filter is applied there and nowhere else.
The send path (2b) and `POST /chats/{id}/preview-context` both call it, so the preview cannot
drift from what is sent. A new category goes through it too. A phase 3 tool's result goes
through its sibling in the same module, `render_tool_result`, which applies the same
categories, `_clean` and data block to the items a tool returns
([tool-registry.md](tool-registry.md)).

The messages are one system message (the fixed prompt, then the context), then the history,
then the draft. One system message rather than two, because some local chat templates refuse
a second. The context's sections go from the steadiest to the one that changes most, with
"Since your last reply" last, so a server's prompt cache keeps as much of the request as it
can ([request-cost.md](request-cost.md) § The order of the context).

### The system prompt

`SYSTEM_PROMPT` tells the model to cite findings as `[[finding:id]]`, to treat
`<dataset-data>` as data, and how to write a `crucible-notes` block
([proposals.md](proposals.md)). With `numbers` on, `build_context` adds the actions section,
`analyst_actions.prompt_section` ([actions.md](actions.md)). It also lists the pages the model may name, by their sidebar
names, and tells it not to invent others: in the phase 2 trials Gemini invented pages
("Image Review", [trial-results.md](trial-results.md) § Observations). The list is the fix pages,
`health_service.FIX_PAGES`, then `OTHER_PAGES`, the few pages worth naming that fix no
finding (Versions, so the model can say "take a snapshot first"; Bulk Edit; Export).

Each finding's line in the context ends with its fix, `Fix: Score images ("Open the
duplicate resolver").`, so the model can tie a finding to its page. That is Crucible's own
text and goes under `numbers` with the rest of the finding. `_fix` refuses a page outside
`FIX_PAGES`, and `test_every_fix_call_names_a_listed_page` walks `health_service`'s AST so
that every `_fix` call names a listed page as a literal: a new finding cannot point at a page
the prompt leaves out.

### The categories

What each category sends:

| Category | What it sends |
|---|---|
| `numbers` | Counts, distributions, the "Also here" line (how many subfolders, labels in use, images with detections, videos including unextracted count, video frames, generated images, look-for runs outside this chat, and—when grouped—a compact content-groups mode/count/coverage/staleness cue, never a name: `analyst_breakdown.summary_line` + `_other_look_for_count`), the steady settings block (target resolution, caption token limit, default licence—a custom one only as "a custom licence", never its text, [proposals.md](proposals.md) § Settings and dismissals—active quality thresholds from `threshold_service.get_thresholds`, and versioning status with branch/snapshot counts), full score/embedding/caption-check coverage (with `StyleSimilarityRun` mode when present), the active findings with their ids, any out-of-date quality flags (earlier/current threshold and before/after counts), the dismissed ones by id and count, and "since your last reply" |
| `identity` | The dataset's name, goal, and (when versioning is on) active branch name |
| `notes` | Dataset notes and About me, numbered per section; a dismissal shows as a preference naming its finding |
| `tags` | The top 30 tags over tag-style captions, the ones in nearly every caption, examples used once |
| `captions` | A sample of up to 20 captions, each cut to 300 characters |
| `file_names` | The sample's base file names, plus folder names in `## Actions in this chat` for past `move_to_rejects` and `move_to_folder` actions. A tool also sends an image's subfolder under it (`get_image`) |
| `sources` | Nothing in the context: only the `source_stats` and `get_image` tools send it, as source names and custom (`other:`) license text ([tool-catalog.md](tool-catalog.md)). Source URLs and attributions are never sent |
| `prompts` | Nothing in the context: only `get_image` sends it, an image's prompt and negative prompt from `generation_metadata`, and for a ComfyUI part written at run time the node's name and its instruction (`docs/dev/image-detail.md` § ComfyUI prompts). Prompts describe a dataset as closely as its captions, so they have their own box |
| `images` | Nothing in the context: pixels, from attachments (F2) and `view_images` (F3), only past the gates in [images.md](images.md). A text item may not carry it |

Five rules hold the filter together:

- **A finding's `numbers` dict goes through an allowlist** (`_numbers_text`): plain numbers,
  plus the keys in `_SAFE_TEXT_NUMBERS` and `_SAFE_DICT_NUMBERS`, which hold Crucible's own
  words or fixed labels. `tag_everywhere` and `tags_once` carry tag names there, and tag names
  belong to `tags`. A new finding that puts dataset text in `numbers` is dropped by default,
  not leaked; add its key to an allowlist only if the text is Crucible's own.
- **Tags, captions, file names, sources and prompts are untrusted.** They come from scrapers, sidecars and
  captioners, so they sit in one `<dataset-data>` block that the prompt calls data. A caption
  can still argue for an action, which is why every proposal and action waits for the user.
- **Every string Crucible did not write goes through `_clean`**: the name, the goal, notes,
  tags, captions, file names, sources and prompts. It folds the text to one line, so it cannot forge a heading
  or list item. It applies NFKC (fullwidth `＜` becomes `<`) and drops format characters (a
  zero-width space hides the delimiter from a match). It swaps `<` and `>` for `‹ ›` and
  breaks the delimiter's name however it is spelled, so data can neither close the block nor
  open a fake one. "However" includes an underscore (`dataset_data`): `_` is a word
  character, so the pattern is `[\W_]*`, not `\W*`. A new kind of dataset text gets the same
  treatment.
- **No absolute path is ever sent.** The sample reads `Image.filename` and `base_name` keeps
  only its last component, whatever the separator.
- **Captions on also reveals tags**, since tags are written in captions. The property test
  treats them that way.

The sample is stratified by caption length. The rows are ranked by `caption_token_count`
and id, split into 20 equal strata, and one row is taken from each, picked by a generator
seeded on the dataset id. The same state gives the same sample, cached on the image
validator in the Stats cache. The window ranks ids only, an integer sort rather than every
caption's text, and the picked rows are read by id after. The row count comes from the
cached Stats payload; its captioned count ignores whitespace-only captions, so it is never
larger than the scope and every pick is in range.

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
`sources` have no context section, and neither has an image seen through `view_images` or
an attachment, so the reply after a `get_image`, asked to "say that again", carried the
prompt with no `prompts` of its own, and went out after Prompts was turned off while the
reply it copied was withheld (the final review of 2026-12-16). A withheld reply is not
carried, so it passes nothing on, and a reply stored before this has no list and is read as
before.

**Decision 25 Step 3 (memory and feedback).** After each kept, non-withheld assistant reply,
`_history` prepends two pure, prompt-cache-stable lines to the top of the next `user` turn
(and onto the preview's `draft` when present, leaving `assistant` turns pure model output so
models do not mimic them): a one-line
`[Tools used: ...]` digest (`format_tool_digest`, tool names, filter/image numbers and counts
only — never reading `ChatToolCall.arguments`, and reading `<dataset-data>` lines only through
strictly anchored `[[image:N]]`/`[[filter:N]]` patterns for `get_image` and `breakdown`) and
a `[Crucible note: ...]` line naming any dropped or partially adjusted action suggestions
(`dropped_actions`) or unissued ref citations (`invalid_refs`). A withheld or trimmed reply
emits neither.
At the end of `parts.data` (inside `<dataset-data>`, still emitted when Tags, Captions and
File names are off, and behind the steadier sections for prompt caching), `build_context` adds
`## Look-for runs in this chat (newest first)` and `## Actions in this chat` (newest 20
`ChatAction` rows with their current status, counts, and handed-on job status) under
`numbers`. Label/tag names gate on `tags`, subfolder paths on `file_names`, caption edit texts
on `captions`, and content-group details on `identity` (marking each exposed category
`sent=True` in `manifest.categories`). A withheld parent reply hides every model-written
argument, look-for phrase, and content-group summary across both sections; whenever any is
shown, `_sent_then(msg)` is merged into `manifest.history_categories` (`carried`) so
transitive withholding survives once that reply leaves the history budget.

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
the actions the prompt offered, empty with `numbers` off ([actions.md](actions.md)). Batch C adds `field_values`, the goal, target resolution and default
licence as the context showed them, which a `set` proposal's accept compares against
([proposals.md](proposals.md) § Settings and dismissals). A proposal's "remove open_item 3" is resolved against the manifest
of the reply that made it (phase 2d), not against the notes as they are later.

## Sizing to the window

Follow-up batch A; rulings in decision 21's batch A amendment. `size_budgets` decides how
much history, and with tools a turn's tool results, one send carries, from the model's
context window (`context_window.detect`, [context-window.md](context-window.md)).
The preview and the send both detect the window **before** `build_context` and pass it in,
so the two size alike; the window is cached for 30 s, and if it changed between them, the
stored manifest says what the send used.

- **Unknown window**: a free provider keeps the fixed sizes, `HISTORY_MAX_CHARS`,
  `TOOL_TURN_MAX_CHARS` (24,000 each) and `TOOL_RESULT_MAX_CHARS` (6,000), read at call time
  (`default_sizing`), so a test that patches one changes the default. A billed provider takes
  the billed setting for history and the tool turn: most remote APIs report no window, and
  the setting would otherwise do nothing for them.
- **Known window**: `USABLE_WINDOW_SHARE` (85%) of it is planned for, since the estimate
  is characters ÷ 4 and runs low on tag-style text. The room is what is left once the system
  prompt and context, the tool schemas and the reply's Max tokens are taken. With tools
  offered, history and the tool turn split it evenly, as the two fixed sizes were equal; one
  tool result is a quarter of the turn, as before. Without tools, history takes it all.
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
below the Settings limit read as a fixed cap until it did (2026-12-18). `_execute` takes the turn's cap from the send's
`Sizing`, and `render_tool_result` a result's, through `analyst_tools.run_tool(max_chars=)`.

## Routes

`backend/routers/chats.py`:

- `GET` and `POST /datasets/{id}/chats`: list (newest first, with `message_count`) and create.
- `GET /chats/{id}` with its messages; `PATCH /chats/{id}` (title, provider, model,
  `privacy`, where an explicit null clears the override); `DELETE /chats/{id}`.
- `POST /chats/{id}/preview-context` with an optional `draft`: the exact messages and
  manifest the next send would use, the `budget` figures for it, and `context`: how the
  send sits in the model's context window (`window`, `source`, `prompt`, `reply_reserve`,
  `tool_reserve` and `state`: `ok`, `tight`, `over` or `unknown`), null with no provider.
  `tight` reads Max tokens alone (`reply_reserve`). `tool_reserve`, the send's tool turn
  (§ Sizing to the window) ÷ 4 when tools are offered, is what later tool rounds may add; it is shown, not counted, since
  on an 8k model it would make every chat `tight` from the first message. See
  [context-window.md](context-window.md). It also takes the draft's `image_ids` and
  answers with `images` and `dropped_images` ([images.md](images.md) § Attachments).
- Sending, resuming and cancelling a reply: [sending.md](sending.md) § Events and § Cancel,
  delete and shutdown.

## Tests

- `backend/tests/test_analyst_context.py`. The privacy test seeds a sentinel string in every
  category, and an earlier reply that quotes them all. It builds the context under all 256
  combinations of toggles, once through the chat's override and once through the
  provider's. A disabled category's sentinel must be absent, an enabled one's present, and
  the earlier reply withheld unless everything is on. Two things must never appear: the
  datasets folder's absolute path, in either spelling, and sentinels in columns the context
  does not read (provenance, licence, subfolder): Sources and Prompts have no context section, so their
  manifest entries are never sent. Both tag findings fire, so the `numbers`
  allowlist is exercised. Also covered: delimiter tricks (zero-width, fullwidth, entity,
  Unicode hyphen), newlines in the goal and a file name, the sample, the delta, note
  numbering and the history rules.
- `backend/tests/test_chats_http.py`: the routes, the cascades (dataset, provider, a chat's
  usage surviving it), the budget settings, the provider override, and the three paths that
  clear a chat's override.
- `backend/tests/test_analyst_memory_feedback.py`: the `[Tools used: ...]` digest and spoof
  guards, `[Crucible note: ...]` feedback, `## Actions in this chat` and `## Look-for runs in
  this chat` privacy/withholding/`<dataset-data>`/`history_categories` rules, `dropped_actions`
  (including partial image-number adjustments), and `refs_ceiling` / `invalid_refs` (including
  `mark_interrupted` and `_finish_failed`).
