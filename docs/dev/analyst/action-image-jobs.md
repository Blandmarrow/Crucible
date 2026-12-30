# Image and file action kinds

**Status: living.** What five of the analyst's image- and file-level actions do (M12 phase 4,
follow-up batch D3, and Decision 25 Step 11): `score`, `move_to_rejects`, `move_to_folder`,
`delete_duplicate_copies`, and `upscale` — the scopes and findings each takes, its choices,
its refusals and warnings, what `execute` calls, and how its status follows the counts. Split from
[action-kinds.md](action-kinds.md) (which covers the LLM-provider caption/check jobs, labels,
and pointers to `look_for` and `update_content_groups`). The shared action machinery is in
[actions.md](actions.md), preview/confirm/undo/snapshots in
[action-lifecycle.md](action-lifecycle.md), the `analyst_action` job in
[action-job.md](action-job.md), and the family hub in [../analyst.md](../analyst.md).

## `score`

It takes `unscored_aesthetic`, `unscored_technical` and `stale_scores`, and since Decision 25
Step 10 also a numbered filter or fixed image set (`filter:N`), numbered images
(`images:…`), or `all` (`scopes = {"finding", "filter", "images", "all"}`). It queues
`quality.py::start_score_job` with the ids, labelled "Analyst: …" and tagged
`analyst_action_id` in the job's config. The action is `done` once the score job is queued:
the queue has one worker, so it never waits, and `result.score_job_id` is what the card
follows. A score job that finds none of the ids left (deleted since the snapshot) queues
nothing, and the action ends `stale`.

- **On a finding scope, the checks follow the finding (unchanged).** `unscored_aesthetic`
  runs the aesthetic check, `unscored_technical` the technical one. `stale_scores` runs
  **every check that wrote a score the scope holds** (the user's ruling 4): an image loses
  its stale mark only when every score it holds is measured again in one job
  (`docs/dev/quality/scores-stale.md` § The clear predicate), and the job's defaults run only
  aesthetic and technical. A scope holding no scores runs the technical check alone, since
  any measurement clears it. `detail.checks` names them for the card.
- **On a non-finding scope (`filter`, `images`, `all`), the card chooses the checks.**
  `SCORE_CHECK_OPTIONS` offers the six top-level checks from `ScoreRequest` (`technical`,
  `aesthetic`, `watermark`, `nsfw`, `embeddings`, `dino`) as a `multiple=True` checkbox group
  starting with nothing ticked (`default=None`), paired with a missing-scores summary note
  (`_score_missing_note`) so Confirm waits until the user picks which models to load.
  `aesthetic_model` carries `when_key="checks"`, `when_value="aesthetic"`, so the card shows
  and `_check_choice` requires it only while `aesthetic` is ticked; it pre-selects the
  scope's majority valid aesthetic model when one exists (matching `stale_scores`).
- **The aesthetic model is a card choice** whenever the aesthetic check runs, since there is
  no server-side default (`docs/dev/quality/aesthetic-model.md`). For `stale_scores` (and
  non-finding scopes with existing aesthetic scores) it pre-selects the model most of the
  scope already used, and the choice's `note` gives the split (the user's ruling 5). A marker
  no picker offers (`laion_gelu`) is shown in the split but never pre-selected. An unscored
  scope pre-selects nothing.
- **Pinned scope and checks.** Confirm pins `detail` in the job's config: on non-finding
  scopes (`pin_finding=False`), `Action.detail_for` adds `scope_key` and `_attempt` refuses
  if the scope's ids drifted before the job ran; on a finding scope, `score` acts on whatever
  matches when the job starts and `execute` re-computes `_score_checks` on the snapshot's
  scope, failing with nothing scored if they differ from `confirmed["checks"]`, since each
  check loads a model and the user agreed to a list.

## `move_to_rejects`

It takes the six flag findings (`health_service.FLAG_FINDING_KEYS`), and since Decision 25
Step 10 also a numbered filter or fixed image set (`filter:N`) or numbered images
(`images:…`) — deliberately **not `all`**, so one bare keyword never rejects an entire
dataset. Health flag findings carry `in_rejects: false` in their `filter_spec`
(`docs/dev/analyst/health.md`), and for
non-finding scopes `_rejects_scope_data` excludes images already under `rejects/`
(`~under_rejects()`) so nothing double-nests into `rejects/rejects/…`, notes how many were
left out, and `_rejects_preview_filter` adds `in_rejects: False` to "Show images" when the
filter did not set it. It files each image as the run gate files its rejects
(`run_gate.apply_gate`): flagged `gate_rejected` with the finding's flag in `gate_reasons`
(ruling 8) on a finding scope or `ANALYST_REJECT_REASON` (`"analyst_rejected"`, privacy-safe)
on a filter/image scope, so exports and kept counts leave it out and moving back out of
`rejects/` clears both keys (`clear_gate_flags_outside_rejects`). Each image moves to
`join_subfolder("rejects", its own folder)` (ruling 7). Every move is staged through
`image_move.move_to_subfolder` with `commit=False` and `clear_gate_flags=False`, then one
commit: all of them move or none. `refresh_stats` runs after, since the service leaves it to
its caller. A subfolder is a database
label, so no file moves and the action cannot end `partial`. `detail.folders` names where
they go, with counts; `_rejects_execute` compares `folders` and `ids_key` only (ignoring
`notes`, which hold label/filter descriptions, and `scope_key`, which `_attempt` already
verified).

## `move_to_folder`

