# Training runs — M14

M14 tracks external LoRA training runs end to end: read-only AI-Toolkit and Generic Folder
ingestion (`loss_log.db` / CSV loss parsing, config sanitization, `.crucible-export.json`
sidecar provenance), `.training_runs/` sample storage, idempotent Sync / Refresh, CLIP
nearest-neighbor memorization checks, Analyst training tools, and the `Training` page UI.
This file is the family's entry point: the tables below route from a code path to whichever
file in `docs/dev/training/` owns it. End-user usage lives in `docs/training.md` and
`docs/training-inspection.md`; the archived M14 record lives in
`docs/dev/roadmap-archive/m14-lora-training-loop.md`.

## The family

| File | Covers |
|---|---|
| [ingestion.md](training/ingestion.md) | SQLite schema & migrations (`f9a3c1d7e2b4`, `a4d7e2b9c5f1`), `AIToolkitImporter`, `GenericFolderImporter`, config sanitization, `loss_log.db`/CSV loss parsing, M14-01 sidecar provenance probe, and the ten `/api/v1` HTTP routes |
| [storage.md](training/storage.md) | `.training_runs/` sample storage & path containment, atomic stage-rename delete (PM-021), frozen dataset summaries, write-lock-safe idempotent Sync / Refresh, and the M14-02 CLIP memorization check |
| [analyst.md](training/analyst.md) | Phase 5b Analyst training tools (`list_training_runs`, `compare_training_runs`, `view_training_samples`, `get_guide("training")`), hyperparameter privacy partitioning, list packing, and sample contact sheets |
| [ui.md](training/ui.md) | Phase 5c & M14.1 `TrainingPage` architecture, hooks (`useTrainingPageState`, `useTrainingAutoSync`, `useTrainingMutations`, `useImportRunForm`), `trainingSessionStore`, modular panels & modals, note-loss and zoom-stability guards, versioning cache invalidation, shell routing, and E2E suites |

## Where things live

### Backend

| Editing… | Read |
|---|---|
| `backend/models/training.py`, `backend/alembic/versions/f9a3c1d7e2b4_add_training_runs.py`, `backend/alembic/versions/a4d7e2b9c5f1_add_training_checkpoint_verdict.py` | `docs/dev/training/ingestion.md` § Data model and migration; + `docs/dev/database.md` |
| `backend/services/training/` (`types.py`, `importers.py`, `aitoolkit_importer.py`, `generic_importer.py`, `sanitize.py`, `loss_parser.py`, `loss_stats.py`) | `docs/dev/training/ingestion.md` § Trainer importers and loss parsing |
| `backend/services/training/sidecar.py` | `docs/dev/training/ingestion.md` § Export sidecar provenance probe (M14-01); + `docs/dev/export.md` |
| `backend/routers/training.py`, `backend/schemas/training.py`, `backend/services/training/service.py` | `docs/dev/training/ingestion.md` § HTTP routes and tests; + `docs/dev/training/storage.md` for `delete_run` staging |
| `backend/services/training/` (`storage.py`, `summary.py`, `sync.py`, `queries.py`) | `docs/dev/training/storage.md` |
| `backend/services/training/` (`memorization.py`, `trajectories.py`) | `docs/dev/training/storage.md` § CLIP memorization check (M14-02); + `docs/dev/models/lifecycle.md` |
| `backend/services/analyst_tools/` (`training.py`, `training_format.py`, `training_hyperparams.py`, `training_samples.py`) | `docs/dev/training/analyst.md`; + `docs/dev/analyst/tool-registry.md` |

### Frontend

| Editing… | Read |
|---|---|
| `frontend/src/types/training.ts`, `frontend/src/api/training.ts`, `frontend/src/utils/` (`trainingFormat.ts`, `trainingSummary.ts`, `trainingSampleGroups.ts`, `trainingChartMath.ts`, `trainingChartAxis.ts`, `trainingDiff.ts`, `trainingDiffValues.ts`, `trainingVerdicts.ts`) | `docs/dev/training/ui.md` § Contracts, API client, and pure helpers |
| `frontend/src/hooks/` (`useTrainingPageState.ts`, `useTrainingAutoSync.ts`, `useTrainingMutations.ts`, `useImportRunForm.ts`), `frontend/src/store/trainingSessionStore.ts` | `docs/dev/training/ui.md` § Page state, auto-sync, import form, and lock safety |
| `frontend/src/pages/TrainingPage.tsx`, `frontend/src/components/training/` (`training.css`, `training-charts.css`, `training-inspect.css`) | `docs/dev/training/ui.md` § Components and styling |
| `frontend/e2e/training.spec.ts`, `frontend/e2e/training-batch1.spec.ts`, `frontend/e2e/training-batch2.spec.ts`, `frontend/e2e/training-batch2-fixes.spec.ts`, `frontend/e2e/training-regressions.spec.ts` | `docs/dev/training/ui.md` § Routing, global invalidation, and E2E |
