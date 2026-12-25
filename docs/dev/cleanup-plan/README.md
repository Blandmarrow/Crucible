# Structural cleanup plan: four bugs, then targeted consolidation

From an architecture review on 2026-10-31, at commit c6ce4af. Progress is in
[m8-structural-cleanup.md](../roadmap-archive/m8-structural-cleanup.md), and the open stages
wait under [roadmap.md](../roadmap.md) § Waiting. This is a recommendation the owner asked to have tracked, not
a ruling, so nothing here has an entry in the decision log yet. Line numbers are from that
commit and will drift, so find code by the function named beside them.

**Lifecycle**: this file is transient. As each stage lands, move what stays true into the topic
file that owns the code. When the milestone finishes, delete this folder and its
`TRANSIENT_DIRS` entry in `scripts/check_docs.py`.

## The finding

The codebase does not need a broad restructure. Imports point the right way, with one
router-to-router import (`labels.py` to `images.py`) and no cycles found. The long functions are
mostly single transactions.

The real cost is **duplicated logic**, and moving code between files does not fix that. About 11
of the 32 postmortems, by one reader's judgement, come from several copies of a rule where one
missed a fix: PM-003, 005, 007, 009, 010, 013, 014, 015, 023, 026, 029. None is clearly caused
by a file being long. The project's existing answer is the right pattern: one writer plus a
guard, as with `utils.record_in_place`. Prefer that to a file split wherever both would work.

## Stage 1: the bugs (landed 2026-11-02)

B1–B4 are fixed on `fix/m8-stage1-bugs`, each with a test that failed first. What stays true now
lives in the topic files: `docs/dev/image-edit-job.md` (the gate, chunking,
stats refresh and the detail page's outcome read), `docs/dev/frontend/jobs.md` (upscale and LUT
in the `failed_count` convention, `backend/job_outcome.py`), `docs/dev/shared-utilities.md` (the
gate-only rule and the rename exemption), `docs/dev/detection/inpaint.md` and CLAUDE.md § Key invariants.

Two things went differently from the plan above. Inpaint was *not* the model to copy for B4: it
wrote the resolved path back into the row, which breaks a linked `datasets_dir`, so every site,
inpaint included, now gates and keeps the stored form. And video re-extraction's `_rewrite` was an
eighth in-place writer the review missed; it is gated too. B3's test pins `chunked` with a spy
rather than `setlimit`, since `chunked`'s 10,000 default sits above any limit low enough to test.

### Stage 1 follow-ups

Found while fixing, and by an independent review of the branch on 2026-11-02. Items 1–6 landed
on `fix/m8-stage1-followups`. Each backend fix has a test that failed first; item 2 is a doc
fix, and the frontend halves of 4 and 6 have no test, since the repo has no frontend unit tests
and no e2e journey can run an upscale. What stays true lives in the files named beside them:

1. **Thumbnails gated** at every in-place site CLAUDE.md lists, crop+upscale's job included, as
   inpaint already did. A refusal is a stale tile, not a failed edit. CLAUDE.md § Key
   invariants, `utils.contained_path`'s docstring.
2. **The `failure_summary` claim corrected**, not the code: captioning's cause-based headline
   says more than a file list would. `docs/dev/frontend/jobs.md`.
