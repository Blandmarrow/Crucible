# Pending code splits

**Status: living.** A handoff queue, not a topic file: it has no Documentation Map row (listed in `NON_TOPIC_DEV_DOCS` in `scripts/check_docs.py`; preserve that entry on any future `docs-architecture` `--reconfigure`). One entry per oversized or coupled code file that needs a split, naming the seam.

Choosing a clean seam is easiest for the session that just read the file; executing a behavior-preserving split (moving code, fixing imports/monkeypatches, running tests) is safest at the **start** of a fresh session. Record the seam here after an urgent hotfix or retrofit survey, then execute the split **first** before the next feature touches that file. (Unlike doc splits in `pending-splits.md` — append now, split next session — code splits happen *before* feature work and queue here only as a hotfix/retrofit buffer.)

## How entries work

- The `##` heading MUST be the file's exact repo-relative POSIX path (case-sensitive, matching `scripts/check_code_health.py`).
- **Keep entries sorted alphabetically by path** under `## Queue` to prevent merge conflicts across parallel branches.
- **Write proposed new filenames as plain text, never in backticks** (`scripts/check_docs.py` FAILs on inline-code paths that do not exist yet).
- Append ` (structural)` to a heading for an under-cap file that still needs a semantic split (skips the staleness WARN).

```markdown
## backend/services/example_service.py

- **Added:** 2026-01-15 (SLOC: 740, cap: 600)
- **Priority:** next-touch | urgent | deferred
- **Extracts:** `build_report`, `format_csv`, `_score_bucket`
- **Proposed target:** backend/services/example_reporting.py
- **Why this seam:** reporting and CSV formatting share no mutable state with CRUD logic
- **Watch for:** `backend/tests/test_example.py` patches `example_service.now_utc` — keep re-export or update patch target; `routers/export.py` imports `build_report`
- **Test command:** `pytest backend/tests/test_example.py -q`
```

`Watch for` and `Test command` save the next session the most time: record monkeypatch targets, circular-import traps, route/ORM registration order, and Fast Refresh boundaries.

`scripts/check_code_health.py` parses only entries under `## Queue` (ignoring fenced code blocks) and warns in both directions:
- **Missing seam WARN**: a file in `PENDING_SPLITS_SCOPE` (default: healthy files in `+25` hotfix headroom or over cap, and legacy files using `+25` hotfix headroom) has no heading here.
- **Stale entry WARN**: a queued file no longer exists or has shrunk to `<= role_cap * SPLIT_TARGET_FRACTION` (default 75%), unless marked `(structural)`. Delete retired entries in the same PR as the split.

## Split verification & branch workflow

Agreed workflow for executing queued splits safely across sessions (starting with the urgent pre-M14 batch in order: `frontend/src/types/index.ts` → `backend/services/analyst_tools.py` → `frontend/src/pages/GalleryPage.tsx`):

- **One branch, one commit per split:** Land the urgent pre-M14 splits on one branch (proposed name: refactor/pre-m14-code-splits) with one atomic, behavior-preserving commit per file split (plus a preceding commit for any new characterization test). That lets the full batch be tested together before merging to `main` while keeping each move easy to review or revert. Wait for explicit user go-ahead before creating the branch, committing, pushing, or merging.
- **Resuming in a new session:** Check `git log main..HEAD` and `## Queue` below to see which splits have already landed, then pick up the next urgent item.
- **Per-split safety loop (repeat for every file):**
  1. **Baseline first:** Run the entry's `Test command` before editing and record exact pass counts.
  2. **Close coverage gaps first:** Verify every seam being extracted is covered by an automated test (for `frontend/src/pages/GalleryPage.tsx`, specifically check the generation-metadata modal and drag-and-drop overlay). If a seam has no test, add a characterization test and confirm it passes before moving code.
  3. **Move code only:** Move code verbatim with no bugfixes, feature edits, or logic rewrites in the split commit. For Python packages, audit every `monkeypatch`/`patch` target and confirm each new submodule imports cleanly in isolation (`python -c "import <pkg>.<submod>"`).
  4. **Verify immediately after the split:**
     - Re-run the entry's `Test command` and verify pass counts match or exceed baseline.
     - For frontend splits, run `npm run build` and `npm run typecheck:e2e`.
     - Run `python scripts/check_code_health.py --update-baseline --write` to lock in any shrunk legacy ceiling, then verify `python scripts/check_code_health.py --fail-on-shrink` exits 0.
     - Retire (or update) the file's entry under `## Queue`, and run `python scripts/check_docs.py`.
