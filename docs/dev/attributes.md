# Dataset attributes

First-class, dataset-scoped structured attributes (`backend/models/attributes.py`,
`backend/services/attribute_service.py`, `backend/routers/attributes.py`,
`backend/schemas/attributes.py`). A dataset defines typed enum axes (such as `camera_angle`
or `subject_type`), each with an ordered list of allowed values and an optional tagging
rubric, and images receive one or more values from those axes.

Related subsystem docs: snapshot mirroring and diff rules live in
`docs/dev/versioning/mirrors.md`, restore passes and Pass 3b reconciliation in
`docs/dev/versioning/restore.md`, gallery filter parameters in `docs/dev/image-filters.md`,
export filtering in `docs/dev/export.md`, in-place pixel rewrites in
`docs/dev/quality/scores-stale.md`, and cross-dataset move/copy in `docs/dev/image-files.md`.
How a user works with attributes and the quota solver is `docs/attributes.md`.

## Tables and schema

Added in Alembic migration `f3b8c2d9a4e1`:

| Table | Purpose |
|---|---|
| `attribute_axes` | Dataset-scoped enum axis definitions (`kind`: `"single"` or `"multi"`), unique on `(dataset_id, key)`, ordered by `(dataset_id, sort_order)`. Holds JSON `allowed_values` (`[{key, label, desc}]`), `rubric`, and `rubric_hash`. Cascades on dataset delete. |
| `image_attributes` | Per-assignment rows `(image_id, axis_id, value_key)` with `source` (`"manual"` or `"model"`), `confidence`, `model`, `rubric_hash`, `pixel_tag`, optional `tag_run_id` (no FK so deleting a run never removes curated tags), and `updated_at`. Unique on `(image_id, axis_id, value_key)`. Cascades on image or axis delete. |
| `attribute_tag_runs` | Resumable multi-axis vision tagger run state (PR 2). Cascades on dataset delete; `provider_id` and `last_job_id` use `ON DELETE SET NULL`. |
| `attribute_tag_results` | Per-image outcomes keyed by `(tag_run_id, image_id)`. Cascades on run delete; no FK on `image_id` (matching `look_for_results` and `chat_image_set_members`), not mirrored on snapshots. |

`image_attributes` carries **no `dataset_id` column** and **no ORM relationship on `Image`**
(the `ImageLabel` `MissingGreenlet`-safe pattern). Unlike global `labels`, each `axis_id`
belongs to a specific dataset, so cross-dataset moves and copies must merge axes and remap
`axis_id` rather than leaving rows untouched.

Migration `f3b8c2d9a4e1` also adds `images.pixel_tag` (`String(16)`, nullable),
`version_image_states.pixel_tag` and `version_image_states.attributes` (both nullable, no
server default), and `llm_usage.{source, job_id, plan_id}` (`source="batch_job"` and
`job_id` are written by the attribute batch tagger, caption check, and Look for;
`source="plan_job"` and `plan_id` — linking to `analyst_plans.id` from migration
`d4e9a1b7c3f2` with no FK — are written by `visual_audit_service.py` and Phase 4 plan
jobs/wakeups; `job_id` uses `ON DELETE SET NULL`).

Limits enforced by `attribute_service.py`: at most `MAX_AXES_PER_DATASET` (50) axes per
dataset, `MAX_VALUES_PER_AXIS` (64) allowed values per axis, normalized slug keys matching
`^[a-z][a-z0-9_]{0,63}$`, and reserved axis key `uncertain` refused on axis creation
(`RESERVED_AXIS_KEYS`, still permitted as an allowed value key).

## Routes

Prefix `/api/v1/datasets/{dataset_id}/attributes` (`backend/routers/attributes.py`);
all axis, assignment, and tag-run mutating routes are gated by `ensure_not_busy(dataset_id)`
(`quota-solve` and `quota-backfill` are not busy-guarded because they only read dataset state
and write an immutable `ChatImageSet`):

