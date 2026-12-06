# Actions

Phase 4 of the analyst (M12): a reply can end with a `crucible-actions` block, and each line
becomes an action on one finding's images that runs only when the user confirms it, and
always after a snapshot. This file covers the block and its parser, which actions are kept,
the `chat_actions` table, the registry, preview, confirm, reject and undo, the
`analyst_action` job and the startup sweep, and the card that confirms it. The design and the user's rulings are in
[../analyst-plan/README.md](../analyst-plan/README.md) § Phase 4; the notes block this one is
modelled on is [proposals.md](proposals.md); the context that lists the findings is
[chat.md](chat.md); the family hub is [../analyst.md](../analyst.md).

4a built the backend with one action, `score`, and 4b the card. 4c added the two file
actions, `move_to_rejects` and `delete_duplicate_copies`, under the user's rulings 6 to 9;
4d added `caption_uncaptioned` under rulings 10 to 13.

## Where things live

- `backend/services/analyst_actions.py`: the parser, `ACTIONS`, `prompt_section`, `store`,
  `preview`, `confirm`, `reject`, `undo`, the job (`_job`, `_attempt`), `settle_after_job`
  and `mark_interrupted`. The cancel route in `backend/routers/jobs.py` and
  `JobQueue._after_terminal` call `settle_after_job`.
- `backend/services/caption_setup.py`: the server's reader of the Captioning page's saved
  setup, the style per model and the models a card offers, for `caption_uncaptioned`.
- `backend/models/chat.py::ChatAction`, migration `e3a7c5d1f9b2`.
- `backend/routers/chats.py`: `GET /chats/{id}/actions/{aid}/preview`,
  `POST …/confirm` with `{expected_count, choice}`, and `POST …/reject` and `…/undo`.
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

**The stored reply keeps its block**; `note_proposals.strip_blocks` removes both fences for
the backend's own use, and the frontend's `stripBlocks` hides both from the displayed text,
even mid-stream.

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

### `score`

It takes `unscored_aesthetic`, `unscored_technical` and `stale_scores`, and queues
`quality.py::start_score_job` with the ids, labelled "Analyst: …" and tagged
`analyst_action_id` in the job's config. The action is `done` once the score job is queued:
the queue has one worker, so it never waits, and `result.score_job_id` is what the card
follows. A score job that finds none of the ids left (deleted since the snapshot) queues
nothing, and the action ends `stale`.

