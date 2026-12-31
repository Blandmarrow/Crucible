# The analyst's tool catalog and breakdown views

**Status: living.** Per-tool behavior, `ToolFilter` resolution and privacy gates,
rank-ordered sampling, and `backend/services/analyst_breakdown.py`'s twelve breakdown views
and context `summary_line`.
Split from [tool-registry.md](tool-registry.md) on 2026-12-22; the four fixed-set tools
(`make_set`, `search_visual`, `find_near_duplicates`, `solve_quota`) live in [tool-sets.md](tool-sets.md). See [tool-registry.md](tool-registry.md) for `ContextItem`, `ImageItem`,
`render_tool_result`, the `TOOLS` registry contract, the summary table, and adding a tool.
Image and filter numbering live in [refs.md](refs.md), content-group storage and algorithms
in [content-groups.md](content-groups.md), and confirmed custom content-group edits in
[content-group-actions.md](content-group-actions.md).

## Where things live

- `backend/services/analyst_tools/`: `filter_models.py` (`ToolFilter`, `_merge_filters`,
  `_validation_message`), `filter_resolve.py` (`_filter_refusal`, `_stored_refusal`,
  `resolve_filter`, `stratified_page`), `sampling.py` (`_sample_page`, `sample_captions`,
  `count_images`, `view_images`), `image_browse.py` (`get_image`, `list_images`),
  `stats.py` (`list_snapshots`, `get_finding`, `tag_stats`, `compare_snapshot`,
  `source_stats`, `breakdown`), `training.py` + `training_format.py` + `training_hyperparams.py` + `training_samples.py` ([training/analyst.md](../training/analyst.md)),
  and `planning.py` (`get_guide`, `search_docs`, `read_doc`)
  (fixed-set tools `search_visual`, `find_near_duplicates`, `make_set`, and `solve_quota`
  are in [tool-sets.md](tool-sets.md)).
- `backend/services/analyst_breakdown.py`: `VIEWS`, `breakdown`, `summary_line`, and
  `_summary_validator`.
- `backend/services/user_docs_service.py` and `backend/routers/docs.py`: top-level
  `docs/*.md` indexer, ranked search, section reader, ref validation, and `/api/v1/docs`
  REST endpoints.

## `ToolFilter` and sampling

- **The model's filter is a flat `ToolFilter`, not the full 48-field `FilterSpec`.** It
  exposes all simple flat gallery filters (`min_score`, `max_score`, `file_size_*`,
  `mp_*`, `ar_*`, `format_filter`, `caption_words_*`, `detection_label`,
  `detection_score_*`, `detection_count_*`, `mask_coverage_*`, `label_match`,
  `label_missing`), a structured `scores` list (`[{field, min?, max?}]`, up to
  `MAX_SCORE_FILTERS = 20`, Decision 25 Step 5), `attr_stale` plus compact `attributes`
  (`[{axis, op, values?}]`, up to 20 clauses), plus word-named `labels`,
  `detection_class`, `licenses`, and active content groups (`content_group`,
  `content_group_filter`, `content_typical`). `resolve_filter` turns those into
  `label_filter`, `detection_label_exact`, `license_filter`, `score_filters`, `attr_filter`,
  and active `content_group` IDs. It refuses raw keys (`label_filter`,
  `detection_label_exact`, `license_filter`, `score_filters`, `attr_filter`),
  `source_video_id`, `look_for_run`/`look_for_answer`, `image_set`/`image_set_part`, and raw
  UUID strings in `content_group`. Passing a `ToolFilter` key at the top level of
  `count_images` returns a validation hint telling the model to nest filter fields inside
  `"filter": {...}`, and passing `"filter_number"` inside `"filter"` hints to put it at the
  top level. In Decision 25 Step 8, `sample_captions` dropped its inline `filter` argument
  so `_FILTER_SCHEMA` is sent only once (on `count_images`); passing `filter` or a
  `ToolFilter` key to `sample_captions`, `list_images`, or `view_images` returns a hint
  pointing to `count_images` first.
