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

Agreed workflow for executing queued splits safely across sessions (Batch 1 on `refactor/pre-m14-code-splits` — `frontend/src/types/index.ts`, `backend/services/analyst_tools/`, and `frontend/src/pages/GalleryPage.tsx` — merged to `main` in PR #333; Batch 2 queued below ahead of M14):

- **One branch, one commit per split:** Land the queued pre-M14 splits on one branch (`refactor/pre-m14-code-splits-2`) with one atomic, behavior-preserving commit per file split (plus a preceding commit for any new characterization test). That lets the full batch be tested together before merging to `main` while keeping each move easy to review or revert. Wait for explicit user go-ahead before creating the branch, committing, pushing, or merging.
- **Batch 2 3-session grouping (`refactor/pre-m14-code-splits-2`):** Session 1 splits `frontend/src/components/layout/Sidebar.tsx` + `frontend/src/components/layout/TopBar.tsx`; Session 2 splits `backend/services/analyst_context.py` + `backend/services/chat_runner.py`; Session 3 splits `backend/services/analyst_actions.py` and runs full `qa-smoke` before merging to `main`.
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
- **Priority:** urgent (pre-M14 Batch 2)
- **Extracts:** fenced-block parser (`ParsedAction`, `parse`, `parse_with_dropped`, `store`), DB/job lifecycle (`preview`, `confirm`, `reject`, `undo`, `settle_after_job`, `mark_interrupted`), recaption trial continuation (`continue_recaption_preview`, `continue_recaption`), Plan-and-Run helpers (`start_plan_score_job`, `execute_plan_tier1_action`), and per-action handler families (scoring/thresholds, folder/reject moves, duplicates, captioning/check, labels, upscale, look_for)
- **Proposed target:** backend/services/analyst_actions/ package (leaf types/scope, parser, lifecycle, recaption, plan_helpers, and domain handler submodules) with a thin __init__.py facade re-exporting public entrypoints
- **Why this seam:** action parsing, confirmation/undo lifecycle, and individual action families share only `Scope`/`Action`/`Outcome` contracts and mutate independent domains; M14 touches `prompt_section` guide gating and may add training-run actions
- **Watch for:** `backend/tests/test_router_import_guard.py` pins exact `(file, router)` allowlist pairs (`analyst_actions.py` holds 9 imports across 2 routers — update allowlist paths if those move); 15+ test files monkeypatch `analyst_actions.*` (e.g. `backend/tests/test_chat_actions.py`, `backend/tests/test_chat_action_snapshot.py`, `backend/tests/test_analyst_plans.py`, `backend/tests/test_pass1c_hardening.py`) — grep `monkeypatch`/`patch` before moving callers into submodules; `backend/workers/job_queue.py` imports `settle_after_job`
- **Test command:** `pytest backend/tests/test_chat_actions.py backend/tests/test_chat_action_snapshot.py backend/tests/test_chat_caption_action.py backend/tests/test_chat_caption_edits.py backend/tests/test_chat_check_action.py backend/tests/test_chat_content_groups_action.py backend/tests/test_chat_file_actions.py backend/tests/test_chat_label_action.py backend/tests/test_chat_look_for_action.py backend/tests/test_chat_recaption_action.py backend/tests/test_chat_scoped_actions.py backend/tests/test_chat_threshold_action.py backend/tests/test_chat_upscale_action.py backend/tests/test_analyst_plans.py backend/tests/test_router_import_guard.py -q`

## backend/services/analyst_context.py

- **Added:** 2026-12-30 (SLOC: 1809, cap: 600)
- **Priority:** urgent (pre-M14 Batch 2)
- **Extracts:** system prompts, `OTHER_PAGES`, privacy categories, `BuiltContext`/`Sizing` types & budget math (`resolve_loop_limits`, `default_sizing`, `size_budgets`, `effective_privacy`); context section builders (`_past_actions_section`, `_plans_section`, `_look_for_lines`, `_versioning_summary`, `_numbers_section`, `_identity_section`, `_notes_section`, `_tags_section`, `_sample_section`); tool-result rendering & privacy filtering (`tool_result_budget`, `format_tool_item`, `render_tool_result`, `format_tool_digest`); and top-level `build_context` assembly
- **Proposed target:** backend/services/analyst_context/ package (prompts/contracts/sizing, sections, tool_rendering, and builder) with a thin __init__.py facade re-exporting public symbols
- **Why this seam:** prompt/privacy/budget contracts, DB-backed section builders, and tool-result privacy rendering are independent layers; M14 adds `Training` to `OTHER_PAGES`, `has_training_runs` to `BuiltContext`, and training-run context/privacy formatting
- **Watch for:** `backend/tests/test_chat_attachments.py` and `backend/tests/test_chat_tools.py` monkeypatch `analyst_context.*`; `backend/tests/test_analyst_context.py` reads `frontend/src/api/chats.ts` to verify `PRIVACY_CATEGORIES` parity and checks `OTHER_PAGES` / `FIX_PAGES`; `backend/tests/test_router_import_guard.py` lists `backend.services.analyst_context` in `ISOLATED_MODULES`
- **Test command:** `pytest backend/tests/test_analyst_context.py backend/tests/test_analyst_guides.py backend/tests/test_analyst_plans.py backend/tests/test_chat_attachments.py backend/tests/test_chat_tools.py backend/tests/test_context_window.py backend/tests/test_user_docs.py backend/tests/test_router_import_guard.py -q`

## backend/services/chat_runner.py

- **Added:** 2026-12-30 (SLOC: 1755, cap: 600)
- **Priority:** urgent (pre-M14 Batch 2)
- **Extracts:** context-window/budget math (`context_status`, `overflow_detail`, `length_ending`, `first_token_limit`, `idle_limit`, `images_fitting_window`, `effective_tool_turn_chars`, `result_cap`), Plan-and-Run async wakeups (`_build_wakeup_prompt`, `_wait_for_chat_idle`, `_write_deterministic_wakeup_message`, `run_plan_wakeup`), and core send/tool-loop execution (`start`, `_execute`, `_run_tools`, `_finish`, `listen`, `cancel`, `cancel_chat`, `cancel_dataset`, `deleting`)
- **Proposed target:** backend/services/chat_runner/ package (budgets/window math, plan_wakeup, and stream/tool-loop runner) with a thin __init__.py facade
- **Why this seam:** `run_plan_wakeup` (~630 raw lines) and pure budget/context-window sizing (~350 raw lines) are distinct responsibilities from interactive streaming and cancellation tracking; M14 threads `has_training_runs` and `view_training_samples` image delivery through the tool loop
- **Watch for:** `backend/tests/fake_llm.py` and 15+ chat/plan/hardening tests patch `chat_runner.*` module globals (e.g. `backend/tests/test_chat_send.py`, `backend/tests/test_chat_tools.py`, `backend/tests/test_context_sizing.py`, `backend/tests/test_context_window.py`, `backend/tests/test_analyst_plans.py`, `backend/tests/test_tool_probe.py`, `backend/tests/test_pass2b_probes_and_timeouts.py`); keep shared in-flight registries (`_active`, listeners) in one module so cancellation and `deleting()` never see split state; `backend/tests/test_router_import_guard.py` covers `chat_runner`
- **Test command:** `pytest backend/tests/test_chat_send.py backend/tests/test_chat_tools.py backend/tests/test_context_sizing.py backend/tests/test_context_window.py backend/tests/test_analyst_plans.py backend/tests/test_tool_probe.py backend/tests/test_router_import_guard.py -q`

## frontend/src/components/layout/Sidebar.tsx

- **Added:** 2026-12-30 (SLOC: 854, cap: 350)
- **Priority:** urgent (pre-M14 Batch 2)
- **Extracts:** inline SVG navigation icons (`IcoDatasets`..`IcoGpu`), hardware meter footer (`MeterRow` + polling footer), `NavItem`, and `DatasetSwitcherRow` (popover switcher + version panel row)
- **Proposed target:** frontend/src/components/layout/SidebarIcons.tsx, frontend/src/components/layout/SidebarMeters.tsx, frontend/src/components/layout/SidebarNavItem.tsx, frontend/src/components/layout/DatasetSwitcherRow.tsx, keeping `frontend/src/components/layout/Sidebar.tsx` as the thin layout shell
- **Why this seam:** static SVG icons, hardware telemetry meters, and the dataset/version switcher popover have separate state and change independently from the lifecycle navigation shell; M14 adds the `Training` item under `SHIP & ITERATE`
- **Watch for:** keep roving-tabindex arrow-key navigation intact across dataset, version, Automate, and lifecycle items (PR #331); keep `SWITCHABLE_SUBPAGES` and non-component constants in a `.ts` leaf (React Fast Refresh); verify narrow/global vs. dataset landmark alignment (`--sidebar-w: 240px`)
- **Test command:** `cd frontend && npm run build && npm run typecheck:e2e && npx playwright test e2e/ui-placement-pass-a.spec.ts e2e/keyboard-nav.spec.ts e2e/chat-beside.spec.ts`

## frontend/src/components/layout/TopBar.tsx

- **Added:** 2026-12-30 (SLOC: 1178, cap: 350)
- **Priority:** urgent (pre-M14 Batch 2)
- **Extracts:** job-type sets, `PAGE_LABELS`, `PAUSED_PLAN_STATUSES`, `planPauseReasonShort`, and `handlePopoverArrowKeys` into a leaf `.ts` module; `PausedPlansPill`, `PausedRunsPill`, and `Breadcrumbs` into sibling subcomponents; global job SSE invalidation/toast reconciliation into a custom hook
- **Proposed target:** frontend/src/components/layout/topBarConstants.ts, frontend/src/components/layout/PausedPlansPill.tsx, frontend/src/components/layout/PausedRunsPill.tsx, frontend/src/components/layout/Breadcrumbs.tsx, and frontend/src/hooks/useTopBarJobEvents.ts
- **Why this seam:** paused-plan/paused-run popovers, breadcrumb labels, and global SSE job-invalidation plumbing are independent responsibilities; M14 adds `training: "Training"` to `PAGE_LABELS`
- **Watch for:** keep `IMAGE_MODIFYING_JOB_TYPES`, `LIVE_IMAGE_JOB_TYPES`, and `THUMBNAIL_EPILOGUE_JOB_TYPES` behavior and per-job high-water-mark invalidation identical (see `docs/dev/frontend/jobs.md`); keep non-component exports in a `.ts` leaf (React Fast Refresh)
- **Test command:** `cd frontend && npm run build && npm run typecheck:e2e && npx playwright test e2e/ui-placement-pass-a.spec.ts e2e/jobs-reconcile.spec.ts e2e/runs.spec.ts e2e/docs-browser.spec.ts`
