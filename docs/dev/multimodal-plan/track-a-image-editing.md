# Phase 0 & Track A Implementation Plan — Image Editing Models

**Status: transient planning specification (2027-01-02; implementation-ready design).**  
**Scope:** Phase 0 (Still-Image Exports for Video LoRAs) and Track A / Phase 1 (Image Editing Models: `Qwen-Image-Edit`, `FLUX Kontext` / `FLUX.2`, `Ideogram 4.6 Dev`, `MOSS-Image` Base/SFT + Edit/Control LoRAs).

---

## 1. Phase 0 — Still-Image Exports for Video LoRAs (PRs 0A–0B)

Phase 0 delivers immediate value on existing curated image datasets with **zero database migrations**.

### 1.1 Declarative Profile Foundation (`profile_service`)
- **Storage layout:** Ship built-in YAML files inside `backend/resources/` under a new `profiles/` subfolder (e.g., `wan_2_2_still.yaml`, `hunyuan_video_1_5_still.yaml` in Phase 0; edit/video profiles added in Phases 1–3) alongside optional user overrides in `{settings.data_dir}/profiles/*.yaml`.
- **Pydantic contract (new `profiles` schema under `backend/schemas/`):**
  - `TargetModelProfile`: `schema_version: Literal[1]`, `id: str`, `display_name: str`, `modality: Literal["image", "image_edit", "video", "audio_video"]`, `family: str`, `is_builtin: bool`.
  - `GeometrySpec`: `spatial_multiple: int = 16` (`32` for Qwen-Image/MiniMax-H3, `16`/`32` ref/out split for Ideogram), `min_side: int | None`, `max_side: int | None`, `max_area: int | None`, `max_aspect_ratio: float | None`.
  - `CaptionSpec`: `default_role: str`, `token_limit: int`, `format_kind: Literal["prose", "tags", "ideogram_json", "moss_layout_json"]`, `ban_weight_syntax: bool = False`, `preserve_quoted_newlines: bool = False`.
  - `ExportTemplateSpec`: `supported_trainers: list[str]`, `default_layout: str`, `requires_stem_folders: bool = False`.
- **Service (`profile_service` in `backend/services/`):** Torch-free, YAML-parsed via `yaml.safe_load` (`PyYAML>=6.0` is already in `backend/requirements-ci.txt`), validates override filenames with `utils.within_datasets_dir`-style containment inside `{data_dir}/profiles/`, exposes `GET /api/v1/profiles` and `GET /api/v1/profiles/{profile_id}`.

### 1.2 Phase 0 Export Integration (`export_service.py`, `ExportPage.tsx`)
- **Preflight advisories in `preview_export`:** Accept optional `target_profile_id: str | None` on `GET /api/v1/export/preview/{dataset_id}` and export POST bodies (`KohyaExportRequest`, `AIToolkitExportRequest`, `PlainExportRequest` in `backend/routers/export.py`). Compute non-blocking counts of exported images violating `spatial_multiple`, `max_area`, or `CaptionSpec.token_limit`.
- **Starter config emission (opt-in `emit_trainer_config: Literal["none", "aitoolkit", "musubi_tuner"] = "none"`):** Renders inspectable starter YAML/TOML from templates in `backend/resources/` (`export_templates/`) into `{output_dir}/train_config.example.{yaml|toml}` via `_write_file_resilient`, using `DatasetExport.config_json` to record `target_profile_id`.
- **Upstream verification note:** Exact 1-frame dataset keys for `ai-toolkit` (`num_frames: 1` / image-dataset block) and `musubi-tuner` (`[[datasets]]` TOML keys) MUST be checked against live upstream repos at PR 0B implementation time before locking template defaults.

---

## 2. Track A — Data Model, Migrations & `VersionImageState` Mirrors

### 2.1 Schema Additions (`backend/models/`)
1. **`Dataset` (`backend/models/dataset.py`):**
   - `workflow_mode: Mapped[str]` (`String(16)`, `nullable=False`, `server_default="auto"` — `"auto" | "images" | "edit" | "video" | "hybrid"`). Pure-image datasets stay `"auto"` (renders identically to today when `control_count == 0` and `video_count == 0`).
   - `target_profile_id: Mapped[str | None]` (`String(64)`, `nullable=True`, soft ID — no FK so custom/removed profiles never break DB loads).
   - `control_count: Mapped[int]` (`Integer`, `nullable=False`, `server_default="0"` — refreshed by `refresh_stats` alongside `image_count` and `video_count`).