- **Content-group filtering (Decision 24 Stage 2):** `content_group` matches an active
  group case-insensitively by name (under that group's privacy category: `identity` for
  Custom, `tags` or `captions` for Auto), `"Other / Unmatched"`, or `"Group N"` (`numbers`
  only, never leaking hidden names). `content_group_filter` accepts a `[[filter:N]]` number
  previously issued by `breakdown(by="content")` (requiring only `numbers` and verified live
  against the active `ContentGrouping` so replaced groupings return a clear error).
  `content_group` and `content_group_filter` are mutually exclusive, and optional
  `content_typical` (`"most"` or `"least"`) requires one of them. Raw UUID group IDs are
  refused.
- **Name matching and normalization:** label and content-group names match by `casefold()`
  in Python, not SQLite's `lower()`, which folds ASCII only ("Ödland" never matched
  itself), and a name shared by two folded labels keeps both. An unknown label or visible
  content-group name is answered, not refused, with close matches emitted under their own
  privacy category (`tags`, `identity`, or `captions`), so the reply's manifest records
  what it was shown — except when any content-group names are hidden by privacy, in which
  case an unmatched `content_group` returns a uniform refusal so a guess never leaks
  whether a hidden group name exists. A subfolder is normalized via `utils._subfolder_parts`
  and refused with `..`; `format_filter` uppercases and maps `"JPG"` → `"JPEG"`.