| Route | Purpose |
|---|---|
| `GET /axes` | List axes ordered by `(sort_order, created_at, id)` with per-value counts, `tagged_count`, `untagged_count`, `stale_count`, and dataset-level distinct `stale_image_count` (`stale_attribute_breakdown`) |
| `POST /axes` | Create an axis (201; 409 on duplicate key, 400 on invalid key/values/limit) |
| `PATCH /axes/{axis_id}` | Update `display_name`, `allowed_values`, `rubric`, or `sort_order`. Removing an in-use value returns 409 unless `prune_removed=true` (deletes those `ImageAttribute` rows and reports `pruned_assignments`) |
| `DELETE /axes/{axis_id}` | Delete an axis and its `ImageAttribute` rows (204; explicit child delete alongside the FK cascade for connections with `foreign_keys` off) |
| `GET /summary` | Dataset axes with stats, `stale_image_count`, plus an optional 2-axis cross-tab matrix when both `axis_a` and `axis_b` are supplied (400 if only one is supplied; 404 if either axis is unknown) |
| `POST /assign` | Manually assign attributes across up to `SELECT_ALL_ID_CAP` (20,000) `image_ids` for one `axis_id` via `set_values`, `add`, `remove`, or `clear` (`source="manual"`, `pixel_tag` copied from each image's current `Image.pixel_tag`) |
| `POST /verify` | Atomically mark existing attribute rows on up to `SELECT_ALL_ID_CAP` `image_ids` (all axes or one `axis_id`) verified (`source="manual"`, stamps current `pixel_tag`, clears `rubric_hash`/`confidence`/`model`/`tag_run_id`, guarded by `ensure_not_busy`) |

Image list responses (`ImageListItem.attr_summary` + `attr_stale`) fetch compact
`{axis_key: [value_keys]}` maps ordered by `(AttributeAxis.sort_order, key, value_key)` and
per-image staleness in one chunked query (`image_attributes_summary_and_stale_bulk`),
short-circuiting after one `SELECT id ... LIMIT 1` axis check on 0-axis datasets. Single-image
responses (`GET /images/{id}` and `GET /images/{id}/meta`) include per-value `source`,
`confidence`, `model`, `stale`, `stale_reason` (`"pixel_edited" | "rubric_changed" | "both" |
null`), and `updated_at`.

## Staleness rules

Staleness is a pure SQL comparison (`is_stale_attr_expr` / `is_row_stale` /
`row_stale_reason`) with zero SQL inside `utils.record_in_place` (preserving PM-013);
`stale_attribute_breakdown` counts distinct stale, pixel-edited, and rubric-changed images
starting `FROM image_attributes` (zero extra `FROM images` scans), and `attribute_validator`
invalidates cached Health reports:

1. **Pixel staleness (manual and model rows):** `Image.pixel_tag` is an opaque 16-hex token
   rotated in memory by `utils.record_in_place` whenever an image's pixels are rewritten in
   place. Every `ImageAttribute` row stores the `pixel_tag` of the pixels it was assigned on;
   `coalesce(ImageAttribute.pixel_tag, '') != coalesce(Image.pixel_tag, '')` marks the row
   stale.
2. **Rubric staleness (model rows only):** `AttributeAxis.rubric_hash` is `SHA-256[:16]` over
   canonical `(kind, allowed_values, rubric)`. Cosmetic edits to `display_name` or
   `sort_order` do not change `rubric_hash`. A row with `source == "model"` is stale when
   `coalesce(ImageAttribute.rubric_hash, '') != AttributeAxis.rubric_hash`; manual rows are
   never invalidated by rubric edits.

**Pre-migration NULL preservation (`evaluates_none()`):** `Image.pixel_tag` is nullable with a
Python default (`lambda: secrets.token_hex(8)`) so pre-migration rows need no backfill while
newly uploaded images and copy-mode derivatives receive a fresh token automatically. The
column uses `String(16).evaluates_none()` so rebuild paths that explicitly pass
`pixel_tag=row.pixel_tag` or `pixel_tag=state.pixel_tag` (cross-dataset copy, duplicate from
disk, duplicate from snapshot) write `NULL` rather than firing the Python default when the
source row's `pixel_tag` is `None` — otherwise copied tags would diverge from their `NULL`
rows and falsely read as stale.

## Cross-dataset merge, copy, duplicate, and derivatives

Because `AttributeAxis` rows are dataset-scoped, cross-dataset operations merge source axes
into the target dataset by `key` via `_merge_axes_into_target` (PM-029 multi-source safe):

- **Missing axis in target:** cloned into target with its `allowed_values`, `rubric`, and
  `rubric_hash`.
- **Same `key` and same `kind`:** missing `allowed_values` are appended up to
  `MAX_VALUES_PER_AXIS` (64), recomputing `rubric_hash`. If the combined value list exceeds
  64, the overflow values are skipped and a human-readable warning is appended to
  `attribute_conflicts`. Both `merge_and_remap_attributes_for_move` (deletes unmerged value
  rows before remapping `axis_id`) and `copy_attributes_cross_dataset` (skips unmerged value
  rows) ensure no row ever references a `value_key` undefined on the target axis.
- **Kind conflict (`single` vs. `multi`):** the conflicting axis is skipped with a warning in
  `attribute_conflicts`; move deletes those rows on the moved images so no row ever points at
  a foreign dataset's axis, and copy skips them.
- **Response surface:** `POST /images/batch/move-dataset` and `POST /images/batch/copy-dataset`
  stage attribute merges ahead of the commit/file operations and return `attribute_conflicts`.
- **Dataset duplicate (`duplicate_dataset`):** Step 2A (on-disk) clones all axes and copies
  live `image_attributes` preserving `pixel_tag` (`clone_dataset_axes_and_attributes`). Step
  2B (from snapshot) clones live axes from the source dataset and populates attributes from
  `VersionImageState.attributes` (`clone_axes_and_restore_snapshot_attributes`).
- **Same-dataset copy-mode derivatives** (`images.crop`, `image_edit_job._edit_loop` for
  upscale and LUT, `detection.crop_to_detection`, `inpaint.run_inpaint`): call
  `copy_attributes_to_derivatives`, which copies parent rows with the parent's `pixel_tag`
  onto a new `Image` born with a fresh default `Image.pixel_tag`. Attributes travel with the
  derivative and immediately surface as stale (`attr_stale=true`) until reviewed or re-tagged.

## Snapshots and restore

`VersionImageState` mirrors both `pixel_tag` and `attributes` (canonical
`{axis_key: [sorted serialized rows]}` built by `serialize_attr_row`). Both columns are
nullable with no server default so pre-Phase-3 snapshots (`attributes IS NULL`) leave live
attributes alone on restore.

- **Diff:** `attributes` is in `_DIFF_COLS` and `_DIFF_COMPARE_FIELDS` and compares
  `{axis_key: sorted_value_keys}` only (`attributes_diff_signature`), rendered via
  `attributes_summary`. `pixel_tag` is mirrored and in `_PIXEL_QUALIFIERS`, but deliberately
  not diffed (like `flag_thresholds`).
- **Restore Pass 2c:** writes `img.pixel_tag = state.pixel_tag` only when
  `state.attributes is not None`, and replaces `image_attributes` via
  `set_attributes_from_snapshot` (authoritative replace keyed on `p.img.id`, skipping
  unchanged rows and `attributes IS NULL` rows). Snapshots store no axis definitions, so
  assignments naming a deleted axis or a value removed via `prune_removed=true` cannot be
  restored: they are dropped with aggregate warnings logged by `attribute_service`, and the
  total dropped count is returned in `restore_snapshot`'s `attributes_dropped` field (which
  reaches `result_data` and `checkout_branch`).