- **The checks follow the finding.** `unscored_aesthetic` runs the aesthetic check,
  `unscored_technical` the technical one. `stale_scores` runs **every check that wrote a
  score the scope holds** (the user's ruling 4): an image loses its stale mark only when every
  score it holds is measured again in one job (`docs/dev/quality/scores-stale.md` § The clear
  predicate), and the job's defaults run only aesthetic and technical. A scope holding no
  scores runs the technical check alone, since any measurement clears it. `detail.checks`
  names them for the card.
- **The aesthetic model is a card choice** whenever the aesthetic check runs, since there is
  no server-side default (`docs/dev/quality/aesthetic-model.md`). For `stale_scores` it
  pre-selects the model most of the scope already used, and the choice's `note` gives the
  split (the user's ruling 5). A marker no picker offers (`laion_gelu`) is shown in the split
  but never pre-selected. An unscored scope pre-selects nothing.
- **The job runs only the checks the card listed.** Confirm pins the action's `detail` in
  the job's config, and `execute` receives it as `confirmed`. The checks are worked out
  again on the scope the snapshot saw; if they differ (the images gained a watermark score,
  or an aesthetic score when the card asked for no model), the action fails with nothing
  scored, since each check loads a model and the user agreed to a list.

### `move_to_rejects`

It takes the six flag findings (`health_service.FLAG_FINDING_KEYS`). Their `filter_spec`
carries `in_rejects: false`, so the default scope already leaves out what is filed
(`docs/dev/analyst/health.md`). It files each image as the run gate files its rejects
(`run_gate.apply_gate`): flagged `gate_rejected` with the finding's flag in its
`gate_reasons` (ruling 8), so an export and a folder's kept count leave it out, and moved to
`join_subfolder("rejects", its own folder)` (ruling 7). Every move is staged through
`image_move.move_to_subfolder` with `commit=False` and `clear_gate_flags=False`, as the gate
passes them, then one commit: all of them move or none. `refresh_stats` runs after, since the
service leaves it to its caller. A subfolder is a database label, so no file moves and the
action cannot end `partial`. `detail.folders` names where they go, with counts.

### `delete_duplicate_copies`

It takes `duplicates`. Its count is the flagged copies, never the finding's groups. The
groups come from `quality.get_duplicates`, the Quality page's read, and the delete goes
through `quality.resolve_duplicates`, the route both of its bulk buttons call, with each
group's keep and delete ids. Ruling 6 makes the survivor a choice, `keep`:

- **`best`**, pre-selected: `_rank_best` ports `QualityPage.rankForKeepBest` (aesthetic score
  descending, unscored last, stable), and like the page's `bulkPlans` it skips a group with
  nothing scored and one scored by two models. Offered only when some group can be ranked.
- **`first`**: each group's root, the image the scan saw first.

Each option's label carries its consequence ("Keep best: delete 2 images in 1 group, skip 2").
**Keep best can delete a group's root**, where a copy scored higher, and the finding's filter
(so "Show images") lists only the flagged copies; the title therefore says how many copies
were found rather than how many go, and a note counts the roots Keep best would delete.

- **A group that lost its root is refused** ("scan for duplicates again"): with two copies of
  a deleted root left, deleting "the copies" would delete the whole group.
- **Two warnings, not refusals**, in `detail.notes`: groups whose members are all frames of
  one video (the Quality page confirms those separately), and images in the groups that are
  `scores_stale`. That one is not a refusal because nothing records when a fingerprint was
  taken, and a technical re-scan leaves `scores_stale` set on an image that also holds an
  aesthetic score, so a refusal could never lift.
- **The status follows the counts**: a file in use or one that would not delete is kept, with
  its group, by `resolve_duplicates`; the action is then `partial`, or `failed` with nothing
  deleted. `_dup_shortfall` words it, and counts a row gone before the delete, which
  `resolve_duplicates` skips without counting.

A finished file action's `result.summary` is a sentence the card shows ("Moved 12 images to
rejects/ and flagged them.").

### `caption_uncaptioned`

It takes `uncaptioned` and queues `captioning.py::start_caption_job` with the ids, labelled
"Analyst: …" and tagged `analyst_action_id` (its new `extra_config`, as `score` passes one).
Like `score`, it is `done` once the job is queued; `result.caption_job_id` is what the card
follows, and a job that finds no image still uncaptioned ends it `stale`. **Never an empty id
list**, which `start_caption_job` widens to the whole dataset: `execute` ends `stale` first.

- **The setup is the Captioning page's saved one** (ruling 10), read by
  `caption_setup.read_setup` from `ThresholdSettings.captioning_workflow`, a blob only the page
  used to read (`docs/dev/app-stored-data.md`). `request_fields` builds the request as the
  page's single-step run does, with five parts overridden: the scope is the finding's,
  `overwrite` and `rename_on_caption` are off, `delimiter_mode` is `overwrite`, and the extra
  pipeline steps do not run. A value of the wrong type falls back to its default, and a note
  names it. **With nothing saved, the job's defaults apply**: the Settings page's Captioning
  defaults are first-run fallbacks kept in the browser, which the server cannot read.
- **The model is a choice from `caption_setup.model_options`** (ruling 11): the local
  captioners, the WD14 taggers, what Ollama reports at that moment (nothing when it is down),
  and each OpenAI-compatible provider at its `default_model`, as `openai_compat:{id}:{model}`.
  A provider with no default model is left off. **One addition to the ruling**: a provider the
  setup saved with a model of its own is offered at that model too, labelled "(your saved
  model)", since that is the user's value and not the model's. The card starts on the saved
  model when it is offered (ruling 12, `saved_value`); otherwise the choice's `note` says it
  is not available.
- **Each option carries a `note` and a `warning`**, new optional fields on
  `ChoiceOptionOut` that the card shows for the picked option. The note is the style it will
  use: `style_for` keeps the saved style where the model's style list has it, else the
  list's first, and WD14 is always `tags`. A model with no list on the page (Ollama, a
  provider) gets the saved style as it is, because the style also decides the tag handling
  after the reply (`_TAG_STYLES`); the note says when it has no prompt for that style and so
  is asked with the detailed one, and when a saved prompt does not reach a model that takes
  none. The warning (ruling 13) says a remote provider sends the images off the machine, and
  a billed one (`is_billed`) pays per image.