2. **`Image` (`backend/models/image.py`):**
   - `item_role: Mapped[str]` (`String(16)`, `nullable=False`, `server_default="target"` — `"target" | "control"`).
   - `caption_role: Mapped[str]` (`String(32)`, `nullable=False`, `server_default="description"` — active role currently materialized in `Image.caption_text`).
   - Composite index consideration: Evaluate `Index("ix_images_dataset_role", "dataset_id", "item_role")` carefully against `backend/tests/test_image_sort_plan.py` and `backend/tests/test_stats_plan.py` — SQLite runs without `ANALYZE`, so a 2-column `(dataset_id, item_role)` equality index could lure score sorts or subfolder scans away from `ix_images_dataset_aesthetic` / `ix_images_dataset_subfolder` and trigger a `TEMP B-TREE` sort (PM-036); omit it if query-plan guards fail, relying on `ix_images_dataset_id` + residual `item_role` filter.
3. **New table `conditioning_attachments` (new ORM module in `backend/models/`):**
   - `id: Mapped[int]` (Integer PK, autoincrement).
   - `target_image_id: Mapped[str]` (`String(36)`, FK `images.id` `ondelete="CASCADE"`, `nullable=False`, `index=True`).
   - `source_image_id: Mapped[str]` (`String(36)`, FK `images.id` `ondelete="CASCADE"`, `nullable=False`, `index=True`).
   - `slot_index: Mapped[int]` (`Integer`, `nullable=False`, 1-based `1..N`).
   - `role: Mapped[str]` (`String(32)`, `nullable=False`, `server_default="control"` — `"edit_source" | "control" | "reference" | "style_ref" | "structural"`).
   - `alignment_mode: Mapped[str]` (`String(24)`, `nullable=False`, `server_default="pixel_aligned"` — `"pixel_aligned" | "free_reference"`).
   - `created_at: Mapped[datetime]` (`DateTime`, default `utcnow`).
   - Constraints: `UniqueConstraint("target_image_id", "slot_index", name="uq_cond_target_slot")`, `CheckConstraint("target_image_id != source_image_id", name="ck_cond_no_self_loop")`.
   - **Deliberately NO `dataset_id` column** and **NO ORM relationships on `Image`** (mirrors `ImageLabel` and `ImageAttribute` so `batch_move_dataset` never breaks on denormalized `dataset_id` and async sessions never hit `MissingGreenlet`).
   - **Same-dataset invariant:** Every write path guarantees `target.dataset_id == source.dataset_id` (verified by a helper in the attachments service). Multi-turn edit chains (`A -> B -> C`) work automatically because `B` is an `Image` with `item_role="target"` and simultaneously `source_image_id` in `C`'s slot 1.
4. **New table `image_captions` (in `backend/models/`):**
   - `id: Mapped[int]` (Integer PK, autoincrement).
   - `image_id: Mapped[str]` (`String(36)`, FK `images.id` `ondelete="CASCADE"`, `nullable=False`, `index=True`).
   - `role: Mapped[str]` (`String(32)`, `nullable=False` — `"description" | "edit_instruction" | "motion_audio" | "structured_json"`).
   - `caption_text: Mapped[str]` (`Text`, `nullable=False`, `server_default=""`).
   - `caption_style: Mapped[str]` (`String(32)`, `nullable=False`, `server_default=""`).
   - `captioned_by: Mapped[str]` (`String(128)`, `nullable=False`, `server_default=""`).
   - `captioned_at: Mapped[datetime | None]` (`DateTime`, `nullable=True`).
   - `caption_hash: Mapped[str | None]` (`String(16)`, `nullable=True`).
   - `caption_token_count: Mapped[int | None]` (`Integer`, `nullable=True`).
   - Constraints: `UniqueConstraint("image_id", "role", name="uq_image_caption_role")`.
   - **Sync rule:** Every write to `image_captions` for the image's active `caption_role` assigns `img.caption_text = text` via ORM (firing `_sync_token_count`; `backend/tests/test_caption_match.py` forbids Core `update(Image)` on `caption_text`, so dataset-wide active `caption_role` switches must iterate ORM rows in chunks), and every legacy write to `Image.caption_text` upserts the matching `(img.id, img.caption_role)` row in `image_captions` via a centralized helper.