- **Restore Pass 3b:** when a pre-Phase-3 snapshot (`state.attributes is None`) actually
  replaces pixels on disk, `_forget_unrecorded_verdict` rotates `img.pixel_tag` so the
  untouched live attributes read as stale over the restored pixels. When a content write
  fails, Pass 3b reconciles both `pre_pixel["pixel_tag"]` and `pre_attributes` back onto the
  row so attributes match the surviving pixels on disk (PM-032).

## Filters and export validation

`utils.parse_and_validate_attr_filter` validates `attr_filter` across `/images/`,
`/images/count`, `/images/ids`, `FilterSpec`, and Export: up to `MAX_ATTR_FILTER_CLAUSES`
(20) clauses of `{"axis", "op", "values"}` with `op` in `in | all | not_in | missing | present`
and up to `MAX_ATTR_FILTER_VALUES` (64) values per clause. `attr_filter_clauses` never joins
`image_attributes` onto the outer query (preventing `count(*)` double-counting on multi-valued
axes); `op="all"` uses one `GROUP BY image_id HAVING count(*) = n` subquery per clause so max
limits never approach SQLite's 1,000-node expression-tree depth cap.

**Gallery vs. Export strictness:** gallery endpoints stay lenient when an axis or value does
not exist on the dataset. Export start (`export.check_export_request`, also called by
`run_service.plan_run`) and `GET /export/preview/{dataset_id}` call
`attribute_service.validate_attr_filter_for_dataset` and reject unknown axis or value keys
with HTTP 400 so a typo or deleted axis in a `not_in` or `missing` clause cannot silently
export images meant to be excluded.

