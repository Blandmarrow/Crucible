# Actions

Phase 4 of the analyst (M12): a reply can end with a `crucible-actions` block, and each line
becomes an action on one finding's images that runs only when the user confirms it, after
a snapshot unless the user's setting says not (§ The snapshot setting). This file covers the block and its parser, which actions are kept,
the `chat_actions` table, the registry, preview, confirm, reject and undo, the
`analyst_action` job and the startup sweep, and the card that confirms it. The user's rulings, and why
this is a block and not a tool, are [decision 21](../decisions/21-dataset-analyst-phases.md)'s
amendment of 2026-12-05; the notes block this one is
modelled on is [proposals.md](proposals.md); the context that lists the findings is
[chat.md](chat.md); the family hub is [../analyst.md](../analyst.md).

4a built the backend with one action, `score`, and 4b the card. 4c added the two file
actions, `move_to_rejects` and `delete_duplicate_copies`, under the user's rulings 6 to 9;
4d added `caption_uncaptioned` under rulings 10 to 13, and 5b-4 `check_captions` under
the user's rulings 15 and 16 of 2026-12-08. What each action does is in
[action-kinds.md](action-kinds.md); this file is the machinery they share.

## Where things live

- `backend/services/analyst_actions.py`: the parser, `ACTIONS`, `prompt_section`, `store`,
  `preview`, `confirm`, `reject`, `undo`, the job (`_job`, `_attempt`), `settle_after_job`
  and `mark_interrupted`. The cancel route in `backend/routers/jobs.py` and
  `JobQueue._after_terminal` call `settle_after_job`.
- `backend/services/caption_setup.py`: the server's reader of the Captioning page's saved
  setup, the style per model and the models a card offers, for `caption_uncaptioned`.
- `backend/models/chat.py::ChatAction`, migration `e3a7c5d1f9b2`; its `snapshot` column and
  `ThresholdSettings.analyst_snapshot_before_action`, migration `e8b2d6f4a1c7`.
- `backend/routers/chats.py`: `GET /chats/{id}/actions/{aid}/preview`,
  `POST …/confirm` with `{expected_count, choice, detail}` and an optional `label` for the
  job, and `POST …/reject` and `…/undo`.
- `frontend/src/components/chat/ActionList.tsx`: the card; the types, calls and `stripBlocks`
  are in `frontend/src/api/chats.ts`.
- `backend/schemas/chat.py`: `ActionOut` (on every `ChatMessageOut` as `actions`, with a computed
  `title` at `count_at_proposal`),
  `ActionPreviewOut`, `ChoiceOut`, `ActionConfirm`, and the manifest's `actions_offered`.

## The block

`prompt_section` writes the format from the registry, so the prompt can never offer an
action the parser does not know: one action and one finding id per line, at most
`MAX_ACTIONS` (5).

```text
score stale_scores
```

