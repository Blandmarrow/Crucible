# M13 Phase 3 Implementation Plan — First-Class Attributes, Batch Tagger & Multi-Axis Quota Solver

**Status: transient (approved 2026-12-27; accompanies [README.md](README.md) and
[design-review-2026-12-26.md](design-review-2026-12-26.md)).** Delete alongside this folder
once M13/M14 ship.

## Locked Delivery Plan (3 Sequential PRs)

1. **PR 1 (`feat/m13-phase3-attributes-core`, Stages 1–2 — complete):**
   - Models & single Alembic migration `f3b8c2d9a4e1`: `attribute_axes`, `image_attributes`,
     `attribute_tag_runs`, `attribute_tag_results`, `images.pixel_tag`,
     `version_image_states.{pixel_tag, attributes}` (nullable, no server default), and
     `llm_usage.{source, job_id, plan_id}`.
   - `utils.record_in_place` rotates `Image.pixel_tag` purely in memory (PM-013).
   - Snapshot mirror/diff/restore + Pass 3b failed-content reconcile (PM-032) + pre-Phase-3
     NULL mirror handling (`_forget_unrecorded_verdict` rotates `pixel_tag` only when pixels
     actually change).
   - PM-029 multi-source axis merges on `batch_move_dataset` / `batch_copy_dataset` (unioning
     new `allowed_values` with `rubric_hash` recomputation, skipping conflicting `single` vs.
     `multi` kinds with non-fatal `attribute_conflicts` warnings), `duplicate_dataset`
     cloning (Step 2A & 2B), and copy-mode derivative inheritance (copied with parent's
     `pixel_tag` against child's fresh `Image.pixel_tag`, surfacing as stale).
   - Shared `attr_filter` + `attr_stale` + `image_set` / `image_set_part` across `/images/`,
     `/count`, `/ids`, `FilterSpec`, and Export; `/api/v1/datasets/{dataset_id}/attributes`
     CRUD, summary/cross-tab, and assignment routes.

2. **PR 2 (`feat/m13-phase3-batch-tagger`, Stage 3 — complete):**
   - `backend/services/vision_batching.py`: shared Phase 1 batching contract
     (`classify_vision_regime`, aspect-bucketed `pack_batches`, `build_contact_sheet` with
     `A1..C3` header strips, `multi_part` builder, keyed JSON prompt + `json_schema` retry,
     strict OOV value rejection).
   - `backend/services/vision_probe.py` & `backend/schemas/openai_provider.py`: two-point
     probe (`512 px` + `max_image_px`) storing `image_tokens_512`, `vision_regime`, and
     `recommended_batch_mode` on `vision_probe[model]`.
   - Unified `LlmUsage` ledger: scope `chat_runner.billed_used(chat_id=...)` to
     `LlmUsage.source == "chat"` while daily budget sums all billed rows; add shared
     `record_llm_usage` and wire `look_for_service.py` + `caption_check.py` to write
     `source="batch_job"`.
   - `backend/services/attribute_tagger.py` + `backend/services/job_retry.py` + routes on
     `backend/routers/attributes.py`: eligibility gated on `provider_sends_images` +
     `vision_verdict` (never logprobs), stratified 30-image calibration sampler (CLIP ->
     video timeline -> hash), click-to-correct disagreement matrix, incremental `axes_needed`
     diffing via `pixel_tag` + `rubric_hash`, config key `tag_run_id` (never `run_id`),
     `RETRY_CAP_FACTOR=4`, bounded 429 backoff, `paused_budget` / `paused_error`, unified
     pre-run token/budget estimator, and `job_retry` handler.

3. **PR 3 (`feat/m13-phase3-quota-analyst-ui`, Stages 4–5 — implemented):**
   - `backend/services/quota_solver.py`: pure-Python + NumPy MRV solver (zero `scipy`;
     measured ~78 ms for 200 picks and ~321 ms for 1,000 picks on 10k images) reusing `make_set_service._eval_spec_ids`,
     `_midrank_percentiles`, and `near_duplicate_service.compute_near_duplicates_sync`;
     joint `<= 1` pick per `dup_group_id` + cap-aware MRV + augmenting-path swap repair +
     soft `balance_axes` + vectorized incremental FPS diversity;
     `ChatImageSet(kind="quota_set")` with `part="runner_up"`, immutable child-set backfill
     (API-only), and `POST /datasets/{id}/image-sets/{set_id}/save-as-label`.
   - Fix `backend/services/analyst_guides.py` non-action seam (`privacy` propagation from
     `analyst_actions.prompt_section` -> `guide_index_prompt`, split action vs. workflow
     wording, generalize `get_guide` tool description) and register `get_guide("attributes")`
     (`action=None`, `needs={"numbers", "identity"}`, `<= 1,500` chars).
   - Lean Analyst surface (preserving `test_fixed_prompt_and_tool_schema_size_ceiling`'s
     `<= 30,000`-char cap): `breakdown(by="attributes")`, compact `ToolFilter.attributes` +
     `attr_stale`, `get_image` attributes under `identity`, and `solve_quota` read-only tool
     gated on `has_attributes=True`.
   - Frontend UI + Playwright E2E spec `frontend/e2e/attributes.spec.ts`:
     - `HealthPage`: **Health** | **Attributes** tab (keeping `ContentSection` on tab 1 until
       the deferred UI placement pass) with axis manager, 2-axis cross-tab click-through,
       batch tagger modal + pre-run estimator, 30-image calibration review & disagreement
       matrix, and quota solver modal.
     - `GalleryPage`: faceted Attributes popover (hidden when dataset has 0 axes) + one-click
       **Save as Label** and **Export this Set** on active `image_set` chips.
     - `ImageDetailPage`: `AttributesPanel` beside `LabelsPanel` (hidden when 0 axes).
     - `SelectionToolbar`: `AttributesBulkModal`, plus surface `attribute_conflicts` returned
       by cross-dataset move/copy (`MoveToDatasetModal` / toast) so dropped tags on kind or
       64-value-cap conflicts are visible.
     - `ExportPage`: `attr_filter` / `attr_stale` / `image_set` + pre-selection from
       **Export this Set**.
     - `VisionCheck`: display two-point `vision_regime` and `recommended_batch_mode`.
     - Frontend `image_set_part` types: accept `runner_up` alongside `keep` and `extra` in
       `frontend/src/api/images.ts` and `frontend/src/utils/filterLink.ts`.

4. **Follow-up PR — Phase 3b (~150 lines, zero UI):** `dataset_exports` table +
   `.crucible-export.json` sidecar in `backend/services/export_service.py` ahead of Phase 4
   and M14.