- **Privacy gates (`_filter_refusal` and async `_stored_refusal`):** run before resolution.
  `subfolder` and `source_video_id` need `file_names`; `labels`, `detection_class`, and
  `detection_label` need `tags`; custom `other:` licenses need `sources` (built-in
  `LICENSE_IDS` need only `numbers`); `search` needs both `file_names` and `captions`
  because it matches current (`filename`) and original file names as well as captions
  (`LIKE`, so `%` and `_` match any text) — with either toggle off, a model could otherwise
  spell out hidden text one guess at a time from match counts; non-constant
  `content_group` names need `identity`, `tags`, or `captions` (with per-group privacy
  enforced inside `resolve_filter`); `attributes` (and any stored `attr_filter`) needs
  `identity` (`attr_stale` needs only `numbers`); and any `image_set` filter checks the set's stored
  `ChatImageSet.privacy_categories` (which transitively records every source filter's
  query-gating categories) so tightening chat privacy blocks reuse of an opaque set ID.
  `count_images`'s line of words uses `describe_filter_for_model` to leave redacted names
  out, and explicitly states whether the numbered result is a live filter or a fixed set
  ([refs.md](refs.md) § The filter's words).
- **Sampling and ordered browsing (`_sample_page` and `list_images`, Decision 25 Step 14):**
  both use `backend/services/image_filters.py`'s `_apply_image_filters` and
  `_apply_image_ordering` (moved out of `routers/images.py` in Decision 25 Step 4b;
  `image_filters.py` itself keeps its `look_for_service` and `content_groups_service`
  imports function-local to stay off the `look_for_service` → `chat_runner` import cycle).
  A filter the builder refuses becomes a tool error, not a 400.
  - `ANALYST_SORT_FIELDS` reuses `image_filters._ALLOWED_SORT_FIELDS` verbatim plus
    `video_order` (22 values total). When `sort_by` is passed without `sort_order`,
    `video_order`, `source_timestamp_ms`, `source_shot_index`, `filename`, and
    `caption_match_logodds` default to `"asc"` while scores, dates, sizes, and counts
    default to `"desc"`, and custom order (`sort_order`) is always `"asc"` regardless of
    direction; `sort_order` requires `sort_by`, and `sort_by="filename"` is refused
    whenever `file_names` is off (`_sort_privacy_refusal`). `sample_captions` deliberately
    omits `sort_by`/`sort_order` (returning a hint pointing to `list_images` or
    `view_images`).
  - When `sort_by` is passed to `_sample_page` (via `view_images`), it orders via
    `_apply_image_ordering(..., nulls_last=True)` with SQL `OFFSET`/`LIMIT` so unscored
    images sort last even on ascending score sorts, and reports how many matching images
    lack that score in the lead (computed alongside the total in one query). Otherwise, when `spec` carries a
    `content_group`, `_sample_page` orders by `content_groups_service.rank_subquery(spec.content_group)`
    (`asc` = most typical first by default, `desc` = least typical first when
    `content_typical == "least"`, nulls last, `images.rowid` tie-break) and paginates with
    SQL `OFFSET`/`LIMIT`; when `spec` carries an `image_set` (and no `content_group`), it
    orders by `image_set_service.rank_subquery(spec.image_set, dataset_id=ds.id)` ascending
    (best matches first), nulls last, `images.rowid` tie-break; otherwise it uses
    `stratified_page`: each caption-length stratum is shuffled once, seeded on the dataset,
    `limit`, filter spec, and stratum, and page *p* takes the *p*-th item of each. Pages
    never repeat an image, every page spans short and long captions, and repeating a call
    returns the same images; strata depend on `limit` (which is in the seed), so pages align
    only at the same limit (the tool tells the model to keep the limit unchanged) and
    reshuffle if counts change. Strata can differ in size by one, so the last page can be
    short; a page past the end returns an error naming the count.
  - **`list_images` (Decision 25 Step 14)** provides compact ordered browsing over a
    `filter_number`, `finding_id`, or the whole dataset (`limit` default 50, max 200;
    0-based `offset`). With `sort_by` omitted, it defaults to `content_group_rank` (for a
    content-group filter), set rank (for a fixed `image_set`), `video_order (asc)` (for a
    `source_video_id` filter), or `created_at (desc)` otherwise; passing `sort_by` overrides
    every default and calls `_apply_image_ordering(..., nulls_last=True)` so unscored images
    sort last in both directions. When sorting by a score column, it computes total and
    unscored counts in one query and embeds the missing-score note inside `_make_header` so
    row packing measures its width; scores use `_fmt_score` (fixed-point 1 decimal from 100
    up, `.3g` below, shared with `get_image`) to avoid scientific notation on large blur
    scores, and rows with `scores_stale=True` mark displayed scores as stale. It selects
    `Image.id` first for sorting, then loads only lightweight metadata columns (never
    deferred blobs, `generation_metadata`, or `caption_text`).
    Because `render_tool_result` enforces a per-call character cap (`ctx.max_chars`),
    `_list_images` peeks exact ref numbers via `analyst_refs.peek_numbers`, measures each
    candidate row and the header using the shared `tool_result_budget` and `format_tool_item`
    helpers from `backend/services/analyst_context/tool_rendering.py`, packs only the longest prefix that fits with
    `cut == 0`, persists `ChatRef` numbers only for those shown rows, and reports
    `Next: offset=<offset + shown>` (or `End of list.`) so paging covers every image once
    without silent skips even when `max_chars` varies across rounds.
- **`view_images` takes a filter by number, not an inline `ToolFilter`**, keeping its
  schema small, and accepts optional `sort_by` and `sort_order` (refused with explicit
  `images=[...]`, and gated on `file_names` for `sort_by="filename"`). `_stored_refusal`
  re-checks the stored spec against the current chat privacy in case privacy narrowed since
  `count_images` numbered it. With no scope it samples the whole dataset, matching
  `sample_captions`. A sample page is sliced at `limit`; past the reply's allowance
  (`max_images_per_reply`, or what the window holds) it shows only the page's first images
  so a follow-up call can still request the next page; `limit` may be up to the reply's
  `max_images_per_reply` (default 4 when omitted). The rest is in
  [images-chat.md](images-chat.md) § view_images.
- **`count_images` is how a reply links to a set of images — and narrows an existing
  `[[filter:N]]` (Decision 25 Step 5).** It accepts `filter`, optional `filter_number`, or
  both (`_merge_filters`): `_load_stored_filter` runs `_stored_refusal` and then checks
  via `analyst_refs.missing_filter_target` that any referenced content group, look-for run,
  or source video still exists in the dataset (the same check runs on every other tool that
  takes `filter_number` — `sample_captions`, `view_images`, `list_images`, `breakdown`,
  `search_visual`, `find_near_duplicates`, `make_set`, and `solve_quota` — so stale numbers return an
  actionable error instead of a silent 0 and never mint a dead `ChatRef`), while `_filter_refusal` checks the new
  `ToolFilter` and `_stored_refusal` re-checks the merged spec. Disjoint keys combine
  (`detection_class` and `detection_score_*` apply to the same detection row, matching
  `_apply_image_filters`), identical values are idempotent, disjoint-field `score_filters`
  entries combine up to `MAX_SCORE_FILTERS`, and conflicting values for the same key
  (including implicit vs. explicit `score_field`, null-vs-bound, and missing-vs-list
  clashes) are refused naming the `ToolFilter` key (plus the score column names for
  `score_field` and `scores` conflicts — never dataset text) and pointing to
  `make_set(all_of=[...])` / `make_set(any_of=[...])`. It numbers the resolved filter
  via `analyst_refs.number_filter`, and the reply's `[[filter:N]]` becomes a live gallery
  chip ([refs.md](refs.md)).

## Breakdown views and `summary_line`

`backend/services/analyst_breakdown.py` implements `breakdown`, one tool with twelve views
rather than twelve tools (decision 21's batch B amendment; `by="content"` added under
[decision 23](../decisions/23-analyst-content-groups.md) and expanded under
[decision 24](../decisions/24-analyst-custom-content-groups.md) Stage 2; `by="attributes"`
added in M13 Phase 3), because small
models handle fewer tools better. It needs `numbers` only; each label or name goes under
its own privacy category so with Numbers alone it still answers with counts:

- **`subfolder`, `label`, `detection_class`, `captioned_by`, `edits`:** `subfolder` counts
  images directly in each folder; `label` and `detection_class` count distinct images, not
  rows; `captioned_by` separates `manual`, `import`, and `comfyui` from models; `edits`
  groups `processing_history` ops via `json_each`.
- **`video_frames`:** queries `Video.id` and `Video.filename` plus a single `_stats_scan`-pinned
  pass over `images` (`_video_frames_counts_stmt`, registered in `test_stats_plan.py::SCANS`,
  replacing the earlier O(videos × images) `LEFT OUTER JOIN` scan) so unextracted videos
  still appear with `0 frames` (even on a zero-image dataset) while counting detached frames
  whose video is no longer in this dataset. When `file_names` is shared (Decision 25 Step 13),
  each shown extracted video (`total_frames > 0`) gets a `[[filter:N]]` link for
  `{"source_video_id": video.id}` (captured in `[Tools used: ...]` digests via end-anchored
  patterns so spoofed filenames cannot forge refs); unextracted 0-frame videos and
  `file_names`-off calls mint no refs.
- **Scoped breakdowns (`filter_number`, Decision 25 Step 13):** `breakdown` accepts optional
  `filter_number` (`[[filter:N]]`, validated by `_load_stored_filter` for privacy and live
  targets) across all twelve views alongside the privacy-redacted filter description. Grouped
  views report matching and total counts per group, sorted by matching count descending with
  0-match groups kept visible — with three exceptions: `scores` reports the nearest-rank
  spread of matching images only (via shared `dataset_service.compute_score_spread`),
  `look_for` keeps its newest-first run order, and `duplicates` omits 0-match groups
  (checking group-member membership in chunks and labeling matching members). Dataset-wide
  filtered queries pin `ix_images_dataset_id` via `_filtered_scan` (with `label` and
  `detection_class` isolating the pinned `Image.id` subquery via `correlate(None)` so
  same-table `EXISTS`/scalar filters never auto-correlate), `source_video_id`-scoped filters
  pin `ix_images_source_video_id`, and `look_for` drives unpinned from
  `ix_look_for_results_run_answer_rank` (all guarded by
  `test_stats_plan.py::test_filtered_breakdown_scans_pin_dataset_wide_and_keep_selective_indexes`).
  In filtered `video_frames` and `content`, per-row `[[filter:N]]` links remain the whole
  video or whole group (labeled `video: [[filter:N]]` / `group: [[filter:N]]`) with a header
  note pointing to `make_set` for `video_frames`, or to `count_images` or `make_set` for
  `content`.
- **`content`:** works on zero-image datasets too (so saved drafts remain visible). Reads
  `content_groups_service.summary_for_analyst` (skipping thumbnail ends), frames active Auto
  and Custom groups as CLIP-estimated (approximate, not ground truth) with coverage and
  staleness, numbers each active group as `[[filter:N]]` for `{"content_group": id}`, puts
  Custom names under `identity`, Auto names under `tags`/`captions`, and
  `Other / Unmatched` or unnamed `Group N` under `numbers`. Under Stage 2, active Custom
  rows also emit their match phrases, exclude phrases, and example counts under `identity`,
  and any saved `content_custom_configs` groups that are paused, unapplied, or saved
  without an active grouping (or while an Auto grouping is active) are listed with their
  mode, cutoff, paused status, phrases, excludes, and example counts under `identity`
  (never inside `<dataset-data>`).
- **`look_for`:** lists recent runs (`look_for_service.list_runs`, up to 20) across gallery
  and chat, numbers both yeses (`yeses: [[filter:N]]`) and noes (`noes: [[filter:M]]`,
  Decision 25 Step 5), keeps this chat's phrases under `numbers`, and gates gallery or
  other-chat phrases under `identity` (outside `<dataset-data>`).
- **`scores`:** reads cached `score_spread` from `get_dataset_stats` (zero extra DB scans
  on hit) and prints `min / p10 / median / p90 / max` per scored column alongside any
  aesthetic model mix and active `StyleSimilarityRun` mode.
- **`duplicates`:** queries flagged copies via `_duplicate_flagged_stmt` (`_stats_scan`,
  registered in `test_stats_plan.py::SCANS`) plus chunked dataset-scoped roots, keeps
  deleted-root groups with ≥2 surviving copies (ignoring lone orphans and foreign roots),
  sorts largest-first, caps at 10 default / 20 max groups and 6 members per group, numbers
  every shown image via `analyst_refs.number_images`, and prefixes each member with
  `Group k:` so group membership stays clear inside `<dataset-data>`.
- **`attributes`:** works on zero-image datasets too (reporting "No dataset attribute axes
  are defined yet." when empty). Reads `attribute_service.list_axes_with_stats`, emitting
  axis count and total stale assignments under `numbers` and each axis's key, display name,
  kind, per-value counts, tagged/untagged counts, and stale count under `identity` (capped by
  `limit`). When `filter_number` is supplied, counts matching images per `(axis_id, value_key)`
  in chunked queries and reports `matching/total` alongside each axis's overall counts.
- **`generated` counts signs, never verdicts:** "At least N" counts generator metadata
  (`source` `a1111` or `comfyui`, or a `prompt` key — narrower than the gallery's "has
  metadata", which includes camera/editor PNG or EXIF comments) or an effective `synthetic`
  licence, normalized like `source_stats`. It states that no sign is no proof an image is
  real and explains why `has_ai_artifacts` is not counted (it marks captioner leftovers in
  caption text, not image pixels; decision 21 batch B amendment, item 7).
- **`summary_line` is the context's "Also here: …" line** ([chat.md](chat.md) § The
  categories). It runs on every context build (each send and each preview), so it is cached
  whole on `_summary_validator` (the image validator, default licence, active
  `ContentGrouping` id/timestamp, and count/max over `image_labels`, `detections`, and
  `videos`, whose rows do not touch the image rows). A miss scans through `_stats_scan`,
  reports total videos (with unextracted count when any have 0 frames) beside video frames,
  and appends a compact `numbers`-only content-groups cue
  (`content groups (custom, N groups, P% covered, …)`) with zero group names. `build_context`
  also appends other-chat Look For (`_other_look_for_count`) and training-run counts (`numbers`).

## Other tools

- **`list_snapshots` comes first and takes one optional `limit`** (default 10, max 20), so
  the `{}` sent by the e2e suite's `[[fake:tool]]` to the first offered tool is valid.
- **`tag_stats` counts as the context's Tags category does:** tag-style captions only, once
  per image, ties by name, from `health_service.caption_summary`'s cached `ranked` list
  (`TAG_STATS_MAX = 500`). `caption_service.get_tag_stats` is not used because it splits
  prose captions on commas too.
- **`compare_snapshot` defaults to a live diff (`diff_version_to_live`)**, working for both
  the latest snapshot and older snapshots against live findings and DB image state without
  re-hashing files on disk. Passing `other_version_id` compares two snapshots via
  `diff_versions`. Example file names (`added`, `removed`, and `changed` with their sorted
  changed column names) are sorted because the diff builds them from sets; `added` and
  `changed` live images get `[[image:N]]` numbers only while `file_names` is on.
- **`get_image` needs only `numbers`; every other detail is an item in its own category**,
  so with Numbers alone it still answers with the number, size, and scores and reports what
  was withheld. A subfolder is part of an image's path, so it goes under `file_names` (the
  user's ruling of 2026-12-11). File-name lookup is refused while `file_names` is off (exact
  match first, case-insensitive only if unique). Caption style is cleaned text, and
  `source: unknown` metadata is labelled "a text comment". Dataset attributes on the image
  (with any `(stale)` marker via `attribute_service.is_row_stale`) are emitted under
  `identity`. It never reads
  `generation_metadata.raw`, workflow JSON, `source_url`, `attribution`, or `source_meta`
  (passing only the four provenance columns to `resolve_provenance` so an async session
  never triggers a deferred lazy load).
- **`source_stats` needs only `numbers`, and sends names under `sources`.** Built-in
  `licenses.LICENSE_IDS` go out as `numbers`; custom `other:` licenses and source names are
  `sources` items prefixed with `"Source: "` / `"Custom license: "`. It counts using the
  same coalesce as the Stats page's license breakdown (`dataset_service._stats_license_stmt`,
  matching `licenses.resolve_provenance`: NULL and `""` inherit the dataset default) via one
  `_stats_scan` query grouping by `(source, license)` pair (checked by `test_stats_plan.py`),
  then sums both lists in Python—normalizing legacy spellings with
  `licenses.normalize_license` and stripping blank source names—includes `rejects/` (and
  says so), and never reads `source_url` or `attribution` (a URL can carry a token or
  private path, an attribution is often a person's name, and neither helps advice on
  sourcing).