**Analyst privacy:** any stored `FilterSpec` or `ChatImageSet` referencing `attr_filter`
requires the `identity` privacy category (`analyst_refs.attached_filter_categories`,
`describe_filter_for_privacy`, `image_set_service.spec_query_privacy_categories`).

**Tests:** `backend/tests/test_attributes_survive_rebuild_paths.py` (AST guards over all
rebuild and derivative sites plus staleness, merge, 64-value cap, snapshot/restore, and
Pass 3b tests), `backend/tests/test_attributes_api_and_filters.py` (axis CRUD, rubric
hashing, assignment, cross-tab, `attr_filter` / `attr_stale`, strict export validation, and
privacy redaction), `backend/tests/test_vision_batching.py` (two-point regime classifier,
aspect-bucketed packing, contact sheets, strict OOV rejection),
`backend/tests/test_attribute_tagger.py` (eligibility, estimator, stratified calibration,
click-to-correct & disagreement matrix, incremental `axes_needed` diffing, batch modes,
`json_schema` retry, per-cell `1x1` fallback, length retry, 429 backoff, budget/error
pauses, `job_retry`, containment guard), and `backend/tests/test_llm_usage_isolation.py`
(chat vs. daily `LlmUsage` ledger isolation across `chat`, `batch_job`, and `plan_job`).

## Shared vision batching (`vision_batching.py`)

`backend/services/vision_batching.py` extracts the Phase 1 measurement harness's
(`backend/scripts/attribute_trials.py`) shared batching contract for M13 Phases 3–5:

- **Two-point regime classification (`classify_vision_regime`):** either token count below
  `MIN_MEASURED_IMAGE_TOKENS` (`32`) → `unmeasured` (`1x1`); `tok_hi <= 450` → `low_ceiling`
  (`1x1`); `px_hi <= 512` → `single_point` (`1x1`); `tok_hi / tok_512 <= 1.20` → `flat_cost`
  (`contact_sheet`); else `area_scaled` (`multi_part`). `resolve_batch_mode("auto",
  provider, model)` maps `contact_sheet` → `sheet_2x2`, `multi_part` → `multi_part`, and
  everything else to `1x1` (`sheet_3x3` is never auto-selected).
- **Packing & rendering:** `pack_batches` groups contact sheets by `aspect_bucket`
  (`landscape`, `square`, `portrait`). `build_contact_sheet` renders aspect-matched grids
  through `open_rgb` with dedicated dark header strips (`A1..C3`) strictly outside image
  pixels, closing all PIL handles in `finally`. `encode_multi_part_urls` builds `N×1`
  `512 px` payloads.
- **Prompts, schema & strict OOV rejection:** `build_prompt` builds keyed JSON prompts
  including each axis's `rubric` text; `build_json_schema` builds the plain strict schema
  used on retry; `parse_structured_response` strips inline thinking (`answer_after_thinking`)
  and markdown fences, rejects positional JSON arrays, and strictly rejects any
  out-of-vocabulary (OOV) value so freeform text never enters `image_attributes`.

## Batch vision tagger & calibration (`attribute_tagger.py`)

