# Action kinds

**Status: living.** What eight of the analyst's fourteen actions do (M12 phases 4 and 5b, batches D2 and D3;
the four caption edits are in [caption-edits.md](caption-edits.md), `look_for` in
[look-for.md](look-for.md), and `update_content_groups` in
[content-group-actions.md](content-group-actions.md)): the
findings it takes, its scope and count, its choices, its refusals and warnings, what
`execute` calls and how its status follows the counts. The machinery every action shares,
the block and its parser, the registry, the `analyst_action` job and the card, is
[actions.md](actions.md) and its companion [action-lifecycle.md](action-lifecycle.md)
(preview, confirm, inline execution, undo and snapshots); the user's rulings are
[decision 21](../decisions/21-dataset-analyst-phases.md)'s amendment of 2026-12-05; the family hub is
[../analyst.md](../analyst.md).

## `score`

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

## `move_to_rejects`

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

## `delete_duplicate_copies`

It takes `duplicates`, and **takes a snapshot whatever the setting says**
(`snapshot="always"`, [action-lifecycle.md](action-lifecycle.md) § The snapshot setting), as the one action
that deletes files. Its count is the flagged copies, never the finding's groups. The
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
  `resolve_duplicates` skips without counting. A `partial` also reaches the Logs page, through
  the job's `result_data` ([action-job.md](action-job.md) § The job).
- **One scan of the groups per request** (`_one_scan`). The card's choices, detail and
  refusals each ask `_dup_plan`, and so do confirm and the job's checks before its delete;
  each used to run the whole group scan again, three times for one preview. Inside a
  `_one_scan` block the plan is worked out once per dataset and dropped when the block ends.
  It is never kept on the session, so the next request scans again, and a block must not
  span anything that changes a duplicate.

A finished file action's `result.summary` is a sentence the card shows ("Moved 12 images to
rejects/ and flagged them.").

## `caption_uncaptioned`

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

## `check_captions`

It takes `captions_unchecked`, added in 5b-4, and queues `caption_check.start_caption_check`,
the one start path the Captioning page's panel and the retry handler use, with the ids,
labelled "Analyst: …" and tagged `analyst_action_id`. Like `caption_uncaptioned`, it is
`done` once the job is queued; `result.check_job_id` is what the card follows. An empty id
list ends it `stale` before the start, as a job that finds nothing left to check does. The
check itself, its scope (`needs_check`), who may run it and its outcome, is
[caption-check-job.md](caption-check-job.md) § The job. The finding appears only once the dataset holds a
verdict, so the action continues a check rather than starting the first one.

- **The model is a choice from `caption_check.check_options`**, the panel's own list, cut to
  the models whose logprobs probe passed: one option per provider and model, its value
  `{provider id}:{model}`, an opaque key looked up whole. Each
  option's `note` names the configuration its verdicts will carry (`config_label`: model,
  thinking, image side), whether it is the measured one, and how many current verdicts it
  made; its `warning` is the provider's (`caption_setup.provider_warning`, as the panel's).
