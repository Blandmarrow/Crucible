# The action card

**Status: living.** How the analyst chat shows an action (M12 phase 4b): the card
(`ActionList`), its preview and Confirm, what it says while the job runs and after, and
what refreshes it. Split from [actions.md](actions.md) on 2026-12-11; the job behind the
card is [action-job.md](action-job.md). The family hub is [../analyst.md](../analyst.md).

## The card

`ActionList` renders a reply's actions under its note proposals. A card's heading is
`ActionOut.title`; only a **pending** card fetches the preview, which supplies the count as
it is now, "Show images" (the finding's or chat filter's `filter_spec`, narrowed by
`preview_filter` where defined, through ChatPage's
`FilteredImagesModal`), the checks, the choices and the refusals. Confirm stays off while
there is a refusal or a choice with no value, and sends the preview's count as
`expected_count` and its `detail`; a 409 refreshes the preview, so a changed count or check
list shows before the user confirms again. Three rulings of 2026-12-06:

- **A pending card on an older reply stays live.** Confirm recounts first, so its age is no
  risk on its own. The recount does not see an earlier action whose job has not reached the
  images yet; [action-job.md](action-job.md) § Two actions on one finding covers that.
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
`["chat"]` detail, the dataset's `["versions"]` and its `["branches"]`, and, since the
event does not say which action ran, what the two that change rows need: the dataset's
content scope (`invalidateDatasetContentScope`) and its `["duplicates"]`. The branches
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
reply: confirmed with versioning on, and refused with it off. The journey accepts the score
job ending `completed` or `failed` and checks that the card reports its outcome (technical
scoring itself is verified in `frontend/e2e/quality.spec.ts`). `frontend/e2e/chat-caption-action.spec.ts` drives the caption card
against the `caption-action` reply, and there the job runs for real, since its model is the
same fake provider: the card starts on the saved model, the caption is written, and the
snapshot's restore takes it away.

