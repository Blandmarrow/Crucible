# Plan-and-Run Auto Mode

**Status: living.** M13 Phase 4 ([decision 27](../decisions/27-analyst-plan-and-run.md)): the
dataset analyst drafts a validated multi-step curation plan via `propose_plan`, obtains one
approval on a Plan Card in Analyst Chat, and executes Tier 0 (plus optional double-opt-in
Tier 1) steps start-to-finish with resumable background jobs, drift guards, unified
`source="plan_job"` budgeting, and KV-cache-preserving async wakeups. The family hub is
[../analyst.md](../analyst.md), the tool registry is [tool-registry.md](tool-registry.md),
budgeting and the shared limiter are [budgets.md](budgets.md), plan-scoped dataset locks are
[../versioning/guards.md](../versioning/guards.md), and job-queue settlement plus startup
reconciliation are [../backend-infrastructure.md](../backend-infrastructure.md).

## Where things live

- `backend/models/analyst_plan.py`: `AnalystPlan`, `AnalystPlanStep`, `VisualAuditRun`,
  `VisualAuditResult`, and status/kind enums (UUID primary keys; `ChatMessage.plans`
  `selectin` relationship in `backend/models/chat.py`).
- `backend/services/analyst_guides.py`: on-demand `get_guide("plan")` workflow guide
  (`needs={"numbers"}`, fits inside `TOOL_RESULT_MIN_CHARS` with zero truncation).
- `backend/services/analyst_tools.py`: `propose_plan` tool (`ProposePlanArgs`,
  `PlanStepArg`, `_propose_plan`), returning validated draft data in `Outcome.staged_plan`
  (carried through `ToolRender.staged_plan`).
- `backend/services/analyst_plan_service.py`: `validate_and_dry_run_plan`, lifecycle
  operations (`create_draft_plan`, `approve_and_start_plan`, `reject_plan`, `pause_plan`,
  `resume_plan`, `cancel_plan`), deterministic step executors (`_advance_plan_steps`),
  `advance_plan`, `finish_wakeup`, `compute_plan_drift`, `reconcile_interrupted_plans`, and
  chat/dataset deletion cleanup helpers (`collect_chat_plan_cleanup`,
  `collect_dataset_plan_cleanup`, `finish_plan_cleanup`). Zero `backend.routers` imports
  (`test_router_import_guard.py`).
- `backend/services/visual_audit_service.py`: resumable `job_type = "visual_audit"` job
  (`1x1` or `multi_part` only — never contact sheets), `audit_summary_dict`,
  `override_audit_verdict`, and `dropped_image_ids`.
- `backend/services/analyst_actions.py`: `PLAN_TIER1_ACTIONS`, `start_plan_score_job`
  (keeps `analyst_plan_service.py` free of router imports), and `execute_plan_tier1_action`
  (creates real `ChatAction` + `ChatActionChange` rows via `_run_inline`).
- `backend/services/chat_runner.py`: commit-bound draft persistence in `_finish` (only when
  `status == "complete"` and `error_kind is None`), `billed_used_for_plan`, and
  `run_plan_wakeup`.
- `backend/services/analyst_context.py`: `format_tool_digest` for `propose_plan` (facts
  only, never raw arguments) and `_plans_section` (`## Active / recent plans`).
- `backend/routers/analyst_plans.py` and `backend/schemas/analyst_plan.py`: REST routes
  under `/api/v1/chats/{chat_id}/plans` and `/api/v1/datasets/{dataset_id}/visual-audits`.

## Drafting and validation

`propose_plan` is tools-only (`tools_ok` required). `validate_and_dry_run_plan` validates
every draft inside the tool loop so the model can self-correct in the same turn:

- **Closed step enum and strict params (`extra="forbid"`):** 1–12 steps across
  `ensure_scores`, `create_axes`, `tag_attributes`, `find_near_duplicates`, `solve_quota`,
  `visual_audit`, `backfill_quota`, `make_set`, and `apply_action`.
- **VRAM phase order:** rejects any `ensure_scores` placed after a vision LLM step
  (`tag_attributes`, `visual_audit`) so PyTorch GPU work finishes before loading a local
  vision server.
- **CLIP and axis prerequisites:** checks live `Image.clip_embedding` (`length == 1536`)
  before allowing `find_near_duplicates` or `solve_quota` (with dedupe or diversity) unless
  an earlier `ensure_scores(checks=["embeddings", ...])` step exists; tracks existing DB
  axes plus earlier `create_axes` steps so `tag_attributes` and `solve_quota` cannot name
  undefined axes or values. Caps `backfill_quota` at `MAX_AUDIT_BACKFILL_ROUNDS = 2`.
- **Privacy and safety tiers:** verifies chat privacy covers every step's required
  categories. `apply_action` allows only the 8 inline undoable zero-choice Tier 1 actions
  (`PLAN_TIER1_ACTIONS`); Tier 2 destructive or generative operations are permanently
  refused. When `ThresholdSettings.analyst_plan_allow_tier1` is `False`, drafts containing
  Tier 1 steps still stage with an explicit warning and cannot be approved until both the
  setting and the Plan Card confirmation box are enabled.
- **Commit-bound staging:** `propose_plan` attaches the validated draft to
  `run.staged_plan` (replacing any earlier draft in the same reply). Only
  `chat_runner._finish` persists `AnalystPlan(status="draft", message_id=msg.id)` on a
  clean `complete` reply with no `error_kind`.

