# Frontend plumbing — state, constants and the job flow

The shared frontend code that is not one page's: the stores, the `SelectionToolbar` action
modals, the JS error console, the `constants/` modules every page imports and the storage-key registry, and the client
half of a background job, from its SSE progress to the caches it invalidates when it ends.
This file is the family's entry point: the tables below route from a code path to whichever
file in `docs/dev/frontend/` owns it. The other frontend topics have files of their own:
the pane shell and lazy routes are `docs/dev/panes-routing.md`, the persistence helpers and
persisted page state `docs/dev/persistence.md`, server-stored form state `docs/dev/app-stored-data.md`,
Tailwind, the themes and modals `docs/dev/styling.md`, and menus and popovers
`docs/dev/menus-popovers.md`. The server half of a job (queue, SSE broadcaster,
cancellation) is `docs/dev/backend-infrastructure.md`.

## The family

| File | Covers |
|---|---|
| [core.md](frontend/core.md) | TanStack Query and the Zustand stores, the `SelectionToolbar` (its docked placement, action modals, dataset breakdown, and refreshing every dataset a selection spans), `uploadStore`, the JS error console, `FileDropGuard` and `NumberField` |
| [constants.md](frontend/constants.md) | The shared modules under `frontend/src/constants/` that more than one page imports, one section each, from the caption style table to the `queryKeys.ts` invalidation helpers, plus `utils/apiError.ts` |
| [jobs.md](frontend/jobs.md) | `useJobSSE`/`useAllJobsSSE` and `jobStore`, reconciling from the durable rows after an SSE gap, job labels, the partial-failure line and the stale-thumbnail warning with its terminal-emit ordering rule |
| [invalidation.md](frontend/invalidation.md) | What a finished job invalidates: the single-job and id-list watcher patterns, `TopBar`'s global watcher, `IMAGE_MODIFYING_JOB_TYPES` and `LIVE_IMAGE_JOB_TYPES`, the import and rescan branches, detection and per-image invalidation |
| [storage-keys.md](frontend/storage-keys.md) | The `constants/storage.ts` key registry: one row per `localStorage`/`sessionStorage` key, the six component-local exceptions, `getGalleryPageSize()` and the rule for adding a key |

## Where things live

Each row names the file that **owns** that code. A `+` clause is a second genuine owner,
not a see-also, and says which part of the code it owns.

| Editing… | Read |
|---|---|
| `frontend/src/store/*` (`selectionStore`, `uploadStore`, `errorConsoleStore`, `uiPrefsStore`) | `docs/dev/frontend/core.md` § Frontend state; + `docs/dev/frontend/jobs.md` for `jobStore`, + `docs/dev/panes-routing.md` for `paneStore` |
| `frontend/src/components/gallery/SelectionToolbar.tsx` | `docs/dev/frontend/core.md` |
| `frontend/src/components/common/ErrorConsole.tsx`, `ErrorBoundary.tsx`, `CopyErrorsButton.tsx`, `FileDropGuard.tsx` | `docs/dev/frontend/core.md` |
| `frontend/src/components/common/NumberField.tsx` | `docs/dev/video/extract-controls.md` § NumberField for its contract; + `docs/dev/frontend/core.md` for its index entry |
| `frontend/src/constants/*`, the modules with a section of their own | `docs/dev/frontend/constants.md` |
| `frontend/src/constants/captionModels.ts` | `docs/dev/captioning.md` |
| `frontend/src/constants/aestheticModels.ts`, `styleModes.ts` | `docs/dev/quality.md` |
| `frontend/src/constants/aspectRatios.ts` | `docs/dev/detection/crop.md` |
| `frontend/src/constants/exportWorkflow.ts` | `docs/dev/comfyui/run-start.md` |
| `frontend/src/constants/storage.ts` | `docs/dev/frontend/storage-keys.md`; + `docs/dev/persistence.md` for `PERSIST_DEBOUNCE_MS` |
| `frontend/src/utils/apiError.ts` | `docs/dev/frontend/constants.md` § Shared non-constant helpers |
| `frontend/src/hooks/useSSE.ts`, `frontend/src/store/jobStore.ts`, `frontend/src/utils/jobReconcile.ts` | `docs/dev/frontend/jobs.md` |
| A job's label, the Logs page's failure line, the stale-thumbnail warning | `docs/dev/frontend/jobs.md` |
| `frontend/src/hooks/useTopBarJobEvents.ts` (the job watcher, mounted by `frontend/src/components/layout/TopBar.tsx`), `frontend/src/utils/throttledInvalidate.ts`, `frontend/src/utils/detectionQueries.ts` | `docs/dev/frontend/invalidation.md`; + `docs/dev/frontend/jobs.md` for the watcher's stale-thumbnail branch |
| A new job-triggering UI, or what a finished job must refresh | `docs/dev/frontend/invalidation.md`; + `docs/dev/frontend/jobs.md` for watching its progress |
