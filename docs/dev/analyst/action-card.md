# The action card

**Status: living.** How the analyst chat shows an action (M12 phase 4b): the card
(`ActionList`), its preview and Confirm, what it says while the job runs and after, and
what refreshes it. Split from [actions.md](actions.md) on 2026-12-11; the job behind the
card is [action-job.md](action-job.md). The family hub is [../analyst.md](../analyst.md).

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

**Thumbnails and Undo** (batch D2): a pending card shows its images' thumbnails
(`action-thumbnails`, the preview's `sample_ids`) under Crucible's words for a filter or
image scope (`action-scope`). An image scope has no filter for "Show images", so it gets
"Show all N" when it holds more than 12. A label action's snapshot line says Undo stands
in for one; once it is `done` the card offers **Undo** (`ActionOut.undoable`), and an
`undone` card shows the result's `undo_summary` (`action-undone`) beside what it did. A
label action's Confirm and Undo refresh the label views themselves (`invalidateLabelScope`)
and every pending preview, since no job's end does it for them; a caption edit's refresh the
caption views (`invalidateCaptionScope`), by `ActionOut.invalidates`.

**Examples** (batch E): a caption edit's `detail.examples`, up to three captions before and
after, show under the notes (`action-examples`), each with the changed middle marked: struck
through before (`action-example-gone`), bold after (`action-example-added`), found by
trimming the common start and end (`splitChange`), with no diff library. Like the notes,
any action's detail may carry them, so the card has no case per action
([caption-edits.md](caption-edits.md) § Counting and the card).

**Two buttons where the card asks** (batch D3): for an action with `asks`, the card reads the
plans for the value picked now (`snapshotPlans`). Two show "Snapshot, then upscale" and
"Upscale without a snapshot", the verb from the detail; one plan of no snapshot on Replace
names that on its single button, and with versioning off the line warns, in warning colour,
that the originals cannot be recovered; a value whose one plan is a snapshot while
versioning is off shows `snapshot_refusal` and a disabled Confirm. Which value overwrites
the originals is the server's `snapshot_asks`, never a name the card assumes. The upscale job it hands on is
followed like the others (`UPSCALING`, `result.upscale_job_id`).
