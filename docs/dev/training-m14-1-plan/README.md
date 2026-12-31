# M14.1 — Training Telemetry, Analytics & UI Pass

**Status: transient.** Design and session-batch plan for the M14.1 milestone tracked in
[roadmap.md](../roadmap.md#now). Delete this folder once all batches ship and durable specs
live in `docs/dev/training.md`, `docs/dev/training/`, `docs/training.md`, and
`docs/dev/roadmap-archive/`.

## Goal

Give deeper visibility into how a LoRA run is progressing, how iterations diverged, and
whether a checkpoint is absorbing style or memorizing/collapsing—while preserving all M14
invariants (read-only `source_dir`, torch-free backend imports, PM-013 staged Sync, PM-021
Windows lock safety, PM-023/PM-035 single-GPU lease discipline, Analyst Invariant #1, and
token-only Dark + Studio Grey Light UI).

## Locked design decisions (2026-12-31)

1. **Multiple `sweet_spot` verdicts allowed:** Do not enforce one sweet spot per run. Expose
   `sweet_spot_steps` (ascending) and `best_checkpoint_step = sweet_spot_steps[0]` (earliest,
   least-overfit sweet spot) on `TrainingRunSummaryOut`, showing `+N` when multiple steps are
   tagged.
2. **Default Loss smoothing:** Default the Loss chart to `EMA 0.85` (with the faint raw curve
   drawn behind it) when a run has ≥ 20 logged points; fall back to `Raw` below 20 points.
3. **Aesthetic scoring (Option B — LAION CPU default + Aesthetic V2.5 GPU option):**
   - Keep zero-VRAM CPU **LAION** (`laion_aesthetic_mean`, `laion_aesthetic_min`,
     `download_if_missing=False`) as the fast automatic default during CLIP Check (~5 ms, 0 MB
     VRAM, runs on cached CLIP embeddings without loading CLIP again).
   - Add an **Aesthetic V2.5 (GPU)** option in `ClipCheckModal` (auto-checked by default when
     `dataset_summary_json.numbers.aesthetic_model == "v2_5"`, opt-in otherwise). When enabled,
     `memorization.py` runs a second leased GPU pass via `model_manager.load_aesthetic_v2_5` +
     `aesthetic_scorer.score_images_batch(..., model="v2_5")` (respecting `auto_unload_after_scoring`
     and PM-035 single GPU thread) and stores `v2_5_aesthetic_mean` / `v2_5_aesthetic_min` on
     each checkpoint's `metrics_json`.
   - Record `dataset_summary_json["numbers"]["aesthetic_model"]` (`"laion"` | `"v2_5"` |
     `"mixed"` | `None`) in `backend/services/training/summary.py` (from existing
     `Image.aesthetic_model` / `VersionImageState.aesthetic_model`).
   - On `CLIP Trajectory`, plot the scorer matching the dataset when available (preferring
     `v2_5` when present and dataset used `v2_5`, with switcher if both exist). Draw the
     dashed dataset average baseline **only** when the plotted curve's scorer matches
     `dataset_summary_json.numbers.aesthetic_model`; otherwise omit the baseline with a clear
     1-line non-comparability note.
4. **Mode-collapse detector added (T3-2b):** Compute `clip_inter_prompt_sim` (mean pairwise
   cosine between distinct `prompt_index` samples at each checkpoint) in pure NumPy over
   cached CLIP embeddings. Omit when fewer than 2 prompts exist at a step.
5. **Explicitly out of scope (skipped for now):**
   - **T3-4** (CLIP image–text prompt adherence — 77-token truncation and noisy range;
     `clip_inter_prompt_sim` covers concept bleed / mode collapse cleanly without text).
   - **T4-1** (`.safetensors` L2 weight norms — separate `A`/`B` norms can mislead, UNet vs
     TE skews by layer count, and `safetensors` is outside `backend/requirements-ci.txt`).
6. **Pre-split first (`Batch 0`):** Several training files sit at 85–99% of
   `scripts/check_code_health.py` SLOC caps. Extract helpers and sub-components first in a
   behavior-preserving batch so every feature batch lands cleanly under caps.

---

## Session batch plan

Each batch is designed to fit in one focused session/PR with its own verification gate.

### Batch 0 — Behavior-preserving SLOC pre-splits

Zero feature or API changes; brings all crowded backend and frontend training files well below
`scripts/check_code_health.py` SLOC caps before adding new code.

- **Backend splits** (add new leaf modules to `ISOLATED_MODULES` in
  `backend/tests/test_router_import_guard.py`; re-export moved symbols from original modules
  for backward compatibility):
  - `backend/services/training/` — extract downsampling, bucket averaging, summary, and
    checkpoint stats from `loss_parser.py` (519 → ~379 SLOC) into new `loss_stats.py`
    (~230 SLOC).
  - `backend/services/training/` — extract `_is_valid_blob`, `_decode_blobs_float32`, and
    `_normalize_rows` from `memorization.py` (514 → ~494 SLOC) into new pure-NumPy
    `trajectories.py` (~220 SLOC).
  - `backend/services/analyst_tools/` — extract sample ordering/packing/item builders and
    memorization sample emitters from `training.py` (569 → ~474 SLOC) and
    `training_format.py` (577 → ~417 SLOC) into new `training_samples.py` (~290 SLOC).
- **Frontend splits** (pure extractions, zero visual or behavioral diff):
  - `frontend/src/utils/` — move `validLossPoints`, `formatLr`, `findSecondaryMetricKeys`,
    and `nearestPoint` out of `TrainingLossSparkline.tsx` into new pure leaf
    `trainingChartMath.ts`.
  - `frontend/src/hooks/` — extract run/checkpoint mutations, `syncingRunId`/`deletingRunId`,
    `waitTwoFrames()` PM-021 delete flow, and cache invalidation out of
    `useTrainingPageState.ts` (343 → ~210 SLOC) into new `useTrainingMutations.ts`.
  - `frontend/src/components/training/` — extract `TrainingRunCard.tsx`,
    `TrainingRunsTable.tsx`, and `TrainingRunBadges.tsx` out of `TrainingRunsPanel.tsx`
    (347 → 134 SLOC); extract `SampleZoomModal.tsx` out of `TrainingSampleCard.tsx`
    (329 → 129 SLOC).
- **Batch 0 gate:** `pytest backend/tests/ -q -n auto`, `scripts/check_code_health.py`,
  `npm run build`, `npm run typecheck:e2e`, and Playwright `training.spec.ts` +
  `training-regressions.spec.ts`.

---

### Batch 1 — Surface existing data & inspection UX (frontend only, zero migration)

All required fields already exist in `TrainingRunSummaryOut` and `TrainingRunDetailOut`.

- **Step 0 — Pre-split seam for `TrainingSampleComparison.tsx` (338/350 SLOC) & `trainingFormat.ts` (295 SLOC):**
  - Extract the `stepGroups` and `zoomItems` builders out of `TrainingSampleComparison.tsx`
    alongside `buildPromptComparisonRows` and `formatSampleMetaLine` from `trainingFormat.ts`
    into a new pure helper `trainingSampleGroups.ts` under `frontend/src/utils/` (~55 SLOC out
    of the component, ~50 SLOC out of `trainingFormat.ts`).
  - Move the `ZoomSampleItem` interface out of `SampleZoomModal.tsx` into
    `trainingSampleGroups.ts` (re-imported by `SampleZoomModal.tsx`) so `utils/` never imports
    from `components/` (`frontend-utils-api-no-ui` rule). Confirm no backend test reads these
    paths before moving, and verify T1-4's strip and T1-5's paired-sample peek fit cleanly on
    the extracted builders.
- **Pre-existing bug fix (Batch 0 review Finding 5 — stale `modelFilter`):**
  - In `TrainingRunsPanel.tsx`, clamp `modelFilter` to
    `models.includes(props.modelFilter) ? props.modelFilter : "all"` for both `filteredRuns`
    and the `<select value>` so deleting, editing, or syncing away the only run of a filtered
    model never leaves the list empty while the dropdown displays `"All models"`. Write a
    failing regression test first in `frontend/e2e/training-regressions.spec.ts`.

- **T1-1 — Collapsible "What Changed (A → B)" diff strip:**
  - New pure helper `trainingDiff.ts` under `frontend/src/utils/` (`buildRunComparisonDiff`,
    `aggregateHotCulprits`, `formatRunPace`).
  - New `RunComparisonDiffStrip.tsx` under `frontend/src/components/training/` mounted in
    `frontend/src/pages/TrainingPage.tsx` between `TrainingRunsPanel` and `TrainingLossChart`.
    Auto-hidden when `!runA || !runB || runA.id === runB.id`; collapsed by default to a 1-line
    chip summary (≤ 4 top diffs + `+N more`); expands to a 2-column diff table (1-column below
    `720px` `@container`) for Hyperparameters and Frozen Dataset Snapshot (0-axis silent) with
    a `Show unchanged` toggle.
- **T1-2 — Clickable chart dots ↔ sample step linking:**
  - Extract Loss SVG into `LossCurvePlot.tsx` + `training-charts.css` under
    `frontend/src/components/training/`.
  - Wrap checkpoint dots in `<g role="button" tabIndex={0}>` with `r="10"` hit target;
    clicking or pressing `Enter`/`Space` jumps `stepA`/`stepB` in Sample Comparison. Render an
    outer focus halo (`r="8"`) and vertical dashed guide on the active `stepA`/`stepB` steps.
- **T1-3 — Loss chart signal controls:**
  - Client-side EMA selector (`Raw` | `EMA 0.6` | `EMA 0.85` default ≥ 20 pts | `EMA 0.95`)
    with faint raw polyline underneath and `ema (raw)` hover readout.
  - `Clip spikes (p5–p95)` chip using SVG `<clipPath>` + visible `"Y clipped p5–p95"` caption.
  - `LR` chip drawing dotted LR overlay on a Right Y-axis (`PAD.r` widens `16 -> 56`).
  - X-axis segmented toggle `Steps` | `Epochs` | `Samples` (for `trainer === "aitoolkit"`,
    multiply `batch_size` by `gradient_accumulation` only—ignoring `gradient_accumulation_steps`—and
    divide computed epochs by `num_repeats` and distinct resolution count; for `generic` runs,
    read `batch_size`/`train_batch_size` and `gradient_accumulation`/`gradient_accumulation_steps`;
    label computed epochs `Epochs (approx.)` and disable computed epochs on multi-dataset runs
    without logged epochs, with explanatory tooltips).
- **T1-4 — "Hot Culprit" training images rollup:**
  - New collapsible `HotCulpritsStrip.tsx` under `frontend/src/components/training/` placed
    inside `TrainingSampleComparison.tsx` above prompt groups (hidden when 0 hits ≥ 0.85 or
    flagged; collapsed by default).
  - Horizontal strip of up to 8 mini-cards (`imagesApi.thumbnailUrl`) clicking into Split View
    `onInspectCulprit(imageId)`, with `img.onError` `"Deleted from dataset"` fallback and
    `deletingRunId` exclusion.
- **T1-5 — Hold-Space A/B flicker & inline 50/50 culprit split in `SampleZoomModal.tsx`:**
  - In `Compare A vs B` mode only, holding `Space` (or pointer-holding `Hold Space: Peek B`)
    swaps instantly to the paired sample with `.on-media` corner badge (`A @step` vs
    `B @step`). Ignored inside inputs/buttons/tabs, on `e.repeat`, or while culprit split is
    open; resets on `keyup`/`blur`/`visibilitychange`/navigation. Preloads paired image with
    dual PM-021 `deleting` + `pairedDeleting` unmount guards.
  - `Compare culprit` toggle switches stage to a 50/50 split (1-col below `640px`) showing the
    sample beside `imagesApi.fileUrl(sample.nn_image_id)` with 404 deleted-image fallback.
- **Batch 1 gate:** `npm run build`, `npm run typecheck:e2e`, `scripts/check_code_health.py`,
  extended Playwright tests in `frontend/e2e/training.spec.ts`,
  `frontend/e2e/training-batch1.spec.ts`, & `frontend/e2e/training-regressions.spec.ts`,
  and Dark + Studio Grey Light + narrow split-pane visual check (`training-inspect.css`
  and `training-charts.css`).

---

### Batch 2 — Checkpoint verdicts, live pace/ETA & loss telemetry

Adds the one 1-column Alembic migration (`verdict`) plus backend loss-parser upgrades and
their matching UI controls.

- **Step 0 — Pre-split check before Batch 2 UI edits:**
  - `SampleZoomStage.tsx`, `LossCheckpointDots.tsx`, `trainingChartAxis.ts`, and
    `trainingDiffValues.ts` were already extracted during Batch 1 review, leaving headroom in
    `SampleZoomModal.tsx` (282 SLOC) and `LossCurvePlot.tsx` (294 SLOC) for verdict pills and
    verdict marker shapes.
  - `TrainingSampleComparison.tsx` (331/350 SLOC) and `TrainingLossChart.tsx` (329/350 SLOC)
    sit near their 350 SLOC caps; split a clean sub-component (such as the chart controls bar
    or compare header) first if Batch 2 adds UI there.

- **T4-2 — Checkpoint verdicts (`sweet_spot`, `underfit`, `overcooked`, `artifacted`):**
  - **Backend:** Add nullable `verdict: String(24)` on `TrainingCheckpoint`
    (`backend/models/training.py`) + Alembic migration revising `f9a3c1d7e2b4`. Extend
    `TrainingCheckpointUpdate` / `TrainingCheckpointOut` (`backend/schemas/training.py`) and
    `PATCH /api/v1/training-runs/{run_id}/checkpoints/{checkpoint_id}` using
    `model_dump(exclude_unset=True)` so partial notes/verdict updates never clobber each other
    and `{"verdict": null}` clears cleanly (invalid strings → HTTP 422). Add
    `best_checkpoint_step` and `sweet_spot_steps` to `TrainingRunSummaryOut` populated via one
    batched query in `backend/services/training/queries.py` (zero N+1). Preserve `verdict`
    across `sync_run`.
  - **Frontend:** New reusable `CheckpointVerdictPills.tsx` under
    `frontend/src/components/training/` wired into `CheckpointNotesPanel.tsx` (icon-only below
    `680px`, `"Noted / rated"` filter, active-step accent bar) and `SampleZoomModal.tsx`;
    star/ring/amber/red verdict shapes on chart dots; clickable `★ Best: @step` (`+N`) pill on
    `TrainingRunCard.tsx` and `TrainingRunsTable.tsx`.
- **T2-1 — `wall_time` pace (`s/it`), progress bar & live ETA:**
  - **Backend:** Extract `steps.wall_time` in `backend/services/training/loss_parser.py`
    (checking table & column presence) and optional CSV timestamp/elapsed columns. Compute
    pause-clamped `elapsed_sec` (`PAUSE_GAP_CAP_SEC = 1800.0`, skipping `dt <= 0`),
    `first_step`, `last_step`, `sec_per_step_median`, and `sec_per_step_recent` (median of
    last 50 step rates) in `loss_stats.py` into `loss_summary_json` (emitting
    `started_at_unix`/`last_step_at_unix` only for real `[2000, 2100]` UTC timestamps), plus
    relative `elapsed_sec` on curve points.
  - **Frontend:** Render 4px progress bar (`last_step / target_steps`, never row-count
    `total_steps`) + pace/elapsed/ETA strip on `TrainingRunCard.tsx` and
    `TrainingRunsTable.tsx` (never showing ETA when `status !== "running"`).
- **T2-2 — Uniform bucket `loss_std` volatility band & global-min pinning fix:**
  - **Backend:** In `loss_stats.py::downsample_loss_curve`, stop pinning the single raw
    un-bucketed global-min step inside the curve (exact `min_loss`/`min_loss_step` stay in
    `loss_summary_json`), partition `ordered[1:-1]` into uniform buckets, and emit population
    `loss_std` for buckets with `len >= 2`. Add `"loss_std"` and `"elapsed_sec"` to
    `_RESERVED_CURVE_KEYS`. Update the single old min-pin assertion in
    `backend/tests/test_training_importers.py`.
  - **Frontend:** Add `±σ band` toggle chip rendering an SVG `<polygon>` (`mean ± 1σ`, never
    min–max).
- **T2-3 — Widened secondary metrics & automatic Right Y-axis:**
  - **Backend:** Rename `_is_extra_loss_key` → `_is_extra_metric_key` allowing `val_loss`,
    `val/loss`, `loss/*`, `loss_*`, `grad_norm*`, `grad/*`, `grad_*`, `ema_loss*`,
    `timestep/*`, `t_bucket_*`, with deterministic `MAX_EXTRA_METRIC_KEYS = 16` priority-tier
    cap + truncation warning.
  - **Frontend:** Exclude reserved keys (`loss_std`, `elapsed_sec`) in
    `findSecondaryMetricKeys` and match `val_loss` / `loss_*` / widened metric prefixes
    case-insensitively (Batch 0 review Finding 3 — stored uppercase CSV keys such as
    `Val_Loss` or `Loss_Normal` currently never appear in the chart's metric picker);
    auto-route divergent-scale metrics (e.g. `grad_norm`) to Right Y-axis. When both `LR` and
    a divergent secondary metric are ON, secondary owns Right Y-axis ticks while `LR` renders
    normalized as `LR (scaled)` with exact `lr` in hover readout.
  - **Pre-existing parser fix (Batch 0 review Finding 2 — validation-only CSV rows):** In
    `parse_loss_csv`, when a row has a blank primary loss cell but carries extra metrics (e.g.
    `val_loss` logged on its own row), attach those extra metrics to the point of the same step
    whenever a training-loss row for that step exists (in either row order). When no primary
    loss row exists for that step, omit it, count it separately, and warn
    `"N row(s) had no primary loss"` instead of `"malformed"`. Check `parse_aitoolkit_loss_db`
    for the same extra-only-step skip rule. Write failing tests first in
    `backend/tests/test_training_importers_edge_cases.py` (for Findings 2 & 3) plus a browser
    check that uppercase extra keys surface in the metric picker.
- **T2-4 — Opt-in Auto-sync polling (60s):**
  - New `useTrainingAutoSync.ts` under `frontend/src/hooks/`: `Auto-sync (60s)` chip in
    `TrainingRunsPanel.tsx` header visible only when a run is `running` with `source_dir`.
    Default OFF, resets on dataset switch, pauses on `visibilitychange === "hidden"`, skips
    ticks while syncing/deleting/modal open, and syncs running runs sequentially.
  - **Pre-existing sync-flag fix (Batch 0 review Finding 4):** In `useTrainingMutations.ts`
    `handleSyncRun` `finally`, clear only the owning run
    (`setSyncingRunId((cur) => (cur === runId ? null : cur))`), and track in-flight sync run
    IDs so a dataset switch away and back cannot lose a still-running Sync or let an earlier
    Sync clear a newer Sync's `"Syncing…"` flag. Write a failing regression test first in
    `frontend/e2e/training-regressions.spec.ts`.
- **Batch 2 gate:** New torch-free tests `test_training_loss_telemetry.py` and
  `test_training_verdicts_and_sync.py` under `backend/tests/`, `scripts/check_migrations.py`,
  `ruff check backend`, `scripts/check_code_health.py`, frontend build + E2E.

---

### Batch 3 — Sync merge fix, CLIP & Aesthetic (V2.5 + LAION) trajectories, mode collapse & Analyst

Ships the critical Sync `metrics_json` preservation fix, full CLIP + mode-collapse +
dual-scorer aesthetic trajectories, the `CLIP Trajectory` chart tab, Analyst integration, and
documentation updates.

- **Critical Sync `metrics_json` merge & invalidation fix (`backend/services/training/sync.py`,
  `types.py`):**
  - Define canonical `CLIP_METRIC_KEYS` (`clip_*`, `laion_aesthetic_*`, `v2_5_aesthetic_*`),
    `is_clip_metric_key(key)`, and pure immutable `merge_loss_metrics` / `merge_clip_metrics`
    helpers in `backend/services/training/types.py` (never mutating JSON dicts in place).
  - Replace `_CKPT_LOSS_FIELDS` with `_CKPT_SCALAR_LOSS_FIELDS = ("loss_mean", "lr", "epoch")`
    and run a **two-pass** merge in `sync.py`: Pass 1 merges loss keys on `chosen_ckpts`
    (stripping any hostile CSV key matching `is_clip_metric_key`); Pass 2 walks **all**
    `existing_ckpts` (including checkpoints omitted from a selective-step Sync) to invalidate
    CLIP/aesthetic keys on `dirty_clip_steps`, `clip_step0_delta` everywhere when step `0`
    changed, and `clip_step_delta` on immediate successors of changed steps.
- **Pure-NumPy CLIP & mode-collapse trajectories (`trajectories.py` + `memorization.py`):**
  - Compute per-checkpoint `clip_nn_mean`, `clip_nn_max`, `clip_style_mean` (corpus unit
    centroid cosine), `clip_memorization_gap`, `clip_step0_delta`, `clip_step_delta`, and
    **`clip_inter_prompt_sim`** (mean upper-triangular cosine across distinct `prompt_index`
    vectors at the same step; omitted when `< 2` prompts).
  - Mid-job optimistic race guard (`raced_steps`): skip writing trajectory metrics for any
    step whose sample update raced with Sync, and drop dependent `clip_step0_delta` /
    `clip_step_delta` keys on downstream checkpoints.
- **Dual aesthetic scoring (CPU LAION default + GPU Aesthetic V2.5 option) & scorer guard:**
  - `backend/services/training/summary.py`: add `"aesthetic_model"` to `_SUMMARY_COL_NAMES`
    and record `aesthetic_model` (`"laion"` | `"v2_5"` | `"mixed"` | `None`) and
    `aesthetic_model_counts` under `dataset_summary_json["numbers"]`.
  - `backend/ml/aesthetic_scorer.py`: add `score_clip_embeddings_laion_cpu(...,
    download_if_missing=False)` running 5-layer `AestheticMLP(768)` strictly on CPU (`0 MB`
    VRAM; registered in `CPU_CALLEES_IN_TORCH_MODULES` in
    `backend/tests/test_gpu_executor_guard.py`). Called lazily in `memorization.py` with
    graceful `None` fallback when torch or cached weights are absent.
  - `backend/services/training/memorization.py`, `backend/schemas/training.py`,
    `backend/routers/training.py`, and `ClipCheckModal` (`TrainingRunModals.tsx`): add
    optional `score_aesthetic_v2_5: bool = False` request/job param (UI defaults it ON when
    the run's `dataset_summary_json.numbers.aesthetic_model === "v2_5"`). When enabled, after
    CLIP embedding finishes (and CLIP is unloaded if `auto_unload_after_scoring` is on),
    lease `"aesthetic_v2_5"` via `model_manager.load_aesthetic_v2_5`, run
    `aesthetic_scorer.score_images_batch(..., model="v2_5")` on the single GPU thread, and
    persist `v2_5_aesthetic_mean` / `v2_5_aesthetic_min` into `checkpoint.metrics_json`.
- **`CLIP Trajectory` chart tab (`ClipTrajectoryPlot.tsx`, `TrainingLossChart.tsx`):**
  - Header tab strip `Loss` | `CLIP Trajectory` (default `Loss`).
  - `CLIP Trajectory` plots `Style Centroid`, `Max-NN` (+ `0.92` threshold line), `Mode
    Collapse` (`clip_inter_prompt_sim`), `Step-0 Drift` / `Step Δ`, and Aesthetic (`V2.5` or
    `LAION` on Right Y-axis `1–10`), with `A` | `B` | `A vs B` scope (solid+filled A vs
    dashed+hollow B), clickable checkpoint dots + verdict shapes, and strict scorer-matched
    dataset baseline (or explicit 1-line non-comparability disclaimer).
- **Analyst integration & privacy matrix (`backend/services/analyst_tools/`,
  `backend/services/analyst_guides.py`):**
  - Add `TrainingCheckpoint.verdict` to `_CKPT_SAFE_COLS` and emit verdicts &
    `sweet_spot_steps` strictly under `notes` (non-`own`).
  - Emit relative pace (`s/it`) and pause-clamped `elapsed_sec` under `numbers`; **never**
    emit `started_at_unix`, `last_step_at_unix`, or raw `wall_time`.
  - Widen `_STANDARD_METRIC_PREFIXES` in `training_format.py` (`grad_norm`, `grad/`,
    `grad_`, `ema_loss`, `timestep/`, `t_bucket_`, `clip_`, `laion_aesthetic_`,
    `v2_5_aesthetic_`) splitting standard (`own=True`) from unknown (`own=False`) keys; map
    non-allowlisted `aesthetic_model` values to `"custom"`.
  - Add 1-line `CLIP trajectory` summary and Top-5 Hot Culprits block (`[[image:N]]` under
    `numbers` + `file_names` label; deleted images emit `"deleted image"`, never raw UUID) in
    `training_samples.py`.
  - Update `GUIDES["training"]` in `backend/services/analyst_guides.py` keeping total output
    under `TOOL_RESULT_MIN_CHARS` (1,500 chars, `cut == 0`).
- **Docs & archive closeout:** Update `docs/dev/training/` (`ingestion.md`, `storage.md`,
  `analyst.md`, `ui.md`), `docs/training.md`, and `docs/dev/roadmap.md` (archive M14.1 and
  remove this transient plan folder).
- **Batch 3 gate:** New torch-free tests `test_training_trajectories.py` and
  `test_analyst_training_m14_1.py` (full 256-combo privacy matrix) under `backend/tests/`,
  `scripts/check_code_health.py`, `scripts/check_docs.py`, full `qa-smoke`, plus live local
  GPU verification of Aesthetic V2.5 + CPU LAION scoring via `run-app`.