- **`detail` pins the setup and the providers** (`Setup.pinned()` and
  `caption_setup.providers_key`, a fingerprint of each provider option's host, remoteness and
  billing). A change before confirm is a 409 that leaves the card pending; after confirm, the
  job fails the action with nothing captioned. Without the providers, a provider moved to a
  remote host or marked billed keeps its option's value and would pass. Ollama's models are
  left out of the fingerprint, since its listing comes and goes; a model of it gone by job
  time fails the action as no longer offered.

`caption_setup` hand-mirrors five frontend pieces: `CAPTIONING_WORKFLOW_DEFAULTS`,
`STYLE_LABELS`, `modelType`, `takesPrompt` and `CaptioningPage`'s `resolveModelId`.
`backend/tests/test_caption_setup.py` checks each, that every saved key is read or named in
its `NOT_READ`, and that `request_fields` sends the same fields as the page's run.

Each preview, confirm and job asks Ollama for its models (`list_vision_models`, a 5 s
timeout). A refused connection answers at once; an unreachable host would hold each for the
timeout, and a pending card re-previews whenever any job ends. Cache the listing if that
shows up in use.

## Preview, confirm, reject and undo

**Preview** answers what confirming would do now: the title, the count, the finding's
`filter_spec` for "Show images", the choices, the detail, the versioning mode, and the
refusals. It changes nothing; a finding gone since reads `stale: true`.

**Confirm** runs in the plan's order. Every refusal leaves the row `pending`, except the
two that make it `stale`:

1. A finding gone since (fixed, dismissed, no longer computed) makes the row `stale`, 409.
2. The choice: every key the card asked for, each value one the server offered, a missing
   one filled from its default; anything else is a 422.
3. Versioning off is a 409 (`VERSIONING_OFF_MSG`); so is a busy dataset
   (`ensure_not_busy`).
4. The recount: none left makes the row `stale`; over `SELECT_ALL_ID_CAP` is refused, never
   cut short; **a count other than `expected_count` is a 409** naming both, so the user never
   confirms a number that is no longer true. Then the action's own `refusals`. **So is a `detail` other than the one the card
   sent** (the checks a score runs): a count can stay the same while the scope gains the
   score that turns on another check, and a check the card did not list never runs. The
   field is optional in the schema, and the card always sends it.
5. **The claim**, `pending` to `running` with a conditional `UPDATE`, as
   `note_proposals._claim` does. The row is the idempotency key: a double click or a second
   pane gets the 409, and the action runs once.
6. An `analyst_action` job is created with the choice and the `detail` the card showed in
   its config, its id stored on the row, and enqueued.

**Reject** marks a pending action `rejected`. **Undo** puts a rejected one back to pending,
and nothing else: an action that ran has no undo in the chat, because its snapshot on the
Versions page is the undo.

## The job

`_job` builds the `analyst_action` job's coroutine. In order:

1. The chat gone (deleted while the job waited) ends it quietly. Versioning turned off
   since, or the finding gone, ends the action with nothing done.
2. **Inside `busy(dataset, "analyst action")`**: the snapshot
   (`create_snapshot(..., source="analyst_action", require_complete=True)`), its id stored
   on the row and committed, then the ids. The scope is therefore what the snapshot saw. A
   snapshot with a hole (`SnapshotIncomplete`, a locked file under PM-021 included) fails
   the action with nothing done.
3. `busy` is released, since it is not reentrant and the service an action calls may check
   it. Nothing can take it in between: every other holder is a job on the same single
   worker. An `HTTPException` from the service fails the action with the snapshot kept.
4. `execute` runs. **The status follows its counts, not only exceptions** (PM-023): `done`,
   `partial` or `failed`.