### 2.2 `VersionImageState` Mirrors & Rebuild Paths (`backend/models/versioning.py`, `backend/services/version_service.py`)
- **Column mirrors on `VersionImageState`:**
  - `item_role: Mapped[str]` (`String(16)`, `nullable=False`, `server_default="target"`). Added to `_DIFF_COLS`, `_LIVE_DIFF_COLS`, and `_DIFF_COMPARE_FIELDS`.
  - `caption_role: Mapped[str]` (`String(32)`, `nullable=False`, `server_default="description"`). Added to `_DIFF_COLS`, `_LIVE_DIFF_COLS`, and `_DIFF_COMPARE_FIELDS`.
- **Join mirrors on `VersionImageState` (following `detections` and `attributes` pattern):**
  - `conditioning_attachments: Mapped[list | None]` (`JSON`, `nullable=True`, `server_default=None`) — `NULL` means pre-migration "not recorded" (left untouched on restore); `[]` means zero slots. Stores sorted canonical dicts `[{"slot_index", "source_image_id", "role", "alignment_mode"}]` with **no FK**. Added to `_DIFF_COLS` / `_DIFF_COMPARE_FIELDS` (not `_HEAVY_DIFF_FIELDS`), with `diff_version_to_live` fetching live attachments alongside labels/attributes.
  - `caption_variants: Mapped[dict | None]` (`JSON`, `nullable=True`, `server_default=None`) — `NULL` = pre-migration; `{}` = none; else `{role: {"text", "style", "by", "at"}}` excluding or complementing `caption_text`. Added to `_DIFF_COLS` / `_DIFF_COMPARE_FIELDS` and fetched in `diff_version_to_live`.
- **4-Pass Restore Integration (`version_service.py`):**
  - **Pass 0 / 0b:** Capture `pre_attachments` and `pre_caption_variants` alongside `pre_dets` and `pre_attrs`. Note: if a control `Image` was moved to another dataset (`fork_new_id` assigned in Pass 0b), maintain `restored_id_map: dict[old_image_id, final_image_id]` so `conditioning_attachments.source_image_id` remaps cleanly onto the restored/forked control ID, and drops any slot whose `source_image_id` is absent from `live_image_ids_after_pass2` (logging a restore warning rather than raising `IntegrityError`).
  - **Pass 2a (Extras `"remove"`):** Explicitly chunk-delete `conditioning_attachments` (matching either `target_image_id` or `source_image_id` in `extra_ids`) and `image_captions` before `db.delete(extra_img)`.
  - **Pass 2c:** Apply `item_role`, `caption_role`, `conditioning_attachments` (after all recreated/forked `Image` rows are flushed!), and `caption_variants`.
  - **Pass 3b (Failure reconcile):** If `needed_content and not p.content_written`, restore `pre_attachments` and `pre_caption_variants` alongside `pre_detections` and `pre_attributes`.
- **Rebuild & Cross-Dataset Paths:**
  - `batch_copy_dataset` & `batch_move_dataset` (`backend/routers/images.py`): Accept optional `include_linked_controls: bool = False`. When `True`, expand selection to include attached `source_image_id` controls from the same source dataset (preserving `licenses.materialize_by_source`). Remap `conditioning_attachments` via `id_map` when both `target` and `source` cross together; strip dangling attachments where only one side crossed and return `detached_links_count` in the response summary; copy `image_captions` rows (`copy_captions_cross_dataset`).
  - `duplicate_dataset` (`backend/services/dataset_service.py`): Step 2A (`on-disk`) copies `item_role`, `caption_role`, `image_captions`, and remaps `conditioning_attachments` via `image_id_map`; Step 2B (`snapshot`) restores `item_role`, `caption_role`, `caption_variants`, and `conditioning_attachments` (remapped through `image_id_map`) from `VersionImageState`.
  - **Structural CI guards:** Update `backend/tests/test_video_lineage_mirrors.py` to assert `item_role`/`caption_role` mirroring, and add AST/schema tests modeled on `backend/tests/test_attributes_survive_rebuild_paths.py` (`test_attachments_survive_rebuild_paths`, `test_caption_variants_snapshot`).

### 2.3 Alembic Migration Strategy
- Single additive migration chained from current head (`d7f3b9a1e6c2` — verify `alembic heads` at kickoff):
  1. `datasets` (`workflow_mode`, `target_profile_id`, `control_count`),
  2. `images` (`item_role`, `caption_role`, `ix_images_dataset_role`),
  3. `version_image_states` (`item_role`, `caption_role`, `conditioning_attachments`, `caption_variants`),
  4. `conditioning_attachments` + `image_captions`.
