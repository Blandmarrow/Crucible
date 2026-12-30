# Action lifecycle: preview, confirm, inline execution, undo and snapshots

**Status: living.** How a proposed analyst action moves from a pending card through preview,
confirm (its check order and refusals), inline execution and Undo, reject, and the snapshot
setting (M12 phase 4 and follow-up batches D and E). Split from [actions.md](actions.md),
which covers the `crucible-actions` block grammar, parser, scopes and registry contract; the
`analyst_action` job and startup sweep are [action-job.md](action-job.md), the confirm card
is [action-card.md](action-card.md), what each action does is in
[action-kinds.md](action-kinds.md) and [action-image-jobs.md](action-image-jobs.md), and the family hub is [../analyst.md](../analyst.md).

## Where things live

- `backend/services/analyst_actions/`: `lifecycle.py` (`preview`, `confirm`, `reject`,
  `undo`, `_run_inline`, `_after_inline`, `_put_back`), `jobs.py` (`_claim`,
  `_snapshot_options`, `_snapshot_plan`, `_in_flight`), and
  `recaption_continuation.py` (`continue_recaption_preview`, `continue_recaption`).
- `backend/models/chat.py`: `ChatAction.snapshot` and
  `ThresholdSettings.analyst_snapshot_before_action` (migration `e8b2d6f4a1c7`), and
  `ChatActionChange` (table `chat_action_changes`, migration `f3a9c7e5b2d4`).
- `backend/routers/chats.py`: `GET /chats/{id}/actions/{aid}/preview`, `POST …/confirm`
  with `{expected_count, choice, detail, snapshot}` (§ The snapshot setting) and an
  optional `label` for the job, `GET …/continue-preview` and `POST …/continue` (for
  continuing a `recaption` 5-image trial onto the remaining images, claiming `done → running`
  atomically), and `POST …/reject` and `…/undo`.
- `backend/schemas/chat.py`: `ActionPreviewOut`, `ChoiceOut`, `ActionConfirm`,
  `RecaptionContinuePreviewOut`, and `ActionContinue`.

## Preview, confirm, reject and undo

**Preview** answers what confirming would do now: the title, the count, the `filter_spec`
for "Show images" (a finding's filter, or a chat filter / `all` scope narrowed by
`Action.preview_filter` where defined), the choices, the detail, the versioning mode,
whether a snapshot will be taken (`snapshot`), and the refusals. It changes nothing; a
finding gone since reads `stale: true`.

**Confirm** runs in this order. Every refusal leaves the row `pending`, except the
two that make it `stale`:

1. A finding gone since (fixed, dismissed, no longer computed) makes the row `stale`, 409.
2. The choice: every applicable key the card asked for, each value one the server offered, a
   missing one filled from its default; anything else is a 422. A `multiple` choice takes
   comma-separated values, requires at least one, and is stored in option order. A choice
   with `when_key` and `when_value` is required only while its parent choice includes
   `when_value`, and is dropped otherwise. That includes a choice that has
   gone since the card was shown (Keep best after the last scored group went). The status
   makes no difference to the card, which reloads its preview after any answer
   (`onSettled` in `ActionList.tsx`), so the M12 review's request for a 409 here was dropped.
   Exception: for `content_groups`, a changed `detail` (fingerprint or grouping ID) is
   checked and returned as 409 **before** the choice check, so a concurrent manual edit
   never surfaces as 422.
3. The snapshot plan (§ The snapshot setting): a `snapshot` other than the one the card
   sent is a 409 (`SNAPSHOT_CHANGED_MSG`). With a snapshot planned, versioning off is a 409
   (`VERSIONING_OFF_MSG`, or `VERSIONING_OFF_ALWAYS_MSG` for the action that always takes
   one); so is a busy dataset (`ensure_not_busy`), and so is an earlier action like this one
   still in flight (`IN_FLIGHT_MSG`, [action-job.md](action-job.md) § Two actions on one finding). The preview lists all
   three.
4. The recount: none left makes the row `stale` (except `content_groups`, where a zero
   count returns 409 and leaves the card `pending` so the refreshed preview explains why, and
   `threshold`, where flagging `0` images is a valid threshold change and `SELECT_ALL_ID_CAP`
   does not apply);
   over `SELECT_ALL_ID_CAP` is refused, never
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

**Reject** marks a pending action `rejected`. **Undo** puts a rejected one back to pending.
On a `done` or `partial` action with its own `undo`, it claims the row to `undone` and runs
that undo once behind the busy guard (in the same transaction for label and caption actions;
for `content_groups`, the claim commits first under `committed_claim` and the saved-config
restore and regrouping commit in separate steps inside `dataset_lock`). Any other action that
ran has no undo in the chat: its snapshot on the Versions page is the undo.

