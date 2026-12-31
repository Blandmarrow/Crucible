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

Agreed workflow for executing queued splits safely across sessions (Batch 1 on `refactor/pre-m14-code-splits` — `frontend/src/types/index.ts`, `backend/services/analyst_tools/`, and `frontend/src/pages/GalleryPage.tsx` — merged to `main` in PR #333; Batch 2 complete on `refactor/pre-m14-code-splits-2`):

- **One branch, one commit per split:** Land the queued pre-M14 splits on one branch (`refactor/pre-m14-code-splits-2`) with one atomic, behavior-preserving commit per file split (plus a preceding commit for any new characterization test). That lets the full batch be tested together before merging to `main` while keeping each move easy to review or revert. Wait for explicit user go-ahead before creating the branch, committing, pushing, or merging.
- **Batch 2 3-session grouping (`refactor/pre-m14-code-splits-2`, complete):** Session 1 split `frontend/src/components/layout/Sidebar.tsx` + `frontend/src/components/layout/TopBar.tsx`; Session 2 split `backend/services/analyst_context/` + `backend/services/chat_runner/`; Session 3 split `backend/services/analyst_actions/` and ran full `qa-smoke` before merging to `main`.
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
  - Run `python scripts/check_code_health.py --fail-on-shrink`, then separately `python scripts/check_code_health.py --check-baseline-diff main` (each mode exits on its own), and `python scripts/check_docs.py`.
  - Optionally do a quick live-browser visual check on the Gallery page for layout and styling sign-off before merging.

## Queue

## backend/services/visual_audit_service.py

- **Added:** 2026-12-31 (SLOC: 1690, legacy ceiling: 1674, cap: 600)
- **Priority:** next-touch
- **Extracts:** `_CallOutcome`, `_AuditCaller`, `_extract_error_detail`, `_encode_image_for_audit`, `_run_audit_job`, and `_execute_audit_waves` (LLM invocation, PNG/JPEG fallback, structured parse/retry, and concurrent wave loop)
- **Proposed target:** backend/services/visual_audit_runner.py (with resolution/estimation helpers `resolve_audit_batch_mode`, `resolve_audit_sizing`, `_estimate_tokens_for_audit`, `estimate_audit_run` optionally in backend/services/visual_audit_sizing.py if needed to stay under 600 SLOC)
- **Why this seam:** run CRUD, result listing, verdict overrides, and settlement share no mutable call/retry state with the `_AuditCaller` + `_execute_audit_waves` execution loop (~1,020 lines)
- **Watch for:** `backend/tests/test_visual_audit.py` and `backend/tests/test_analyst_plans.py` import/patch helpers on `visual_audit_service` (e.g. `job_queue`, `make_client`, `model_probes`); keep thin re-exports or update patch targets, and keep zero `backend.routers` imports (`test_router_import_guard.py`)
- **Test command:** `pytest backend/tests/test_visual_audit.py backend/tests/test_analyst_plans.py backend/tests/test_model_probes.py -q`

## backend/tests/test_attribute_tagger.py

- **Added:** 2026-12-31 (SLOC: 1158, legacy ceiling: 1136, cap: 900)
- **Priority:** next-touch
- **Extracts:** resume/retry, rubric-drift, untried-before-failed ordering, `resume-estimate`, shutdown reconciliation, and `/tag-options` route serialization tests (`test_retry_old_calibration_job_refused_after_calibration_ready_or_full` through `test_tag_options_route_serializes_vision_status_and_cap_fields`)
- **Proposed target:** backend/tests/test_attribute_tagger_resume.py
- **Why this seam:** core tagging/calibration/batching tests (first half) and resume/estimate/options lifecycle tests (second half) share only `_png_bytes` and `_setup_dataset_and_provider`, which can live in a small shared helper or stay duplicated as minimal fixtures
- **Watch for:** keep `api_env` / `fake_llm` fixture usage unchanged and verify both files pass independently and under `-n auto`
- **Test command:** `pytest backend/tests/test_attribute_tagger.py -q`

## backend/tests/test_chat_tools.py

- **Added:** 2026-12-31 (SLOC: 1280, legacy ceiling: 1274, cap: 900)
- **Priority:** next-touch
- **Extracts:** vision-window budgeting, measured `image_tokens`, and Round 2+ `tokens_in` safety-net tests (`_setup_vision_many`, `_send_images`, `test_viewing_past_eight_images_trims_later_tool_text_to_fit_window` through `test_small_window_server_overshoot_keeps_tool_floor_until_window_full`)
- **Proposed target:** backend/tests/test_chat_tools_vision_budget.py
- **Why this seam:** those ~680 lines test context-window / image-token accounting with their own `_setup_vision_many` / `_send_images` helpers, cleanly separate from core tool-loop round-trip, leak-guard, and privacy tests
- **Watch for:** shared `_call`, `_setup`, `_chat_requests`, `_offered`, `_rows` helpers — move or copy minimal helpers so both test modules run standalone
- **Test command:** `pytest backend/tests/test_chat_tools.py -q`

## frontend/src/components/health/BatchTaggerModal.tsx

- **Added:** 2026-12-31 (SLOC: 540, legacy ceiling: 533, cap: 350)
- **Priority:** next-touch
- **Extracts:** pre-run estimator card (`formatSentResolution`, `freshEmptyMultiAxes`, token/batch/budget/auto-probe summary markup) and input validation/sizing helpers (`effective1x1Px`, `effectiveCellPx`, `effectiveSheetPx`)
- **Proposed target:** frontend/src/components/health/BatchTaggerEstimatePanel.tsx
- **Why this seam:** the estimator readout is a pure presentational section over `estimate`, `estError`, `axes`, and `selectedAxes` with no form-submission state
- **Watch for:** keep `data-testid` attributes (`tagger-estimate-panel`, `tagger-empty-multi-hint`, `tagger-auto-probe-hint`) intact for `frontend/e2e/attributes.spec.ts` and `frontend/e2e/auto-probes.spec.ts`; preserve Fast Refresh (component-only default export)
- **Test command:** `Set-Location frontend; npm run build; npm run typecheck:e2e`