- **`search_docs` and `read_doc` (`backend/services/user_docs_service.py`):** both register
  with `needs=frozenset()` and return `ContextItem(None, ..., own=True)` items so they remain
  offered even when every dataset privacy toggle is off and never add dataset categories to
  the reply manifest.
  - `get_index` scans direct top-level `docs/*.md` files only (excluding `docs/dev/` and
    symlinks escaping `DOCS_DIR`, enforcing `^[a-z0-9-]+$` slugs), caches by
    `(resolved_dir, sorted(name, mtime_ns, size))`, and parses `##`/`###` sections with a
    fence-aware Markdown parser (backticks and tildes) producing GFM anchors.
  - `search_docs` drops grammatical filler stopwords when other terms remain and ranks doc
    intros and sections by exact, singular/plural, and prefix term strength, phrase hits,
    and term coverage, returning `[[doc:slug]]` / `[[doc:slug#anchor]]` refs with excerpts.
  - `read_doc` normalizes `docs/`/`.md`, sizes its budget to `tool_result_budget("Result of
    read_doc", ctx.max_chars) - 260` (clamped to `400`–`4,500` chars, then re-budgeted
    against the actual rendered header with 32-char headroom so `render_tool_result` never
    truncates it), returns full text for short docs (`<= 3,500` chars) or a section outline
    for long docs when `section` is omitted, exposes the top-of-file intro as a readable,
    offset-paged section (`section="intro"`, or `doc-intro` if a guide defines `## Intro`,
    listed in the outline with an explicit truncation callout when cut), resolves sections
    by exact anchor, case-insensitive heading, or unique substring, bundles a `##` section
    with its `###` children only at `offset=0` when the bundle fits in one call (so
    continuation calls at `offset > 0` stay on the same split body across varying caps), and
    slices long sections by character offset (`offset`, `Next: offset=K`)—preferring
    paragraph breaks (`\n\n`) outside fenced code blocks when at least half the budget is
    used, falling back to line breaks (`\n`) outside fences to avoid near-empty first chunks
    ahead of long lists/tables, and splitting inside a fenced code block line-by-line only
    when a single fence exceeds the page limit.