**Preview** also returns the card's thumbnails (`sample_ids`: the first 12 images, or all of
an image scope, which "Show images" cannot open), `scope_words` for a filter or image scope
("filter 3"), and `undo`, whether the action has its own. `_sample_ids` reads the 12 with a
`LIMIT` rather than the full id list, since every pending card previews again whenever any
job ends; past the id cap the card still shows them. An action with its own `scope_ids`
reads its own list, except on a finding scope whose `finding_sample_from_filter` is `True`
(`move_to_rejects`, `check_captions`), which keeps the `LIMIT` query past the cap.

### Inline execution and Undo

- **`inline`** runs the action inside confirm's request, with no job and no snapshot
  (`snapshot="never"`): for label and caption actions, the claim, the work, its change
  records and the outcome commit together, so a failure rolls all of it back and leaves the
  card pending; for `content_groups`, `_run_inline` commits the claim first
  (`committed_claim`) to release SQLite's write lock before `execute` acquires
  `dataset_lock` ([content-group-actions.md](content-group-actions.md) § Inline execution,
  lock order, and save-first `partial`). For work of
  milliseconds that the one-worker queue would hold behind a long caption job. Files go
  last (batch E): `Outcome.sidecars` are written after every row is staged and flushed,
  just before the commit, so a failed write still leaves the card pending; then
  `_after_inline` refreshes the stats of an action whose **`invalidates`** is "captions" or
  "subfolders", outside the transaction, since `refresh_stats` commits on its own. A failure
  after the write puts the files back (`_put_back`, from `Outcome.sidecars_before`).
  `invalidates` ("labels", "captions", "subfolders", "content_groups", or "thresholds", on `ActionOut`) is
  also what the card refreshes. A resolved `Scope` carries `cache`, so work one request
  repeats (the count, the detail, the ids) is done once.
- **`undo`** reverses exactly what the action recorded in `chat_action_changes` (ruling 4):
  one row per change, with no foreign key to the image or the label, as the labels mirror
  has none. An action with one offers Undo once it is `done` or `partial`
  (`ActionOut.undoable`). It may return `_sidecars`, written as `inline`'s are, before the
  undo's commit.

### The snapshot setting

Ruling 5 of 2026-12-10 and decision 21's batch D amendment, ruling 1.
`ThresholdSettings.analyst_snapshot_before_action` ("Take a snapshot before each action" in
Settings → Analyst, on by default) decides whether an action takes one. `Action.snapshot`
says how it reads the setting: `"setting"` follows it, `"always"` ignores it, which only
`delete_duplicate_copies` sets, as the one action that deletes files, and `"never"` is for an
action with its own Undo, or for one that changes no image (`Action.changes_images` False:
`look_for`, whose card says so rather than blaming the setting). `_snapshot_options` works
out the plans Confirm may send.

**An action can ask** (batch D's ruling 7; extended in Decision 25 Step 12). `Action.asks`
names a choice value that overwrites the originals (`("mode", "replace")` on `upscale`) or
`True` when the action always overwrites (`recaption`); with the setting off, that
action/value has two plans, a snapshot or none, and the card shows a button for each with
neither a default. Preview returns `snapshot_key` and `snapshot_plans` for choice-keyed
asking, or `snapshot_asks_always` and `snapshot_options` for unconditional asking, plus
`snapshot_refusal` when the one plan is a snapshot while versioning is off. Confirm (and
`recaption`'s `continue`) refuses a request that sends no plan where there are two ("Pick
whether to take a snapshot first").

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
  and the job's `started_at` where none was ([action-job.md](action-job.md) § The job, the startup sweep paragraph).

## Tests

`backend/tests/test_chat_actions.py`: confirm taking the snapshot before the score job is
asked for; a double confirm running once; every refusal leaving the action pending, and a
finding gone since making it stale; a finding fixed while the job waits ending it stale with
no snapshot; a failed snapshot running nothing, and the snapshot asked for complete and
marked as the analyst's; a refusal from the action keeping the snapshot; the checks and the
pre-selected model per finding; confirm refusing checks that changed since the card; a score
job that queues nothing ending the action stale; a queued action cancelled, and versioning
turned off while it waits; not retryable; the startup sweep, with and without a snapshot; a
chat deleted while its job waits; the analyst snapshot read back from the versions routes;
and confirm taking a label for its job. The score job itself is replaced by a recorder there,
since a real one would load models.

`backend/tests/test_chat_action_snapshot.py` covers the setting: on by default; off, an
action running with no snapshot and versioning off; the duplicate delete snapshotting
anyway, and refused with versioning off; a setting changed since the card refused; the job
keeping the plan confirm pinned in both directions; the settle wording for an action with
none, and the sweep's for every kind of row; a chat deleted as a no-snapshot job starts,
running nothing; and a forced stop saying there is no snapshot.

Parser, storage and scope tests are in [actions.md](actions.md) § Tests, and each action's
own rules are in [action-kinds.md](action-kinds.md) § Tests and
[action-image-jobs.md](action-image-jobs.md) § Tests.