- **End-of-branch verification (before merging to `main`):**
  - Run the full `qa-smoke` suite (full backend `pytest`, `npm run build`, `npm run typecheck:e2e`, `npm run lint`, and full Playwright E2E suite).
  - Run `python scripts/check_code_health.py --fail-on-shrink --check-baseline-diff main` and `python scripts/check_docs.py`.
  - Optionally do a quick live-browser visual check on the Gallery page for layout and styling sign-off before merging.

## Queue

## backend/services/analyst_actions.py

- **Added:** 2026-12-30 (SLOC: 3762, cap: 600)
- **Priority:** next-touch
- **Extracts:** fenced-block parser (`ParsedAction`, `parse`, `parse_with_dropped`, `store`), DB/job lifecycle (`preview`, `confirm`, `reject`, `undo`, `settle_after_job`, `mark_interrupted`), recaption trial continuation (`continue_recaption_preview`, `continue_recaption`), Plan-and-Run helpers (`start_plan_score_job`, `execute_plan_tier1_action`), and per-action handler families (scoring/thresholds, folder/reject moves, duplicates, captioning/check, labels, upscale, look_for)
- **Proposed target:** backend/services/analyst_actions/ package (leaf types/scope, parser, lifecycle, recaption, plan_helpers, and domain handler submodules) with a thin __init__.py facade re-exporting public entrypoints
- **Why this seam:** action parsing, confirmation/undo lifecycle, and individual action families share only `Scope`/`Action`/`Outcome` contracts and mutate independent domains
- **Watch for:** `backend/tests/test_router_import_guard.py` pins exact `(file, router)` allowlist pairs (`analyst_actions.py` holds 9 imports across 2 routers — update allowlist paths if those move); 15+ test files monkeypatch `analyst_actions.*` (e.g. `backend/tests/test_chat_actions.py`, `backend/tests/test_chat_action_snapshot.py`, `backend/tests/test_analyst_plans.py`, `backend/tests/test_pass1c_hardening.py`) — grep `monkeypatch`/`patch` before moving callers into submodules; `backend/workers/job_queue.py` imports `settle_after_job`
- **Test command:** `pytest backend/tests/test_chat_actions.py backend/tests/test_chat_action_snapshot.py backend/tests/test_chat_caption_action.py backend/tests/test_chat_caption_edits.py backend/tests/test_chat_check_action.py backend/tests/test_chat_content_groups_action.py backend/tests/test_chat_file_actions.py backend/tests/test_chat_label_action.py backend/tests/test_chat_look_for_action.py backend/tests/test_chat_recaption_action.py backend/tests/test_chat_scoped_actions.py backend/tests/test_chat_threshold_action.py backend/tests/test_chat_upscale_action.py backend/tests/test_analyst_plans.py backend/tests/test_router_import_guard.py -q`

## backend/services/analyst_tools.py

