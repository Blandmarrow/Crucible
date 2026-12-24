# The analyst's tool catalog and breakdown views

**Status: living.** Per-tool behavior, `ToolFilter` resolution and privacy gates,
rank-ordered sampling, read-only CLIP visual search (`search_visual`), read-only CPU
near-duplicate search (`find_near_duplicates`), filter combination and set building
(`make_set`), and `backend/services/analyst_breakdown.py`'s eleven breakdown views and
context `summary_line`.
Split from [tool-registry.md](tool-registry.md) on 2026-12-22; see
[tool-registry.md](tool-registry.md) for `ContextItem`, `ImageItem`, `render_tool_result`,
the `TOOLS` registry contract, the summary table, and adding a tool. Image and filter
numbering live in [refs.md](refs.md), content-group storage and algorithms in
[content-groups.md](content-groups.md), and confirmed custom content-group edits in
[content-group-actions.md](content-group-actions.md).

## Where things live

- `backend/services/analyst_tools.py`: `ToolFilter`, `_filter_refusal`, `_stored_refusal`,
  `resolve_filter`, `stratified_page`, `_sample_page`, `SearchVisualArgs`, `_search_visual`,
  `FindNearDuplicatesArgs`, `_find_near_duplicates`, `MakeSetArgs`, `_make_set`, and each
  tool handler.
- `backend/services/near_duplicate_service.py`: pure-NumPy CPU pairwise CLIP cosine
  near-duplicate grouping (`find_near_duplicates`, `compute_near_duplicates_sync`,
  `phash_distance`).
- `backend/services/make_set_service.py`: read-only boolean set algebra, look-for `"not"`
  accounting, midrank percentile ranking, deterministic shuffle, and per-group capping
  (`build_make_set`, `_midrank_percentiles`, `_slice_count`).
- `backend/services/analyst_breakdown.py`: `VIEWS`, `breakdown`, `summary_line`, and
  `_summary_validator`.

## `ToolFilter` and sampling

- **The model's filter is a flat `ToolFilter`, not the full 46-field `FilterSpec`.** It
  exposes all simple flat gallery filters (`min_score`, `max_score`, `file_size_*`,
  `mp_*`, `ar_*`, `format_filter`, `caption_words_*`, `detection_label`,
  `detection_score_*`, `detection_count_*`, `mask_coverage_*`, `label_match`,
  `label_missing`), a structured `scores` list (`[{field, min?, max?}]`, up to
  `MAX_SCORE_FILTERS = 20`, Decision 25 Step 5), plus word-named `labels`,
  `detection_class`, `licenses`, and active content groups (`content_group`,
  `content_group_filter`, `content_typical`). `resolve_filter` turns those into
  `label_filter`, `detection_label_exact`, `license_filter`, `score_filters`, and active
  `content_group` IDs. It refuses raw keys (`label_filter`, `detection_label_exact`,
  `license_filter`, `score_filters`), `source_video_id`, `look_for_run`/`look_for_answer`,
  `image_set`/`image_set_part`, and raw UUID strings in `content_group`. Passing a `ToolFilter` key at the top level of
  `count_images` returns a validation hint telling the model to nest filter fields inside
  `"filter": {...}`, and passing `"filter_number"` inside `"filter"` hints to put it at the
  top level. In Decision 25 Step 8, `sample_captions` dropped its inline `filter` argument
  so `_FILTER_SCHEMA` is sent only once (on `count_images`); passing `filter` or a
  `ToolFilter` key to `sample_captions` returns a hint pointing to `count_images` first.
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
  enforced inside `resolve_filter`); and any `image_set` filter checks the set's stored
  `ChatImageSet.privacy_categories` (which transitively records every source filter's
  query-gating categories) so tightening chat privacy blocks reuse of an opaque set ID.
  `count_images`'s line of words uses `describe_filter_for_model` to leave redacted names
  out, and explicitly states whether the numbered result is a live filter or a fixed set
  ([refs.md](refs.md) § The filter's words).
- **Sampling (`_sample_page`, shared by `sample_captions` and `view_images`):** uses
  `backend/services/image_filters.py`'s `_apply_image_filters` (moved out of `routers/images.py`
  in Decision 25 Step 4b; `image_filters.py` itself keeps its `look_for_service` and
  `content_groups_service` imports function-local to stay off the `look_for_service` →
  `chat_runner` import cycle). A filter the builder refuses becomes a tool error, not a 400.
  - When `spec` carries a `content_group`, `_sample_page` orders by
    `content_groups_service.rank_subquery(spec.content_group)` (`asc` = most typical first
    by default, `desc` = least typical first when `content_typical == "least"`, nulls last,
    `images.rowid` tie-break) and paginates with SQL `OFFSET`/`LIMIT`.
  - When `spec` carries an `image_set` (and no `content_group`), `_sample_page` orders by
    `image_set_service.rank_subquery(spec.image_set, dataset_id=ds.id)` ascending (best
    matches first), nulls last, `images.rowid` tie-break, with SQL `OFFSET`/`LIMIT`.
  - Otherwise it uses `stratified_page`: each caption-length stratum is shuffled once,
    seeded on the dataset, `limit`, filter spec, and stratum, and page *p* takes the *p*-th
    item of each. Pages never repeat an image, every page spans short and long captions,
    and repeating a call returns the same images; strata depend on `limit` (which is in the
    seed), so pages align only at the same limit (the tool tells the model to keep the
    limit unchanged) and reshuffle if counts change. Strata can differ in size by one, so
    the last page can be short; a page past the end returns an error naming the count.
