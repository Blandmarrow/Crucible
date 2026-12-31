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
  for `TOOLS`, `dispatch.py` for `offered`, `tool_specs`, and `run_tool`, plus `training.py`,
  `training_format.py`, `training_hyperparams.py`, and `training_samples.py` for M14 Phase 5b training tools). Per-tool
  handlers, `ToolFilter`, and `backend/services/analyst_breakdown.py`
  are documented in [tool-catalog.md](tool-catalog.md); `search_visual`,
  `find_near_duplicates`, `make_set`, and `solve_quota` are documented in [tool-sets.md](tool-sets.md).
- `backend/services/analyst_guides.py`: closed `GUIDES` registry, `offered_guides`,
  `guide_index_prompt`, and `action_to_guide_topic` powering `get_guide`.
- `backend/services/user_docs_service.py` and `backend/routers/docs.py`: allowlisted
  top-level `docs/*.md` indexer, section reader, ref validator, and `/api/v1/docs` routes
  powering `search_docs`, `read_doc`, and `[[doc:...]]` citations ([tool-catalog.md](tool-catalog.md)).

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
- **Tags, captions, file names, sources, and prompts sit inside one `<dataset-data>`
  block**, which the system prompt calls data, never instructions. A line goes there when
  its category, or a label it shows, is one of `DATA_CATEGORIES`. Identity and notes are
  the user's own words: cleaned, but outside the block, as in the context.
- **A result stops at the send's `Sizing.tool_result_chars`** (`TOOL_RESULT_MAX_CHARS`,
  6,000, with the window unknown; [chat-history.md](chat-history.md) § Sizing to the window), each item at
  `TOOL_ITEM_MAX_CHARS` (300), and says how many items were cut and at what cap.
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
captions once captions are turned off ([chat-history.md](chat-history.md) § History).

## The registry

Tool schemas travel with every request that offers tools, so holding the tool count down
matters. With `PLAN_DRAFTING_ENABLED = True` (the default since Phase 4 PR 3 shipped the
Plan Card UI, offering `propose_plan` and `get_guide("plan")`), every category on yields:

- **No training runs, no attribute axes:** 18 tools (20,275 characters as compact JSON;
  21,633 with default spacing) with vision, or 17 tools (18,743 compact; 20,000 default)
  without vision.
- **No training runs, with attribute axes (`solve_quota`):** 19 tools (22,605 compact;
  24,139 default) with vision, or 18 tools (21,073 compact; 22,506 default) without vision.
- **With training runs (`has_training_runs=True`, adding the three training tools and
  `get_guide("training")`):** 21 tools (23,398 compact; 24,937 default) with vision or 19
  tools (20,266 compact; 21,610 default) without vision without attribute axes; 22 tools
  (25,728 compact; 27,443 default) with vision or 20 tools (22,596 compact; 24,116 default)
  without vision with attribute axes.
- **Kill-switch `PLAN_DRAFTING_ENABLED = False`** (tested via monkeypatch, hiding
  `propose_plan` and the `"plan"` guide topic): lowers the no-training-runs counts to 17
  tools (19,194 compact; 20,473 default) with vision or 16 tools (17,662 compact; 18,840
  default) without vision without axes, and 18 tools (21,524 compact; 22,979 default) with
  vision or 17 tools (19,992 compact; 21,346 default) without vision with axes.

