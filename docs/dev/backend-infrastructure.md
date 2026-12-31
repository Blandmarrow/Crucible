# Backend infrastructure: the job queue, SSE & CI

This file covers the job queue and what surrounds it: the CI workflows, the SSE progress broadcaster and the `GET /jobs/` filters, job cancellation, how the job queue stops at shutdown, and the startup cleanup and retention sweeps. What wraps every request — the Host/Origin request guard, production frontend serving, the app-level exception handlers and the shutdown/restart control endpoints — is in `docs/dev/http-edge.md`. The database — engine, schema conventions, indexes, the drift check and the startup backup — is in `docs/dev/database.md`. Venv/dependency/GPU setup (`manage.ps1`/`manage.sh`) moved to `docs/dev/environment-setup.md`.

### CI workflows

**The CI jobs.** Seven workflows run on pull requests: `backend-tests.yml` runs the pytest suite
and the `migration-drift` job (`docs/dev/database.md` § Migration drift check); `backend-lint.yml` runs `ruff check backend` as its own
status check, kept separate so `backend-tests.yml`'s carefully curated dependency list stays
intact; `frontend-build.yml` runs `npm run build` then `npm run typecheck:e2e` (both blocking)
and then `npm run lint` with `continue-on-error: true`, so lint is reported and can never fail
the check while the pre-existing react-hooks backlog stands; `e2e-smoke.yml` runs Playwright,
whose webServer is the Node launcher `frontend/e2e/serve.mjs` (Node rather than bash so it
also starts on Windows); `check-docs.yml` runs `scripts/check_docs.py --self-test` and then
`scripts/check_docs.py` on every PR, unfiltered, where only its FAIL checks block (broken
links and anchors, missing inline-code paths, the `@docs/` footgun, a stale link label); `check-code-health.yml` runs `scripts/check_code_health.py --self-test`, `--fail-on-shrink`, and (on PRs without `allow-baseline-increase`) `--check-baseline-diff` to enforce SLOC caps, import boundaries, and monotonic baselines (`docs/dev/code-architecture.md`); and `check-mark.yml` runs `scripts/check_mark.py`, the brand-mark drift
check (`docs/dev/styling.md`), only when a file it compares changes. An eighth workflow,
`release-portable.yml` (the only workflow triggered by a published GitHub Release — plus
`workflow_dispatch` dry runs — and the only one with `permissions: contents: write`), builds
and verifies the Windows portable zip via `scripts/build_portable.py` and uploads the archive
and its `.sha256` checksum to the release.