- **The card starts on the configuration most of the dataset's current verdicts came from**
  (the user's ruling 15 of 2026-12-08), so the new verdicts and their log-odds compare with
  the old ones; when that one is not offered, on the measured one (`is_measured`); else on
  nothing. Current means captioned with a hash that still matches, as the filter reads it.
  Verdicts are matched by model and image side, thinking on and off together: one option
  makes both labels, since a model probed with thinking off can still think on an image
  and the job then records it. **Where two providers offer the match, the card starts on
  the local, unpaid one**, never on a paid one because its name sorts first (the Opus
  review's finding). The choice's `note` gives the split when two models made verdicts,
  or says the most-used one is not offered now.
- **`detail` pins every option's state**: a fingerprint of each option's provider, host,
  remoteness, billing, image side, model and probed thinking mode, as `providers_key` pins
  the caption card's. A switch turned off, a probe cleared or re-run in another mode, a new
  URL or billing makes confirm a 409, and after confirm fails the action with nothing
  checked. `start_caption_check` checks the switch and the probe again on its own, so an
  edit the fingerprint misses still cannot send an image.
- **Nothing eligible is a refusal** that names the step actually missing
  (`_no_check_option_refusal`, shared with look-for's card): with no provider sending
  images, where to turn Send images on and the count of providers whose switch is off;
  with one or more sending, that no model has passed the logprobs probe, the providers to
  run it on and how many models failed it. A local provider sends images by default, so
  naming the switch there sent the user to a box already ticked. The choice is then left
  out, so confirm answers with the refusal rather than a 422 for a missing pick.
- **The finished card gives the "no" count** (ruling 16), read from the check job's row:
  "Check finished. 3 of 40 captions may not match." (`ActionList.tsx`'s `CHECKING` words),
  in warning colour, and the images edited while their question was out, which were left
  unchecked.

## `upscale`

Batch D3, under ruling 7 of 2026-12-10 and decision 21's batch D amendment, rulings 6 and 7.
It takes `low_resolution`, a filter or images ([actions.md](actions.md) § Scopes), and
queues the Upscale page's own job through `upscale_job.start_upscale_job`, with a config
that is the page's request (`UpscaleRunRequest`) plus `analyst_action_id`, so `_in_flight`
counts it. `batch_upscale` has no retry handler, so the Logs page offers no Retry for it,
as it offers none for the page's own upscales. Like the score action it is `done`
once the job is queued, and `result.upscale_job_id` is what the card follows.

- **The model is a card choice** from `scan_upscale_models` on the models folder, its value
  the file's path; one model is pre-selected, more are not. Each option's note says, at the
  scale its name gives, how many of the images would still fall short of the target. No
  model installed is a refusal naming the folder, with no choice, so confirm answers with
  the refusal. A model gone by job time fails the action with nothing upscaled.
- **`mode` is Replace, pre-selected, or Copy**: copies go beside the originals, which then
  still trip the finding.
- **Each result is shrunk to the target short side**: the dataset's `target_resolution`,
  or the health report's default (`DEFAULT_TARGET_SHORT_SIDE`), pinned in `detail`. A
  512 px image through a 4x model would otherwise be 2048 px.
- **Only images below the target** (`_upscale_ids`), for every scope: a filter or image
  scope can hold images past it, and upscaling one only to shrink it back is a lossy round
  trip. As a second guard the upscaler never shrinks below the source's own short side, so
  no upscale ends smaller than it began. Both from the Opus review of PR #240, which found a
  1500 px image in a filter overwritten at 1024 px.
- **The card asks about the snapshot** (`asks=("mode", "replace")`,
  [action-lifecycle.md](action-lifecycle.md) § The snapshot setting): with the setting off and versioning on, an in-place upscale
  offers "Snapshot, then upscale" and "Upscale without a snapshot", neither a default, and
  confirm refuses a request that picks neither. With versioning off, only the second, and
  the card warns that the originals cannot be recovered. With the setting on it snapshots
  as any action does, and copies follow the setting. The user's call of 2026-12-11: a
  forced snapshot would fill the Versions page.

## `look_for`

Its rules live with the run it starts: `docs/dev/analyst/look-for.md` § The chat action.

## `update_content_groups`

Its block grammar, patch simulation, inline `committed_claim` execution, save-first
`partial` outcome, and Undo live in [content-group-actions.md](content-group-actions.md).

## `add_label` and `remove_label`

Batch D2, under rulings 2 and 3 of 2026-12-10 and decision 21's batch D amendment. Both
take any finding, a filter the chat numbered, images it numbered or `all` (since batch E3's
trials) ([actions.md](actions.md)
§ Scopes), with the label's name in quotes: `add_label "needs review" filter:3`. They are
offered only while the chat's Tags category is on, since a label name is a tag.

- **Through the gallery's own code.** `label_service.assign` is the work of
  `POST /labels/assign` (de-dup, unknown ids, `guard_batch_datasets`, the chunked writes),
  moved out of the route so both call it; with `record=True` it also reports which
  (image, label) pairs it added and removed. `label_service.create_label_row` makes a label
  as the route's create does, flushed and not committed.
- **`add_label` creates a name no label has.** The card says so ("Creates the new label…
  Labels are shared by all datasets"), and its `detail` pins the label's id, or `new`. An
  existing label is matched case-insensitively and stored in its own spelling. A note
  counts the images that already carry it, which are left as they are.
- **`remove_label` needs a label that exists**, or the line is dropped at `store`; its
  count is only the scope's images that carry it, so a scope with none is out of date.
- **Run at Confirm** (`inline`): no job and no snapshot, the claim, the assignment, the
  `chat_action_changes` rows and the outcome in one commit. A busy dataset is a 409 that
  leaves the card pending.
- **Undo, exactly as ruling 3 says** (`_label_undo`): take the label off only the images
  the action put it on, put it back only on the images it took it from (and still in the
  chat's dataset), and delete a label it created only if nothing uses it by then. An image
  the user took the label off since is not touched; a label deleted since leaves nothing to
  do, and an add that found the label on every image says there was nothing to take back
  (the label is found from the result when no change was recorded). The result's
  `undo_summary` says what it did.
- **The card refreshes what it changed.** With no job, TopBar's job-end refresh never fires,
  so Confirm and Undo call `invalidateLabelScope` (the label vocabulary, the gallery's
  dots, the chip counts, the export preview) and every pending card's preview.

## Tests

The shared machinery's tests are in [actions.md](actions.md) § Tests and
[action-lifecycle.md](action-lifecycle.md) § Tests.

`backend/tests/test_chat_file_actions.py` covers 4c: the flag findings leaving out `rejects/`
(and `Rejects/`, which is not the gate's folder) while their filter still selects their count;
a move filing, flagging and restoring; *Keep best* keeping the best-scored image and skipping
the unscored and mixed-model groups, and a restore bringing the files back; *Keep first*;
*Keep best* not offered with nothing scored, and keeping a root that scored highest; the
rootless refusal; a file in use ending `partial` with the job's `result_data` saying so, and
the shortfall's wording; a preview, a confirm and the job each scanning the groups once; the
video and edit warnings; a scope over the cap refused; and, for each action, other images
behind the same numbers at job time left alone.

`backend/tests/test_chat_caption_action.py` covers 4d: a real caption job against the fake
LLM, with the saved prompt sent, ruling 10's overrides in the job's config, a captioned image
left alone and a restore emptying the caption and its `.txt`; the remote and billed warnings,
a provider with no default left off, and the saved provider model offered and started on; a
saved model not offered starting the card on nothing; nothing saved; a setup, a provider's
host or billing, or an Ollama model changed after the card captioning nothing; the note for a
style with no prompt; and never an empty id list. `backend/tests/test_caption_setup.py`
covers the reader, the style rule, the overrides, and the mirrors. The e2e journey adds a
second run whose every image fails, which the card must not call finished.

`backend/tests/test_chat_check_action.py` covers 5b-4: a real check against the fake LLM on
the unchecked image only, tagged and labelled, a current verdict left alone and a restore
clearing the new one; the options leaving out a failed model, a provider with images off
and an unprobed default, with the measured note and the remote warning; ruling 15's default,
its fallbacks and the split note; the local provider preferred where two offer one model,
and a thinking-on verdict counted for its model; nothing eligible refused with confirm answering the
refusal; a probe re-run before confirm and billing changed after it checking nothing; and
never an empty id list. The e2e journey `frontend/e2e/chat-check-action.spec.ts` confirms
the card on a "no", reads the count on the card, and restores.

`backend/tests/test_chat_label_action.py` covers D2's label actions: add creating the label
and Undo deleting it once unused, once only; Undo taking back only what the action did,
leaving an image labelled before and one the user changed since; remove and its Undo
putting the label back only where it was taken; a busy dataset refusing confirm and Undo;
a filter whose images changed while its count did not, refused; two confirms at once
running once; an add that changed nothing undone in those words; and a refusal after the
claim (the new label already made) leaving the card pending with nothing kept. The e2e journey `frontend/e2e/chat-label-action.spec.ts` confirms the card and
undoes it.

`backend/tests/test_chat_upscale_action.py` covers D3, with the job replaced by a recorder
since it needs torch: the shrink never enlarging; no model installed refused; the models
offered with their reach, the target pinned and the job started with it; with the setting
off, Replace asking and both buttons honoured, a confirm with neither refused; with
versioning off only "without" left; the setting on with versioning off refused; Copy on a
filter scope with two models; a model removed before the job upscaling nothing; and a
filter holding an image past the target leaving it out.