Tools with `needs=frozenset()` (`search_docs`, `read_doc`) remain offered even when every
dataset privacy toggle is off (in which case `build_context` swaps `TOOLS_PROMPT` for the
short `DOCS_TOOLS_PROMPT` so no unoffered dataset tools are named). The nested `ToolFilter`
schema is sent once (on `count_images`, after Decision 25 Step 8 dropped `sample_captions`'s
inline `filter` and the 2026-12-26 prompt diet tightened descriptions).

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
- **`needs`**, the categories it reads. `offered(privacy, vision, has_attributes=..., has_training_runs=...)` keeps a tool only while
  all of them are on, and `tool_specs` is what a request offers. That is the first layer;
  the filter is the second. A tool marked **`vision`** (`view_images`, `view_training_samples`) also needs `vision`,
  every image gate open (`analyst_images.image_gate`); a tool marked **`requires_attributes`**
  (`solve_quota`) also needs `has_attributes=True`; and tools marked **`requires_training_runs`**
  (`list_training_runs`, `compare_training_runs`, `view_training_samples`) plus
  `get_guide("training")` need `has_training_runs=True` so datasets without training runs pay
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

`run_tool(db, ds, name, arguments, privacy, max_chars, *, chat_id, vision, images_left, images_window_capped, max_images, has_attributes=False, has_training_runs=False, recommended_batch_mode="1x1", in_wakeup=False)` is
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

