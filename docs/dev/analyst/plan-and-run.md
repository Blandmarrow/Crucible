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
  (`needs={"numbers"}`, fits inside `TOOL_RESULT_MIN_CHARS` with zero truncation; hidden
  only if `analyst_tools.PLAN_DRAFTING_ENABLED` is set `False`).
- `backend/services/analyst_tools/` (`__init__.py` `PLAN_DRAFTING_ENABLED` gate, `True`
  by default since Phase 4 PR 3 shipped the Plan Card UI; `planning.py` `propose_plan`
  tool — `ProposePlanArgs`, `PlanStepArg`, `_propose_plan`), returning validated draft data
  in `Outcome.staged_plan` (carried through `ToolRender.staged_plan`) and refusing calls
  when `ToolCtx.in_wakeup` is `True`.
- `backend/services/analyst_plan_service.py`: `validate_and_dry_run_plan`, lifecycle
  operations (`create_draft_plan`, `approve_and_start_plan`, `reject_plan`, `pause_plan`,
  `resume_plan`, `cancel_plan`), server-authored step descriptions (`describe_plan_step`),
  plan output enrichment (`enrich_plan_out`, `is_wakeup_pending`), visual-audit sync &
  override lock helpers (`sync_audit_step_result`, `is_audit_overrides_locked`),
  deterministic step executors (`_advance_plan_steps`), `advance_plan`, `finish_wakeup`,
  `compute_plan_drift`, `reconcile_interrupted_plans`, and chat/dataset deletion cleanup
  helpers (`collect_chat_plan_cleanup`, `collect_dataset_plan_cleanup`,
  `finish_plan_cleanup`). Zero `backend.routers` imports (`test_router_import_guard.py`).
- `backend/services/visual_audit_service.py`: resumable `job_type = "visual_audit"` job
  (`1x1` or `multi_part` only — never contact sheets), `audit_summary_dict`,
  `list_audit_results` (stable `image_id ASC` order), `override_audit_verdict` (checks
  `is_audit_overrides_locked` and syncs owning plan step via `sync_audit_step_result`),
  and `dropped_image_ids`.
- `backend/services/analyst_actions/plan_execution.py`: `PLAN_TIER1_ACTIONS`,
  `start_plan_score_job` (keeps `analyst_plan_service.py` free of router imports), and
  `execute_plan_tier1_action` (creates real `ChatAction` + `ChatActionChange` rows via
  `lifecycle.py::_run_inline`).
- `backend/services/chat_runner/`: commit-bound draft persistence in `_finish`
  (`persistence.py`, only when `status == "complete"` and `error_kind is None`),
  `billed_used_for_plan` (`budgets.py`), and `run_plan_wakeup` (`plan_wakeup.py`).
- `backend/services/analyst_context/` (`tool_rendering.py` `format_tool_digest` for
  `propose_plan` — facts only, never raw arguments; `activity_sections.py`
  `_plans_section` for `## Active / recent plans`).
- `backend/routers/analyst_plans.py`, `backend/schemas/analyst_plan.py`, and
  `backend/routers/chats.py`: REST routes under `/api/v1/chats/{chat_id}/plans`,
  `/api/v1/datasets/{dataset_id}/plans`, `/api/v1/plans` (global status-filtered list for
  `TopBar`, enriching `chat_title`, `provider_name`, and `dataset_name`), and
  `/api/v1/datasets/{dataset_id}/visual-audits` (populating `overrides_locked` /
  `overrides_locked_reason`), plus `_serialize_message` in `routers/chats.py` calling
  `enrich_plan_out` so embedded plans carry `wakeup_pending`, `tokens_used` (via
  `_plan_tokens_for_messages` / `analyst_plan_service.plan_tokens_used`), and
  server-authored `details`.
- `frontend/src/pages/RunsPage.tsx` and `frontend/src/components/runs/AnalystPlansTab.tsx`:
  two underline `.tabs` (**ComfyUI Runs** | **Analyst Plans**, with `?tab=plans` deep-link
  on routed/first pane) listing all dataset plans across chats with status badges, step
  progress, token usage, clickable emitted Image Set chips, and **Open in Chat** /
  **Resume / Review** actions.
