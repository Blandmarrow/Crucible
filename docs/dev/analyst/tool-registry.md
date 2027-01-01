# The analyst's tools and their privacy filter

**Status: living.** M12 phase 3c: the read-only tools a model that passed the tool-call
probe can call, how a tool's result is built, and the filter it goes through. Per-tool behavior, `ToolFilter`, and `analyst_breakdown.py`'s twelve views live in
[tool-catalog.md](tool-catalog.md) (split from this file on 2026-12-22); the four fixed-set
tools (`search_visual`, `find_near_duplicates`, `make_set`, and `solve_quota`) live in
[tool-sets.md](tool-sets.md). The probe and the
stream's tool calls are [tools.md](tools.md); the context and its filter, which this one
mirrors, are [chat.md](chat.md) § `build_context`: the one choke point. The loop that
offers the tools and calls them is [tool-loop.md](tool-loop.md).

## Where things live

- `backend/services/analyst_context/` (`__init__.py` facade, `contracts.py` for
  `ContextItem`, `ImageItem`, `SampleImageItem`, `ToolRender`, and `tool_rendering.py` for
  `tool_result_budget`, `format_tool_item`, and `render_tool_result`, the tools' privacy
  filter). It sits beside `build_context` on purpose: these two are the only code that turns
  dataset data into text an LLM sees.
- `backend/services/analyst_tools/` (`__init__.py` facade, `contracts.py`, `schemas.py`
  for `TOOLS`, `dispatch.py` for `offered`, `tool_specs`, and `run_tool`, `attachments.py`
  for `search_attachments` and `read_attachment`, plus `training.py`, `training_format.py`,
  `training_hyperparams.py`, and `training_samples.py` for M14 Phase 5b training tools). Per-tool
  handlers, `ToolFilter`, and `backend/services/analyst_breakdown.py`
  are documented in [tool-catalog.md](tool-catalog.md); `search_visual`,
  `find_near_duplicates`, `make_set`, and `solve_quota` are documented in [tool-sets.md](tool-sets.md).
- `backend/services/analyst_guides.py`: closed `GUIDES` registry, `offered_guides`,
  `guide_index_prompt`, and `action_to_guide_topic` powering `get_guide`.
- `backend/services/user_docs_service.py`, `backend/services/doc_text.py`,
  `backend/services/note_attachments_service.py`, and `backend/routers/docs.py`:
  shared text parsing/search/outline/paging engine (`doc_text.py`), allowlisted top-level
  `docs/*.md` indexer powering `search_docs`/`read_doc` ([tool-catalog.md](tool-catalog.md)),
  and dataset/library note attachments powering `search_attachments`/`read_attachment`
  ([notes.md](notes.md) § Note attachments and shared library).

## A tool returns items, never text

A handler returns `ContextItem`s, each in one privacy category, and `render_tool_result`
alone turns them into the string the model gets. So a tool cannot send what the chat's
privacy holds back, whatever its handler does. An item has:

- `text`, cleaned by `_clean` when rendered, unless `own`.
- `own=True` for Crucible's own words, sent as written: a count, an id, a date, a
  finding's line (`finding_line`, which drops tag names from `numbers`), or built-in manual
  text. **Only `numbers` items or static Crucible documentation (`category=None`) may be
  `own`**, and the filter raises on any other; a `category=None` item requires `own=True`,
  forbids `label` / `label_category`, emits into facts with an empty category set (never
  inside `<dataset-data>`, never adding dataset categories or triggering history
  withholding), and must never contain dataset or user text.
- `label` and `label_category`: dataset or user text shown before the text (a file name
  before its caption, a snapshot's name before its counts), sent only while its own
  category is on, and cleaned.
- `prefix` and `suffix`: Crucible's words around it, such as `added: ` or ` (42)`.
- `multiline=True` and optional `max_chars`: used for long-form attachment text (`read_attachment`
  and `search_attachments` excerpts/bodies). Forbids `category=None`, `category="images"`,
  and `own=True`; sanitizes via `_clean_multiline` (preserving `\n` and `\t` while applying
  NFKC, dropping Unicode `Cf` format chars and non-`\n`/`\t` `Cc` control chars, swapping
  `<`/`>` to `‹`/`›`, and breaking `_DELIMITER_NAME_RE`); and **forces placement inside
  `<dataset-data>` even when `category="notes"`** (outside `DATA_CATEGORIES`) while still
  recording `"notes"` in `ToolRender.categories` so turning `notes` off later withholds
  earlier replies.

`ImageItem(number, image_id)` (for dataset images from `view_images` or nearest-neighbor
culprits) and `SampleImageItem(label, sample_id, sheet_group)` (for training sample images
from `view_training_samples`) are the two non-text items. The filter decides both identically,
below.

## The filter

`render_tool_result(title, items, privacy, error=None) -> ToolRender`:

- **An item whose category is off is left out and counted.** The result ends with "Not
  shared in this chat: 3 captions", so the model can tell the user why. A label whose
  category is off is dropped from its line, and the line still goes.
- **Dataset and user text is cleaned** by `_clean`, as the context's is: one line, no
  format characters, NFKC-folded, no angle brackets, the delimiter's name broken.
- **Tags, captions, file names, sources, prompts, and `multiline=True` items sit inside one
  `<dataset-data>` block**, which the system prompt calls data, never instructions. A line
  goes there when its category, or a label it shows, is one of `DATA_CATEGORIES`, or when
  `item.multiline` is set (so attached reference docs under `notes` are always wrapped as
  untrusted data). Regular single-line identity and notes items remain cleaned outside the
  block, as in the context.
- **A result stops at the send's `Sizing.tool_result_chars`** (`TOOL_RESULT_MAX_CHARS`,
  6,000, with the window unknown; [chat-history.md](chat-history.md) § Sizing to the window),
  each item at `item.max_chars or TOOL_ITEM_MAX_CHARS` (300 by default), and says how many
  items were cut and at what cap.