- **`view_images` takes a filter by number, not an inline `ToolFilter`**, keeping its
  schema small. `_stored_refusal` re-checks the stored spec against the current chat
  privacy in case privacy narrowed since `count_images` numbered it. With no scope it
  samples the whole dataset, matching `sample_captions`. A sample page is sliced at
  `limit`; past the reply's allowance (`max_images_per_reply`, or what the window holds) it shows only the page's first
  images so a follow-up call can still request the next page; `limit` may be up to the
  reply's `max_images_per_reply` (default 4 when omitted). The rest is in
  [images.md](images.md) § view_images.
- **`count_images` is how a reply links to a set of images — and narrows an existing
  `[[filter:N]]` (Decision 25 Step 5).** It accepts `filter`, optional `filter_number`, or
  both (`_merge_filters`): `_load_stored_filter` runs `_stored_refusal` and then checks
  via `analyst_refs.missing_filter_target` that any referenced content group, look-for run,
  or source video still exists in the dataset (the same check runs on `sample_captions`,
  `view_images`, and `search_visual` so stale numbers return an actionable error instead of
  a silent 0 and never mint a dead `ChatRef`), while `_filter_refusal` checks the new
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

## Combining filters and building sets (`make_set`)

Added in Decision 25 Step 8 (`backend/services/make_set_service.py`,
`analyst_tools._make_set`): one flat tool over numbered `[[filter:N]]` refs with no nesting:

- **Set algebra and live-filter fast path:** accepts `all_of` (AND), `any_of` (OR), and
  `none_of` (NOT), up to 20 filter numbers each, evaluated as
  `((∩ all_of) ∩ (∪ any_of)) \ (∪ none_of)` (or over the whole dataset when both `all_of`
  and `any_of` are omitted). When the request is a pure `all_of` (no `any_of`, `none_of`,
  ranking, shuffling, or slicing), detection-`EXISTS` keys (`detection_label_exact`,
  `detection_score_min`/`max`/`null`) do not come from multiple source filters with
  different constraints, and folding `_merge_filters` across all specs succeeds (including
  refusing conflicting effective `look_for_answer` `"yes"` vs. `"no"` on the same
  `look_for_run`), `_make_set` returns a **live gallery filter** instead of creating a fixed
  `ChatImageSet`. When `all_of` has ≥ 2 filters and returns 0 matches, it emits a hint
  suggesting `any_of` for mutually exclusive filters (such as two subfolders).
- **Look-for `"not"` safeguard:** in `none_of`, a filter with `look_for_run` keeps only
  images that answered the opposite (`"no"` when excluding `"yes"`, `"yes"` when excluding
  `"no"`), excluding and counting images whose `LookForResult.answer` is `NULL`, `"failed"`,
  or absent (order-independent across multiple `none_of` runs, and scoped to any extra keys
  carried alongside `look_for_run`). An excluded `image_set` whose recipe references
  `look_for_run` (directly or transitively via `get_sets_recursive` and
  `collect_recipe_specs`, including `make_set`, `visual_search`, and `near_duplicates`
  scoped by a look-for filter) takes the same safeguard so unanswered images never leak
  through. Passing a `look_for_answer="no"` filter into `none_of` also emits a note
  clarifying that excluding `"no"` keeps `"yes"`, and to put `noes` filters in `all_of` or
  `yeses` filters in `none_of`.
