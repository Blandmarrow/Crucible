# M14.1 — Training Telemetry, Analytics & UI Pass

**Status: archive (landed 2027-01-01).** *Record for the M14.1 line in the
[roadmap](../roadmap.md#landed).* Deepens visibility into LoRA run progression, A→B
divergence, checkpoint quality/verdicts, loss volatility, CLIP style/memorization/mode-collapse
trajectories, and Analyst training diagnostics while preserving all M14 invariants (read-only
`source_dir`, torch-free backend imports, PM-013 staged Sync, PM-021 Windows lock safety,
PM-023/PM-035 single-GPU lease discipline, Analyst Invariant #1, and token-only Dark + Studio
Grey Light UI). Subsystem records live in `docs/dev/training.md`,
`docs/dev/training/ingestion.md`, `docs/dev/training/storage.md`,
`docs/dev/training/analyst.md`, and `docs/dev/training/ui.md`; end-user docs live in
`docs/training.md` and `docs/training-inspection.md`.

## Locked design decisions (2026-12-31)

- **Multiple `sweet_spot` verdicts allowed:** No single-sweet-spot constraint per run;
  `TrainingRunSummaryOut` exposes ascending `sweet_spot_steps` and
  `best_checkpoint_step = sweet_spot_steps[0]` (earliest, least-overfit sweet spot), with
  `+N` shown when multiple steps are tagged.
- **Default Loss smoothing:** Default `EMA 0.85` (with faint raw curve behind) whenever every
  plotted run has ≥ 20 points, falling back to `Raw` below 20 points.
- **Dual aesthetic scoring (Option B — CPU LAION default + opt-in GPU Aesthetic V2.5):**
  Automatic zero-VRAM CPU LAION (`laion_aesthetic_mean`/`min`, `download_if_missing=False`)
  runs over cached CLIP embeddings during CLIP Check; an opt-in **Aesthetic V2.5 (GPU)**
  pass (`score_aesthetic_v2_5`, auto-checked when `dataset_summary_json.numbers.aesthetic_model == "v2_5"`)
  runs under a `model_manager` lease on the single GPU thread and stores
  `v2_5_aesthetic_mean`/`min`. `CLIP Trajectory` plots the scorer matching the dataset when
  available and draws the dashed dataset average baseline **only** when scorers match
  (otherwise showing a 1-line non-comparability disclaimer).
- **Mode-collapse detector (`clip_inter_prompt_sim`):** Pure-NumPy mean pairwise cosine
  between distinct `prompt_index` vectors per step (omitted when `< 2` prompts).
- **Skipped out of scope:** T3-4 (CLIP image–text prompt adherence — 77-token truncation and
  noisy range) and T4-1 (`.safetensors` L2 weight norms — `safetensors` outside
  `backend/requirements-ci.txt` and misleading layer-count skew).
- **Pre-split first (Batch 0):** Behavior-preserving SLOC extractions ran before feature
  batches so every backend and frontend training module stayed cleanly below
  `scripts/check_code_health.py` caps.

## Shipped batches

- [x] **Batch 0 — Behavior-preserving SLOC pre-splits (PR #340):** Extracted backend
  (`loss_stats.py`, `trajectories.py`, `training_samples.py`) and frontend
  (`trainingChartMath.ts`, `useTrainingMutations.ts`, `TrainingRunCard.tsx`,
  `TrainingRunsTable.tsx`, `TrainingRunBadges.tsx`, `SampleZoomModal.tsx`) modules with zero
  behavior change.
- [x] **Batch 1 — UI quick wins (frontend only, zero migration; PR #341):** Extracted
  `trainingSampleGroups.ts`, `SampleZoomStage.tsx`, `LossCheckpointDots.tsx`,
  `trainingChartAxis.ts`, and `trainingDiffValues.ts`; fixed stale `modelFilter`; shipped
  T1-1 collapsible `What Changed (A → B)` diff strip (`RunComparisonDiffStrip.tsx`), T1-2
  clickable chart dots ↔ sample step linking, T1-3 EMA (`0.85` default) / spike clip / LR /
  `Steps`/`Epochs`/`Samples` X-axis controls, T1-4 collapsible `HotCulpritsStrip.tsx`, and
  T1-5 Hold-Space A/B flicker & 50/50 inline culprit split in `SampleZoomModal.tsx`, plus
  `frontend/e2e/training-batch1.spec.ts`.
- [x] **Batch 2 — Checkpoint verdicts, live pace/ETA & loss telemetry (PR #342):** Added
  1-column Alembic migration `a4d7e2b9c5f1` (`training_checkpoints.verdict`) + batched
  `best_checkpoint_step`/`current_step`/`sweet_spot_steps` + `CheckpointVerdictPills.tsx`,
  verdict chart markers, and `★ Best: @step` jump (T4-2); `wall_time` pause-clamped
  pace/progress/running-only ETA (T2-1); uniform bucket `loss_std` (removing single-step
  min-pinning) + `±σ band` (T2-2); widened 16-key extra metrics, blank-primary CSV/DB row
  handling, case-insensitive metric picker, and auto Right Y-axis with `LR (scaled)` (T2-3);
  opt-in 60s `Auto-sync` via `useTrainingAutoSync.ts` and `trainingSessionStore.ts` (T2-4);
  split `docs/training.md` into `docs/training-inspection.md`; and added
  `test_training_loss_telemetry.py`, `test_training_verdicts_and_sync.py`,
  `training-batch2.spec.ts`, and `training-batch2-fixes.spec.ts`.
- [x] **Batch 3 — Sync merge fix, CLIP & Aesthetic trajectories, mode collapse & Analyst:**
  Added `CLIP_METRIC_KEYS`/`CLIP_METRIC_PREFIXES`/`is_clip_metric_key` and immutable
  `merge_loss_metrics`/`merge_clip_metrics` in `types.py`, hostile-key stripping on import
  (`_make_checkpoint_row`), and two-pass `sync.py` preservation & selective-step invalidation;
  recorded `aesthetic_model` & `aesthetic_model_counts` in `summary.py`; implemented pure-NumPy
  `trajectories.py` (`compute_checkpoint_trajectories_sync`, `clip_inter_prompt_sim`,
  `clip_step0_delta`, `clip_step_delta`, `filter_raced_trajectories`) and torch-free
  `sample_scoring.py` (CPU LAION via `aesthetic_scorer.score_clip_embeddings_laion_cpu` with
  `download_if_missing=False`, opt-in GPU Aesthetic V2.5 with `model_manager.lease` and
  `auto_unload_after_scoring`, plus `raced_steps` guard); built the `Loss` | `CLIP Trajectory`
  tab strip (`trainingTrajectoryMath.ts`, `trainingMarkerShapes.tsx`, `ClipTrajectoryPanel.tsx`,
  `ClipTrajectoryToolbar.tsx`, `ClipTrajectoryPlot.tsx`, scorer-matched dataset baseline vs
  non-comparability disclaimer) and `ClipCheckModal` Aesthetic V2.5 checkbox; updated Analyst
  training tools & `get_guide("training")` (verdicts/`sweet_spot_steps` under `notes`,
  relative pace/`elapsed_sec` without wall-clock timestamps, widened standard vs custom
  `metrics_json` split, `aesthetic_model` allowlist, 1-line `CLIP trajectory` summary, Top-5
  Hot Culprits with `"deleted image"` fallback); and added `test_training_trajectories.py`,
  `test_analyst_training_m14_1.py` (256-combo matrix), and `training-batch3.spec.ts`.
