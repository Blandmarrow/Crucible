# The action job

**Status: living.** What runs between an analyst action's Confirm and its outcome (M12
phase 4): the `analyst_action` job's steps, stopping it, two actions on one finding, the
settle after a job that ends without an outcome, and the startup sweep. Split from
[actions.md](actions.md) on 2026-12-11; that file holds the contract an action is written
against (the block, scopes and the registry), [action-lifecycle.md](action-lifecycle.md)
covers preview, confirm, inline execution, undo and the snapshot setting, and
[action-card.md](action-card.md) how the chat shows it. The family hub is
[../analyst.md](../analyst.md).

## The job

`_job` builds the `analyst_action` job's coroutine. In order:

1. The chat gone (deleted while the job waited) ends it quietly, and so does a row that
   is not this job's (below). Versioning turned off
   since, or the finding gone, ends the action with nothing done. So does work an earlier
   action already handed to a job (§ Two actions on one finding), and so does a stop
   (§ Stopping the job).
2. **Inside `busy(dataset, "analyst action")`**: the snapshot, when confirm planned one
   (`create_snapshot(..., source="analyst_action", require_complete=True)`), its id stored
   on the row and committed, then the ids. With none planned, a conditional `UPDATE` of
   the row's `updated_at` does the same probing, then the ids. The id goes in by a conditional `UPDATE`, not the
   loaded row: a chat deleted during the snapshot took the row with it, and the ORM's flush
   failed the job on "0 rows matched". A store that matches nothing ends the job as step 1
   does, quietly, with the snapshot kept. A delete after that point does not stop the
   action: it was confirmed, and `_end`'s update then matches nothing, harmlessly. The scope is therefore what the snapshot saw. A
   snapshot with a hole (`SnapshotIncomplete`, a locked file under PM-021 included) fails
   the action with nothing done.
3. `busy` is released, since it is not reentrant and the service an action calls may check
   it. Nothing can take it in between: every other holder is a job on the same single
   worker. An `HTTPException` from the service fails the action with the snapshot kept,
   where it took one.
4. `execute` runs. **The status follows its counts, not only exceptions** (PM-023): `done`,
   `partial` or `failed`.

`_attempt` does the work in one session and returns the outcome; `_run` writes it with
`_end`, from a fresh session, once that one has closed. A failed action fails its job too, so
the job list agrees with the card; a forced stop is caught as `BaseException` and recorded
under `asyncio.shield`, with `STOPPED_MSG` rather than an empty `CancelledError`.