**The model names an action and a finding, nothing else**: never a path, a filter or SQL. An
action's scope is the finding's own `filter_spec` (the user's ruling 3). The parser is
forgiving about form and strict about meaning, as the notes parser is:

- **Forgiving**: case, a list marker, a colon after the action, and the finding written
  bare, as `finding:id`, or as `[[finding:id]]` (a model that has just cited findings
  that way writes them that way here too). An action's `_` also matches a space or a
  hyphen, so "move to rejects" reads as `move_to_rejects`.
- **Strict**: an unknown action, extra words after the finding, or a line with no finding
  is dropped. A repeated line is kept once.
- **Linear in the line's length.** The reply is a model's text, so it is not trusted, and
  stdlib `re` holds the GIL. `_line_re` and `_bare_re` never put two patterns that both
  match spaces side by side: `\s*(?::\s*|\s+)` tried a run of spaces at every split, and
  took 13.6 s on 40,000 of them (measured 2026-12-09), with the whole server stopped. The
  notes parser's `_TEXT` was measured the same day and is linear as written.
- **One exception to the strict rule (ruling 17, 4e)**: an action named alone is read as its one
  finding when it takes exactly one, so `caption_uncaptioned` reads as `uncaptioned` and
  `delete_duplicate_copies` as `duplicates`. Gemini 2.5 Flash wrote the bare name in the
  trials ([trials.md](trials.md) § Observations). An action that takes several findings
  named alone is still dropped, since which was meant would be a guess. The prompt asks for
  the id even when there is only one.

`backend/tests/fake_llm.py`'s `actions` and `actions-malformed` presets are the corpus: two
good lines in two forms, and five lines that must all come to nothing.

## Which actions are kept

`chat_runner._finish` calls `analyst_actions.store` beside `note_proposals.store`, each in its
own `try`, only for a reply that ended `complete` with no `error_kind`: a cut-off reply may
hold half a block. A parsed line is stored as a pending action only when all of these hold:

- the reply's prompt offered the action (`context_manifest.actions_offered`);
- the action takes the finding (`Action.findings`);
- **the finding is in the reply's own `findings_summary`**, what its context showed. The
  column is NULL when the `numbers` category is off, and then the prompt leaves the action
  section out and `actions_offered` is empty, so nothing is stored;
- the finding is still active and selects images: a dismissed finding is one the user has
  said is fine as it is.

`count_at_proposal` is the action's own count of its scope then, never `finding.count`: a
duplicates finding counts groups, and its action deletes copies.

**The stored reply keeps its block**, and the frontend's `stripBlocks` hides both fences
from the displayed text, even mid-stream. The backend has no stripper: it shows no reply.

## The registry

`ACTIONS` is closed, like `analyst_tools.TOOLS`. An `Action` holds the findings it takes, its
words for the prompt, its card title, and six functions: `scope_count` and `scope_ids`
(default: the finding's filter, through `routers/images.py::_apply_image_filters` and
`_ordered_ids_query`, imported late as the captions tool does), `choices`, `detail`,
`refusals` and `execute`. **`execute` calls the service the UI's own route calls**, never a
parallel path.

- **`detail`** is pinned: confirm compares it with the one the card sent, and `execute`
  works it out again on the scope the snapshot saw and fails with nothing done when it
  differs (`_changed`). Its `notes` are sentences the card shows as they are, so the card
  needs no case per action. A file action's `detail` also carries `ids_key`, a fingerprint
  of exactly which images (`_ids_key`): counts can stay the same while the images change,
  as when a re-score between confirm and the job makes Keep best keep another image.
- **`refusals`** are the action's own reasons it cannot run now, beside the shared ones.
  Preview lists them, and confirm answers the first as a 409 with the row left pending.

Each action's own rules, `score`, `move_to_rejects`, `delete_duplicate_copies`,
`caption_uncaptioned` and `check_captions`, are in [action-kinds.md](action-kinds.md).

## Preview, confirm, reject and undo

**Preview** answers what confirming would do now: the title, the count, the finding's
`filter_spec` for "Show images", the choices, the detail, the versioning mode, whether a
snapshot will be taken (`snapshot`), and the refusals. It changes nothing; a finding gone
since reads `stale: true`.

**Confirm** runs in this order. Every refusal leaves the row `pending`, except the
two that make it `stale`:

1. A finding gone since (fixed, dismissed, no longer computed) makes the row `stale`, 409.
2. The choice: every key the card asked for, each value one the server offered, a missing
   one filled from its default; anything else is a 422. That includes a choice that has
   gone since the card was shown (Keep best after the last scored group went). The status
   makes no difference to the card, which reloads its preview after any answer
   (`onSettled` in `ActionList.tsx`), so the M12 review's request for a 409 here was dropped.
3. The snapshot plan (§ The snapshot setting): a `snapshot` other than the one the card
   sent is a 409 (`SNAPSHOT_CHANGED_MSG`). With a snapshot planned, versioning off is a 409
   (`VERSIONING_OFF_MSG`, or `VERSIONING_OFF_ALWAYS_MSG` for the action that always takes
   one); so is a busy dataset (`ensure_not_busy`), and so is an earlier action like this one
   still in flight (`IN_FLIGHT_MSG`, § Two actions on one finding). The preview lists all
   three.
4. The recount: none left makes the row `stale`; over `SELECT_ALL_ID_CAP` is refused, never
   cut short; **a count other than `expected_count` is a 409** naming both, so the user never
   confirms a number that is no longer true. Then the action's own `refusals`. **So is a `detail` other than the one the card
   sent** (the checks a score runs): a count can stay the same while the scope gains the
   score that turns on another check, and a check the card did not list never runs. The
   field is optional in the schema, and the card always sends it.
5. **The claim**, `pending` to `running` with a conditional `UPDATE`, as
   `note_proposals._claim` does. The row is the idempotency key: a double click or a second
   pane gets the 409, and the action runs once.
6. An `analyst_action` job is created with the choice, the `detail` the card showed and the
   snapshot plan in its config, the plan and the job's id stored on the row, and enqueued. Its label is the request's `label`,
   or "Analyst: " and the card's title; the card sends none.

**Reject** marks a pending action `rejected`. **Undo** puts a rejected one back to pending,
and nothing else: an action that ran has no undo in the chat, because its snapshot on the
Versions page is the undo.

### The snapshot setting

Ruling 5 of 2026-12-10 and decision 21's batch D amendment, ruling 1.
`ThresholdSettings.analyst_snapshot_before_action` ("Take a snapshot before each action" in
Settings → Analyst, on by default) decides whether an action takes one. `Action.snapshot`
says how it reads the setting: `"setting"` follows it, and `"always"` ignores it, which only
`delete_duplicate_copies` sets, as the one action that deletes files. `_snapshot_plan` works
the answer out for preview and confirm.

- **Pinned at confirm.** The plan goes to the job as `_job(..., snapshot=)`, and in its
  config and on the row (`ChatAction.snapshot`) for the record; the job never reads the
  setting. A setting flipped while the job waits changes nothing. One value reaches both
  `_attempt` and `_run`'s forced-stop wording, so they cannot disagree.
- **The card sends the plan back** (`ActionConfirm.snapshot`), as it sends `detail`, so an
  action never runs with or without a snapshot the card did not say.
- **With no snapshot planned, the versioning-off refusal lifts**, in confirm and again in
  the job.
- **The row's `snapshot` words the endings.** `settle_after_job`, `mark_interrupted` and a
  forced stop (`STOPPED_NO_SNAPSHOT_MSG`) read it: with no snapshot there is none to send
  the user to. NULL, on a row confirmed before the setting existed, reads as a snapshot
  taken. The sweep's mark of work not begun is the snapshot's id where one was planned,
  and the job's `started_at` where none was (§ The job, its startup sweep).

## The job

`_job` builds the `analyst_action` job's coroutine. In order:

1. The chat gone (deleted while the job waited) ends it quietly. Versioning turned off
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

### Stopping the job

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
the three that queue a job return at once, with that job stoppable on its own.

### Two actions on one finding

An action with `queues_job` set (`score`, `caption_uncaptioned`, `check_captions`) is done
once its job is queued, and its images go on matching the finding until that job reaches
them. A second action on the same finding, run in between, takes the same ids: a caption
job fixes its rows when queued and never re-checks at save, so every caption is written
twice and every call paid twice. The recount does not catch it, because nothing has
changed yet.

`_in_flight` is the guard: another `ChatAction` with the same `action` and `finding_id`
whose `analyst_action` job, or the job it handed on (`config["analyst_action_id"]`), is
`pending` or `running` on the dataset. A retry of the handed-on job from the Logs page
carries that id on (`job_retry._carried`), so it counts too. Only the two keys are read
(`json_extract`), never the whole config: a score job's holds its image ids, and every
pending card's preview asks each time a job ends. The same action on another finding runs other
checks and is not held back. Confirm refuses with `IN_FLIGHT_MSG` before the recount, since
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

## The card

`ActionList` renders a reply's actions under its note proposals. A card's heading is
`ActionOut.title`; only a **pending** card fetches the preview, which supplies the count as
it is now, "Show images" (the finding's `filter_spec`, through ChatPage's
`FilteredImagesModal`), the checks, the choices and the refusals. Confirm stays off while
there is a refusal or a choice with no value, and sends the preview's count as
`expected_count` and its `detail`; a 409 refreshes the preview, so a changed count or check
list shows before the user confirms again. Three rulings of 2026-12-06:

- **A pending card on an older reply stays live.** Confirm recounts first, so its age is no
  risk on its own. The recount does not see an earlier action whose job has not reached the
  images yet; § Two actions on one finding covers that.
- **The finished card links the Versions page**, not one version: it names the snapshot by
  name or time (`GET …/versions/{id}`), and says so when that answers 404 (deleted since).
- **The card follows the score job too**, and a caption job and a caption check the same
  way (`HandedOnJobLine`). The action is `done` once the job is queued, so
  `result.score_job_id`, `result.caption_job_id` or `result.check_job_id` is read from
  `jobStore` (live) and `GET /jobs/{id}` (durable,
  re-read when the live status ends and polled every 5 s until it does), and the card says
  whether the work finished, failed or was stopped. An error stops the polling: finished
  jobs are swept after 30 days, and a 404 reads as the job's record cleared. **A caption job
  ends `completed` even when images failed** (a provider down fails all of them), so the
  line reads the row's `result_data.failed_count` and `failure_summary`, and says "finished,
  but N of M failed" in warning colour, or error colour when all failed (PM-023). It waits
  for the row before saying anything is finished, since the stream ends first.

**The snapshot plan is on the card**: a pending card says whether a snapshot will be taken
(`action-snapshot-plan`), the running line says "Taking a snapshot…" only when one is, and a
finished card with none says so (`action-no-snapshot`). Settings → Analyst's switch
invalidates every pending card's preview.

**What refreshes a card**: `TopBar`, when an `analyst_action` job ends, invalidates every
`["chat"]` detail, the dataset's `["versions"]` and its `["branches"]`. The branches
matter: a never-branched dataset's first snapshot creates `main`, and the sidebar's cached
empty list otherwise left the Versions page saying "No snapshots yet". **Any** job that ends
invalidates the `["chat-action-preview"]` prefix: a snapshot, restore or prune releases
`busy`, and a score job can change the checks, so a pending card's refusal or list would
otherwise stay stale. A card whose row still reads `running` after its job ended (a queued
job cancelled, or an outcome settled after TopBar's refetch) shows "Finishing…" and reads
the chat again at 1 s and 4 s. The job is also in
`IMAGE_MODIFYING_JOB_TYPES`, for 4c's file actions. `VersionsPage`'s `SOURCE_BADGE`
shows the snapshot as **Analyst action**; `VersionOut.source` lists `analyst_action`, and
before 4b it did not, so a dataset with an analyst snapshot answered 500 for its whole
version list.

`frontend/e2e/chat-actions.spec.ts` drives the card against the fake LLM's `actions`
reply: confirmed with versioning on, and refused with it off. The score job needs torch, which
e2e lacks, so the journey accepts its ending `completed` or `failed` and checks only that
the card reports it. `frontend/e2e/chat-caption-action.spec.ts` drives the caption card
against the `caption-action` reply, and there the job runs for real, since its model is the
same fake provider: the card starts on the saved model, the caption is written, and the
snapshot's restore takes it away.

## Tests

`backend/tests/test_chat_actions.py`: the parser (forgiving forms, the malformed corpus, a
repeated line, other fences, the count cap, a long run of spaces read in linear time); an actions reply
storing pending actions, with the prompt section and `actions_offered`; nothing offered or
stored with `numbers` off; only active findings the reply saw kept; a cut-off reply proposing
nothing; confirm taking the snapshot before the score job is asked for; a double confirm
running once; every refusal leaving the action pending, and a finding gone since making it
stale; a finding fixed while the job waits ending it stale with no snapshot; a failed
snapshot running nothing, and the snapshot asked for complete and marked as the analyst's;
a refusal from the action keeping the snapshot; the checks and the pre-selected model per
finding; checks that changed since the card refused; a score job that queues nothing ending
the action stale; a queued action cancelled, and versioning turned off while it waits; not
retryable; the startup sweep, with and without a snapshot; a chat deleted while its job waits; and the analyst snapshot
read back from the versions routes; confirm refusing checks that changed since the card; and
confirm taking a label for its job. The score job itself is replaced by a recorder there,
since a real one would load models.

The same file covers the stop and the in-flight guard: a stop pressed during the snapshot,
and one before it, each running nothing; a second action on a finding refused while the
first one's own job, and then the job it handed on, is in flight, with the same action on
another finding let through; two confirms that both passed the check handing the images
on once; and a retried handed-on job still holding the second card back.

`backend/tests/test_chat_action_snapshot.py` covers the setting: on by default; off, an
action running with no snapshot and versioning off; the duplicate delete snapshotting
anyway, and refused with versioning off; a setting changed since the card refused; the job
keeping the plan confirm pinned in both directions; the settle wording for an action with
none, and the sweep's for every kind of row; a chat deleted as a no-snapshot job starts,
running nothing; and a forced stop saying there is no snapshot.

The tests for each action's own rules are in [action-kinds.md](action-kinds.md) § Tests.