- **Added:** 2026-12-30 (SLOC: 3499, cap: 600)
- **Priority:** urgent (pre-M14 split PR)
- **Extracts:** leaf contracts and filter resolution (`Outcome`, `ToolCtx`, `Tool`, `ScoreBound`, `AttrClause`, `ToolFilter`, `resolve_filter`, `stratified_page`), read/browse tools (`list_snapshots`, `get_finding`, `sample_captions`, `count_images`, `get_image`, `view_images`, `list_images`, `tag_stats`, `compare_snapshot`, `source_stats`, `breakdown`), search/dedupe/set tools (`search_visual`, `find_near_duplicates`, `make_set`), planning/quota/docs tools (`solve_quota`, `propose_plan`, `get_guide`, `search_docs`, `read_doc`), and registry dispatch (`offered`, `tool_specs`, `run_tool`)
- **Proposed target:** backend/services/analyst_tools/ package (leaf filter/contracts, browse/stats tools, search/sets tools, planning/docs tools, and registry) with a thin __init__.py facade
- **Why this seam:** M14 Phase 5b adds 4 training tools (`list_training_runs`, `compare_training_runs`, `view_training_samples`, `get_guide("training")`); splitting by tool family lets M14 land cleanly in a dedicated training-tools submodule rather than appending to a 3,500-SLOC monolith
- **Watch for:** `backend/tests/test_router_import_guard.py` lists `analyst_tools` in `ISOLATED_MODULES`; tests monkeypatch `analyst_tools.*` (`backend/tests/test_analyst_tools.py`, `backend/tests/test_analyst_guides.py`, `backend/tests/test_analyst_plans.py`, `backend/tests/test_quota_solver.py`, `backend/tests/test_look_for_runs.py`, `backend/tests/test_chat_content_groups_action.py`, `backend/tests/test_pass3_audit_and_cleanup.py`) — keep facade re-exports or update patch targets atomically; `resolve_filter` and `ToolFilter` are imported by `backend/services/analyst_actions.py`, `backend/services/analyst_breakdown.py`, and `backend/services/analyst_plan_service.py`
- **Test command:** `pytest backend/tests/test_analyst_tools.py backend/tests/test_analyst_guides.py backend/tests/test_analyst_refs.py backend/tests/test_image_sets.py backend/tests/test_make_set.py backend/tests/test_near_duplicates.py backend/tests/test_user_docs.py backend/tests/test_router_import_guard.py -q`

## backend/services/chat_runner.py

- **Added:** 2026-12-30 (SLOC: 1755, cap: 600)
- **Priority:** next-touch
- **Extracts:** context-window/budget math (`context_status`, `overflow_detail`, `length_ending`, `first_token_limit`, `idle_limit`, `images_fitting_window`, `effective_tool_turn_chars`, `result_cap`), Plan-and-Run async wakeups (`_build_wakeup_prompt`, `_wait_for_chat_idle`, `_write_deterministic_wakeup_message`, `run_plan_wakeup`), and core send/tool-loop execution (`start`, `_execute`, `_run_tools`, `_finish`, `listen`, `cancel`, `cancel_chat`, `cancel_dataset`, `deleting`)
- **Proposed target:** backend/services/chat_runner/ package (budgets/window math, plan_wakeup, and stream/tool-loop runner) with a thin __init__.py facade
- **Why this seam:** `run_plan_wakeup` (~630 raw lines) and pure budget/context-window sizing (~350 raw lines) are distinct responsibilities from interactive streaming and cancellation tracking
- **Watch for:** `backend/tests/fake_llm.py` and 15+ chat/plan/hardening tests patch `chat_runner.*` module globals (e.g. `backend/tests/test_chat_send.py`, `backend/tests/test_chat_tools.py`, `backend/tests/test_context_sizing.py`, `backend/tests/test_context_window.py`, `backend/tests/test_analyst_plans.py`, `backend/tests/test_tool_probe.py`, `backend/tests/test_pass2b_probes_and_timeouts.py`); keep shared in-flight registries (`_active`, listeners) in one module so cancellation and `deleting()` never see split state; `backend/tests/test_router_import_guard.py` covers `chat_runner`
- **Test command:** `pytest backend/tests/test_chat_send.py backend/tests/test_chat_tools.py backend/tests/test_context_sizing.py backend/tests/test_context_window.py backend/tests/test_analyst_plans.py backend/tests/test_tool_probe.py backend/tests/test_router_import_guard.py -q`

## frontend/src/pages/GalleryPage.tsx