- **Training tools (M14 Phase 5b):** see [training/analyst.md](../training/analyst.md).
- **User-doc REST API, citation validation, and digest (`backend/routers/docs.py`,
  `backend/services/chat_runner/persistence.py` for citation checks,
  `backend/services/analyst_context/tool_rendering.py` for the digest):** `GET /api/v1/docs`,
  `GET /api/v1/docs/search`, and `GET /api/v1/docs/{slug:path}` expose the same allowlisted index (using `{slug:path}` so
  multi-segment or encoded traversal paths like `dev/tool-registry` or `..%2FCLAUDE` return
  404 JSON rather than falling through to `spa_fallback` 200 HTML when `frontend/dist`
  exists). `chat_runner.DOC_REF_RE` matches `[[doc:...]]` case-insensitively (accepting an
  optional `.md` suffix and normalizing slug/anchor to lowercase), fetches `get_index()` at
  most once per reply and deduplicates cited refs in `_record_ref_state`, and records
  unresolved refs in `invalid_refs` (same `MAX_INVALID_REFS` cap).
  `backend/services/analyst_context/tool_rendering.py::_digest_one_call` summarizes `search_docs` (`N match(es)`) and `read_doc`
  (`slug`, `slug#anchor`, or `slug, outline`) from the facts header alone, never raw model
  arguments.