- **An error is rendered too**, cleaned, since it may quote an argument the model sent;
  it carries no category.
- **An `ImageItem` or `SampleImageItem` passes only while Images is on and `images_ok`**
  (every image gate open at the send), and is otherwise withheld and counted as an image.
  Passing items come back in `ToolRender.images` or `ToolRender.sample_images`, never in
  the text; a text item may not carry Images. The loop turns them into pixels
  ([images-chat.md](images-chat.md) § view_images; `analyst_images.materialize_training_samples`
  for training samples).

`ToolRender.categories` lists the categories the text carries. The loop (3d) merges them
into the reply's manifest, so the history rule withholds a reply that quoted a tool's
captions or read an attached doc once that category is turned off
([chat-history.md](chat-history.md) § History). In `tool_rendering.py`, `_digest_one_call`
(`format_tool_digest`) emits argument-free summaries for `search_attachments` and
`read_attachment` (match counts and read modes only, read from safe fact headers—never raw
arguments or doc titles).

## The registry

Tool schemas travel with every request that offers tools, so holding the tool count down
matters. With `PLAN_DRAFTING_ENABLED = True` (the default since Phase 4 PR 3 shipped the
Plan Card UI, offering `propose_plan` and `get_guide("plan")`), every category on yields
(adding `has_attachments=True` adds 2 tools and 1,433 compact / 1,517 default characters to
every row below):

- **No training runs, no attribute axes:** 18 tools (20,291 characters as compact JSON;
  21,650 with default spacing) with vision, or 17 tools (18,759 compact; 20,017 default)
  without vision — with attachments: 20 tools (21,724 compact; 23,167 default) with vision,
  or 19 tools (20,192 compact; 21,534 default) without vision.
- **No training runs, with attribute axes (`solve_quota`):** 19 tools (22,621 compact;
  24,156 default) with vision, or 18 tools (21,089 compact; 22,523 default) without vision
  — with attachments: 21 tools (24,054 compact; 25,673 default) with vision, or 20 tools
  (22,522 compact; 24,040 default) without vision.
- **With training runs (`has_training_runs=True`, adding the three training tools and
  `get_guide("training")`):** 21 tools (23,569 compact; 25,118 default) with vision or 19
  tools (20,437 compact; 21,791 default) without vision without attribute axes (with
  attachments: 23 tools, 25,002 compact / 26,635 default with vision; 21 tools, 21,870
  compact / 23,308 default without vision); 22 tools (25,899 compact; 27,624 default) with
  vision or 20 tools (22,767 compact; 24,297 default) without vision with attribute axes
  (with attachments: 24 tools, 27,332 compact / 29,141 default with vision; 22 tools,
  24,200 compact / 25,814 default without vision).
- **Kill-switch `PLAN_DRAFTING_ENABLED = False`** (tested via monkeypatch, hiding
  `propose_plan` and the `"plan"` guide topic): lowers the no-training-runs counts to 17
  tools (19,210 compact; 20,490 default) with vision or 16 tools (17,678 compact; 18,857
  default) without vision without axes (with attachments: 19 tools, 20,643 / 22,007 with
  vision; 18 tools, 19,111 / 20,374 without vision), and 18 tools (21,540 compact; 22,996
  default) with vision or 17 tools (20,008 compact; 21,363 default) without vision with
  axes (with attachments: 20 tools, 22,973 / 24,513 with vision; 19 tools, 21,441 / 22,880
  without vision).