`backend/services/attribute_tagger.py` (`job_type = "attribute_tag"`) runs resumable
multi-axis tagging over `AttributeTagRun` and `AttributeTagResult` under
`/api/v1/datasets/{dataset_id}/attributes`:

| Route | Purpose |
|---|---|
| `GET /tag-options` | Providers with `send_images` enabled and vision-checked or unchecked models (`build_tag_option_models`); `TagOptionModelOut` exposes `vision_status` (`passed`/`unchecked`/`capped`/`failed`), `capped_by_probe`, `failed_px`, `vision_regime`, and `recommended_batch_mode` |
| `POST /tag-runs/estimate` | Unified pre-run estimator: `resolved_batch_mode`, `needs_vision_probe` (conservative `1x1` sizing until measured), `images_to_tag`, `images_already_fresh`, `per_axis_needed`, token/batch counts, daily & run budget checks |
| `GET /tag-runs` / `GET /tag-runs/{run_id}` | List or inspect tag runs with live `running` flag and `reviewed_count` |
| `POST /tag-runs` | Create and queue a `calibration` or `full` tag run (`ensure_not_busy`) |
| `POST /tag-runs/{run_id}/resume-estimate` | Pre-resume/promote estimate using the same eligibility, in-flight, and axis-drift 409 checks as `resume`: remaining candidates, batches, tokens, daily & run cap checks (`cap_already_reached`), `current_max_tokens_budget`, and `provider_warning` |
| `POST /tag-runs/{run_id}/resume` | Resume a non-running tag run (including `completed`, which retries failures and picks up new/stale images; optionally overriding `max_tokens_budget`, clearing a stored cap via `clear_tokens_budget: true` — mutually exclusive with `max_tokens_budget`, 400 if both are sent — or overriding `batch_mode`, `include_uncertain`, or `label`, otherwise preserving the previous job's `include_uncertain` and custom `label`), or promote `calibration_ready` → `full`. Refuses with 409 if any axis in `axes_snapshot` was deleted or its `rubric_hash` changed since the run started |
| `GET /tag-runs/{run_id}/calibration` | Return calibration items and the computed per-axis disagreement matrix (single-axis confusion + multi-axis TP/FP/FN) |
| `POST /tag-runs/{run_id}/calibration/correct` | Validate and store click-to-correct `human_corrected` values, optionally writing `source="manual"` rows onto `image_attributes`, and return the refreshed matrix |
| `DELETE /tag-runs/{run_id}` | Delete a non-running tag run and its `AttributeTagResult` rows (409 while in-flight; never deletes curated `image_attributes`) |

Key rules:

- **Eligibility:** gated on `provider_sends_images` and vision checks, never `logprobs_ok` /
  `caption_check.check_eligible`. Start and resume accept unchecked models via
  `model_probes.check_vision_start_eligible` / `model_probes.vision_hard_eligibility_error`
  (wrapped by `attribute_tagger.hard_eligibility_error`, refusing only `send_images=False`,
  stored vision failures, or `capped_by_probe` with 409). At job Step 0,
  `model_probes.ensure_vision_run_step0` auto-probes unchecked models (settling inconclusive
  probes as `paused_error` so resume continues the same run, and definitive failures or caps
  as `failed`); the strict `vision_verdict is True` check runs after Step 0 and before each
  wave (which can hold several batches).
- **Incremental `axes_needed` diffing:** skips axes already covered by a fresh manual row
  (matching `pixel_tag`, unless `overwrite_manual=true`) or a fresh model row (matching
  `pixel_tag` and `rubric_hash`, unless `overwrite_fresh=true`), including explicit fresh
  empty `[]` evaluations on `multi` axes **only when the image currently has zero live
  `image_attributes` rows on that axis** (tracked via `_pixel_tag` in `AttributeTagResult`,
  stamped on calibration corrections only when `apply_to_image=true` and stripped from
  public responses), and packs batches by `axes_needed` signature so adding a new axis never
  re-tags existing ones. On resume, images with a prior `failed` result are packed in a
  second tier strictly after untried images (and calibration resumes sample untried images
  first) so persistent per-image failures never block untried images.
- **Stratified calibration sampler (`select_calibration_sample`):** deterministic cascade:
  CLIP farthest-point sampling (`clip_fps`) → video timeline stratification
  (`video_timeline`) → hash + aspect/subfolder bucketing (`hash_aspect`).
- **Execution, image sizing & retry contract:** `resolve_image_sizing(provider, resolved_arm, image_px)` lets `1×1` mode, `1×1` per-cell fallback, and 1-image tail batches use `provider.max_image_px` directly (Decision 28), while multi-image modes keep `512 px` (`4×1`) / `1024 px` (`2×2`/`3×3`) defaults clamped by `provider.max_image_px`; optional per-run `image_px` (`>= 128`, clamped to `max_image_px`, persisted in `BackgroundJob.config["image_px"]` across resume/promote) overrides either. Re-reads live `Image` (`file_path`, `pixel_tag`) and `AttributeTagResult` right before each batch so moved/deleted/already-tagged images are never billed; sends `thinking=off` by default, retrying an HTTP `400`/`422` immediately without the thinking-off fields and keeping them off for the rest of the job only once that plain retry succeeds; `prompt`-only keyed JSON by default, initial and `RETRY_CAP_FACTOR = 4` length-retry caps clamped to `cfg.max_tokens` (`self.ceiling`), automatic `json_schema` retry on parse/OOV/missing-cell errors, per-cell `1×1` fallback (`used_fallback=true`) for parse/OOV/missing-cell failures, encoding errors, or HTTP `400`/`413`/`422` rejections (skipped on server/network errors — 5xx, timeout, connection error, or exhausted 429 retries — so batch failures do not fan out into `N` extra calls), bounded HTTP `429` exponential backoff lowering job-local wave concurrency down to floor `1`, `contained_path` gate before pixels leave the machine, and conditional `pixel_tag` guard before writing `image_attributes`.
- **Pausing, reconciliation, config key & `job_retry`:** `BackgroundJob.config` carries
  `"tag_run_id"` (never `"run_id"`) and optional `"image_px"`. Hitting `max_tokens_budget`, the owning plan's
  `AnalystPlan.max_tokens_budget` (when run inside a plan), or (on billed providers only)
  `analyst_daily_budget_tokens` pauses cleanly as `paused_budget`; fatal auth errors,
  server shutdown (`job_queue.interrupted_by_stop`), or `MAX_CONSECUTIVE_ERRORS` (5) pause
  as `paused_error` while keeping committed progress. Cancelling a pending job
  (`routers/jobs.py`), early worker failures (`job_queue._after_terminal`), and startup
  recovery (`main.py::_reconcile_interrupted_tag_runs`) settle stranded
  `running`/`calibrating` runs cleanly (`settle_after_job` ignores stale jobs whose id is
  not `run.last_job_id`). Registered in `job_retry._HANDLERS` as `"attribute_tag"`, which
  passes `allow_promote=False` and refuses (409) retrying an older `calibration` job once
  the run is `calibration_ready` or `full`.
- **Unified `LlmUsage` ledger:** records `LlmUsage` via `chat_runner.record_llm_usage(...,
  source="batch_job", job_id=job_id)` for standalone runs — or `source="plan_job",
  plan_id=plan_id` when owned by an `AnalystPlan` — whenever a reply arrives or a sent
  non-4xx request fails on a billed provider (a refused 4xx call, or a failed call on a
  free provider, writes no row; shared with `look_for` and `caption_check`).
  `chat_runner.billed_used(chat_id=...)` scopes interactive chat budgets to
  `LlmUsage.source == "chat"`, while `billed_used()` (daily budget) sums all billed sources.

## Multi-axis quota solver (`quota_solver.py`)

`backend/services/quota_solver.py` solves balanced, deduplicated, visually diverse subsets
using pure Python + NumPy (zero `scipy`; measured on CPU at ~78 ms for 200 picks and
~321 ms for 1,000 picks over 10,000 images with 768-d CLIP vectors using contiguous BLAS
`vec_mat @ vec_mat[idx]` and in-place `np.maximum`) and saves immutable
`ChatImageSet(kind="quota_set")` rows:

- **Nullable `chat_image_sets.chat_id` (migration `a7c9e2b4d6f8`):** chat-owned sets keep
  `chat_id` and cascade when their chat is deleted; standalone sets solved from the
  **Health → Attributes** UI set `chat_id = NULL` and cascade on dataset delete. Its
  `downgrade()` deletes `chat_image_set_members` and `chat_image_sets` where `chat_id IS NULL`
  before restoring `NOT NULL`.
- **Reused primitives & validation:** optional `scope_spec` is strictly validated through
  `FilterSpec.model_validate` (raising `ValueError`/HTTP 400 on unknown keys or `dataset_id`)
  and evaluated via `make_set_service._eval_spec_ids`; 1–3 `rank_by` quality percentiles use
  `make_set_service._midrank_percentiles` (missing scores take a `0.25` fallback rather than
  dropping scarce-bucket candidates); CLIP near-duplicate grouping reuses
  `near_duplicate_service.compute_near_duplicates_sync` (over its `MAX_POOL_SIZE = 25_000`
  pairwise ceiling, `_load_solver_pool` rewrites the error with quota-solver guidance:
  disabling dedupe via `dedupe_similarity=null`/`no_dedupe=true`, setting
  `dedupe_across_videos=false`, or narrowing the scope).
- **Percent splits, cap-aware MRV + repair swap, soft balance, and FPS diversity (`solve_quota_sync`):**
  - `min_percent` values on a `single`-choice axis are apportioned via largest-remainder
    (Hamilton) rounding so exact splits never exceed `target_total` (still refusing infeasible
    sums `> target_total` or `min_count > max_count`).
  - Constraint supply is counted in distinct `dup_group_id`s, and picking an image blocks all
    other members of its group (`<= 1` per group). Phase A satisfies hard `min_count` deficits
    using cap-aware MRV (effective slack under active caps, prioritizing forced/tight buckets
    and penalizing candidates that consume cap room needed by other unmet quotas), blended
    with vectorized incremental FPS diversity (`sims = vec_mat @ vec_mat[idx]; np.maximum(max_sim, sims, out=max_sim)`).
  - If hard deficits remain after Phase A, a bounded signature-based augmenting-path BFS
    repair pass (up to 4 hops) swaps picks to resolve cross-axis cap deadlocks while
    protecting `preselected_indices` and rebuilding availability and `max_sim`. Any remaining
    shortfall with `supply_groups >= min_count` is reported as blocked by cross-axis caps or
    solver limits rather than lacking single-axis supply.
  - Phase B1 treats `balance_axes` as soft even-share targets (Hamilton integer targets per
    axis over values not hard-capped at `max_count == 0`, clamped by hard `max_count`,
    prioritizing tight buckets then largest deficit) filled before Phase B2 pure
    quality/diversity fill.
  - Phase C stores selected images as `part="keep"` and up to
    `min(max(target_total, 200), 2_000)` deduplicated backups as `part="runner_up"`,
    excluding candidates matching any constraint with `max_count == 0`, reusing the
    maintained `max_sim` array directly with neutral `0.5` diversity for missing-vector
    candidates (matching `_score_pool`).
- **Stale-tag reporting:** `_load_solver_pool` checks `attribute_service.is_row_stale` on
  solved axes and returns `stale_candidate_count` and `stale_selected_count` on
  `QuotaSolveOut` / `QuotaSolveResult` (stale tags still participate so rubric edits do not
  empty sets, while `QuotaSolverModal` and Analyst `solve_quota` warn when either count is
  non-zero).
- **Immutable child-set backfill (`backfill_quota_set`):** exposed via
  `POST /quota-backfill` and called by Plan-and-Run's `backfill_quota` step
  (`docs/dev/analyst/plan-and-run.md`; no standalone UI page or chat tool yet). Dropping
  audited images never mutates the parent `ChatImageSet`; it creates a new child
  `ChatImageSet(kind="quota_set")` carrying `parent_set_id` and cumulative
  `dropped_image_ids`, excludes the entire near-duplicate group of dropped images
  (`exclude_dup_groups_of`) so twins cannot re-enter, unconditionally preserves surviving
  keeps (`include_image_ids` + protected `preselected_indices`) even if they were re-tagged
  or no longer match the original scope, and refills open deficits from remaining candidates.
- **Routes:** `POST /datasets/{id}/attributes/quota-solve`,
  `POST /datasets/{id}/attributes/quota-backfill`, and
  `POST /datasets/{id}/image-sets/{set_id}/save-as-label` (in `backend/routers/chats.py`,
  reusing `label_service`).

## Analyst integration and frontend UI

- **Analyst tools & guides:** `breakdown(by="attributes")` (unfiltered + `filter_number`),
  compact `ToolFilter.attributes` + `attr_stale` (resolved to canonical `attr_filter` and
  merged in `_merge_filters`), per-image attributes under `identity` in `get_image`,
  `solve_quota` gated on `has_attributes=True` (checked once per turn in
  `analyst_context.build_context` and passed through `chat_runner`), and workflow guide
  `get_guide("attributes")` (`action=None`, `needs={"numbers", "identity"}`, `<= 1,500`
  chars, cross-referencing `get_guide("plan")` / `propose_plan` `create_axes` &
  `tag_attributes` when `PLAN_DRAFTING_ENABLED` is true) after fixing `analyst_guides.py`'s
  non-action `privacy` propagation seam; `VisionCheck` and provider saves also invalidate
  `["attributes"]` so `BatchTaggerModal`'s `tag-options` stay fresh.
- **Frontend:** `HealthPage` uses 3 underline `.tabs` (**Findings** | **Attributes** |
  **Content Groups**, persisted per dataset in `sessionStorage` `health-tab-${datasetId}`,
  migrating legacy `"health"` → `"findings"`). `AttributesTab.tsx` organizes into 3
  collapsible bounded panels: **Structured Axes** (`Ask Analyst`, search,
  `All axes | Single-value | Multi-value | Has stale`, `Cards | Compact table` toggle,
  clickable stale counts opening `BatchTaggerModal` pre-scoped to stale images on that axis
  with **Clear scope**, `AxisEditorModal` with `keyTouched` and `prune_removed` 409 panel),
  **2D Cross-Axis Coverage Matrix** (sticky row/col headers, **Swap**, **Quota target
  shading**, **Shortfalls only**, Gallery click-through), and **Batch Tag & Calibration
  History** (pinning active and attention runs and always showing the 5 newest completed runs
  above **Show all**, `BatchTaggerModal` with pre-scoped stale re-tag support,
  `CalibrationReviewModal`, `ResumeTagRunModal`, `QuotaSolverModal`). `GalleryPage` adds
  `AttributesFilterPopover`, removable `attr-filter-chip-*`, amber `gallery-attr-stale-chip`
  (staying visible at `Stale (0)` while `attrStale === true`), `SetScopePill` (with
  `Keep / Runner-ups` switcher, **Save as Label**, **Export this Set**), and `ImageCard`
  `.attr-tag` + `card-attr-stale-dot` (all 0-axis hidden); `ImageDetailPage` renders
  `AttributesPanel` with coverage/provenance header, `stale_reason` callout + **Mark
  verified** / per-axis **Verify**, and value buttons (single-choice sets `Manual` and clears
  stale, or clears the active value; multi-choice adds/removes only that value as `Manual`
  while other values keep `AI` provenance and stale state until verified); `SelectionToolbar`
  adds `AttributesBulkModal` + `attribute_conflicts` warnings; `ExportPage` supports
  `attr_filter`, `attr_stale`, and `usePaneExportSet`; `VisionCheck` shows `vision_regime`
  and `recommended_batch_mode`.
- **Tests:** `backend/tests/test_quota_solver.py`, `backend/tests/test_pass_b_endpoints.py`,
  `backend/tests/test_analyst_tools.py` (256-combination privacy matrix; see
  `docs/dev/analyst/tool-registry.md`), `backend/tests/test_analyst_guides.py`,
  `frontend/e2e/attributes.spec.ts`, and `frontend/e2e/ui-placement-pass-b.spec.ts`.