- **Ranking and shuffling:** optional `rank_by` takes 1–3 `{field, direction}` entries over
  `SCORE_FIELDS` (`desc` default, `asc` lowest first), drops and counts images missing any
  requested score, averages midrank percentiles in `[0, 1]` across terms (ties share their
  midrank and break on the raw score values in `rank_by` order first, then `images.rowid`),
  and warns when `"aesthetic_score"` spans multiple `Image.aesthetic_model`s. Mutually
  exclusive `random=true` shuffles deterministically via SHA-1 seeded on
  `(chat_id, canonical_recipe)`. Without either, source rank is preserved whenever positive
  filters (`all_of` and `any_of`) carry one unique `image_set` or `content_group` (falling
  back to `images.rowid ASC` for any unranked members); otherwise `images.rowid ASC`. The
  chosen `order_note` is always included in the reply whenever `rank_by`, `random`, `take`,
  or `take_percent` is given.
- **Slicing and `per` grouping:** optional `take` (count `1..100,000`) or `take_percent`
  (`>0..100`, nearest whole number half-up, at least 1 per non-empty group), optionally
  scoped `per` `"folder"`, `"video"`, `"label"`, or `"content_group"`. Overlapping groups
  (`label`, Independent `content_group`) take each group's top slice independently and
  deduplicate keeping each image's best overall rank—reporting `"top N from each …"` and
  emitting an explicit note whenever overlapping memberships put any group over the slice
  cap. Images without a video, label, or active content group are left out and counted
  (top-level `""` is its own folder).
- **Privacy and persistence:** every input filter passes `_load_stored_filter`;
  `per="folder"`/`"video"` require `file_names`, `per="label"` requires `tags`, and
  `per="content_group"` requires only `numbers` (no group names emitted). Non-empty results
  store `ChatImageSet(kind="make_set")` with transitive `privacy_categories`, structured
  `recipe` (`all_of_specs`/`any_of_specs`/`none_of_specs`/ranking/slicing rendered by
  `image_set_service.describe_set`), and chunked DB reads (`utils.chunked`). Empty results
  create no set. `format_tool_digest` emits `make_set -> [[filter:N]] (K images)` or
  `make_set (0 images)` without reading arguments.

## Visual search (`search_visual`)

Added under [decision 24](../decisions/24-analyst-custom-content-groups.md) Stage 3: a fast,
read-only CLIP search over stored image vectors that never mutates `content_custom_configs`
or `content_groupings`.

- **Arguments (`SearchVisualArgs`):** `phrases` (up to `SEARCH_VISUAL_PHRASES_MAX = 20`,
  max `SEARCH_VISUAL_PHRASE_CHARS = 120` chars each), optional `exclude_phrases` (same
  caps), optional `example_images` (up to `SEARCH_VISUAL_EXAMPLES_MAX = 20` chat
  `[[image:N]]` numbers), `strictness` (`"loose"`, `"balanced"` default, or `"strict"`),
  optional `filter_number` (a chat `[[filter:N]]` checked by `_stored_refusal`), and
  `limit` (default 12, max `SEARCH_VISUAL_LIMIT_MAX = 30`). Requires at least one phrase or
  example image; needs only `numbers`.
- **Execution (`_search_visual` → `content_groups_service.search_visual`):** resolves
  `example_images` via `analyst_refs.resolve_images` (loading vectors for valid
  same-dataset examples even when they sit outside a `filter_number` subset, passed via
  `example_vecs`), reads `ThresholdSettings.clip_text_on_cpu` to pass `on_cpu` to
  `clip_text.encode_texts`, and runs `content_grouping.group_custom(..., independent=True)`
  in memory on the default CPU executor. Example-only queries skip CLIP text encoding
  entirely and work on torch-free installs.