Tools with `needs=frozenset()` (`search_docs`, `read_doc`) remain offered even when every
dataset privacy toggle is off, and attachment tools (`search_attachments`, `read_attachment`,
`needs=frozenset({"notes"})`, `requires_attachments=True`) remain offered when `notes=True`
and `has_attachments=True` even with `numbers=False`. When no other dataset tools are
offered (`has_dataset_tools=False` in `build_context`), `build_context` swaps `TOOLS_PROMPT`
for `DOCS_TOOLS_PROMPT` (pure doc-only) or `DOCS_AND_ATTACHMENTS_TOOLS_PROMPT` (when
`_ATTACHMENT_TOOLS` are offered alongside `_DOC_ONLY_TOOLS`) so no unoffered dataset tools
are named, and appends `ATTACHMENTS_PROMPT` whenever `_ATTACHMENT_TOOLS` are offered. Datasets without attachments
(`has_attachments=False`) omit both tools and `ATTACHMENTS_PROMPT` for zero schema or prompt
overhead. The nested `ToolFilter` schema is sent once (on `count_images`, after Decision 25
Step 8 dropped `sample_captions`'s inline `filter` and the 2026-12-26 prompt diet tightened
descriptions).

Each `Tool` in `TOOLS` has:

- **A hand-written JSON schema** of plain types, with no `anyOf` and no `null`, since
  servers accept different amounts of JSON Schema.
- **A pydantic model** (`extra="forbid"`) that validates what the model sent. Every
  number is bounded and every string capped, the nested filter included (`ToolFilter`,
  [tool-catalog.md](tool-catalog.md) § `ToolFilter` and sampling), so a wild value is an
  error for the model and never an overflow in SQLite.
  `test_each_schema_names_its_models_fields` checks the schema and the model agree, and
  that the filter's `score_field` and `quality_flag` enums are the values
  `backend/services/image_filters.py` accepts (`_ALLOWED_SCORE_FIELDS`, `ALLOWED_FLAG_KEYS`).
- **`needs`**, the categories it reads. `offered(privacy, vision, has_attributes=..., has_training_runs=..., has_attachments=...)` keeps a tool only while
  all of them are on, and `tool_specs` is what a request offers. That is the first layer;
  the filter is the second. A tool marked **`vision`** (`view_images`, `view_training_samples`) also needs `vision`,
  every image gate open (`analyst_images.image_gate`); a tool marked **`requires_attributes`**
  (`solve_quota`) also needs `has_attributes=True`; a tool marked **`requires_attachments`**
  (`search_attachments`, `read_attachment`) needs `has_attachments=True` (from
  `note_attachments_service.has_dataset_attachments`); and tools marked **`requires_training_runs`**
  (`list_training_runs`, `compare_training_runs`, `view_training_samples`) plus
  `get_guide("training")` need `has_training_runs=True` so datasets without those features pay
  zero schema or prompt overhead.
- **A handler**, `(db, dataset, args, ctx) -> Outcome(items, error, staged_plan)`. `ctx` is a
  `ToolCtx`: the chat's privacy, which is for what a tool may *query* by, since its output
  goes through the filter whatever the handler does; the chat's id, whose numbering a tool
  gives images and filters ([refs.md](refs.md)); `images_left`, how many more images the
  reply may be shown; `images_window_capped`, whether the context window lowered that
  number; `max_images_per_reply`, the send's configured per-reply image limit; `max_chars`,
  the character cap `render_tool_result` will apply (read by `list_images` so cap-aware
  offset paging never skips truncated rows); `has_training_runs`, whether the dataset has
  saved training runs; `recommended_batch_mode`, the provider's auto-resolved vision batch
  mode; and `in_wakeup`, whether the call runs inside an automated plan wakeup (where
  `_propose_plan` and `_view_training_samples` refuse without changing the offered `tools` list).

`run_tool(db, ds, name, arguments, privacy, max_chars, *, chat_id, vision, images_left, images_window_capped, max_images, has_attributes=False, has_training_runs=False, has_attachments=False, recommended_batch_mode="1x1", in_wakeup=False)` is
the one entry point. An unknown tool, one not offered under this privacy, arguments that
are not a JSON object (nested deep enough to exhaust the parser included) or fail
validation, and a handler that raises all become a short error the model can act on; a
raise is also logged. **An offered action called as a tool** gets its own error explaining
that it is an action and naming its fenced block (`crucible-content-groups` for
`update_content_groups`, `crucible-recaption` for `recaption`, and `crucible-actions` for
every other action) — and for guide-backed actions (`recaption`, `update_content_groups`),
pointing the model at `get_guide(topic=...)` when that guide is offered under `privacy` — not "There is no tool
called…", which Gemma 4 12B read as "it cannot be done" (G2d's trials,
[trial-runs-m12.md](trial-runs-m12.md) § Batch G, look for). **The one thing a tool writes is the
chat's numbering** (`analyst_refs`), flushed by the tool and committed by the loop with the
call's row ([refs.md](refs.md) § Written by tools, committed by the loop).