**Thumbnails and Undo** (batch D2; extended for custom content groups in Decision 24 Stage 4):
a pending card shows its images' thumbnails (`action-thumbnails`, the preview's
`sample_ids`) under Crucible's words for a filter, image, or `content_groups` scope
(`action-scope`). An image scope has no filter for "Show images", so it gets "Show all N"
when it holds more than 12. `SnapshotPlan` distinguishes actions that change no images and
offer Undo (`!changes_images && undo`: "No snapshot needed (does not modify images). You
can undo this action from this card after it runs."). Once an undoable action is `done` or
`partial` (`ActionOut.undoable`), the card offers **Undo**, and an `undone` card shows
`undo_summary` (`action-undone`) beside what it did. Because inline actions run no job,
Confirm and Undo invalidate directly by `ActionOut.invalidates`: `"labels"` calls
`invalidateLabelScope`, `"captions"` calls `invalidateCaptionScope`, `"subfolders"` calls
`invalidateDatasetContentScope` plus `["image"]`, `["export-preview"]`, and
`["chat-preview"]`, `"thresholds"` invalidates `["settings", "thresholds"]`,
`["dataset-health"]`, `["chat-preview"]`, `["quality", "reflag-preview"]`, and
`["chat-action-preview"]`, and `"content_groups"` invalidates `contentGroupKeys.summary(datasetId)`
(prefix-matching `customConfig` and `summaryLite`), `["images", datasetId]`, and calls
`invalidateContentGroupChatQueries` with `groupingChanged: true` (invalidating
`["chat-action-preview"]`, `["chat-preview"]`, and `["chat"]`).

**Content-group and threshold card follow-up buttons**: for `update_content_groups` (`pending`, `done`,
`partial`, or `undone`), `ActionCard` renders **Edit groups…**
(`data-testid="action-edit-content-groups"`), opening `ContentGroupsModal` on the Custom
tab via `onEditContentGroups` from `ChatPage`. For a finished (`done`) `set_threshold` card with `eligible_count > 0`,
`ActionCard` renders **Re-flag this dataset…** (`data-testid="action-reflag-threshold"`),
opening Step 15's `ReflagModal` pre-scoped to that check via `onReflagCheck` from `ChatPage`
(`ReflagModal` also invalidates `["chat-preview"]` and `["chat-action-preview"]` on inline
completion). The card's footer button row sets
`flexWrap: "wrap"` so **Reject**, **Edit groups…**, **Re-flag this dataset…**, and **Confirm**
stay inside narrow split panes. `frontend/e2e/chat-content-groups.spec.ts` drives `search_visual`, Confirm
with stale-config refusal, Gallery filter sync, Undo, stale-Undo refusal, Save-only
fallback, and the CPU CLIP text setting; `frontend/e2e/chat-threshold-action.spec.ts` drives
`[[fake:threshold-action]]` through preview, Confirm, **Re-flag this dataset…**, and Undo.

**Examples** (batch E): a caption edit's `detail.examples`, up to three captions before and
after, show under the notes (`action-examples`), each with the changed middle marked: struck
through before (`action-example-gone`), bold after (`action-example-added`), found by
trimming the common start and end (`splitChange`), with no diff library. Like the notes,
any action's detail may carry them, so the card has no case per action
([caption-edits.md](caption-edits.md) § Counting and the card).

**Multi-select and conditional choices** (Decision 25 Step 10): `ChoiceOut` supports
`multiple: true` (rendered as a checkbox `<fieldset>`, `action-choice-<key>-<value>`,
serialized as comma-separated canonical option values; `multiValues` checks `hasOwnProperty`
so unchecking the last box keeps `""` instead of snapping back to `default`) and
`when_key` / `when_value` (the choice is shown and required only while `when_key` includes
`when_value`, used by `score`'s `aesthetic_model` when `checks` includes `aesthetic`). On
non-finding `score` cards, `action-checks` reads the currently ticked checks dynamically so
the live model-load and duplicate-rescan note tracks the checkboxes.

**Two buttons where the card asks** (batch D3; extended for `recaption` in Decision 25 Step
12): for an action with `asks`, the card reads the plans for the value picked now
(`snapshotPlans`, supporting both choice-keyed `snapshot_key`/`snapshot_plans` on `upscale`
and unconditional `snapshot_asks_always`/`snapshot_options` on `recaption`). Two show
"Snapshot, then upscale/recaption" and "Upscale/Recaption without a snapshot", the verb from
the detail; one plan of no snapshot names that on its single button, and with versioning off
the line warns, in warning colour, that the originals cannot be recovered; a plan of a
snapshot while versioning is off shows `snapshot_refusal` and a disabled Confirm. Which
value overwrites the originals is the server's `snapshot_asks` (or `snapshot_asks_always`),
never a name the card assumes. The upscale job it hands on is followed like the others
(`UPSCALING`, `result.upscale_job_id`).

**Multi-line recaption prompt and trial review** (Decision 25 Step 12): when `detail.prompt`
is present on a pending `recaption` card, `PendingBody` renders the verbatim multi-line
prompt inside a scrollable pre-wrap box (`action-recaption-prompt`). When confirmed as a
5-image trial (`result.trial === true`), `Outcome` tracks the trial job (`TRIAL_CAPTIONING`)
and mounts `RecaptionTrialFollowup` once the trial ends: it fetches
`GET …/continue-preview` (under the `["chat-action-preview", "continue", chatId, actionId]`
prefix so `TopBar` and `SettingsPage` invalidate it automatically), displays the 5 trial
thumbnails with their newly written captions (`recaption-trial-sample`), shows any remote or
billed `model_warning` and snapshot plan, and offers **Run the rest (N)** (or both snapshot
buttons when the setting is off and versioning is on). Once continued, `Outcome` links both
`trial_version_id` and `version_id` snapshots when distinct and follows `result.rest_job_id`
(`REST_CAPTIONING`, `action-recaption-rest-job`). `frontend/e2e/chat-recaption-action.spec.ts`
drives the full 5-image trial, in-card sample review, **Run the rest**, and snapshot restore
against `[[fake:recaption-action]]`.