- `frontend/src/api/plans.ts`, `frontend/src/components/chat/PlanCard.tsx`, and
  `frontend/src/components/chat/VisualAuditReviewModal.tsx`: Plan Card UI (draft review
  with `Tier 0 · Auto` / `Tier 1 · Reversible` badges, server-authored step `details`,
  non-numbered `.plan-phase-divider` automatic GPU handoff divider between `ensure_scores`
  and vision steps (rendered only on local providers when `thresholds.llm_gpu_handoff` is
  enabled), optional per-plan cap override, double-opt-in Tier 1 checkbox listing
  exact Tier 1 step details + direct `/settings?tab=analyst` links, live step progress via
  `useJobStore`, calibration review via `CalibrationReviewModal`'s `onPromote` +
  `promoteBlockedReason`, semantic `--warn-bg`/`--bad-bg` pause cards, audit-review pause
  panel before backfill, pause-after-step status, token cap controls in all resumable states
  plus plain Resume for daily-cap pauses, light-mode `--accent-text` icon contrast, per-step
  cache invalidation, emitted set actions, and per-step Tier 1 Undo with `undo_summary`),
  plus visual audit verdict review (`1×1 frames` / `4×1 frames` `audit-batch-mode-badge`,
  `audit-fallback-note` when `fallback_cells > 0`, `.chip` filter pills, `failed` row
  badge/filter with no buttons, read-only banner when `overrides_locked`, and
  click-to-override syncing the Plan Card).
- `frontend/src/components/settings/AnalystPanel.tsx` (`PlanAutoMode`): Settings → Analyst
  controls for `analyst_plan_budget_tokens` and `analyst_plan_allow_tier1`.
- `frontend/src/hooks/useTopBarJobEvents.ts`, `frontend/src/components/layout/TopBar.tsx`,
  and `frontend/src/pages/ChatPage.tsx`:
  terminal `visual_audit` / `attribute_tag` / `quality_score` / `analyst_action` SSE
  invalidations in `useTopBarJobEvents.ts` for `["plan"]`, `["plans"]`, `["visual-audit", ds]`, `["chat"]`, and
  `["chat-preview"]` (plus `jobStatusKey` in `TopBar.tsx` invalidating `ACTIVE_PLANS_KEY` and `PlanCard`
  invalidating `ACTIVE_PLANS_KEY` + `datasetPlansKey(datasetId)` on status/step changes),
  plus active plan and `wakeup_pending` polling in `PlanCard` (1.5 s) and `ChatPage` (2 s,
  skipping `resumeReply` while a non-streamed plan wakeup is pending) so async wakeups
  appear without reloading.

## Drafting and validation

`propose_plan` is tools-only (`tools_ok` required) and enabled by default
(`analyst_tools.PLAN_DRAFTING_ENABLED = True`; tests can still monkeypatch it `False` to
verify the kill-switch). `_propose_plan` refuses calls during automated wakeups
(`ToolCtx.in_wakeup=True`) without altering the offered `tools` list so prompt KV caches
stay intact.
`validate_and_dry_run_plan` validates every draft inside the tool loop so the model can
self-correct in the same turn:

- **Closed step enum and strict params (`extra="forbid"`):** 1–12 steps across
  `ensure_scores`, `create_axes`, `tag_attributes`, `find_near_duplicates`, `solve_quota`,
  `visual_audit`, `backfill_quota`, `make_set`, and `apply_action`.
- **VRAM phase order:** rejects any `ensure_scores` placed after a vision LLM step
  (`tag_attributes`, `visual_audit`) so PyTorch GPU work finishes before loading a local
  vision server.
- **CLIP, axis, filter, and constraint prerequisites:** checks live `Image.clip_embedding`
  (`length == 1536`) before allowing `find_near_duplicates` or `solve_quota` (with dedupe
  or diversity) unless an earlier `ensure_scores(checks=["embeddings", ...])` step exists;
  tracks existing DB axes plus earlier `create_axes` steps and validates `solve_quota`
  constraints/ranking through `quota_solver._normalize_constraints` and `_normalize_rank_by`;
  verifies every referenced `filter_number` and `make_set` filter ref exists and satisfies
  live privacy; validates Tier 1 `apply_action` arguments via `action.clean_arg`/`clean_args`
  (allowing `remove_label` for labels created by an earlier `add_label` step in the same
  plan); and caps `backfill_quota` at `MAX_AUDIT_BACKFILL_ROUNDS = 2`.