- Run `python scripts/check_migrations.py` and keep pre-migration DB backups (`db_maintenance.py`) intact.

---

## 3. Track A — Subsystem Changes & New APIs

### 3.1 Conditioning Attachment & Edit-Pair APIs (new `conditioning` router + service)
- `GET /api/v1/images/{image_id}/attachments` → target's ordered `slots` (`[{slot_index, source_image_id, source_filename, thumbnail_url, width, height, role, alignment_mode, format}]`) + `used_by_targets` (reverse links so UI warns before editing/deleting a shared control!).
- `PUT /api/v1/images/{image_id}/attachments` (`ensure_not_busy`): atomic replace of target's ordered slot list (`slot_index >= 1`, `role`, `alignment_mode`); enforces `target.dataset_id == source.dataset_id`, prevents self-loops and direct cycles in `edit_source` chains, bumps `target.updated_at` so `_image_validator_stmt` invalidates Stats/Health caches, and refreshes `Dataset.control_count`. Deleting a control `Image` (which cascades `conditioning_attachments`) should warn via `used_by_targets` in UI delete confirmations and refresh `Dataset.control_count` in `backend/services/image_delete.py`.
- `POST /api/v1/datasets/{dataset_id}/pairs/auto-link`: pairs existing files in `{dataset}` by filename suffix/prefix rules (e.g. `_ctrl`, `_1`, subfolder `controls/` matching `targets/`) with dry-run preview before committing.
- `GET /api/v1/images/{image_id}/pair-diff` (on-demand CPU analysis): computes pixel-diff summary (`unchanged_pct`, `mean_delta`, optional mask-excluded background delta using `Detection` polygons via `backend/ml/mask_utils.py`, and PNG heatmap preview) on default executor (no GPU needed).

### 3.2 Gallery Filtering, Stats & Quota Solver (`image_filters.py`, `dataset_service.py`, `quota_solver.py`)
- **`ImageFilterParams` (`backend/schemas/image.py`) & `backend/services/image_filters.py`:**
  - Add `item_role: Literal["target", "control", "all"] = "target"` (default `"target"` preserves every pure-image endpoint, count, and Gallery view untouched!).
  - Add `pair_filter: Literal["any_pair", "has_controls", "unpaired", "incomplete_slots", "aligned_mismatch"] | None = None`, `slot_count_min: int | None`, `slot_count_max: int | None`, `caption_role: str | None`.
  - Implement all pair filters as correlated `EXISTS` / scalar subqueries on `conditioning_attachments` (never joining outer `Image` rows), preserving `_ROWID` tie-breakers and `backend/tests/test_image_sort_plan.py`.
- **`Stats` & `Health` Index Pins (`backend/services/dataset_service.py`, `backend/services/health_service.py`):**
  - Inside `_stats_scan`, scope the existing 6 `/stats` queries and `/score-values` to `Image.item_role == "target"` (or expose `control_count` separately via `_image_validator_stmt` / dataset row). `EXPLAIN QUERY PLAN` still enters `images INDEXED BY ix_images_dataset_id` first, keeping `backend/tests/test_stats_plan.py` satisfied.
- **`QuotaSolver` (`backend/services/quota_solver.py`):**
  - `_load_solver_pool` filters to `item_role == "target"` by default so control assets never consume target quota slots.

### 3.3 Linked Spatial Editing (`images.py`, `image_edit_job.py`, `detection.py`)
- Add `apply_to_linked_controls: bool = False` to:
  - `POST /api/v1/images/{id}/crop`, `POST /api/v1/images/batch/crop`, `POST /api/v1/images/{id}/resize`, `POST /api/v1/images/batch/resize` (`backend/routers/images.py`),
  - `EditSpec` / `UpscaleRunRequest` (`backend/schemas/upscale.py`) / `LutRunRequest` (`backend/schemas/lut.py`) (`backend/services/image_edit_job.py`, `backend/services/upscale_job.py`, `backend/routers/lut.py`),
  - `POST /api/v1/detection/crop` (`backend/routers/detection.py`).
