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
server default), and `llm_usage.{source, job_id, plan_id}` (schema groundwork for PR 2's
unified billing and chat-budget scoping; `job_id` uses `ON DELETE SET NULL`).

Limits enforced by `attribute_service.py`: at most `MAX_AXES_PER_DATASET` (50) axes per
dataset, `MAX_VALUES_PER_AXIS` (64) allowed values per axis, normalized slug keys matching
`^[a-z][a-z0-9_]{0,63}$`.

## Routes

Prefix `/api/v1/datasets/{dataset_id}/attributes` (`backend/routers/attributes.py`),
all mutating routes gated by `ensure_not_busy(dataset_id)`:

| Route | Purpose |
|---|---|
| `GET /axes` | List axes ordered by `(sort_order, created_at, id)` with per-value counts, `tagged_count`, `untagged_count`, and `stale_count` |
| `POST /axes` | Create an axis (201; 409 on duplicate key, 400 on invalid key/values/limit) |
| `PATCH /axes/{axis_id}` | Update `display_name`, `allowed_values`, `rubric`, or `sort_order`. Removing an in-use value returns 409 unless `prune_removed=true` (deletes those `ImageAttribute` rows and reports `pruned_assignments`) |
| `DELETE /axes/{axis_id}` | Delete an axis and its `ImageAttribute` rows (204; explicit child delete alongside the FK cascade for connections with `foreign_keys` off) |
| `GET /summary` | Dataset axes with stats, plus an optional 2-axis cross-tab matrix when both `axis_a` and `axis_b` are supplied (400 if only one is supplied; 404 if either axis is unknown) |
| `POST /assign` | Manually assign attributes across up to `SELECT_ALL_ID_CAP` (20,000) `image_ids` for one `axis_id` via `set_values`, `add`, `remove`, or `clear` (`source="manual"`, `pixel_tag` copied from each image's current `Image.pixel_tag`) |

Image list responses (`ImageListItem.attr_summary`) include compact `{axis_key: [value_keys]}`
maps fetched in one chunked query (`image_attributes_summary_bulk`), short-circuiting after
one lightweight `SELECT id ... LIMIT 1` existence check on datasets with zero axes.
Single-image detail responses (`GET /images/{id}` and `GET /images/{id}/meta`) include
`attributes` with per-value `source`, `confidence`, `model`, `stale`, and `updated_at`.

## Staleness rules

Staleness is a pure SQL comparison (`is_stale_attr_expr` / `is_row_stale`) with zero SQL
inside `utils.record_in_place` (preserving PM-013):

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
Pass 3b tests) and `backend/tests/test_attributes_api_and_filters.py` (axis CRUD, rubric
hashing, assignment, cross-tab, `attr_filter` / `attr_stale`, strict export validation, and
privacy redaction).