- **Output:** reports vector coverage (`with_vector` of `total_candidates`), match count at
  the chosen strictness, an explicit CLIP-estimated caveat ("approximate, not ground
  truth"), any skipped/missing/vectorless example images, top `limit` ranked hits, and up
  to `SEARCH_VISUAL_BORDERLINE_MAX = 4` lowest-scoring matches still above the cutoff so
  the model can verify threshold accuracy with `view_images`. When at least one image
  matches (Decision 25 Step 6), it stores all matches in `chat_image_sets` /
  `chat_image_set_members` via `image_set_service.create_set` (inheriting the query-gating
  `privacy_categories` of any `filter_number` scope), numbers `{"image_set": set.id}` as a
  fixed-set `[[filter:N]]` (also recorded in `[Tools used: ...]` digests as
  `search_visual -> [[filter:N]] (M matches)`), and prints the privacy-redacted recipe so
  the model can link all matches in the gallery, narrow them with `count_images`, inspect
  more pages with `view_images`, or act on them (e.g. `add_label`). Shown images are numbered via
  `analyst_refs.number_images`, with base file names gated under `file_names`. When zero
  images pass the cutoff (including a 1-vector candidate pool where z-scores are 0.0), it
  creates no set and suggests `strictness="loose"`, broader phrases, or different examples.

## Near-duplicate search (`find_near_duplicates`)

Added under [decision 25](../decisions/25-analyst-tool-limits-and-near-duplicates.md)
Step 7: a read-only, pure-NumPy CPU tool over stored CLIP image vectors
(`backend/services/near_duplicate_service.py`) that never writes `quality_flags` and works
on torch-free installs.

- **Arguments (`FindNearDuplicatesArgs`, `allow_inf_nan=False`):** optional `filter_number`
  (`[[filter:N]]` checked by `_load_stored_filter`), `similarity_min` (`0.50`–`1.0`,
  default `0.96` calibrated on `Anime-2000s` and `test2`), `include_flagged` (default
  `false`: skips rows with `quality_flags["is_duplicate"] == True` while keeping unflagged
  roots active so a third unflagged copy is still caught), `across_videos` (default `false`:
  video frames compare only within the same `source_video_id`, non-video images compare
  within scope; `true` compares all candidates in one bucket), and `keep_by` (`"blur_score"`
  default = sharpest, `"aesthetic_score"`, `"resolution"`, or `"earliest"`). Needs only
  `numbers`.
- **Execution (`near_duplicate_service.find_near_duplicates`):** streams candidate metadata
  and `clip_embedding` blobs in 2,000-row partitions, decodes and L2-normalizes float16
  vectors in 4,096-row slices (counting missing/corrupt/zero-norm vectors), enforces a
  per-bucket ceiling (`MAX_POOL_SIZE = 25_000`), runs chunked float32 upper-triangle
  matrix blocks (`BLOCK_SIZE = 1024`) on the default CPU executor, and groups pairs with
  cosine ≥ `similarity_min - 1e-6` (`_MATCH_EPS = 1e-6`, compensating for float32
  normalization rounding at `1.0`) via iterative Union-Find, skipping already-connected
  blocks and columns in bulk so low thresholds stay fast on dense pools. Inside each group
  it selects one `keep` image (always ranking images under `rejects/` last via
  `gate_flags.is_under_rejects`, so a rejected copy is kept only when the whole group is
  rejected), marks the rest `extra`, computes exact `min_pair_cos` (exact up to 512
  members, deterministic 512-member sample beyond) to flag chaining drift
  (`min_pair_cos < similarity_min - 1e-4`), and computes advisory pHash Hamming distances
  via `technical_scorer.POPCNT` (never used as a gate).
- **Output & fixed sets:** when groups are found, stores all grouped members in one
  `ChatImageSet` (`kind="near_duplicates"`, `part="keep"|"extra"`, 0-based `group_id`,
  monotonic group-order `rank`, inheriting `spec_query_privacy_categories` from any
  `filter_number` scope) and numbers two fixed-set filters via `analyst_refs.number_filter`:
  extras (`{"image_set": id, "image_set_part": "extra"}`) and all members
  (`{"image_set": id}`), both recorded in `[Tools used: ...]` digests. Reports vector
  coverage, missing-vector and skipped-flagged counts, what actually decided the kept image
  when the requested score is missing on some or all groups, largest group size + weakest
  pair cosine, any chaining-drift note, mixed-`aesthetic_model` warnings when
  `keep_by="aesthetic_score"`, the dataset-wide `duplicate_threshold` alternative, and up
  to 5 sample groups (4 extras each, always including a drifted group when drift occurred)
  numbered via `number_images` with `file_names`-gated labels.

## Breakdown views and `summary_line`

`backend/services/analyst_breakdown.py` implements `breakdown`, one tool with eleven views
rather than eleven tools (decision 21's batch B amendment; `by="content"` added under
[decision 23](../decisions/23-analyst-content-groups.md) and expanded under
[decision 24](../decisions/24-analyst-custom-content-groups.md) Stage 2), because small
models handle fewer tools better. It needs `numbers` only; each label or name goes under
its own privacy category so with Numbers alone it still answers with counts:

- **`subfolder`, `label`, `detection_class`, `captioned_by`, `edits`:** `subfolder` counts
  images directly in each folder; `label` and `detection_class` count distinct images, not
  rows; `captioned_by` separates `manual`, `import`, and `comfyui` from models; `edits`
  groups `processing_history` ops via `json_each`.
- **`video_frames`:** uses a `LEFT OUTER JOIN` from `Video` to `Image` so unextracted
  videos appear with `0 frames` (even on a zero-image dataset), while still counting frames
  whose video is no longer in this dataset.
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
  also appends a chat-scoped count cue when the dataset has Look For runs outside the
  current chat (`_other_look_for_count`).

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
  `source: unknown` metadata is labelled "a text comment". It never reads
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

## Tests

In `backend/tests/test_analyst_tools.py` (mechanism, filter, and the 256-combination
sentinel matrix are in [tool-registry.md](tool-registry.md) § Tests):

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
- **Stage 3 visual search (`test_search_visual_tool`):** example-only search without CLIP,
  phrase + exclude search passing `on_cpu=True` when `clip_text_on_cpu` is on,
  `filter_number` scoping with external same-dataset example vectors, top + borderline
  numbering, zero-match messaging, and validation errors.
- **Step 7 near-duplicate search (`backend/tests/test_near_duplicates.py`):** within-video
  and cross-video (`across_videos`) bucketing, chunked block-size equivalence, synthetic
  A–B–C–D chaining-drift detection and warning, all four `keep_by` modes plus mixed
  `aesthetic_model` warning, `include_flagged` semantics (skipping flagged copies while
  keeping roots active), missing/zero-norm vectors, advisory pHash distances, extras and
  all-members fixed sets (`add_label` + Undo, gallery endpoints, transitive privacy, tool
  digest), and pool-cap/validation refusals.
- **Step 8 `make_set` (`backend/tests/test_make_set.py`):** live-filter fast path vs.
  conflicting-`all_of` fixed-set fallback, Step 5 `_merge_filters` `make_set` refusal hints,
  look-for `"not"` safeguard (pure and compound `none_of`, unanswered/failed counts, and
  double-negation note), 1–3 score midrank percentile ranking, missing-score counts, mixed
  `aesthetic_model` warning, deterministic `random`, `take` / `take_percent` rounding, `per`
  folder/video/label/content_group capping and privacy gates, structured recipe rendering,
  tool digest, and single-copy `_FILTER_SCHEMA` (`sample_captions` inline `filter` removed);
  256-combination privacy matrix coverage lives in `test_analyst_tools.py` and the E2E
  journey (`[[fake:make-set]]`) in `frontend/e2e/chat-image-sets.spec.ts`.
- **Breakdown views:** `test_breakdown_counts_each_view`,
  `test_breakdown_look_for_privacy_and_filter_links`,
  `test_breakdown_scores_spread_edge_cases`,
  `test_breakdown_duplicates_groups_deleted_root_and_cross_dataset`, and
  `test_breakdown_video_frames_with_zero_images_and_unextracted_video` cover every view's
  edge cases, numbers-only output, and `summary_line` cache invalidation.
- **`get_image` and `view_images`:** per-category gating on `get_image`, and
  `test_view_images_scopes_paging_and_caps` /
  `test_render_lets_images_through_only_past_every_gate`.