**A `partial` action's job ends `completed`**, since `_run` returns normally, so
`_note_partial` writes the job's `result_data`: the action's own result with `failed_count`
(`Outcome.not_done`, the images left undone) and `failure_summary` (the action's error).
Those are the two keys the Logs page's amber line reads (`docs/dev/frontend/jobs.md`);
without them the job list showed a clean success for a delete that left files behind
(PM-023). It runs after `_end` and cannot fail the job: the action's row already holds the
outcome.

**The job runs only the row its own confirm claimed** (`_is_this_jobs`: the id, with
`status == "running"` and `job_id` this job's). `chat_actions.id` is a plain integer key,
and SQLite gives the highest freed id to the next row. A chat deleted while its action's
job waited frees its ids, and the next reply's actions, in any chat, take them. Loaded by
id alone, the job found a `pending` card nobody had confirmed, ran it, and wrote `done` on
it (the final review of 2026-12-16;
`docs/dev/postmortems/PM-039-a-reused-rowid-named-another-chats-action.md`). So `_attempt`
returns as for a deleted chat unless the row is its own, the two conditional `UPDATE`s in
step 2 match on the pair, and so does `_end`: no path writes on a row by its id alone. A new
write from the job goes through `_is_this_jobs` too.

## Stopping the job

The TopBar's × on a running job only raises the queue's flag (`jobs.cancel_job` calls
`request_cancel`), and a job stops only where its own code reads it. `_attempt` reads it
twice, through `_raise_if_stopped`: before the snapshot, and after it, before `execute`
(with no snapshot planned, before and after the ids are read). The snapshot itself cannot
be interrupted, so the second read is the first moment a stop pressed during it can be
honoured. Either one raises `_Stopped`: `_run` records the action
`failed` with `STOPPED_EARLY_MSG` ("Nothing was done", plus "The snapshot it took is kept"
after the snapshot) and raises `CancelledError`, so the job ends `cancelled` as any job
stopped by its own check does (at shutdown the queue records it `failed` with its
interrupted message, as it does for every job it stops itself). Before this the flag was read nowhere, and a stopped
"Delete duplicates" still deleted, while a stopped caption action still queued its paid
run. **A new step between the snapshot and `execute` goes before the second read.**
`execute` itself is not interruptible: the two actions that change rows commit once, and
the six that queue a job return at once, with that job stoppable on its own.

## Two actions on one finding

An action with `queues_job` set (`score`, `caption_uncaptioned`, `recaption`, `check_captions`, `upscale`
and `look_for`) is done
once its job is queued, and its images go on matching the finding until that job reaches
them. A second action on the same finding, run in between, takes the same ids: a caption
job fixes its rows when queued and never re-checks at save, so every caption is written
twice and every call paid twice. The recount does not catch it, because nothing has
changed yet.

`_in_flight` is the guard: another `ChatAction` with the same `action` on the same scope
(`Scope.same_target`: the same finding, filter number, image numbers or `all`, and the same
quoted arguments — ignoring structured payload fields like `recaption`'s prompt and style
so two recaptions on one scope block each other — plus the same chat via
`ChatMessage.chat_id` for `filter` and `images`
scopes, since filter and image numbers are per-chat) whose `analyst_action` job, or the job
it handed on (`config["analyst_action_id"]`), is
`pending` or `running` on the dataset. A retry of the handed-on job from the Logs page
carries that id on (`job_retry._carried`), so it counts too. Only the two keys are read
(`json_extract`), never the whole config: a score job's holds its image ids, and every
pending card's preview asks each time a job ends. The same action on another scope (another
finding, or another filter) is not held back even if its images overlap, while the same
scope is held back regardless of which checks the user ticked.

Confirm refuses with `IN_FLIGHT_MSG` before the recount, since
the earlier job changes the count as it works and "the images changed" would send the user
to confirm again into the same race. The queue runs in order on one worker, so the gap is
real only until the first action's own job has run; the handed-on job is counted as well so
the rule is one sentence for the user. Two confirms at once can both pass that check, so
`_attempt` checks again before the snapshot, with `handed_on_only`: another action's own
job waiting behind this one is no reason to stop, work already handed on is.
`move_to_rejects` and `delete_duplicate_copies` need none of this: they change the rows
themselves, and each compares its `detail` (an `ids_key`) with the one confirmed.

**A job that ends without an outcome is settled by `settle_after_job`**: a job cancelled
while it waits in the queue is skipped by the worker, so `_run` never runs and the row would
read `running` until a restart. The cancel route's queued branch settles it at once, and the
queue's `_after_terminal` hook settles any `analyst_action` job whose action is still
`running` when the job ends (a failure before or while writing the outcome). Both turn only
a `running` row `failed`, so an action that recorded its own outcome is left alone. `analyst_action` is in `NON_COOPERATIVE_GRACE` (the snapshot commits
once at its end), and **it is not retryable**: it is absent from `job_retry._HANDLERS`,
since a retry would run an action without its card. The snapshot's own progress events go
out on this job's id.

**The startup sweep**: `main.py` calls `analyst_actions.mark_interrupted` beside the chat
sweep. An action left `running` by a crash becomes `failed`, since its job did not survive
the restart. One with a `version_id` is pointed at its snapshot. One that planned a
snapshot and has none had not started its work, since the id is committed before
`execute` runs (an action still queued at the restart is the usual case), so it says
nothing was done (`INTERRUPTED_EARLY_MSG`) and names no snapshot. One that planned none
reads its job's `started_at` instead: still queued says nothing was done, started (or a
job row pruned since) says some of it may have been (`INTERRUPTED_NO_SNAPSHOT_MSG`).

## Recaption continuation job

Continuing a completed `recaption` 5-image trial (`continue_recaption` →
`_job_continue_recaption` / `_attempt_continue_recaption`) runs a second `analyst_action`
job on the same `ChatAction` row (`done` → `running` → `done`). Before queuing, it saves
`trial_version_id` and `trial_snapshot` into `result`, clears `version_id` so crash
detection sees whether the continuation snapshot ran, and clears any prior `rest_error`.

Unlike a first confirm, an early failure, refusal, stop, queued cancellation
(`settle_after_job`), or restart (`mark_interrupted`) before `start_caption_job` queues a
rest job never turns the row into a `failed` dead end or writes "Nothing was done." Instead
`_revert_continue_recaption` (and the matching branches in `settle_after_job` and
`mark_interrupted`, all keyed on `_is_this_jobs` per PM-039) returns the row to `done`,
restores `version_id` and `snapshot` from `trial_version_id` and `trial_snapshot`, keeps the
trial's `result` intact, and records the honest reason in `result["rest_error"]` so the card
shows it and still lets the user run the rest. A running row is recognized as a continuation
by `_is_recaption_continuation` (`result.trial is True` and no `rest_job_id`; during the
first trial job `result` is still empty).

## Tests

`backend/tests/test_chat_actions.py` covers the stop and the in-flight guard: a stop pressed during the snapshot,
and one before it, each running nothing; a second action on a finding refused while the
first one's own job, and then the job it handed on, is in flight, with the same action on
another finding let through; two confirms that both passed the check handing the images
on once; and a retried handed-on job still holding the second card back.