## Execution engine, calibration, and Tier 1 Undo

Approving a draft pins `provider_id`, `model`, `privacy_snapshot`, `axes_rubric_hashes`,
`allow_tier1`, and `max_tokens_budget` (defaulting to `analyst_plan_budget_tokens` on billed
providers), enforces max 1 active plan per dataset, acquires a plan-scoped `dataset_busy`
hold (`acquire_plan_busy`), and runs synchronous steps inside `plan_busy_scope(plan.id)`
until a background job is enqueued or the plan completes.

- **Background step chaining:** `ensure_scores`, `tag_attributes`, and `visual_audit` tag
  their `BackgroundJob.config` with `analyst_plan_id` and `analyst_plan_step_id`. When a
  job ends (or a queued job is cancelled via `DELETE /jobs/{id}`), `job_queue` settles the
  leaf run table first and then calls `analyst_plan_service.advance_plan(plan_id, job.id)`
  under `_plan_lock(plan_id)`.
- **Calibration gate (`> 60` images):** when `tag_attributes` needs more than
  `CALIBRATION_AUTO_THRESHOLD` (60) images and `force_full` is false, it runs 30-image
  calibration first. On `calibration_ready`, `advance_plan` extrapolates calibration class
  rates onto the full pool against any downstream `solve_quota` minimums, moves the plan to
  `awaiting_calibration`, releases `dataset_busy` after commit, and fires an async wakeup.
  Resuming with `promote_calibration=True` re-pins `axes_rubric_hashes` (starting a fresh
  full run if the user edited rubrics during calibration review) and runs full tagging.
- **Visual audit and immutable backfill:** if `visual_audit` drops 0 images, an immediately
  following `backfill_quota` step is marked `skipped`. Otherwise `backfill_quota` calls
  `quota_solver.backfill_quota_set` to create a new immutable child `ChatImageSet` and new
  `[[filter:N]]` ref, capped at 2 rounds.
- **Tier 1 double opt-in and Undo:** `_exec_apply_action` re-verifies both
  `plan.allow_tier1` and live `ThresholdSettings.analyst_plan_allow_tier1`, takes one
  pre-plan snapshot (`version_service.create_snapshot(..., source="analyst_plan")`) before
  the first Tier 1 step when versioning and `analyst_snapshot_before_action` are on, and
  executes through `analyst_actions.execute_plan_tier1_action` so per-step chat Undo works
  via `POST /chats/{id}/actions/{aid}/undo`.
- **Drift checks on resume:** `compute_plan_drift` refuses resume with HTTP 409 if the
  provider/model lost vision eligibility, chat privacy dropped a required category, axis
  rubrics changed (outside `promote_calibration=True`), or Tier 1 auto-execution was turned
  off in Settings while Tier 1 steps remain.

## Async wakeups and KV-cache preservation

Wakeups (`completed`, `calibration_ready`, `paused_error`, `shortfall`) are scheduled via
`asyncio.create_task` (never awaited inside `job_queue._after_terminal`) and tracked in
`_wakeup_tasks` so chat/dataset deletion (`chat_runner.deleting`) and shutdown
(`chat_runner.stop_all`) can cancel them cleanly.

`chat_runner.run_plan_wakeup` shares `_deleting_chats`, `_deleting_datasets`, `_starting`,
and `_runs` with interactive sends: it waits up to `WAKEUP_WAIT_S` (10 s) for an active
interactive turn to settle, claims `_starting[chat_id]` synchronously before allocating the
next `ChatMessage.seq`, and builds the request via `build_context(..., draft=wakeup_prompt)`
so the system prompt and tool schema list match interactive turns verbatim (preserving local
prompt KV caches). Wakeups run on `llm_limiter.BACKGROUND`, record
`LlmUsage(source="plan_job", plan_id=plan.id)`, cap tool loops at `WAKEUP_MAX_TOOL_ROUNDS = 2`,
and fall back cleanly to a deterministic Crucible summary message when an exclusive GPU job
is active, no provider is configured, or budgets are exhausted.

## Tests and trials

- `backend/tests/test_analyst_plans.py`: `propose_plan` validation (VRAM, CLIP, privacy,
  Tier 2 exclusion, Tier 1 warning, backfill cap), commit-bound draft staging and tool
  digest, full Tier 0 chain (`ensure_scores` skip → `create_axes` → `tag_attributes` →
  `solve_quota` → `visual_audit` → immutable `backfill_quota` + audit REST override +
  KV-cache wakeup), `> 60`-image calibration pause + extrapolation + promote, Tier 1 double
  opt-in + pre-plan snapshot + chat Undo, `paused_budget` extend/resume + drift guard,
  pause/cancel + dataset delete cleanup, zero-drop backfill skip, and wakeup concurrency.
- `backend/tests/test_analyst_guides.py`: verifies `get_guide("plan")` fits inside
  `TOOL_RESULT_MIN_CHARS` with `cut == 0` and guards the fixed prompt + tool schema ceiling
  (`<= 32,000` chars).
- `backend/tests/test_analyst_tools.py`: includes `propose_plan` and `get_guide("plan")` in
  the 256-combination privacy sentinel matrix.
- `scripts/analyst_trials.py`: `plan-draft-quota` and `plan-vram-order` conversations verify
  real models consult `get_guide("plan")`, respect VRAM ordering, and emit valid drafts.