## Tests

In `backend/tests/test_analyst_tools.py` (mechanism, filter, and the 256-combination
sentinel matrix are in [tool-registry.md](tool-registry.md) § Tests; fixed-set tool tests
are in [tool-sets.md](tool-sets.md) § Tests):

- **Filters and paging:** `test_the_new_filters_and_paging`,
  `test_stratified_page_spans_every_stratum`,
  `test_tool_filter_scores_validation_and_count_images`,
  `test_count_images_narrow_filter_number_and_conflicts`,
  `test_count_images_narrow_filter_privacy_safeguards`, and
  `test_stale_filter_number_refused_across_tools` cover flat `ToolFilter` fields,
  `scores`, `count_images(filter_number, filter)` narrowing/conflicts/privacy safeguards,
  stale `filter_number` refusals across tools, raw-key refusals, unknown labels, chip
  words, and deterministic paging.
- **Stage 2 content groups (`test_content_breakdown_saved_config_toolfilter_and_rank_ordering`):**
  saved/paused custom group visibility in `breakdown(by="content")` (including on 0-image
  datasets and while Auto grouping is active), `ToolFilter` filtering by `content_group`
  name / `"Other / Unmatched"` / `"Group N"` / `content_group_filter` with raw UUID refusal
  and privacy gates, and `rank_subquery` ordering in `sample_captions` and `view_images`
  (`most` vs `least`).
