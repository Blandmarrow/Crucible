# The analyst's fixed-set tools (`make_set`, `search_visual`, `find_near_duplicates`, `solve_quota`)

**Status: living.** The four read-only analyst tools that build or combine fixed image
sets (`ChatImageSet` / `ChatImageSetMember`): boolean filter combination, ranking, and
per-group slicing (`make_set`), read-only CLIP visual search (`search_visual`),
read-only CPU near-duplicate grouping (`find_near_duplicates`), and multi-axis attribute
quota solving (`solve_quota`).
Split from [tool-catalog.md](tool-catalog.md) on 2026-12-24; see
[tool-catalog.md](tool-catalog.md) for `ToolFilter`, sampling, `breakdown`'s twelve views,
and the remaining read-only tools, [tool-registry.md](tool-registry.md) for `ContextItem`,
`render_tool_result`, and the `TOOLS` registry contract, [refs.md](refs.md) for
`ChatImageSet` storage, filter numbering, and recipe descriptions,
[content-groups.md](content-groups.md) for custom content-group algorithms, and
`docs/dev/attributes.md` for attribute axes and quota solver internals.

## Where things live

- `backend/services/analyst_tools/`: `visual_search.py` (`SearchVisualArgs`,
  `_search_visual`), `near_duplicates.py` (`FindNearDuplicatesArgs`,
  `_find_near_duplicates`), `sets.py` (`MakeSetArgs`, `_make_set`), and `planning.py`
  (`SolveQuotaArgs`, `_solve_quota`).
- `backend/services/near_duplicate_service.py`: pure-NumPy CPU pairwise CLIP cosine
  near-duplicate grouping (`find_near_duplicates`, `compute_near_duplicates_sync`,
  `phash_distance`).
- `backend/services/make_set_service.py`: read-only boolean set algebra, look-for `"not"`
  accounting, midrank percentile ranking, deterministic shuffle, and per-group capping
  (`build_make_set`, `_midrank_percentiles`, `_slice_count`).
- `backend/services/quota_solver.py`: pure-NumPy multi-axis MRV quota solver with joint
  near-duplicate grouping, augmenting-path swap repair, soft axis balancing, and incremental
  FPS diversity (`solve_and_save_quota_set`, `solve_quota_sync`; full algorithm in
  `docs/dev/attributes.md` § Multi-axis quota solver (`quota_solver.py`)).

## Combining filters and building sets (`make_set`)

Added in Decision 25 Step 8 (`backend/services/make_set_service.py`,
`analyst_tools._make_set`): one flat tool over numbered `[[filter:N]]` refs with no nesting.
Two design principles govern all three set tools: **Crucible does the set work** (the model
names filters and rules rather than copying long lists of image numbers), and **a live filter
is returned wherever one can say it, a fixed set only where none can** (so a filter stays
editable in the gallery and tracks later changes):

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
  (top-level `""` is its own folder). There is deliberately no `"per shot"` cap: on the
  measured 9,154-frame video dataset, every extracted frame was the only one from its shot,
  so a per-shot limit did nothing; capping works per near-duplicate group, folder, or video
  instead.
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
on torch-free installs. Why CLIP across the whole video rather than neighbours or pHash
alone: on 9,154 real frames already scanned by the 8-bit pHash check, CLIP ≥ 0.96 found
507 pairs across 369 groups (451 extras), of which only 171 had pHash distance ≤ 14 and
104 were more than 5 frames apart. DINO vectors were deferred until measured rather than
rejected ([decision 25](../decisions/25-analyst-tool-limits-and-near-duplicates.md) item 4
still mentions DINO, while the shipped tool compares CLIP vectors).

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

## Quota solver (`solve_quota`)

Added in M13 Phase 3 (`analyst_tools._solve_quota` → `quota_solver.solve_and_save_quota_set`):
builds a balanced, deduplicated, visually diverse fixed image set meeting multi-axis dataset
attribute quotas plus ranked backups.

- **Gating and arguments (`SolveQuotaArgs`):** requires `numbers`, `identity`, and
  `has_attributes=True` (checked once per turn in `analyst_context.build_context` so datasets
  with zero axes pay zero schema overhead). Accepts `target_total` (`1..100,000`),
  `constraints` (up to 64 `{axis, value, min_count?, max_count?, min_percent?, max_percent?}`
  entries), `balance_axes` (up to 20 axis keys for soft even-share balance), optional
  `filter_number` (`[[filter:N]]` checked via `_load_stored_filter`), `exclude_rejects`
  (default `true`), `dedupe_similarity` (`0.50..1.0`, default `0.96`), `no_dedupe`,
  `dedupe_across_videos`, `rank_by` (1–3 `{field, direction}` score columns, default
  `aesthetic_score` + `blur_score`), and `diversity_weight` (`0.0..1.0`, default `0.35`).
- **Output and fixed sets:** saves a `ChatImageSet(kind="quota_set", chat_id=ctx.chat_id)`
  holding `part="keep"` picks and up to `min(max(target_total, 200), 2_000)` `part="runner_up"`
  backups (excluding `max_count == 0` candidates), and numbers up to two `[[filter:N]]` refs
  via `analyst_refs.number_filter`: keeps (`{"image_set": id, "image_set_part": "keep"}`) and,
  when non-empty, runner-ups (`{"image_set": id, "image_set_part": "runner_up"}`). Emits
  counts, dedupe/missing-vector/missing-score/mixed-aesthetic/stale-tag notices, and
  shortfall totals under `numbers` (noting cross-axis caps or solver limits whenever
  `shortfall > 0` with `supply_groups >= min_count`), and per-constraint reports and
  `balance_summary` distributions under `identity`. When zero images are selected, no set is
  saved. See `docs/dev/attributes.md` § Multi-axis quota solver (`quota_solver.py`) for the
  algorithm and API-only child-set backfill.

## Tests

- **Stage 3 visual search (`backend/tests/test_analyst_tools.py::test_search_visual_tool`):**
  example-only search without CLIP, phrase + exclude search passing `on_cpu=True` when
  `clip_text_on_cpu` is on, `filter_number` scoping with external same-dataset example
  vectors, top + borderline numbering, zero-match messaging, and validation errors.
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
- **M13 Phase 3 `solve_quota` (`backend/tests/test_quota_solver.py`,
  `backend/tests/test_analyst_tools.py`):** multi-axis MRV, cap-aware repair swaps, Hamilton
  percent splits, soft `balance_axes`, FPS diversity, stale-tag counts, `runner_up` capping,
  immutable child-set backfill, `has_attributes` gating, and 256-combination privacy matrix
  coverage.