- **Privacy and safety tiers:** verifies chat privacy covers every step's required
  categories — including `"images"` for vision steps (`VISION_STEP_KINDS`: `tag_attributes`
  and `visual_audit`, added in `_step_required_privacy` so drafting, approval, between-step
  live checks, and resume drift checks all enforce the chat's **Images** toggle).
  `apply_action` allows only the 8 inline undoable zero-choice Tier 1 actions
  (`PLAN_TIER1_ACTIONS`); Tier 2 destructive or generative operations are permanently
  refused. When `ThresholdSettings.analyst_plan_allow_tier1` is `False`, drafts containing
  Tier 1 steps still stage with an explicit warning (`PlanValidationResult.warnings`,
  persisted in `summary_json["draft_warnings"]`) and cannot be approved until both the
  setting and the Plan Card confirmation box are enabled. `describe_plan_step` produces
  plain server-authored parameter and scope lines (`AnalystPlanStepOut.details`) directly
  from `step.params_json` so users never approve a Tier 1 edit or vision/quota step from
  the model's free-text `step.title` alone.
- **Commit-bound staging:** `propose_plan` attaches the validated draft to
  `run.staged_plan` (replacing any earlier draft in the same reply). Only
  `chat_runner._finish` persists `AnalystPlan(status="draft", message_id=msg.id)` on a
  clean `complete` reply with no `error_kind`.

## Execution engine, calibration, and Tier 1 Undo

Approving a draft runs under `_dataset_plan_lock(dataset_id)` → `_plan_lock(plan_id)` (the
same lock order as `resume_plan`), atomically claims `WHERE status='draft'`, pins
`provider_id`, `model`, `privacy_snapshot`, `axes_rubric_hashes`, `allow_tier1`, and
`max_tokens_budget` (defaulting to `analyst_plan_budget_tokens` on billed providers),
enforces max 1 active plan per dataset, acquires a plan-scoped `dataset_busy` hold
(`acquire_plan_busy`) with no `await` after `ensure_not_busy`, and runs synchronous steps
inside `plan_busy_scope(plan.id)` until a background job is enqueued or the plan completes.
Before each step runs, `_advance_plan_steps` re-checks live chat/provider privacy, commits
step start so SQLite's write lock is never held during slow CPU/disk steps, and on error
rolls back and reloads by scalar ID before marking `paused_error` and releasing the busy
hold.

- **Scope resolution and near-duplicate targets:** `_resolve_step_scope` separates unscoped
  steps from empty scoped references so an empty source set skips or yields 0 images rather
  than widening to the whole dataset (Boolean `make_set` rules preserve empty `none_of` as
  excluding nothing). A `from_step` pointing at `find_near_duplicates` consistently targets
  the **extra copies** (`image_set_part="extra"`, matching `filter_ref`) across all
  downstream step kinds including `visual_audit`. `visual_audit` uses `source_set_id` only
  when the scope spec has no filter keys beyond `image_set` and `image_set_part`.
- **Background step chaining:** `ensure_scores`, `tag_attributes`, and `visual_audit` tag
  their `BackgroundJob.config` with `analyst_plan_id` and `analyst_plan_step_id`. When a
  visual audit starts on an unchecked model with `batch_mode="auto"`, `visual_audit_service.start_run`
  stores `batch_mode="auto"` until Step 0 finishes probing and resolves the concrete arm.
  During Step-0 vision auto-probing (`model_probes.ensure_vision_run_step0`), inconclusive
  probe errors (`JobProbeIssue(kind="inconclusive")`, such as transient 502 / GPU-busy /
  budget 409) settle `AttributeTagRun` and `VisualAuditRun` as `paused_error` (so resuming
  the plan continues the same run without starting over), while definitive failures or 256 px
  caps settle them as `failed`. When a
  job ends (or a queued job is cancelled via `DELETE /jobs/{id}`), `job_queue` settles the
  leaf run table first and then calls `analyst_plan_service.advance_plan(plan_id, job.id)`
  under `_plan_lock(plan_id)` via the shared `_settle_finished_step_job` helper.
- **Calibration gate (`> 60` images):** when `tag_attributes` needs more than
  `CALIBRATION_AUTO_THRESHOLD` (60) images and `force_full` is false, it runs 30-image
  calibration first. On `calibration_ready`, `advance_plan` extrapolates calibration class
  rates onto the full pool against any downstream `solve_quota` minimums, moves the plan to
  `awaiting_calibration`, releases `dataset_busy` after commit, and fires an async wakeup.
  Any resume from `awaiting_calibration` promotes the step to full tagging; passing
  `promote_calibration=True` also re-pins `axes_rubric_hashes` so rubrics edited during
  calibration review pass drift checks (starting a fresh full run when rubrics changed).
- **Immediate cooperative pause, resume, and startup reconciliation:** `pause_plan` moves
  the plan to `paused`; when a step's child job is `pending` it cancels it immediately (via
  `settle_pending_cancel`) and releases `dataset_busy`, and when `running` it requests
  cooperative cancellation (`job_queue.request_cancel`), keeps `dataset_busy` held (and
  `_ensure_no_other_active_plan` blocks starting another plan on the dataset) until the
  in-flight batch finishes and `advance_plan` settles the step with saved partial progress
  (`Paused by user.`) and releases `dataset_busy` right after commit (`PlanCard` displays
  `"Pausing…"` with Resume disabled until the batch settles, while `cancel_plan` still
  cancels the plan immediately). `resume_plan` refuses with HTTP 409 while
  `job_queue.cancel_requested(job.id)` is still active, passes `allow_plan_id=plan.id` to
  `ensure_not_busy`, checks both the per-plan cap and (when billed vision steps remain) the
  live daily billed cap upfront (409 naming Settings → Analyst), settles any `running` or
  `cancelled` step before advancing — resetting `cancelled` steps back to `pending` so
  resumable `attribute_tag` / `visual_audit` / `ensure_scores` steps pick up from saved
  progress — and `_advance_plan_steps` refuses to step past a `running` step.
  `reconcile_interrupted_plans` reconciles `running`, `waking`, and `paused` plans that
  still hold a `running` step on startup.
