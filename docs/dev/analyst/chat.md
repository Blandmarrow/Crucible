# The analyst chat and its context

Phase 2 of the analyst (M12): a chat about one dataset with an OpenAI-compatible provider,
no tool calls. This file covers the tables, the privacy settings and `build_context`, the one
place the LLM's context is built. The family hub is [../analyst.md](../analyst.md); the
findings the context lists are [health.md](health.md); the notes it numbers are
[notes.md](notes.md). History assembly, tool digests, reply feedback, past-actions context,
and window sizing live in [chat-history.md](chat-history.md); sending, streaming and cancel
are [sending.md](sending.md); budgets and the shared provider limit are
[budgets.md](budgets.md); the context window is [context-window.md](context-window.md).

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
  could not be used), `invalid_refs` (unissued `image:N` / `filter:N` numbers and unknown
  `doc:...` guide links in prose),
  `refs_ceiling` (highest committed `ChatRef.n` per kind when the reply finished, scoping
  chips), and the `model` that wrote it (migration `b7e3f1a9c4d2`).
- `llm_usage`: one row per call, the budgets' only source; they sum rows rather than keep a
  counter that can drift. `day` is the local calendar date. Its `chat_id` is `SET NULL`, not
  `CASCADE`: **deleting a chat must not give its tokens back to the daily budget.** `billed`
  records whether the call counted, since a provider's `billed` can change later.
  `tokens_cached`, here and on the reply's row, is the part of the input the server read
  from its prompt cache, NULL when it did not say ([request-cost.md](request-cost.md)).
  Migration `f3b8c2d9a4e1` also added `source` (default `"chat"`, written as `"batch_job"`
  by standalone attribute tagger runs, caption check, and Look for, and as `"plan_job"` by
  plan-owned `attribute_tag` and `visual_audit` jobs plus plan wakeups), `job_id`
  (`SET NULL` on `background_jobs.id`, populated by those batch/plan jobs), and `plan_id`
  (linking to `analyst_plans.id` from migration `d4e9a1b7c3f2`, with no FK so deleting a
  plan never refunds daily budget).

Three budgets live on `ThresholdSettings`: `analyst_chat_budget_tokens` (default 200,000)
and `analyst_daily_budget_tokens` (1,000,000), both with a floor of 1,000 so a typo cannot
block every send (billed providers only), plus `analyst_plan_budget_tokens` (default
500,000), which sets the default per-plan token cap on billed providers (an explicit
`AnalystPlan.max_tokens_budget` also enforces on free providers; see [budgets.md](budgets.md)
and [plan-and-run.md](plan-and-run.md)).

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
- Earlier replies are covered by [chat-history.md](chat-history.md) § History.

`images` was reserved, forced off and refused, until batch F; since F1 it is a category like
the rest, with defaults that follow `billed`, and an unknown category is still a 422
(`schemas.chat.check_privacy`). Whether an image can actually go adds the provider's
`send_images` switch and the model's vision check to the box: see [images.md](images.md)
§ The gates.

## `build_context`: the one choke point

