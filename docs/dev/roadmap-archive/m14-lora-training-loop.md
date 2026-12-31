# M14 — LoRA Training Iteration Loop

**Status: archive (landed 2026-12-31).** *Record for the M14 line in the
[roadmap](../roadmap.md#landed).* Closes the external LoRA training feedback loop
(`Export → Train externally → Import/Sync → Check memorization → Ask Analyst → v2`)
across AI-Toolkit and arbitrary generic trainers without coupling Crucible to a trainer
runtime. Design spec in
[analyst-next-plan/README.md](../analyst-next-plan/README.md#phase-5--lora-training-run-tracking--dataset-iteration-loop-m14)
and [ui-placement-plan.md § 4](../analyst-next-plan/ui-placement-plan.md#4-m14-training-ui-blueprint-ships-in-m14-not-m13-pass);
pre-M14 structural splits governed by [code-architecture.md](../code-architecture.md) and
[decision 29](../decisions/29-code-architecture.md). Subsystem records live in
`docs/dev/training.md`, `docs/dev/panes-routing.md`, and `docs/dev/analyst/tool-registry.md`;
end-user documentation lives in `docs/training.md`.

## The section

- [x] **Pre-M14 code splits (Batch 1, PR #333):** split `frontend/src/types/index.ts`,
  `backend/services/analyst_tools/`, and `frontend/src/pages/GalleryPage.tsx` (graduated
  3,062 → 531 SLOC) merged to `main` ([code-architecture.md](../code-architecture.md),
  [decision 29](../decisions/29-code-architecture.md)).
- [x] **Pre-M14 code splits (Batch 2, PR #334):** merged `refactor/pre-m14-code-splits-2`
  to `main`: split `frontend/src/components/layout/Sidebar.tsx` (854 → 254 SLOC),
  `frontend/src/components/layout/TopBar.tsx` (1,178 → 319 SLOC),
  `backend/services/analyst_context/` (1,809 SLOC → 7 files, max 385),
  `backend/services/chat_runner/` (1,755 SLOC → 8 files, max 553), and
  `backend/services/analyst_actions/` (3,762 SLOC → 15 files, max 455), verified with full
  `qa-smoke` ([pending-code-splits.md](../pending-code-splits.md)).
- [x] **Phase 5a — Schema, `TrainerImporter`, Sync / Refresh, native `loss_log.db`, & CLIP memorization check:**
  added Alembic migration `f9a3c1d7e2b4` (`training_runs`, `training_checkpoints`,
  `training_samples`), read-only `AIToolkitImporter` and `GenericFolderImporter` (with
  `regex`-guarded step extraction, host-path/secret scrubbing, and native `loss_log.db` +
  CSV loss parsing/downsampling), M14-01 `.crucible-export.json` two-level sidecar
  provenance probe, dual-contained `.training_runs/` sample storage + File Browser guard +
  PM-013 staged idempotent Sync / Refresh + frozen dataset summaries, M14-02 background
  `training_memorization` CLIP nearest-neighbor check (`export → version → live` corpus
  precedence, lazy GPU lease, chunked CPU cosine matching), and 10 `/api/v1` routes
  (`docs/dev/training.md`).
- [x] **Phase 5b — Analyst training tools:** added `has_training_runs`-gated read-only
  tools (`list_training_runs`, `compare_training_runs`, `view_training_samples`) and
  `get_guide("training")` (`backend/services/analyst_tools/training.py`,
  `training_format.py`, `training_hyperparams.py`), explicit per-field privacy partitioning
  excluding raw configs/host paths, 2×2 contact-sheet vision materialization with shared
  image budget and history withholding, and chat UI tool labels (`docs/dev/training.md`,
  `docs/dev/analyst/tool-registry.md`).
- [x] **Phase 5c — `Training` page UI (`feat/m14-phase-5c-training-ui`):** added `+1` page
  under `SHIP & ITERATE` wired across all 7 pickable-page routing sites, `SidebarDatasetNav`,
  `DatasetSwitcherRow`, `useTopBarJobEvents` (`training_memorization`), `pageGuides.ts`,
  `docsCatalog.ts`, and `OTHER_PAGES`; implemented `frontend/src/types/training.ts`,
  `frontend/src/api/training.ts`, `frontend/src/utils/trainingFormat.ts`, unkeyed
  `useTrainingPageState.ts` (`prevDatasetId` reset + 2-RAF-tick unmount before `DELETE`),
  `TrainingPage.tsx`, `TrainingRunsPanel.tsx` (Cards/Table, 0-axis-silent Attribute Mix,
  inline notes), `TrainingLossChart.tsx` (SVG Run A vs B + checkpoint markers),
  `TrainingSampleComparison.tsx` (`Compare A vs B` & `Step progression` + zoom lightbox +
  inline checkpoint notes), `ImportRunModal.tsx` + `ImportPreviewSection.tsx` (3-tab
  preview-first flow with sidecar receipt & live step-regex tester), `TrainingRunModals.tsx`
  (local-only `RawConfigModal`, `EditRunModal`, `ClipCheckModal`, `DeleteRunConfirmModal`),
  user guide `docs/training.md` (+ `docs/features.md` and `README.md`), and Playwright E2E
  (`frontend/e2e/`, `training.spec.ts`).