- **Execution rules (preserving PM-013, `record_in_place`, and shared-control safety):**
  1. Resolve `pixel_aligned` attachments (`alignment_mode == "pixel_aligned"`) for each target; skip `free_reference` slots so aspect-independent style/subject refs are never cropped/distorted.
  2. **Shared-control guard:** If a `pixel_aligned` control is attached to `> 1` target (e.g. shared base image in an edit chain or multi-target batch), refuse in-place overwrite unless the caller specifies `fork_shared_controls=True` (copy-on-edit creates a dedicated control `Image` row and rebinds `conditioning_attachments.source_image_id`), preventing silent desync of sibling targets.
  3. **Atomic stage-flush-swap-commit:** Gate both target and control paths with `contained_path(..., settings.datasets_dir)`, call `version_service.protect_file_before_overwrite` + `commit()` for all affected files, write temp siblings (`temp_sibling`), call `utils.record_in_place` on every mutated `Image` row (updating `processing_history`, `scores_stale`, `caption_match_hash`, `pixel_tag`, and `clear_embeddings`), `flush()`, execute `replace_retrying` for each file, then `commit()` and recut thumbnails in the post-commit epilogue.
  4. In `copy` mode (`replace=False`), copy attached `conditioning_attachments` onto the newly created derivative `Image` (linking either the forked transformed `pixel_aligned` control copy or the existing `free_reference` source).

### 3.4 Multi-Image VLM Captioning, Verification & Structured Formatters
- **Multi-image VLM interface (`backend/ml/openai_compat_captioner.py`, `backend/ml/ollama_captioner.py`):**
  - Extend `caption_image` (or add `caption_image_pair`) to accept `image_paths: list[Path]` (`[control_1..N, target]`), preserving `open_rgb` / `preprocess_for_caption` (`LANCZOS`, `Image.close()` before network/GPU call) and `provider_sends_images()`.
  - Label each image part cleanly (`Control 1`, `Control 2`, `Target`) with edit-delta prompt templates (`caption_role="edit_instruction"`).
  - Local 1-image models (`florence2`, `paligemma2`, `joycaption`, `wd14`) reject multi-image `edit_instruction` jobs cleanly at `POST /api/v1/captioning/run` with HTTP 422 unless future multi-image local adapters are explicitly added.
- **Pair-aware `Check captions` (`backend/services/caption_check.py`, `backend/services/yes_no_image.py`):**
  - When `caption_role == "edit_instruction"` (or item has `conditioning_attachments`), send `[control_1..N, target]` + instruction in `ImageAsker` (`backend/services/yes_no_image.py`, keeping single-image `look_for_service.py` callers unchanged; counting measured multi-image tokens via `vision_probe` + `OpenAIProvider.max_image_px` clamp), checking both whether the instruction describes the delta *and* whether unmentioned collateral changes occurred.
- **Structured caption formatters & validators (new `caption_formatters` service in `backend/services/`):**
  - **Ideogram 4.6 Dev formatter:** LLM pass converting/structuring `description` + `edit_instruction` into Ideogram JSON (`high_level_description`, `style_description`, `compositional_deconstruction` with `<= 5` `elements`), validating JSON schema and element count before storing in `image_captions(role="structured_json")`.
  - **MOSS layout JSON converter:** Pure-Python deterministic exporter mapping `Detection` rows (`bbox` normalized `0..1`, `label`) + caption text into MOSS bounding-box layout JSON; includes helper to strip `(tag:1.5)` weighting syntax and preserve quoted literal newlines.
- **Hygiene & Bulk Edit (`backend/services/caption_hygiene.py`, `backend/routers/captions.py`):**
  - Add optional `caption_role: str | None = None` (default `"active"`) to `/captions/dataset/{id}/bulk-edit`, `/captions/dataset/{id}/find-replace`, `/captioning/run`, `/captioning/check`, and `/tag-consolidation/*`.
  - Update `caption_hygiene.has_negations` to accept `caption_role`: skip or apply an edit-safe rule when `caption_role == "edit_instruction"` (where imperative phrases like `"without changing"` or `"no hat"` can be intentional, flagged separately only if configured).

### 3.5 Edit-Specific Health Checks & Analyst Integration (`health_service.py`, `analyst_*`)
- **New `health_service.py` findings (all behind closed `FilterSpec` fields and `_stats_scan`):**
  1. `edit_incomplete_slots` (`error`): `slot_index` gap (e.g. slot 2 exists without slot 1 — prevents MOSS silent slot shift!).
  2. `edit_alignment_mismatch` (`warn`): `pixel_aligned` control `width`/`height` or color mode (`RGBA` vs `RGB`) differs from target.
  3. `edit_orphan_controls` (`info`): `item_role == "control"` rows attached to zero targets.
  4. `edit_geometry_profile` (`warn`): dims violate active `TargetModelProfile` (`spatial_multiple`, `max_area`, `max_aspect_ratio`).
  5. `edit_ref_token_budget` (`warn`): aggregate attached reference tokens exceed profile limit (e.g. Ideogram `20,480` token budget — exact formula verified at implementation time).
  6. `edit_caption_syntax` (`warn`): invalid Ideogram/MOSS JSON, `> 5` elements, or `(tag:1.5)` weighting syntax when profile sets `ban_weight_syntax=True`.
  7. `edit_collateral_drift` (`info`/`warn`, computed lazily/cached when requested): high background pixel delta outside `Detection` masks on `pixel_aligned` pairs.