**The Windows job.** `backend-tests.yml` also runs the same suite on `windows-latest` as
`backend-tests-windows` — the platform most users run, and the one whose filesystem rules
(PM-021's open-file unlink, privileged symlinks, `\` separators) the Linux job cannot see. It
mirrors `backend-tests`' installs under `shell: bash`. It **does not run on pull requests**
(`if: github.event_name != 'pull_request'`, decision 11): at about 43 minutes against the
Linux job's 10 it was the whole wait on every backend PR, so it runs on each push to `main`
and on demand. It stays `continue-on-error: true`, so a Windows break is reported on `main`
right after the merge that caused it rather than blocking one. The workflow's
`workflow_dispatch` runs it on a branch from the Actions tab — the way to check a change to
Windows-sensitive filesystem code before merging. Its first two steps parse `manage.ps1` under Windows PowerShell 5.1 and
PowerShell 7 (`Parser::ParseFile`, failing on any error); nothing else in CI can, since the Linux
runners have no PowerShell. Those two steps sit under the same `continue-on-error` and do not
run the script. Tests that need a real symlink carry `conftest.needs_symlinks`
(`docs/dev/video/tests.md` § cv2 in CI, and the skip convention).

### SSE progress

`ProgressBroadcaster` (singleton in `workers/progress.py`) maintains per-job `asyncio.Queue`s. Emitting a progress event pushes to the job-specific channel and the `"all"` channel. A 25-second heartbeat keeps proxies from closing idle connections. Per-job streams (`GET /jobs/stream/{job_id}`) close when status becomes one of `TERMINAL_STATUSES` (`completed`, `failed`, `cancelled`). The global stream (`GET /jobs/stream/all/events`) uses `stop_on_terminal=False` and stays open for the session lifetime. All progress events include `dataset_id` (nullable for jobs with no associated dataset) and `label` (the job's display name, nullable — always taken directly from `job.label` on the in-memory `BackgroundJob` object).

**A terminal event is never dropped** (GPT-014). Subscriber queues are unbounded, and `emit` enforces the `SUBSCRIBER_BACKLOG_CAP` of 200 for **non-terminal** events only. A reader that stops draining loses progress ticks, which the next tick supersedes. It never loses the event that ends a job, which nothing supersedes, so the overshoot is at most one event per job. The old 200-slot `maxsize` dropped whatever came next, the terminal event included. A worker that emits its own terminal status must commit what a completion handler fetches *before* that emit: `docs/dev/frontend/jobs.md` § The stale-thumbnail warning, and the ordering rule behind it.

**There is no replay and no snapshot.** A subscriber sees only what is emitted while it is subscribed, so a client that was disconnected (a network gap, a restart, a backgrounded tab) catches up from the durable rows instead. See `docs/dev/frontend/jobs.md` § Reconciling from the durable rows. `backend/tests/test_progress_broadcaster.py` pins both halves.

### Listing jobs: the `GET /jobs/` filters

`GET /jobs/` returns rows newest first, with `limit` (1–500, default 50). Two optional filters exist for the reconcile, and they are ANDed:

- `status`, a comma-separated subset of `pending,running,completed,failed,cancelled`. An unknown value is a 422.
- `ids`, comma-separated job ids, at most 500 (422 above). An `ids` naming nothing matches nothing, never "no filter".

`frontend/src/api/jobs.ts` exposes them as `jobsApi.list(limit, { status?, ids? })`, and the reconcile sends ids in chunks of 100 to keep the request line short. `backend/tests/test_jobs_list_filters_http.py` covers both filters, both together, and the two 422s.

### Job cancellation

`DELETE /jobs/{job_id}` calls `job_queue.request_cancel(job_id)`, which adds the id to an in-memory `set` on the single-process, single-worker `JobQueue`. Running loops poll this set cooperatively — no DB access from `ml/` modules.

- **Only a `pending` job gets `status="cancelled"` written at request time** — the worker's dequeue check reads that status to skip it, and nothing is running to report a different outcome. A **running** job's status is left alone and the worker writes the real final status when the job actually stops.
- **Why the running job's row is not marked terminal immediately**: cancellation is cooperative, so a running job keeps working until its next poll (for `comfy_prompts`, a whole LLM call — up to the provider's `timeout_s`, default 300 s). Marking the row terminal at request time put a `cancelled` badge on the Logs page for a job still doing work, and was wrong outright when the job went on to finish what was asked. It also freed the "one job at a time" guards (`comfy_generate`/`comfy_prompts` per plan, `rescan` per dataset) while the old job was still writing.
- **Two check helpers**: `raise_if_cancelled(job_id)` raises `asyncio.CancelledError` (used by loops that commit per item or produce additive file output, where nothing needs preserving); `cancel_requested(job_id)` is a non-raising check (used by loops that `break` → commit partial progress → then `raise_if_cancelled` after the commit so the worker still marks the job `cancelled`).
- **Scope**: all per-item jobs are cancellable and **keep partial progress** (work finished before the stop is committed). A job cancelled while still queued is skipped by the worker before it starts. Snapshot, restore, and branch-checkout jobs are intentionally **not** cancellable (they must complete atomically to leave the version store consistent). The flag is cleared in `_run_item`'s `finally`, which the pending-skip path runs through too. A shutdown uses this same flag to ask the running job to stop (§ Shutdown: stopping the job queue).

### After a job ends: the run hook

`_finish` ends by calling `_after_terminal(job)`, and so does `_run_item`'s cancelled-while-queued branch, the one terminal path that skips `_finish`. It runs **after** the terminal commit and the emit, so it can neither change the job's outcome nor delay its event, and it catches `Exception` only: a failure is logged and swallowed (PM-013), while a forced stop's `CancelledError` still propagates. It is skipped while the queue is stopping, and the startup reconcile below pauses active runs/plans instead. Because it runs inside the worker task, a slow step delays the next job, so a stage's slow work goes in a child job of its own, never in the hook. Settlement runs in two strict stages (shared with `routers/jobs.py::cancel_job` for queued cancels via `job_queue.settle_pending_cancel(job)`):

1. **Leaf job-type settlement (`_settle_leaf`)**: settles `analyst_action` (`analyst_actions.settle_after_job`, `docs/dev/analyst/action-job.md` § The job), `attribute_tag` (`attribute_tagger.settle_after_job`, `docs/dev/attributes.md`), and `visual_audit` (`visual_audit_service.settle_after_job`) first so child run rows reflect their final state before any parent orchestrator inspects them.
2. **Parent orchestrator advance (`_advance_orchestrator`)**: when `job.config` carries `run_id` (ComfyUI automated run, `docs/dev/comfyui/automation.md`), calls `run_service.advance_run`; when it carries `analyst_plan_id` (M13 Phase 4, [decision 27](decisions/27-analyst-plan-and-run.md)), calls `analyst_plan_service.advance_plan`.

### Shutdown: stopping the job queue

`main.py`'s lifespan awaits `job_queue.stop()` on every shutdown, which is what SIGTERM, Ctrl+C and both TopBar power buttons reach (the routes behind the buttons are `docs/dev/http-edge.md` § Server control endpoints). It used to hang forever whenever a job was running (GPT-012, `docs/dev/postmortems/PM-027-shutdown-cancel-swallowed-by-job-handler.md`). `stop()` delivered one `task.cancel()`, and the worker's per-job `except CancelledError` could not tell it from a cooperative `raise_if_cancelled`. So it recorded the job `cancelled`, went back to `await self._queue.get()`, and waited there; the next queued job even started mid-shutdown. The cancel propagated only when it landed while the worker was idle in `get()`, which is why it looked like a race. It never was one: a running job wedged shutdown every time.

**The state machine.** Two flags keep the two kinds of stop apart. `_stopping` means the queue is shutting down, and the cancel *flag* (`request_cancel`) means a job should stop. `stop(grace=None, unwind=STOP_UNWIND_SECONDS)`:

1. sets `_stopping`, so the worker loop (`while not self._stopping`) dequeues nothing more. Queued jobs never start and stay `pending` for the next startup's sweep (below);
2. if the worker is idle, sends `task.cancel()`, which propagates out of `get()`;
3. otherwise asks the running job to stop through the cooperative flag, and records it as `_stop_interrupted` unless the user had already cancelled it. It then waits up to `grace` with `asyncio.wait({task}, timeout=…)`. That must not be `wait_for`, which cancels on timeout and would be a second, uncounted cancel;
4. past the grace, sends **exactly one** `task.cancel()` and waits `unwind` more;
5. if the task is still running (a job that swallows `CancelledError`), logs an error and abandons it. **`stop()` always returns**, within about grace + unwind.

**The per-job handler** reads `asyncio.current_task().cancelling() > 0`, which is zero after a cooperative raise and one after a task cancel. Either way the job stop asked to stop is recorded `failed` with `INTERRUPTED_MSG`, any other job `cancelled`, and a task cancel is then **re-raised** so the worker exits. A cancel that lands in the completion bookkeeping propagates out of `_finish` and leaves the row `running`. `Task.cancelling()` exists from Python 3.11; CI runs 3.12, which still has no `asyncio.Queue.shutdown()`.

**The per-type grace.** `STOP_GRACE_SECONDS` is 10 s. `NON_COOPERATIVE_GRACE` gives 120 s to `create_snapshot`, `create_branch` (its job form always snapshots), `restore_snapshot` and `checkout_branch`. These never poll the flag (see § Job cancellation), so their grace is pure waiting, and forcing one mid-run leaves a half-written snapshot or a half-applied dataset. An explicit `grace` overrides both, which is what `api_env`'s teardown does with `stop(grace=2.0)`.

**Every item is wrapped, too** (GPT-013). The dequeue, the session open and the `running` write used to sit outside the job's `try`, so one failure there killed the only worker and every later job sat `pending` forever. Now `_run_item` covers the whole lifecycle. A failed start fails just that job ("Could not start job: …"), and a failed final write gets one fallback write as `failed`. The terminal event is emitted either way, and `task_done()` sits in the worker's `finally`. A done-callback logs at CRITICAL if the worker task ends while not stopping; there is no auto-restart, because the only exits left are ones a restart would not cure.

Three limits follow, all by design:

- **An executor thread cannot be stopped.** A forced cancel abandons the `run_in_executor` future, and the job is recorded interrupted, but the thread runs on: the interpreter's exit waits for one in-flight blocking call such as an inference or a write.
- **A job's abort refresh spends the unwind window.** The edit jobs' `_run_with_stats` wrappers run `dataset_service.refresh_stats_after_abort` in their `except BaseException`, before the cancel reaches `_run_item`. A refresh held past `STOP_UNWIND_SECONDS` (a SQLite lock) gets the worker abandoned, and the row reads `running` until the next startup's `mark_interrupted_jobs` writes the same `failed`. Accepted: a timeout on the refresh would trade that delayed status for a missed refresh.
- **The shutdown's own terminal events reach nobody.** sse-starlette closes the streams as shutdown begins, before the lifespan's `stop()` runs. The UI learns how those jobs ended from the client reconcile after it reconnects (`docs/dev/frontend/jobs.md` § Reconciling from the durable rows).

`backend/tests/test_job_queue_lifecycle.py` pins all of it: idle and cooperative stops, the forced stop, a cancel in the completion bookkeeping, the executor limit, a user cancel that stays `cancelled`, the long grace, restart after stop, and the GPT-013 start failure.

### Stale job cleanup at startup

The queue is in-memory, so a shutdown/restart orphans any `running`/`pending` job rows — nothing will ever resume them, and they render as stuck-forever in the UI. `mark_interrupted_jobs()` (in `workers/job_queue.py`, called from the `lifespan` hook before `job_queue.start()`) marks them all `failed` with `INTERRUPTED_MSG`, "Interrupted by server shutdown or restart". That is the same constant `stop()` writes for the job it interrupts, so the two read identically on the Logs page. After a bounded shutdown the sweep catches only the queued jobs and the rare row a forced cancel left `running`.

Right after `mark_interrupted_jobs()`, the startup sequence reconciles higher-level run and chat state:

- `reconcile_interrupted_runs()` (`services/run_service.py`) sets every automated run still `running` to `paused`, its running stage back to pending, for an explicit resume — with three exceptions: a stage whose child completed is recorded `done`, a stage whose completed child failed every item is recorded `failed` and fails the run (the rule `advance_run` applies), and a run whose cancel was waiting on its snapshot becomes `cancelled` (`docs/dev/comfyui/automation.md` § Cancel, pause, resume, restart).
- `reconcile_interrupted_tag_runs()` (`services/attribute_tagger.py`) moves any `AttributeTagRun` left `running` or `calibrating` to `paused_error`, and `reconcile_interrupted_visual_audits()` (`services/visual_audit_service.py`) moves any `VisualAuditRun` left `running` to `paused_error`.
- `reconcile_interrupted_plans()` (`services/analyst_plan_service.py`) pauses any `AnalystPlan` left `running` or `waking`, releases its busy hold, marks a completed child step `done`, preserves a finished calibration (`calibration_ready` → `awaiting_calibration`) or `paused_budget` step with its `job_id` intact, and resets any other interrupted running step to `pending`.
- `main._sweep_interrupted_chats` runs `chat_runner.mark_interrupted()` (turning a `partial` analyst reply into `error: interrupted`) and `analyst_actions.mark_interrupted()` (failing an analyst action left `running` and pointing a user whose action took its snapshot at the Versions page — `docs/dev/analyst/action-job.md` and `docs/dev/analyst/action-lifecycle.md`); at shutdown `chat_runner.stop_all()` ends streaming replies the same way (`docs/dev/analyst/sending.md` § Cancel, delete and shutdown).

`main.py`'s lifespan also coordinates local Strata VRAM resets (`docs/dev/comfyui/gpu-handoff.md`): on startup it fires `_reset_strata_vram_on_startup()` as a tracked background task in `_background_tasks` (never blocking app startup on stopped local servers) to clear any reserve left by an earlier crash when `llm_gpu_handoff` is on; on graceful shutdown (after `job_queue.stop()`) it awaits `_reset_strata_vram_on_shutdown()` to restore `reserve_mib: null` on any tracked shrunk Strata server.

### Retrying a stopped job

`POST /jobs/{id}/retry` resubmits a stopped job's stored `BackgroundJob.config` through that job type's own start function (M9 stage 8, `docs/dev/scale-plan/README.md`). The logic is `backend/services/job_retry.py`, which raises its own `RetryRefused` for the router to map to a status. It calls `start_score_job` in `routers/quality.py`, as `services/run_service.py` does, and that function can raise an `HTTPException` 422 for `only_unscored` with `only_mismatched`; the handler never sends that pair. There is no checkpoint: a retry is a fresh job, and whatever the stopped one committed is the resume point.

**Three conditions make a job retryable**, all read by the pure `is_retryable(job)` that `GET /jobs/` and `GET /jobs/{id}` report as `JobOut.retryable`. The status is `failed` (an interrupted job is `failed` with `INTERRUPTED_MSG`) or `cancelled`. The `job_type` has a handler in `_HANDLERS`. And `config` has neither `run_id` nor `analyst_plan_id`: a child of an automated run or an analyst plan is refused, because the parent's own Resume is the way back and a direct retry would step it a second time. A fourth, `dataset_id` NULL, hides the button on a job whose dataset was deleted (the FK is `SET NULL`, and every type in the registry is dataset-scoped); it answers 404. Two checks need the DB and run only on the POST: a retry of this job still `pending`/`running` (found by `json_extract(config, '$.retry_of')`) is a 409, and the handler may refuse a config it can no longer read (409) or a dataset deleted since the list loaded (404). The in-flight check and the new job's commit are separate steps, so two POSTs at the same moment can both pass it, and it sees only direct retries, not a retry of a retry. Both are accepted rather than locked: the worker is serial, and under `only_unscored` each chunk re-reads its filter, so the second job visits next to nothing. Under `only_mismatched` it re-scores its frozen ids, which wastes time but writes the same values.

**A type joins `_HANDLERS` only once its stored config is checked to rebuild its request completely.** `quality_score` stores `body.model_dump()`, so it was first. Its handler drops `run_id`, `run_stage` and the previous `retry_of`, validates the rest back into a `ScoreRequest` (a field added since takes its default), turns on `only_unscored` unless `only_mismatched` is set (the two are a 422 together, and a mismatched re-run already skips finished rows), and calls `start_score_job` with the label prefix `Retry: ` and `extra_config={"retry_of": <old id>}` (`_carried`, which also keeps an analyst action's `analyst_action_id`, so the retried job still counts as that action's work: `docs/dev/analyst/action-job.md` § Two actions on one finding). So a retry resumes rather than redoes, by the user's ruling of 2026-11-08; the cost is that rows the stopped job never reached keep any older score it was meant to replace. Narrowing a full re-score's retry to rows with `updated_at` before the stopped job's start was considered and rejected: `updated_at` is per row and a job runs several checks, so a row the technical check finished would drop out of the aesthetic check it never reached. A config that stores the request's image ids keeps them, while one scoped by dataset or subfolder is re-resolved, so images added since are included. `backend/tests/test_job_retry.py` holds it, and `frontend/e2e/logs-retry.spec.ts` the Logs page's button.

**`caption_check` (M12 5b) is the second handler.** It stores `CaptionCheckRequest.model_dump(mode="json")`, and its handler resumes: a plain check's answers are current already, and a re-check keeps `recheck_all` with `checked_before` set to the stopped job's start, so only what it did not reach is asked. It calls `start_caption_check`, which checks the provider's send-images switch and refuses only a stored failure or 256 px cap (`check_start_eligible`; unchecked models auto-probe at Step 0), so a retry cannot reach a provider switched off or failed since: [caption-check-job.md](analyst/caption-check-job.md) § The job.

**`look_for` (M12 batch G) is the third.** `_retry_look_for` resumes too: the run's rows record what is answered, so it asks only the unanswered and failed rows, within the stopped job's own limit (a stopped trial stays a trial), through `queue_answers`, which checks the provider again: [look-for.md](analyst/look-for.md).

**`attribute_tag` (M13 Phase 3) is the fourth.** `_retry_attribute_tag` reads `config["tag_run_id"]` (never `run_id`), refuses with 409 if the retried job's `phase` was `"calibration"` and the run is now `calibration_ready` or `full`, and calls `attribute_tagger.resume_run(..., allow_promote=False)`, skipping images that already have an `ok` `AttributeTagResult` row or fresh attributes, ordering untried images ahead of previously failed ones, and re-checking vision-probe eligibility and axis rubric hashes: [attributes.md](attributes.md).

**`visual_audit` (M13 Phase 4) is the fifth.** `_retry_visual_audit` reads `config["audit_run_id"]` for standalone visual audits (plan-owned ones are refused via `analyst_plan_id`) and calls `visual_audit_service.resume_run`, skipping images with an existing `ok` `VisualAuditResult` and retrying failed ones after untried images.

### Job retention sweep

`background_jobs` otherwise only grows — every captioning/export/detection/import run appends a row and nothing removes them. `sweep_old_jobs()` (`workers/job_queue.py`, called from `lifespan` immediately **after** `mark_interrupted_jobs()`, wrapped so a failure can't block startup) deletes rows that are `completed`/`failed`/`cancelled` **and** older than `JOB_RETENTION_DAYS` (30) **and** outside the newest `JOB_RETENTION_MIN_KEEP` (500) rows overall. The min-keep floor is a second `created_at` bound derived from an `OFFSET 499 LIMIT 1` query, so an install idle for a year still shows its last runs; ordering matters — the interrupted-jobs pass runs first so nothing eligible is still labelled `running`. Unfinished rows are never touched. Consumers are safe by construction: `routers/jobs.py` lists at most 500 newest, LogsPage requests 200, and the comfy duplicate-job guards query only `pending`/`running`. `BackgroundJob.created_at` is indexed (`ix_background_jobs_created_at`, migration `d8200045f01b`) for both the sweep's filter and the listing's `ORDER BY`. User-facing consequence — the 30-day Logs history horizon — is documented in `docs/workspace.md` (§ Logs).

### Per-image start events for slow jobs

`batch_upscale` and `batch_lut` emit a progress event (`"Upscaling {filename}…"` / `"Applying LUT to {filename}…"`, `done=i`) *before* each image is processed, not only after. On CPU-only machines (e.g. the dev container — no GPU) a single upscale can take minutes; without the pre-start event a small job sits at "Starting…" the whole time, looking hung. Note cancellation is cooperative and only checked between images, so cancelling mid-image doesn't interrupt the current upscale.