`_attempt` does the work in one session and returns the outcome; `_run` writes it with
`_end`, from a fresh session, once that one has closed. A failed action fails its job too, so
the job list agrees with the card; a forced stop is caught as `BaseException` and recorded
under `asyncio.shield`, with `STOPPED_MSG` rather than an empty `CancelledError`.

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
sweep. An action left `running` by a crash becomes `failed`, pointing at its snapshot, since
its job did not survive the restart.

## The card

`ActionList` renders a reply's actions under its note proposals. A card's heading is
`ActionOut.title`; only a **pending** card fetches the preview, which supplies the count as
it is now, "Show images" (the finding's `filter_spec`, through ChatPage's
`FilteredImagesModal`), the checks, the choices and the refusals. Confirm stays off while
there is a refusal or a choice with no value, and sends the preview's count as
`expected_count` and its `detail`; a 409 refreshes the preview, so a changed count or check
list shows before the user confirms again. Three rulings of 2026-12-06:

- **A pending card on an older reply stays live.** Confirm recounts first, so its age is no
  risk.
- **The finished card links the Versions page**, not one version: it names the snapshot by
  name or time (`GET …/versions/{id}`), and says so when that answers 404 (deleted since).
- **The card follows the score job too**, and a caption job the same way
  (`HandedOnJobLine`). The action is `done` once the job is queued, so
  `result.score_job_id` or `result.caption_job_id` is read from `jobStore` (live) and `GET /jobs/{id}` (durable,
  re-read when the live status ends and polled every 5 s until it does), and the card says
  whether the work finished, failed or was stopped. An error stops the polling: finished
  jobs are swept after 30 days, and a 404 reads as the job's record cleared. **A caption job
  ends `completed` even when images failed** (a provider down fails all of them), so the
  line reads the row's `result_data.failed_count` and `failure_summary`, and says "finished,
  but N of M failed" in warning colour, or error colour when all failed (PM-023). It waits
  for the row before saying anything is finished, since the stream ends first.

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
repeated line, other fences, the count cap); `strip_blocks` on both fences; an actions reply
storing pending actions, with the prompt section and `actions_offered`; nothing offered or
stored with `numbers` off; only active findings the reply saw kept; a cut-off reply proposing
nothing; confirm taking the snapshot before the score job is asked for; a double confirm
running once; every refusal leaving the action pending, and a finding gone since making it
stale; a finding fixed while the job waits ending it stale with no snapshot; a failed
snapshot running nothing, and the snapshot asked for complete and marked as the analyst's;
a refusal from the action keeping the snapshot; the checks and the pre-selected model per
finding; checks that changed since the card refused; a score job that queues nothing ending
the action stale; a queued action cancelled, and versioning turned off while it waits; not
retryable; the startup sweep; a chat deleted while its job waits; and the analyst snapshot
read back from the versions routes; and confirm refusing checks that changed since the card. The score job itself is replaced by a recorder there,
since a real one would load models.

`backend/tests/test_chat_file_actions.py` covers 4c: the flag findings leaving out `rejects/`
(and `Rejects/`, which is not the gate's folder) while their filter still selects their count;
a move filing, flagging and restoring; *Keep best* keeping the best-scored image and skipping
the unscored and mixed-model groups, and a restore bringing the files back; *Keep first*;
*Keep best* not offered with nothing scored, and keeping a root that scored highest; the
rootless refusal; a file in use ending `partial`, and the shortfall's wording; the video and
edit warnings; a scope over the cap refused; and, for each action, other images behind the
same numbers at job time left alone.

`backend/tests/test_chat_caption_action.py` covers 4d: a real caption job against the fake
LLM, with the saved prompt sent, ruling 10's overrides in the job's config, a captioned image
left alone and a restore emptying the caption and its `.txt`; the remote and billed warnings,
a provider with no default left off, and the saved provider model offered and started on; a
saved model not offered starting the card on nothing; nothing saved; a setup, a provider's
host or billing, or an Ollama model changed after the card captioning nothing; the note for a
style with no prompt; and never an empty id list. `backend/tests/test_caption_setup.py`
covers the reader, the style rule, the overrides, and the mirrors. The e2e journey adds a
second run whose every image fails, which the card must not call finished.