Decision 25 Step 11. Moves images into a virtual subfolder (or `/` for the top level, `""`)
through `image_move.move_to_subfolder(..., rename_on_move=False, commit=False, clear_gate_flags=True)`,
on any finding, numbered filter or fixed image set, numbered images, or `all`
(`scopes = {"finding", "filter", "images", "all"}`, `findings = frozenset()`), with the folder
path in quotes before the scope (`move_to_folder "curated/best" filter:3`). Offered only while
the chat's `file_names` privacy category is on (`needs = {"file_names"}`), and `_format_past_action`
in `backend/services/analyst_context/activity_sections.py` gates the folder argument on `file_names` (and parent-reply withholding).

- **Route-matching guards and `rejects` separation.** `_clean_folder` validates through
  `utils.normalize_subfolder` (rejecting `..` segments, converting `\` to `/`, stripping
  slashes and whitespace per segment, and normalizing `/` to `""`), rejects whitespace-only
  inputs, ASCII control characters, and paths over `ChatAction.arg`'s 64-character column
  width, and drops destinations inside `rejects/` (`is_under_rejects`) with the privacy-safe
  drop reason `"use move_to_rejects to file images under rejects/"` so unflagged images are
  never filed under `rejects/`. Subfolder names are case-sensitive (PM-034), so
  `fold_args = False`.
- **Excludes images already in the target folder.** `_folder_scope_data` loads current
  `(subfolder, quality_flags)` via PK-only `Image.id.in_(chunk)` lookups, excludes images
  whose `subfolder == target` (exact case), notes the skipped count (and whether `target` is
  a new folder), and counts `rejects_leaving` (images carrying `gate_rejected` that will lose
  their reject flag when moved out of `rejects/`). `detail` pins `subfolder`, `ids_key`, and
  `rejects_leaving` alongside `scope_key`.
- **Inline at Confirm with `chat_action_changes` Undo.** Runs with `inline = True`,
  `snapshot = "never"`, and `invalidates = "subfolders"` (refreshing `Dataset.updated_at`
  via `refresh_stats` in `_after_inline`, and invalidating dataset content, image detail,
  export preview, and chat preview queries in `ActionList`). `_folder_execute` records one
  `ChatActionChange(kind="subfolder", before=old_subfolder, after_hash=target)` per moved
  image, plus a `kind="gate_flags"` change row for any image whose `gate_rejected` flag is
  cleared by leaving `rejects/`. `_folder_undo` moves back only images still in `after_hash`
  (leaving images moved manually since by the user where they are and counting them and any
  deleted images in `undo_summary`), restores saved `gate_rejected`/`gate_reasons` before
  staging subfolder updates for images returning under `rejects/`, and calls
  `clear_gate_flags_outside_rejects` once at the end.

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

## Tests

`score`'s finding-level tests live beside the shared lifecycle suite in
`backend/tests/test_chat_actions.py` ([action-lifecycle.md](action-lifecycle.md) § Tests).

`backend/tests/test_chat_file_actions.py` covers 4c: the flag findings leaving out `rejects/`
(and `Rejects/`, which is not the gate's folder) while their filter still selects their count;
a move filing, flagging and restoring; *Keep best* keeping the best-scored image and skipping
the unscored and mixed-model groups, and a restore bringing the files back; *Keep first*;
*Keep best* not offered with nothing scored, and keeping a root that scored highest; the
rootless refusal; a file in use ending `partial` with the job's `result_data` saying so, and
the shortfall's wording; a preview, a confirm and the job each scanning the groups once; the
video and edit warnings; a scope over the cap refused; and, for each action, other images
behind the same numbers at job time left alone.

`backend/tests/test_chat_upscale_action.py` covers D3, with the job replaced by a recorder
since it needs torch: the shrink never enlarging; no model installed refused; the models
offered with their reach, the target pinned and the job started with it; with the setting
off, Replace asking and both buttons honoured, a confirm with neither refused; with
versioning off only "without" left; the setting on with versioning off refused; Copy on a
filter scope with two models; a model removed before the job upscaling nothing; and a
filter holding an image past the target leaving it out.

`backend/tests/test_chat_scoped_actions.py` covers Decision 25 Step 10 (`score`,
`move_to_rejects`, and `check_captions` on `filter`, fixed `image_set`, `images`, and `all`):
`score`'s multi-select checks and conditional `aesthetic_model`, `_filtered` on `images:`,
`scope_key` drift refusal on `score` and `check_captions` filters, Health finding cards
surviving late uploads/captions, `move_to_rejects` refusing `all`, skipping existing
`rejects/`, writing `gate_reasons=["analyst_rejected"]`, export and kept-count exclusions,
clearing flags on move back out, label-rename survival, snapshot restore, `check_captions` on
unchecked datasets with `needs_check` narrowing and per-chat `_in_flight` isolation, SQLite PK
lookup plans in batch helpers (including `_folder_scope_data`), finding thumbnails past `SELECT_ALL_ID_CAP`, `prompt_section`
(including no-tools wording), and `_past_actions_section` privacy for `move_to_rejects`.
The e2e journey `frontend/e2e/chat-scoped-actions.spec.ts` drives all three actions on a
`[[filter:N]]` against `[[fake:filter-actions]]`.

`backend/tests/test_chat_folder_action.py` covers Decision 25 Step 11 (`move_to_folder`):
`file_names` privacy gating (offering, prompt, dropped-action feedback, and past-action
context including parent-reply withholding), route-matching subfolder normalization and
unsafe/`rejects` rejection, case-sensitive dedup and already-in-folder exclusion, all scopes
(filter, fixed `ChatImageSet`, `images:`, finding, `all`), Confirm + clean Undo across
multiple source folders, Undo leaving manually moved images untouched while counting deleted
images, moving out of `rejects/` clearing flags and Undo restoring them, busy-dataset and
drift refusals, and double Confirm/Undo races. The e2e journey
`frontend/e2e/chat-folder-action.spec.ts` runs `[[fake:folder-action]]`, confirms inline,
manually moves one image, and verifies Undo leaves the manually moved image alone.