- **Analyst (`backend/services/analyst_context/`, `backend/services/analyst_tools/`, `backend/services/analyst_actions/`):**
  - Surface edit-pair counts, active `target_profile_id`, and new Health findings through `backend/services/analyst_context/dataset_sections.py` (`numbers` partition only; no new auto-offered heavy tools unless dataset has controls/pairs).
  - Extend `ToolFilter` (`backend/services/analyst_tools/filter_models.py`) with `pair_filter` and `item_role`; extend `_view_images` / `ViewImagesArgs` (`backend/services/analyst_tools/sampling.py` / `schemas.py`, backed by `backend/services/analyst_images.py` contact-sheet helpers) with an optional `include_controls=True` parameter rendering `[Control 1 | Target]` side-by-side contact pairs while respecting existing `max_images_per_reply` & `image_gate` limits.
  - Keep automated edits in `PLAN_TIER1_ACTIONS` / `chat_actions` strictly confirmed (`replace_text` / `set_caption_role` / `auto_link_dry_run`); structural deletes remain Tier 2.

### 3.6 ComfyUI Synthetic Pair Factory (`comfy_service.py`, `blueprint_service.py`, `routers/comfy.py`)
- **Schema extensions (`backend/models/comfy.py`):**
  - `ComfyPlan`: `pair_mode: Mapped[str]` (`"none" | "forward_edit" | "reverse_degrade"`, `server_default="none"`), `pair_slot_role: Mapped[str]` (`"control" | "edit_source" | "structural"`), `pair_alignment_mode: Mapped[str]` (`"pixel_aligned" | "free_reference"`).
  - `ComfyRow`: `source_image_id: Mapped[str | None]` (`FK images.id ondelete="SET NULL"`, migrated via `op.batch_alter_table("comfy_rows")` with named FK for `scripts/check_migrations.py`), supporting an input `image_pin` (`is_image_input=True` in `pinned_params`). Because `ComfyClient` (`backend/services/comfy_service.py`) currently has `fetch_image`/`submit` with no upload endpoint, add `ComfyClient.upload_image` (gated by `contained_path` before reading bytes, plus fake-ComfyUI support in `frontend/e2e/`).