3. **Chunked:** detection crop's and the detection run's request-time lookups, and the batch
   resize and crop jobs' id loads. Every loop over a client's list now dedupes it first, which
   one `IN` used to do for free (`utils.chunked`'s docstring). The rest of the class is item 9.
4. **The detail-page toast names its cause.** Upscale and LUT write `missing` beside `skipped`.
   `docs/dev/image-edit-job.md` § The run's outcome.
5. **Stats refresh on a partway failure** for upscale, LUT and inpaint, through
   `dataset_service.refresh_stats_after_abort` around `_run` rather than a `try/finally`
   inside it. Same section.
6. **The detail-page race closed** with a generation ref per tool. Same section.

Items 8–11 merged on 2026-11-07 as PRs #114 and #115, each backend fix with a test that
failed first. What stays true lives in the files named beside them:

8. **Every in-place edit job keeps a refusal's reason**: detection crop, batch resize and crop,
   inpaint and re-extraction write `failed_count` and `failure_summary`, through
   `job_outcome.note_failure`, and the three forms with a UI toast it.
   `docs/dev/frontend/jobs.md` § The partial-failure line on the Logs page.
9. **Every client id list is chunked or capped** before it reaches an `IN`, except batch move
   and copy to another dataset, which wait for M4. `_apply_bulk_filters` answers 422 above
   `SELECT_ALL_ID_CAP` instead of chunking. `docs/dev/shared-utilities.md` (`chunked`),
   `docs/dev/bulk-ops.md`.
10. **Batch resize and crop, and detection crop, refresh stats on a partway failure** through
    item 5's `_run_with_stats` wrapper. `docs/dev/bulk-image-jobs.md`,
    `docs/dev/detection/crop.md`.
11. **A dataset joins `touched` before its commit** at every replace site, which closes the
    hard-cancel edge. The shutdown edge is accepted rather than fixed:
    `docs/dev/backend-infrastructure.md` § Shutdown: stopping the job queue, and
    `refresh_stats_after_abort`'s docstring.

Item 14 merged on 2026-11-08 as PR #116:

14. **Every batch copy branch commits its row before the thumbnail**: the upscale and LUT
    loop and detection crop now take inpaint's PM-013 Tier 1 order, so a thumbnail raise is
    a counted `thumbnails_stale`, not a failed run that rolls back every copy row.
    `docs/dev/image-edit-job.md` § Copy mode commits each row before its thumbnail.

Still open:

7. **Crop+upscale's replace job** completes with `processed: 0` when its row vanished mid-run,
   and the detail page still toasts "Crop & upscale applied". An edge case; stage 6 replaces
   that effect.
9. **Batch move and copy to another dataset** still bind every id in one `IN` and are not
   capped. They wait for M4, which rewrites both routes.
12. **After navigating away mid-job, the detail page refreshes the wrong image.** The upscale and
    LUT completion effects invalidate `["image", imageId]` for the image now on screen, not the
    one edited, and the stale-outcome branch item 6 added skips `injectNavId` for a copy-mode
    result, so the new image is missing from the arrows until the gallery refetches. Stage 6
    replaces both effects, so it is folded in there, as item 7 is.
13. **The detail page's toolbar overflows under the right-hand panel.** With the upscale or LUT
    tool open, Run sits beneath the info panel at a 1280px viewport, and at 1700px once the
    gallery arrows are in the toolbar too, so it cannot be clicked;
    `frontend/e2e/detail-edit-outcome.spec.ts` sets a 1920px viewport to get past it. Seen only
    in Playwright's Chromium so far, so confirm by hand first. Stage 6 moves those controls into
    forms, so it is folded in there.
15. **`images.py`'s two single-image copy paths still cut the thumbnail before the row**:
    the synchronous copy crop (`POST /images/{id}/crop` without an upscale) and the new-file
    `crop_upscale` worker. A raise there leaves one orphan file and no row, not a batch
    rollback, so this is milder than item 14 was. PM-013's last open Tier 3 instances. They
    wait for M4, which rewrites `images.py`, and fit stage 8. Found while fixing item 14.

## Stages 2 to 4: no port conflict

No port branch touches `upscaling.py`, `lut.py`, `inpaint.py`, `detection.py`, the upscale and
LUT forms or `DatasetsPage.tsx`.

- **Stage 2 (landed on `refactor/m8-stages-2-3`): one helper for a job's image scope.**
  `services/image_scope.py` holds `resolve_scope_ids`, `scope_query` and `flag_exclusions`,
  indexed in `docs/dev/shared-utilities.md`. Upscale, LUT, inpaint and `crop_to_detection` use
  the resolver; the detection run, detection bulk delete, caption bulk edit and captioning's
  `exclude_flags` use the parts that match them. There was no behaviour change: captioning's
  request models already 422 an unknown flag, so `flag_exclusions` dropping one changes nothing there.
- **Stage 3 (landed on the same branch): a shared job loop for upscale and LUT.**
  `services/image_edit_job.py`, described in `docs/dev/image-edit-job.md`.
  Inpaint and `crop_to_detection` stayed out: their count keys, commit order and model lease
  would each need a flag. One intended change: a LUT replace now writes `width`/`height` from
  the result, as an upscale does. A grade keeps the size, so the values are the same.
- **Stage 4 (merged 2026-11-08 as PR #117): `DatasetsPage` dialogs.** Five independent forms moved into `frontend/src/components/datasets/`, taking the
  page from 1,805 lines to 1,334. One addition kept behaviour the same: each dialog's mutation
  has a shared `mutationKey`, read through `useIsMutating`, because a mutation owned by a
  dialog that unmounts no longer keeps a reopened dialog's submit disabled.
  `docs/dev/datasets-page.md`.

### Found during stages 2 and 3, left as they were

A consolidation stage changes no behaviour, so these were recorded rather than fixed:

- **Two id-list conventions.** The stage 2 sites treat `image_ids: []` as "nothing", but
  `score_quality`, style similarity, `run_captioning`, `run_pipeline` and the exports test
  `if body.image_ids:`, so an empty list widens to the whole dataset. M6 §4 calls score and
  caption with id lists, so it must skip a stage with no ids rather than send `[]`.
- **No scope 404s on an unknown `dataset_id`.** It reads as an empty scope, and upscale, LUT,
  inpaint and detection crop still enqueue a job of 0 items, where the detection run, scoring
  and captioning answer `{"job_id": null}`.
- **Flags with explicit ids differ by site.** The stage 2 sites ignore flags when ids are
  given; `_apply_bulk_filters`, caption bulk edit and captioning apply them. Stage 8 is the
  place to settle that, with `_apply_bulk_filters`.
- **Export's flag filter runs in Python**, after the query, so it is not `flag_exclusions`.

## Stages 5 to 8: after M4 and M7

These files carry port changes. M4 changes `GalleryPage` by 187 lines and `images.py` by 161;
`ImageDetailPage` and `SelectionToolbar` are changed by both M4 and M7.

- **Stage 5: `SelectionToolbar` dialogs into forms**, following `UpscaleForm` and `LutForm`. It is
  about 80 lines of toolbar plus 14 inline dialogs, and about 85% moves out. Keep `anyModalOpen`
  (fed to the Delete key handler) and `jobFormRunning` working by having each form report upward.
- **Stage 6: the detail page's inline tools.** Replace upscale and LUT with the existing forms,
  then move out the AI caption panel and the detect modal's fields. The forms need a new callback,
  because the page opens the new image after a copy-mode run. The arrow and Delete handlers read
  many of these states, so an extracted tool must report whether it is open.
- **Stage 7: `StatsPage` into files.** About 60% is already separate functions, so this is a move
  with no state change.
- **Stage 8: split `backend/routers/images.py` by section**, and move `_apply_bulk_filters` out. It
  has the most changes and fix commits of any file, and its sections are mostly independent.
  The filter and ordering section moved earlier, as Step 4b of
  [Decision 25](../roadmap-archive/decision-25-analyst-loop.md).

## Any time (both done 2026-11-08 on `chore/m8-any-time`)

- Add a coverage config with `concurrency = greenlet,thread`, and update
  `docs/dev/backend-tests.md`. The documented `--cov=backend` loses lines after an `await`:
  `images.py` reads 50% instead of 87%. Done 2026-11-08 as `.coveragerc`: `images.py` went
  from 55% to 89% and the backend total, tests and migrations omitted, reads 78%.
- Correct CLAUDE.md § Data flow, which says logic lives in the service layer. Job bodies are
  closures in routers, and apart from stage 3's upscale and LUT loop that stays true after this
  plan. Done 2026-11-08; the rewrite also names `run_service.py`'s automated runs.

## Leave alone

| Code | Why |
|---|---|
| `version_service.restore_snapshot` | One ordered transaction; splitting names the coupling but does not remove it |
| `dataset_service.duplicate_dataset` | The same, though its two copy strategies could be extracted |
| `GalleryPage` filter and persistence core | One ordered unit, and the site of PM-012 |
| `CaptioningPage`, `ExportPage`, `SettingsPage` | Cohesive, or already split by tab |
| `utils.py` | Well indexed, and a split changes every importer |
| Moving all job bodies into services | High churn, and does not fix the duplication by itself |

## What will bite

- `backend/tests/test_labels_survive_rebuild_paths.py` and `test_video_lineage_mirrors.py` walk
  named functions, so moving a job body fails or silently changes what they count. Update them
  in the same commit and check they still see the moved code.
- Job bodies import `AsyncSessionLocal` inside the function because `conftest.py` rebinds it. A
  module-level import in extracted code bypasses the test database.
- Tests patch router attributes, such as `upscale_image_sync` and `apply_lut_sync` on the router
  modules. Moved code breaks those patches.
- Module-level state must not be duplicated: `_stats_cache`, `dataset_busy._busy`, and
  `_poster_locks` and `_poster_failures` in `videos.py`.
- Gallery's persistence blob, `liveStateRef` and the unmount save are one ordered unit. The
  detail page's `navRefreshSeq` effect relies on a deliberate gap in its dependencies.

## Safety net at the review

Backend: 1,346 passed, 9 skipped, 75% coverage excluding tests and migrations. `images.py` is at
87% and `videos.py` at 94%, but `comfy.py` is at 58% and `captioning.py` at 63%, so add tests
before moving those two. Frontend: no unit tests, only 32 Playwright specs, not run during the
review. They are the only check on a dialog extraction beyond the build, so keep each extraction
small and run `modal-a11y.spec.ts` after it.