- **Added:** 2026-12-30 (SLOC: 3062, cap: 600)
- **Priority:** urgent (pre-M14 split PR)
- **Extracts:** pure filter/saved-state sanitizers (`sanitizeScoreFilters`, `sanitizeAttrClauses`, `sanitizePreviousFilters`, `isLinkSpecStillActive`, `loadSavedState`, `writeSavedState`, `isInSubtree`, `withoutSubtree`), subfolder tree sidebar & context menu, drag-and-drop/chat-drop overlay (`DragOverlay`), filter toolbar row & removable filter/attribute chips, and generation-metadata modal
- **Proposed target:** frontend/src/utils/galleryState.ts (leaf sanitizers & localStorage state), frontend/src/components/gallery/SubfolderSidebar.tsx, frontend/src/components/gallery/GalleryFilterBar.tsx, frontend/src/components/gallery/GalleryDragOverlay.tsx, and a drag/subfolder hook under frontend/src/hooks/
- **Why this seam:** pure localStorage/link sanitizers, sidebar tree rendering, filter bar presentation, and drag-overlay JSX are independently testable regions around `GalleryPage`'s core query/selection coordinator
- **Watch for:** **PM-012 mount/debounce effect coupling** (`docs/dev/postmortems/PM-012-mount-debounce-reset-restored-gallery-page.md`): do NOT split mutually dependent `useState`/`useEffect` chains for `loadSavedState`, debounced filter inputs (`input === committed` bail), `appliedSubfolder`/`linkedSubfolder` deep-link refs, and `writeSavedState` across separate files — keep those coupled lifecycle effects together in one hook/file; respect `react-refresh/only-export-components` (pure helpers in .ts, components in .tsx)
- **Test command:** `cd frontend && npm run build && npm run typecheck:e2e && npx playwright test e2e/gallery-restore.spec.ts e2e/gallery-filter-row.spec.ts e2e/gallery-subfolders.spec.ts e2e/gallery-select-all.spec.ts e2e/gallery-nav-filters.spec.ts`

## frontend/src/types/index.ts

- **Added:** 2026-12-30 (SLOC: 487, cap: 500)
- **Priority:** urgent (pre-M14 split PR)
- **Extracts:** domain type modules for versioning (`Branch`, `Version`, `VersionDiff`), datasets & stats (`Dataset`, `DatasetStats`, `SubfolderInfo`), images & detections (`ImageListItem`, `ImageDetail`, `GenerationMetadata`, `Detection`, `ResolvedProvenance`, `CaptionData`), jobs (`Job`, `JobRetryResult`, `JobProgress`), tags/synonyms (`BooruTag`, `TagCheckResponse`, `DictionaryStatus`, `SynonymsResponse`), video (`Video`, `CropRect`, `VideoProbeResult`, `VideoExtractRequest`, `VideoReextractRequest`, `VideoFramesSummary`), and models/captions (`ModelInfo`, `Wd14ModelInfo`, `OllamaModel`, `SimilarCaptionsOut`)
- **Proposed target:** domain files under frontend/src/types/ (versioning.ts, datasets.ts, images.ts, jobs.ts, tags.ts, video.ts, models.ts) re-exported from a thin frontend/src/types/index.ts barrel
- **Why this seam:** `frontend/src/types/index.ts` is at 487/500 SLOC (13 lines from cap) before M14 adds training-run types; splitting by domain keeps every type file small while preserving all existing `../types` imports via re-exports
- **Watch for:** **`backend/tests/test_version_sources.py` reads `frontend/src/types/index.ts` by literal path** (line 23) to parse the `Version["source"]` union — update `backend/tests/test_version_sources.py` in the same PR to read the new versioning types file (or walk frontend/src/types/*.ts); sibling type files must import each other directly, never through the index.ts barrel (avoids circular TDZ issues)
- **Test command:** `pytest backend/tests/test_version_sources.py -q` and `cd frontend && npm run build && npm run typecheck:e2e`