- **Ingestion rules (`routers/comfy.py::_start_run`):**
  - **`forward_edit`** (e.g., relight/object-add/turnaround): ingested output becomes `item_role="target"`; row's `source_image_id` is linked as `slot_index=1` (`conditioning_attachments`).
  - **`reverse_degrade`** (e.g., style-stripping or synthetic degradation from curated target `X` -> degraded `Y`): ingested output `Y` is created with `item_role="control"` and attached as `slot_index=1` onto existing target `X` (`target_image_id = source_image_id`, `source_image_id = Y.id`), preserving `X`'s existing captions, labels, attributes, and provenance!
  - Provenance respects `output_is_synthetic` (`False` inherits source image's provenance via `copy_provenance(source_img)` for real-photo degradation; `True` stamps `"synthetic"`).

### 3.7 Pair-Aware Export & M14 Training Integration (`export_service.py`, `services/training/`)
- **Export (`export_service.py`, `routers/export.py`):**
  - Add `export_pairs: bool = False` (auto-enabled when `target_profile_id` has `modality == "image_edit"`), `control_layout: Literal["stem_folders", "aitoolkit_multi", "jsonl_only"] = "stem_folders"`, `include_license_notice: bool = False`.
  - **Hard preflight guard:** If any exported target has a missing active slot (e.g., `slot 2` without `slot 1`), **fail export preflight** (HTTP 400) rather than silently shifting `control_2` into slot 1!
  - **Directory layouts:**
    - `stem_folders`: `{dest}/target/{stem}.{ext}` + `{dest}/control_1/{stem}.{ext}` .. `{dest}/control_N/{stem}.{ext}` + `{dest}/metadata.jsonl` (linking target, ordered `control_paths`, and `caption` from chosen `caption_role` / `structured_json`).
    - Shared-control deduplication option vs materialized per-stem folders (default: materialize stem-matched files in `control_k/` for maximum trainer compatibility, or emit relative paths into `{dest}/controls/` when `control_layout == "jsonl_only"`).
  - **Base-model license notice:** When `include_license_notice=True` or set by `TargetModelProfile`, append sanitized notice text into `CREDITS.md` via `_md_inline` / `_md_link`.
  - **Sidecar (`EXPORT_SIDECAR_SCHEMA_VERSION = 1`):** Add optional `target_profile_id`, `caption_role`, and `pair_count` keys (backwards-compatible with M14 `sidecar.py`).
- **M14 `TrainingPage` (`backend/services/training/`, `TrainingPage.tsx`):**
  - Extend `TrainingRun` / `TrainingSample` (`control_rel_paths: JSON | None`, `base_model_variant: str | None` e.g. `"base" | "sft"`, `control_preservation_score: float | None`).
  - `AIToolkitImporter` / `GenericFolderImporter` match sample images against linked `DatasetExport` `control_1` (or `{source_dir}/controls/`) via stem/prompt index so `TrainingSampleComparison` and `SampleZoomModal` render `[Control] -> [Checkpoint Output]` cards with `Hold Space` A/B toggle!
  - `trajectories.py`: Add `clip_control_sim` (cosine between sample CLIP vector and `control_1` CLIP vector, pure NumPy, torch-free!) on `TrainingCheckpoint.metrics_json` to chart control-preservation drift alongside `clip_nn_mean`.

---

## 4. Frontend Integration & SLOC Splitting Plan

Per `docs/dev/code-architecture.md` and current `scripts/code-health-baseline.json` ceilings, several core Track A touchpoints are already at or over their legacy SLOC ceilings:
- `backend/services/version_service.py`: **1859 SLOC** (ceiling 1856 — already `+3` in `LEGACY_HOTFIX_HEADROOM`; note `backend/tests/test_version_sources.py` and `inspect.getsource()` guards in `test_*_survive_rebuild_paths.py` / `test_detections_snapshot.py`)
- `frontend/src/pages/ImageDetailPage.tsx`: **3034 SLOC** (ceiling 3029 — already `+5` in `LEGACY_HOTFIX_HEADROOM`)
- `frontend/src/pages/CaptioningPage.tsx`: **1131 SLOC** (ceiling 1113 — already `+18` in `LEGACY_HOTFIX_HEADROOM`)
- `frontend/src/components/gallery/SelectionToolbar.tsx`: **1822 / 1822** (0 headroom)
- `frontend/src/pages/ExportPage.tsx`: **1156 / 1156** (0 headroom)
- `frontend/src/pages/ComfyPage.tsx`: **1115 / 1115** (0 headroom)
- `frontend/src/components/gallery/ImageCard.tsx`: **434 / 434** (0 headroom)
- `frontend/src/pages/ComparePage.tsx`: **551 / 600** (`CAP_NEARING`)
- `frontend/src/pages/GalleryPage.tsx`: **543 / 600** (`CAP_NEARING`)

**Mandatory rule:** Land behavior-preserving splits **before** adding Track A UI, and house every new Track A UI capability in dedicated modules (`<= 350 SLOC` components/hooks):
- **Pre-splits (PR 1.0):** Split `backend/services/version_service.py` (separating object store/COW hooks or diff/maintenance from `create_snapshot`/`restore_snapshot` while preserving `test_version_sources.py` and `inspect.getsource` guards); extract `ImageDetailCaptionSection` + `ImageDetailToolsPanel` out of `ImageDetailPage.tsx`; extract `CaptioningWriteForm` out of `CaptioningPage.tsx`; extract `ExportMaskAndLicenseSection` out of `ExportPage.tsx`.
- **New Track A UI modules (no bloat in existing legacy files):**
  - `TypeFocusBar` (`Images | Pairs | Controls | All` compact pill in `Gallery`, hidden when dataset has zero controls/pairs — zero extra chrome on pure-image datasets).
  - `PairAttachmentsPanel` (ordered slots `1..N`, `pixel_aligned` vs `free_reference` toggle, shared-control badge, drag/pick attach inside `ImageDetailPage`).
  - `PairOverlayBadge` (lightweight `control_1` pip + `1->1` / `3->1` slot badge composed inside `ImageCard` via a tiny `< 10` SLOC slot prop).
  - `ABView.tsx` (`frontend/src/components/compare/ABView.tsx` is only 223/350 SLOC!): Reuse its existing `"swipe"` (`clipPath`), `"flip"` (`Space`), and `"difference"` (`mixBlendMode`) engine directly inside a `PairInspectModal` / `ImageDetailPage` tab and `ComparePage` pair mode!
  - `TargetProfilePicker` & `EditExportOptions` (inside `ExportPage` / `NewDatasetDialog` / `EditDatasetDialog`).

---

## 5. Ordered PR Breakdown (Phase 0 & Track A)

| PR | Scope | Key Files / Modules | Verification Gate |
| :--- | :--- | :--- | :--- |
| **PR 0A** | Target Model Profile YAML loader & `/profiles` API | `backend/resources/` (`profiles/*.yaml`), new `profiles` schema & `profile_service`, router | `pytest` profile validation + `check_code_health.py` + torch-free CI check |
| **PR 0B** | Phase 0 Still-Image Video LoRA Export templates & preflight advisories | `export_service.py`, `routers/export.py`, `ExportPage.tsx` (after small Export panel extract) | `pytest` export tests + Playwright `export.spec.ts` + upstream trainer template check |
| **PR 1.0** | Pre-Track A behavior-preserving backend & frontend SLOC splits | `version_service.py`, `ImageDetailPage.tsx`, `CaptioningPage.tsx`, `ExportPage.tsx`, `scripts/code-health-baseline.json` | `pytest` versioning tests, `npm run build`, `npm run typecheck:e2e`, `npx playwright test`, `check_code_health.py --fail-on-shrink` |
| **PR 1.1** | Track A DB schema, Alembic migration, `VersionImageState` mirrors & structural guards | `dataset.py`, `image.py`, `versioning.py`, new `conditioning` & `image_captions` models, `version_service.py` | `check_migrations.py`, `test_video_lineage_mirrors.py`, new `test_attachments_survive_rebuild_paths.py`, `test_stats_plan.py` |
| **PR 1.2** | Attachment CRUD, `image_filters` `item_role` / `pair_filter`, cross-dataset copy/move/dup, linked spatial editing | `image_filters.py`, `image_delete.py`, `images.py`, `image_edit_job.py`, `detection.py`, `dataset_service.py` | `pytest` PM-013/PM-029/linked-edit tests + `test_scores_stale.py` + `test_image_sort_plan.py` |
| **PR 1.3** | Frontend Gallery `TypeFocusBar`, `ImageCard` pip, `PairAttachmentsPanel`, `ABView` pair inspection | `GalleryPage.tsx`, `ImageDetailPage.tsx`, `ComparePage.tsx`, `ABView.tsx`, new `edit/` components | `npm run build`, `npm run typecheck:e2e`, Playwright pair-inspection E2E |
| **PR 1.4** | Edit Health checks & Analyst context/tools (`ToolFilter`, pair `view_images`) | `health_service.py`, `analyst_context/`, `analyst_tools/` | `test_stats_plan.py`, `test_analyst_context.py`, `pytest` health & analyst tests |
| **PR 1.5** | Multi-image VLM captioning, pair `caption_check`, Ideogram/MOSS formatters & role-aware `Bulk Edit` / hygiene | `openai_compat_captioner.py`, `ollama_captioner.py`, `caption_check.py`, `caption_hygiene.py`, `captions.py` | `test_gpu_executor_guard.py`, `test_ml_image_opens.py`, `fake_llm` pair caption/check tests |
| **PR 1.6** | ComfyUI Synthetic Pair Factory (`forward_edit` & `reverse_degrade` ingestion) | `comfy.py`, `comfy_service.py`, `blueprint_service.py`, `routers/comfy.py`, Comfy UI panels | `pytest` fake-ComfyUI pair tests + provenance inheritance tests |
| **PR 1.7** | Pair-aware Export (`target/` + `control_1..N/`, `metadata.jsonl`, slot-gap hard fail, license notice) | `export_service.py`, `routers/export.py`, `ExportPage.tsx` | `pytest` export escaping (`_md_inline`/`_csv_cell`) & slot-gap tests + `e2e` |
| **PR 1.8** | M14 `[Control] -> [Sample]` UI, `clip_control_sim` trajectory & Base/SFT markers | `services/training/`, `TrainingPage.tsx`, `SampleZoomModal.tsx` | `pytest` training sync/trajectory tests + `npm run build` + Playwright `training.spec.ts` |