- **Visual audit review pause and immutable backfill:** if `visual_audit` drops and flags 0
  images, a following pending `backfill_quota` step is marked `skipped` while carrying
  forward the parent quota set's `set_id`, `filter_ref`, `runner_up_filter_ref`, and counts
  so downstream `from_step` steps keep working. When `drop_count > 0` or
  `flag_retag_count > 0` and a pending `backfill_quota` step follows,
  `_settle_finished_step_job` advances `current_step_index`, pauses the plan for review
  (`status="paused"`, recording `audit_review_run_id` and `audit_review_step_index` in
  `summary_json`, cleared on resume/cancel), releases `dataset_busy`, and schedules an
  async `paused` wakeup. While paused before backfill, `override_audit_verdict` updates
  verdicts in stable `image_id ASC` order and calls `sync_audit_step_result` in the same
  transaction so `PlanCard` counts stay in sync. Resuming runs `backfill_quota` via
  `quota_solver.backfill_quota_set` (skipping cleanly if overrides removed all drops, or
  creating a new immutable child `ChatImageSet` and `[[filter:N]]` ref, capped at 2 rounds),
  after which `is_audit_overrides_locked` locks overrides on that audit run (HTTP 409 and
  read-only UI banner).
- **Tier 1 double opt-in, Undo, and frontend cache invalidation:** `_exec_apply_action`
  re-verifies both `plan.allow_tier1` and live `ThresholdSettings.analyst_plan_allow_tier1`,
  takes one pre-plan snapshot (`version_service.create_snapshot(..., source="analyst_plan")`,
  allowed in `VersionOut.source` and `VersionsPage.tsx`'s `SOURCE_BADGE`) before the first
  image-modifying Tier 1 step (skipping `set_threshold`, which changes no images) when
  versioning and `analyst_snapshot_before_action` are on, commits
  `plan.pre_plan_version_id` immediately so retries never take a duplicate snapshot, and
  executes through `analyst_actions.execute_plan_tier1_action` so per-step chat Undo works
  via `POST /chats/{id}/actions/{aid}/undo` (rendering `result.undo_summary` in both the
  toast and `PlanStepRow`). `PlanCard` invalidates the touched dataset caches (attributes,
  dataset content, labels, captions via `invalidateCaptionScope`, subfolders + `["image"]`,
  thresholds + `["dataset-health"]`, and versions/branches on `pre_plan_version_id`) once
  per newly `done` step regardless of plan status, and omits `image_set_part` when exporting
  a `make_set` set (`entry.part === null`).
- **Drift checks and cap controls on resume:** `compute_plan_drift(..., exclude_step_ids=...)`
  refuses resume with HTTP 409 if the provider/model hit a hard vision blocker
  (`attribute_tagger.hard_eligibility_error`: Send images off, stored vision failure, or
  256 px cap — an unchecked model is **not** drift and will auto-probe at Step 0), chat privacy
  dropped a required category (including `"images"` for vision steps), axis rubrics changed
  (outside `promote_calibration=True`), or Tier 1 auto-execution was turned off in Settings
  while remaining Tier 1 steps exist (`resume_plan(..., skip_failed_step=True)` passes the
  failed step's id in `exclude_step_ids`). `PlanCard` surfaces cap-extension and clear-cap
  controls in every resumable state (`paused_budget`, `paused`, `paused_error`, and
  `awaiting_calibration`) whenever `tokens_used >= max_tokens_budget` (sending cap changes
  together with `promote_calibration` or `skip_failed_step`, and blocking modal promote via
  `promoteBlockedReason`), while showing a plain **Resume** button and Settings → Analyst
  link when `paused_budget` was triggered by the daily billed cap under the plan's own cap.

## Async wakeups and KV-cache preservation

Wakeups (`completed`, `calibration_ready`, `paused`, `paused_error`, `shortfall`) are
scheduled via `asyncio.create_task` right after `await db.commit()` and before exiting
`AsyncSessionLocal()` (closing the poll race where a paused plan could be read before its
wakeup task is registered; never awaited inside `job_queue._after_terminal`, with `paused`
triggered by live between-step privacy drift or pre-backfill visual-audit review) and
tracked in `_wakeup_tasks`, `_wakeup_by_plan`, `_wakeup_by_chat`, and `_wakeup_by_dataset`
so `cancel_plan` cancels only that plan (`cancel_wakeups(plan_id=...)`) while chat/dataset
deletion (`chat_runner.deleting`) and shutdown (`chat_runner.stop_all`) cancel cleanly by
chat, dataset, or all. `is_wakeup_pending(plan_id)` inspects `_wakeup_by_plan` and is
exposed as `AnalystPlanOut.wakeup_pending` on both `/plans` and `/chats` responses so
`PlanCard` (1.5 s) and `ChatPage` (2 s) keep polling and refresh the chat automatically
once a paused, calibration, or error summary completes. Per-plan monotonic tokens
(`_plan_wakeup_tokens`) and `expect_waking` ensure only the current wakeup scheduled from
`waking` can transition `plan.status` in `finish_wakeup`, and stale wakeups of any kind
waiting on a busy chat skip posting once superseded by a pause, resume, or cancel.

`chat_runner.run_plan_wakeup` shares `_deleting_chats` and `_deleting_datasets` with
interactive sends, reads `_runs` only to wait for an active reply, and holds
`_starting[chat_id]` for its entire turn without ever entering `_runs` (so interactive
Send is refused with 409 meanwhile, and wakeups have no live SSE stream or Stop button).
It intersects receiving-provider and chat privacy (`eff_privacy`), filters the LLM prompt
lines through `analyst_plan_service.build_wakeup_prompt_lines(plan, reason, summary_lines,
eff_privacy)` (redacting `plan.title`, `apply_action` summaries, `calibration_ready`
axis/value keys, and `paused_error` details when their categories are off while keeping
full `summary_lines` for local deterministic fallbacks), and builds the request via
`build_context(..., draft=wakeup_prompt, provider_override=..., model_override=...,
privacy_override=eff_privacy)` — so private context never leaks across providers, while
the system prompt and tool schema list match interactive turns verbatim (preserving local
prompt KV caches) whenever the plan and chat share the same provider, model, and effective
privacy.

Wakeups run on `llm_limiter.BACKGROUND`, record `LlmUsage(source="plan_job", plan_id=plan.id)`
(including estimated usage on partial, failed, or cancelled rounds, closing any stranded
`partial` `ChatMessage` as `cancelled` in a shielded `finally`), and cap tool loops at
`WAKEUP_MAX_TOOL_ROUNDS = 2`. They fall back cleanly to a deterministic Crucible summary
message (with zero LLM calls) when:

- the chat stays busy past `WAKEUP_WAIT_S` (10 s) — the wakeup waits for the active
  interactive reply to finish, writes the plain summary, and continues (`running` for a
  mid-plan shortfall) or completes (`completed`);
- `eff_privacy["numbers"]` is `False`;
- an exclusive GPU job is active;
- no provider/model is configured; or
- plan or daily billed budgets are exhausted.

## Tests and trials

- `backend/tests/test_analyst_plans.py` and `backend/tests/test_visual_audit.py`:
  `propose_plan` validation (VRAM, CLIP, `"images"` privacy on vision steps, Tier 2
  exclusion, Tier 1 warning, backfill cap, server-authored step `details`), commit-bound
  draft staging and tool digest, full Tier 0 chain (`ensure_scores` skip → `create_axes` →
  `tag_attributes` → `solve_quota` → `visual_audit` → audit-review pause + live REST
  override syncing step counts + stable `image_id` ordering → immutable `backfill_quota` +
  post-backfill 409 override lock + KV-cache wakeup), `> 60`-image calibration pause +
  extrapolation + cap-bumped promote, Tier 1 double opt-in + pre-plan snapshot + chat Undo,
  `paused_budget` (per-plan cap bump vs. daily billed cap upfront 409 & plain resume),
  `skip_failed_step` drift exclusion, pause-after-step busy-lock retention + re-attach vs.
  immediate cancel, `wakeup_pending` flag lifecycle, dataset delete cleanup, zero-drop
  backfill skip, and wakeup concurrency.
- `backend/tests/test_analyst_guides.py`: verifies `get_guide("plan")` fits inside
  `TOOL_RESULT_MIN_CHARS` with `cut == 0` and guards the fixed prompt + tool schema ceiling
  (`<= 32,000` chars).
- `backend/tests/test_analyst_tools.py`: verifies `propose_plan` and `get_guide("plan")`
  are offered by default (`PLAN_DRAFTING_ENABLED = True`), still hidden/refused when the
  kill-switch is set `False`, and covered across the 256-combination privacy sentinel matrix.
- `scripts/analyst_trials.py`: `plan-draft-quota` and `plan-vram-order` conversations (in
  `IMAGE_CONVERSATIONS`) verify real models consult `get_guide("plan")`, respect VRAM
  ordering, and emit valid drafts.
- `frontend/e2e/chat-plan.spec.ts` (backed by `[[fake:plan]]`, `[[fake:plan-tier1]]`,
  `[[fake:plan-audit]]`, `[[fake:plan-make-set]]`, `[[fake:plan-caption-edit]]`,
  `[[fake:plan-cal-cap]]`, and `[[fake:plan-slow-pause]]` plus automatic vision classifier
  and `"slow-summary"` wakeup replies in `backend/tests/fake_llm.py`): covers Tier 0
  curation + audit-review pause, stable-order override syncing card counts, backfill,
  post-backfill read-only lock, and **Save as Label** persistence; `paused_budget` cap
  extension + resume; >60-image calibration cap exhaustion + modal block + raise & promote;
  `make_set` **Export this Set**; slow paused wakeup summary arriving automatically;
  draft Tier 1 step details + double opt-in + pre-plan snapshot + live caption refresh +
  partial-Undo `undo_summary`.