- **Breakdown views:** `test_breakdown_counts_each_view`,
  `test_breakdown_look_for_privacy_and_filter_links`,
  `test_breakdown_scores_spread_edge_cases`,
  `test_breakdown_duplicates_groups_deleted_root_and_cross_dataset`,
  `test_breakdown_video_frames_with_zero_images_and_unextracted_video`,
  `test_breakdown_video_frames_filter_links_and_privacy`,
  `test_breakdown_filter_number_all_eleven_views_and_fixed_sets`, and
  `test_breakdown_video_frames_filter_number_10k_images` cover every view's edge cases,
  per-video `[[filter:N]]` links, filtered counts per group across live and fixed-set
  filters (including 10,000 video frames across 20 episodes in one call), numbers-only
  output, and `summary_line` cache invalidation. Query plans are guarded in
  `backend/tests/test_stats_plan.py`.
- **`get_image`, `view_images`, and `list_images`:** per-category gating on `get_image`,
  `test_view_images_scopes_paging_and_caps`,
  `test_render_lets_images_through_only_past_every_gate`,
  `test_view_images_sort_by_order_privacy_and_validation`,
  `test_list_images_scopes_sorting_and_privacy`,
  `test_list_images_cap_aware_paging_covers_every_image_once`,
  `test_step14_score_sort_nulls_last_and_unscored_notes`,
  `test_step14_high_score_formatting_and_stale_marks`,
  `test_step14_sort_order_always_asc_and_inline_filter_hints`, and
  `test_step14_list_images_paging_all_22_sorts_both_directions` (plus fixed-set `list_images`
  in `test_image_sets.py` and the `ordered-browse` loop in `test_chat_view_images.py`).
- **User-doc lookup (`backend/tests/test_user_docs.py`):** top-level `docs/*.md` allowlist
  and `docs/dev/` exclusion, 100% internal anchor link parity across all `docs/*.md` files,
  fence-aware heading parsing and mtime/size cache reload, GitHub duplicate-heading suffixes,
  path-traversal rejection, `search_docs` ranking, `read_doc` full/outline/bundled/paginated
  modes, and `/api/v1/docs` 200/404 API tests (plus `test_chat_tools.py` all-off privacy
  round-trip and `test_analyst_memory_feedback.py` digest & `invalid_refs` checks).