| Tool | Arguments | Needs | Reads | Sends |
|---|---|---|---|---|
| `list_snapshots` | `limit` ≤ 20 | numbers | `DatasetBranch` and `DatasetVersion` rows, the branch head (`health_service._baseline`) | branch and snapshot counts, each branch's active flag and head id, each snapshot's id, date, image count, source, pinned, latest on current branch / branch head, findings recorded (numbers); active branch name, each branch's name, each snapshot's name and branch label (identity); description (identity) |
| `get_finding` | `finding_id` | numbers | `health_service.find`, dismissed findings included | the finding's line and its count at the latest snapshot (numbers); the dismissal's date and count (numbers) and reason (notes); the tags in `tag_everywhere` and `tags_once` (tags) |
| `sample_captions` | `finding_id`, `filter_number`, or none; `limit` ≤ 20; `page` (inline `filter` dropped in Decision 25 Step 8 so `_FILTER_SCHEMA` is sent once) | captions | finding's `filter_spec` or numbered filter/set (`_stored_refusal`) via `_apply_image_filters`; ordered by `content_group_rank`, `image_set` rank, or stratified by caption length (`stratified_page`) | match count, sample count, order note, and page (numbers); each caption (captions) after its `[[image:N]]`, with base file name (file_names label) |
| `count_images` | `filter` (`ToolFilter`, incl. `scores`), optional `filter_number` | numbers | resolved `ToolFilter` (and/or narrowed `filter_number` via `_merge_filters` + `_stored_refusal`) through `_apply_image_filters` (including active `content_group` / `content_group_filter` and `content_typical`) | count, `[[filter:N]]`, and live / fixed / live-over-fixed note (numbers); `describe_filter`'s words, cleaned (numbers) |
| `get_image` | `image` (number), or `file_name` (exact) | numbers | the image; labels, detections by class, dataset attributes, source video, resolved provenance | `[[image:N]]`, size, format, caption facts, ten scores and `scores_stale`, quality flags, duplicate's root by number, edits by op, video time/shot, vocabulary licence (numbers); `captioned_by`, cleaned (numbers); file name, subfolder, video file name (file_names); caption (captions); labels and detection classes (tags); dataset attributes and stale markers (identity); source name and custom licence (sources); generation prompts (prompts) |
| `view_images` | `images` (up to the send's `max_images_per_reply` numbers), `filter_number`, `finding_id`, or none; optional `sort_by` (`_ALLOWED_SORT_FIELDS` + `video_order`) and `sort_order`; `limit` (up to `max_images_per_reply`, defaults to 4); `page` | numbers, images, and `vision` (`sort_by="filename"` adds `file_names`) | images by number (`resolve_image`), or `_sample_page` (ordered via `_apply_image_ordering` when `sort_by` is set, rank-ordered for content-group/set filters, else stratified) | match count, shown count, order note, page, each `[[image:N]]`, held numbers (numbers); each file name (file_names label); each image (images, as `ImageItem`) |
| `list_images` | `filter_number`, `finding_id`, or none; optional `sort_by` (`_ALLOWED_SORT_FIELDS` + `video_order`) and `sort_order`; `limit` ≤ 200 (default 50); `offset` (0-based, default 0) | numbers (`sort_by="filename"` adds `file_names`, plus `filter_number`'s privacy categories via `_stored_refusal`) | `_apply_image_filters` + `_apply_image_ordering` (or set/group rank, `video_order` for `source_video_id`, `created_at desc` by default); fetches lightweight metadata only, packs rows to `tool_result_budget` via `format_tool_item` with `peek_numbers` so `render_tool_result` cuts 0 lines, and numbers only the shown prefix | shown range, total count, order note, `Next: offset=K` / `End of list.`, each `[[image:N]]`, size, video time/shot, and sort value (numbers); base file names (file_names labels) |
| `tag_stats` | `contains`, `limit` ≤ 100 | tags | `health_service.caption_summary`'s `ranked` (top 500 tags) | tag-style and prose counts (numbers); each tag with its count (tags) |
| `compare_snapshot` | `version_id`, optional `other_version_id` | numbers | live diff (`diff_version_to_live`) by default, or two-snapshot diff (`diff_versions`) when `other_version_id` is set | image counts, finding changes, added/removed/changed counts, changes by column (numbers); snapshot names (identity labels); up to 5 added and 5 changed file names with `[[image:N]]` (changed lines include the changed columns) and 5 removed (file_names) |
| `breakdown` | `by` (one of twelve views), `limit` ≤ 50 (default 20; `duplicates` default 10, max 20; `look_for` max 20), optional `filter_number` | numbers (plus `filter_number`'s privacy categories via `_stored_refusal`) | `analyst_breakdown.breakdown`: subfolders, labels, detections, edits, `captioned_by`, `video_frames`, `generated`, `content` (active groups + saved/paused custom configs), `look_for`, `scores` (cached when unfiltered, computed on demand when filtered), `duplicates`, or `attributes` (dataset attribute axes, value counts, untagged, stale) — optionally counting matches for `filter_number` alongside totals per group | totals and matching/total counts (numbers); subfolders, video names (with `[[filter:N]]` links per extracted video when `file_names` is on), duplicate file names (file_names); labels, detection classes, Tags-named Auto groups (tags); Captions-named Auto groups (captions); Custom group names, saved/paused custom definitions (phrases/excludes/examples), gallery/other-chat look-for phrases, and attribute axes/values (identity); edit ops, captioning models, this-chat look-for phrases (numbers); `[[filter:N]]` and `[[image:N]]` refs (numbers) |
| `source_stats` | `limit` ≤ 50 | numbers | `Image.source_name` and `Image.license` coalesced with dataset default | image, source, and vocabulary licence counts (numbers); source names and custom licence text (sources) |
| `search_visual` | `phrases`, `exclude_phrases`, `example_images`, `strictness`, `filter_number`, `limit` ≤ 30 | numbers | `content_groups_service.search_visual` over stored CLIP vectors (`independent=True`, read-only; honors `clip_text_on_cpu`); saves the full match as a fixed `ChatImageSet` numbered as `[[filter:N]]` | vector coverage, match count, fixed set `[[filter:N]]`, CLIP-estimated caveat, skipped examples, top and up to 4 borderline `[[image:N]]` scores (numbers); base file names (file_names labels) |
| `find_near_duplicates` | `filter_number`, `similarity_min` (`0.50`–`1.0`, default `0.96`), `include_flagged`, `across_videos`, `keep_by` (`blur_score` / `aesthetic_score` / `resolution` / `earliest`) | numbers | `near_duplicate_service.find_near_duplicates` (CPU-only, pure NumPy over stored CLIP vectors, within each video by default or across all candidates); saves all grouped members in one fixed `ChatImageSet` (`part="keep"|"extra"`) numbered as two `[[filter:N]]` sets (extras and all members) | vector coverage, missing-vector and skipped-flagged counts, group/extra counts, fixed-set `[[filter:N]]` links, largest group size and chaining-drift note, `duplicate_threshold` note, sample groups with CLIP cosine and advisory pHash distances (numbers); base file names (file_names labels) |
| `make_set` | `all_of`, `any_of`, `none_of` (up to 20 filter numbers each), `rank_by` (1–3 `{field, direction}` score columns) or `random`, `take` or `take_percent`, `per` (`folder` / `video` / `label` / `content_group`) | numbers (`per` adds `file_names` for `folder`/`video`, `tags` for `label`) | `make_set_service.build_make_set`: combines numbered filters (inverting look-for runs in `none_of` to opposite answer while excluding/counting unanswered images), averages midrank score percentiles or shuffles deterministically, slices overall or per group; returns a live filter on pure compatible `all_of`, else saves a fixed `ChatImageSet` (`kind="make_set"`) | match count, `[[filter:N]]`, `describe_filter_for_model` recipe, live-vs-fixed note, unanswered look-for count, missing-score and ungrouped counts, mixed `aesthetic_model` warning (numbers) |
| `solve_quota` | `target_total`, `constraints` (`axis`, `value`, min/max count or percent), `balance_axes`, `filter_number`, `exclude_rejects`, `dedupe_similarity`, `no_dedupe`, `dedupe_across_videos`, `rank_by`, `diversity_weight` | numbers, identity, and `has_attributes=True` | `quota_solver.solve_and_save_quota_set`: pure-NumPy MRV + joint dedupe + incremental FPS diversity; saves `ChatImageSet(kind="quota_set")` with `part="keep"` and `part="runner_up"` numbered as `[[filter:N]]` | selected/runner-up counts, `[[filter:N]]` links, dedupe/vector/score/shortfall counts (numbers); per-constraint reports and balance distributions (identity) |
| `propose_plan` | `title`, `goal`, `steps` (`[{kind, title, params}]`, 1–12 steps) | numbers (plus per-step categories validated inside `validate_and_dry_run_plan`, e.g. `images` for `tag_attributes`/`visual_audit`, `identity` for axes/quota, `tags` for labels); enabled by default (`PLAN_DRAFTING_ENABLED = True`), hidden if kill-switched `False`, and refused when `in_wakeup=True` | `analyst_plan_service.validate_and_dry_run_plan`: validates VRAM phase order, CLIP coverage, privacy, Tier 1/Tier 2 rules, and dry-run token estimates; stages draft on `ToolRender.staged_plan` for commit-bound persistence on clean completion ([plan-and-run.md](plan-and-run.md)) | staged step count, per-step tier/estimate lines, warnings (numbers); plan title (identity) |
| `list_training_runs` | `limit` ≤ 50 (default 20), optional `status`, `trainer` | numbers and `has_training_runs=True` | safe columns of `TrainingRun`, checkpoint/sample counts, linked parent/version names (never `source_dir`, `import_config_json`, or `raw_config_text`) | run ids, trainer, status, dates, counts, step range, lineage/snapshot/export links, loss & memorization summaries, sanitized base model (numbers); run/parent/snapshot names (identity); truncated notes (notes) |
| `compare_training_runs` | `run_id`, optional `other_run_id`, `include_checkpoints` (default true), `include_loss_curve` (default false) | numbers and `has_training_runs=True` | safe columns of `TrainingRun`, `TrainingCheckpoint` (omitting `filename`), `TrainingSample`, live `Image` rows for `nn_image_id` | overview, frozen dataset stats/deltas, numeric and allowlisted technical text hyperparams/diffs plus count of omitted unrecognized text settings, loss summary/curve, checkpoints, memorization stats & culprit `[[image:N]]` refs (numbers); run/parent/snapshot names, config run/output/metadata/dir names, frozen identity & attribute mix (identity); trigger words (tags); config captions (captions); sample/config prompts (prompts); run & checkpoint notes (notes); sample & culprit basenames (file_names) |
| `view_training_samples` | `run_id`, optional `other_run_id`, `steps` (≤ 12), `prompt_index`, `flagged_only`, `include_nearest_neighbor`, `batch_mode` (`auto`/`1x1`/`multi_part`/`sheet_2x2`), `limit`, `page` | numbers, images, `vision`, and `has_training_runs=True` | safe columns of `TrainingSample` (ordered single-run or interleaved cross-run), live `Image` rows for `nn_image_id`; shares `max_images_per_reply` budget with `view_images` | counts, page, `A1..B2` sheet legend, step/seed/cosine/`[[image:N]]` (numbers); run names (identity); sample & culprit basenames (file_names); sample prompt (prompts); `SampleImageItem` + optional culprit `ImageItem` (images) |
| `get_guide` | `topic` (dynamic enum of currently offered topics from `analyst_guides.GUIDES`: `recaption`, `content_groups`, `attributes`, `plan` unless kill-switched `False`, and `training` when `has_training_runs=True`) | numbers (plus per-guide `needs`, e.g. `identity` for `content_groups` and `attributes`, and `has_training_runs=True` for `training`; omitted when no guide is offered) | `analyst_guides.GUIDES`: Crucible's own static syntax/workflow rules (kept after dataset tools so `list_snapshots` stays tool #0 for e2e `[[fake:tool]]`); every guide fits inside `TOOL_RESULT_MIN_CHARS` (1,500) with zero truncation; `analyst_actions.prompt_section` forwards `privacy` and `has_training_runs` to `guide_index_prompt`, which splits action vs. workflow wording | `- Guide: <topic>` header (read by `format_tool_digest`, never raw arguments) plus Crucible's own block syntax or workflow rules (`numbers`, `own=True`) |
| `search_docs` | `query` (1–200 chars), `limit` ≤ 12 (default 6) | *(none)* (`frozenset()`) | `user_docs_service.search_docs` over the allowlisted top-level `docs/*.md` index | `- Docs search: N match(es).` header (read by `format_tool_digest`), ranked `[[doc:slug]]` / `[[doc:slug#anchor]]` hits with titles, headings, and excerpts (`category=None`, `own=True`) |
| `read_doc` | `doc` (1–80 chars), optional `section` (1–120 chars, incl. `"intro"`), `offset` (0–500,000, default 0) | *(none)* (`frozenset()`) | `user_docs_service.read_doc` sized against `tool_result_budget`: full text for short docs (≤ 3,500 chars), section outline for long docs (with readable `intro`), or character-offset sliced sections (`Next: offset=K`) | `- Doc:` / `- Doc outline:` header with `[[doc:slug]]` or `[[doc:slug#anchor]]` (read by `format_tool_digest`) plus Markdown manual content (`category=None`, `own=True`) |

Per-tool notes, filter rules, and breakdown view details are in
[tool-catalog.md](tool-catalog.md); the four fixed-set tools (`make_set`,
`search_visual`, `find_near_duplicates`, `solve_quota`) are in [tool-sets.md](tool-sets.md).

## Adding a tool

1. A pydantic args model on `_Args`, a schema built with `_object`, plain types only.
2. A handler returning `ContextItem`s: dataset or user text never `own`, numbers `own`.
3. Its `needs`: every category it cannot do without. A category it only sometimes sends
   (a label) need not be in `needs`; the filter handles it. A tool that shows images is
   `vision=True` and returns `ImageItem`s (or `SampleImageItem`s for training sample images).
4. Add calls to `_calls` in `test_analyst_tools.py`, so the sentinel test runs them
   under all 256 combinations, and seed a sentinel for any new kind of text.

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
- The numbering itself is in `backend/tests/test_analyst_refs.py` ([refs.md](refs.md)).