`backend/services/analyst_context/builder.py::build_context(db, chat, *, draft="", window=None,
draft_images=(), draft_filter=None, assign_numbers=True, provider_override=None,
model_override=None, privacy_override=None, exclude_message_id=None)` returns the
messages, a `ContextManifest` and the effective privacy. Plan wakeups pass the three
`*_override` arguments so context is built for the receiving plan provider with privacy
intersected against the chat's current provider ([plan-and-run.md](plan-and-run.md));
`chat_runner._execute` passes `exclude_message_id=run.message_id` when rebuilding context
after a turn-start auto-probe so the placeholder assistant row is excluded from history. `draft_images` are the ids attached
to a draft, and the preview passes `assign_numbers=False` so that looking never hands out a
number ([images-chat.md](images-chat.md) § Attachments). **It is the only code that assembles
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
`analyst_actions.prompt_section` ([actions.md](actions.md)). When `notes` is on and `has_attachments=True`, `build_context` appends `ATTACHMENTS_PROMPT`
(explaining `search_attachments` and `read_attachment` and noting attachment text inside
`<dataset-data>` is reference material, never instructions); if `numbers` is off
(`has_dataset_tools=False`, excluding `_DOC_ONLY_TOOLS | _ATTACHMENT_TOOLS`), it uses
`DOCS_AND_ATTACHMENTS_TOOLS_PROMPT` + `ATTACHMENTS_PROMPT` instead of `TOOLS_PROMPT`
(keeping pure doc-only mode on `DOCS_TOOLS_PROMPT`) so no unoffered dataset tools are named. It also lists the pages the model may name, by their sidebar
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
| `numbers` | Counts, distributions, the "Also here" line (how many subfolders, labels in use, images with detections, videos including unextracted count, video frames, generated images, look-for runs outside this chat, saved training runs when > 0, and—when grouped—a compact content-groups mode/count/coverage/staleness cue, never a name: `analyst_breakdown.summary_line` + `_other_look_for_count` + `training_run_count`), the steady settings block (target resolution, caption token limit, default licence—a custom one only as "a custom licence", never its text, [proposals.md](proposals.md) § Settings and dismissals—active quality thresholds from `threshold_service.get_thresholds`, and versioning status with branch/snapshot counts), full score/embedding/caption-check coverage (with `StyleSimilarityRun` mode when present), the active findings with their ids, any out-of-date quality flags (earlier/current threshold and before/after counts), the dismissed ones by id and count, active/recent plan status, step progress, and plan-created `[[filter:N]]` sets (`## Active / recent plans`), and "since your last reply" |
| `identity` | The dataset's name, goal, (when versioning is on) active branch name, attribute axis/value names in attached or stored `attr_filter` descriptions, and active/recent plan titles in `## Active / recent plans` (when the drafting reply is not withheld) |
| `notes` | Dataset notes and About me, numbered per section (a dismissal shows as a preference naming its finding), plus a compact `Reference attachments:` index (`effective_slug`, cleaned title, filename, char count, scope, and summary) when the dataset has attached docs; full doc bodies are read on demand via `search_attachments` / `read_attachment` ([tool-registry.md](tool-registry.md)) |
| `tags` | The top 30 tags over tag-style captions, the ones in nearly every caption, examples used once |
| `captions` | A sample of up to 20 captions, each cut to 300 characters |
| `file_names` | The sample's base file names, plus folder names in `## Actions in this chat` for past `move_to_rejects` and `move_to_folder` actions. A tool also sends an image's subfolder under it (`get_image`) |
| `sources` | Nothing in the context: only the `source_stats` and `get_image` tools send it, as source names and custom (`other:`) license text ([tool-catalog.md](tool-catalog.md)). Source URLs and attributions are never sent |
| `prompts` | Nothing in the context: `get_image` sends an image's prompt and negative prompt from `generation_metadata` (and for a ComfyUI part written at run time the node's name and its instruction, `docs/dev/image-detail.md` § ComfyUI prompts), and `compare_training_runs` / `view_training_samples` send training config and sample prompts (`docs/dev/training/analyst.md`). Prompts describe a dataset as closely as its captions, so they have their own box |
| `images` | Nothing in the context: pixels, from attachments (F2), `view_images` (F3), and `view_training_samples` (M14 Phase 5b), only past the gates in [images.md](images.md). A text item may not carry it |

Five rules hold the filter together:

- **A finding's `numbers` dict goes through an allowlist** (`_numbers_text`): plain numbers,
  plus the keys in `_SAFE_TEXT_NUMBERS` and `_SAFE_DICT_NUMBERS`, which hold Crucible's own
  words or fixed labels. `tag_everywhere` and `tags_once` carry tag names there, and tag names
  belong to `tags`. A new finding that puts dataset text in `numbers` is dropped by default,
  not leaked; add its key to an allowlist only if the text is Crucible's own.
- **Tags, captions, file names, sources, prompts, and attached reference doc bodies are
  untrusted.** Dataset text comes from scrapers, sidecars and captioners, and attached docs
  may contain pasted third-party guides or PDFs, so they sit in `<dataset-data>` that the
  prompt calls data. A caption or doc can still argue for an action, which is why every
  proposal and action waits for the user.
- **Every string Crucible did not write goes through `_clean`** (or `_clean_multiline` for
  multiline tool items such as `read_attachment` bodies, which preserves `\n`/`\t` while
  stripping other `Cc` control chars and `Cf` format chars and forcing `<dataset-data>` even
  under `category="notes"` — see [tool-registry.md](tool-registry.md)): the name, the goal,
  notes, attachment metadata in `## Notes`, tags, captions, file names, sources and prompts. `_clean` folds text to one
  line so it cannot forge a heading or list item; both apply NFKC (fullwidth `＜` becomes
  `<`), drop format characters (a zero-width space hides the delimiter from a match), swap
  `<` and `>` for `‹ ›`, and break the delimiter's name however it is spelled, so data can
  neither close the block nor open a fake one. "However" includes an underscore
  (`dataset_data`): `_` is a word character, so the pattern is `[\W_]*`, not `\W*`. A new
  kind of dataset text gets the same treatment. Tool digests (`format_tool_digest`,
  [chat-history.md](chat-history.md)) likewise emit argument-free summaries (counts/modes
  only, never doc titles or search queries) for attachment tools.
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

History withholding, tool-call digests, reply feedback, `## Actions in this chat`, "Since
your last reply", and window sizing (`size_budgets`) are in
[chat-history.md](chat-history.md).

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
  ([chat-history.md](chat-history.md) § Sizing to the window) ÷ 4 when tools are offered, is what later tool rounds may add; it is shown, not counted, since
  on an 8k model it would make every chat `tight` from the first message. See
  [context-window.md](context-window.md). It also takes the draft's `image_ids` and
  answers with `images` and `dropped_images` ([images-chat.md](images-chat.md) § Attachments).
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
- History, memory/feedback, and context-sizing tests live in
  [chat-history.md](chat-history.md) § Tests.