The full 24-tool reference table (arguments, `needs`, reads, and emitted categories) and
the checklist for adding a new tool live in [tool-summary-table.md](tool-summary-table.md).
Per-tool notes, filter rules, and breakdown view details are in
[tool-catalog.md](tool-catalog.md); the four fixed-set tools (`make_set`,
`search_visual`, `find_near_duplicates`, `solve_quota`) are in [tool-sets.md](tool-sets.md).

## Tests

`backend/tests/test_analyst_tools.py` (per-tool, filter, and breakdown tests are listed in
[tool-catalog.md](tool-catalog.md) § Tests; fixed-set tool tests are in
[tool-sets.md](tool-sets.md) § Tests):

- **The sentinel matrix:** a dataset with 17 sentinels across every privacy category
  (snapshot name and description, branch name, active and paused custom content-group names
  and phrases/excludes, gallery look-for phrase/exclude, dataset attribute axis and value
  names, dismissal reason, captions, tags, file names, subfolder, source names and custom
  license, label, detection class, and generation prompts), and 70 tool calls (including
  `get_guide` for all topics, `search_docs`, `read_doc` outline and section, `propose_plan`, `scores`, `content_group` and `attributes` filters,
  `breakdown(by="content")`, `breakdown(by="look_for")` with yes/no answers,
  `breakdown(by="attributes")`, filtered `breakdown` calls with `filter_number`,
  example-only `search_visual`, `find_near_duplicates` both within-video and
  `across_videos=True`, `make_set` combinations and `per` gates, `solve_quota`,
  `list_images` plain/filtered/sorted, and sorted `view_images` including
  `sort_by="filename"` and `sort_by="video_order"`) under all 256 combinations of toggles. A tool needing an off category is not offered and refuses to run. One that
  runs sends no disabled category's sentinel, no absolute path, and none of the source URL,
  attribution, or raw metadata sentinels, and its `categories` are all on. With everything
  on, every sentinel arrives somewhere.
- **Registry and filter:** the schemas against their pydantic models, what each privacy
  offers, the action-called-as-tool error (naming `crucible-actions`; the
  `crucible-content-groups` case is tested in `test_chat_content_groups_action.py`), and
  `render_tool_result` on its own (withheld counts, dropped
  labels, `<dataset-data>`, delimiter tricks, size cap, `own` outside `numbers`/`category=None`
  refused, `category=None` requiring `own=True` and forbidding labels while emitting zero
  categories with all privacy toggles off, cleaned errors, and bad arguments such as deep
  nesting, unbounded numbers, NaN, or unknown image numbers). All-off privacy doc round-trips
  and invalid `[[doc:...]]` citations live in `test_chat_tools.py` and
  `test_analyst_memory_feedback.py`.
- **Training tools (M14 Phase 5b):** `backend/tests/test_analyst_training_tools.py` runs
  its own 256-combination privacy sentinel matrix (asserting zero leaks across all toggles
  plus forbidden columns `source_dir`, `import_config_json`, `raw_config_text`, `rel_path`,
  and `TrainingCheckpoint.filename`), `has_training_runs` gating, filtering/diffs/modes,
  `materialize_training_samples` containment safety, and tool digests;
  `backend/tests/test_analyst_training_fixes.py` covers unknown/widened hyperparam privacy,
  6,000/1,500-char comparisons, real-output multi-run digests, contact-sheet placeholders,
  and multi-sheet/leftover/held-back packing;
  `backend/tests/test_chat_training_tools.py` covers end-to-end `fake_llm` chat turns,
  `1x1`/`sheet_2x2`/`auto` delivery, `run_plan_wakeup` refusal, multi-turn digests,
  `Images`-off history withholding, shared per-reply budget with `view_images`, and
  `include_nearest_neighbor=True` recording `ChatToolCall.images`.
- **Note attachments (`search_attachments`, `read_attachment`):**
  `backend/tests/test_note_attachments_analyst.py` runs a 256-combination privacy sentinel
  matrix over private and linked library attachments (title, filename, summary, and body
  sentinels), verifies `notes`-only prompt selection (`DOCS_AND_ATTACHMENTS_TOOLS_PROMPT` +
  `ATTACHMENTS_PROMPT`), multiline `<dataset-data>` delimiter-injection attacks,
  `has_attachments=False` zero-overhead gating and refusal, argument-free `format_tool_digest`
  output, history withholding when `notes` is turned off, and an end-to-end `fake_llm` chat
  turn.
- The numbering itself is in `backend/tests/test_analyst_refs.py` ([refs.md](refs.md)).
