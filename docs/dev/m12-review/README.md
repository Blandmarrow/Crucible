# M12 branch review

**Status: transient (2026-12-09).** The findings of a code review and an end-of-branch doc
audit of `feat/analyst` against `main`, run on 2026-12-09 at commit `035de0f` (168 commits,
322 files, about 39,600 added lines). Its place in the order is in
[../roadmap.md](../roadmap.md) (M12, before the final PR). Nothing here is fixed yet: the
session that ran the review changed no code and no topic file.

**How it was run.** One first pass over the whole diff, then four Opus reviewers split by
area (the chat stack, actions and jobs, the analyst frontend, the gallery and captioning
refactors) and four Sonnet readers for the docs (about 1,400 claims checked against the
final code). Each item below says how far it was verified:

- **confirmed**: re-read or run by the reviewing session itself.
- **read**: a reviewer read the code that shows it; not re-checked.
- **plausible**: the mechanism is in the code, the failure was not reproduced.

**Gates on that commit.** `python scripts/check_docs.py`: 0 errors, 3 budget warnings, each
with a seam queued. `python scripts/check_migrations.py`: single head `f4b8d2a6c1e9`, no
drift. `ruff check backend`: clean. Backend pytest: 2712 passed, 17 skipped. Not run: the
frontend build, lint and the Playwright journeys.

**Lifecycle.** Tick a box in the commit that fixes it, or strike it with the user's reason
when the user drops it. A fix whose rationale is worth keeping goes into the topic file that
owns the code, never only here. Delete the folder, and its `TRANSIENT_DIRS` entry in
`scripts/check_docs.py`, once every box is ticked or dropped.

## Fix before the final PR

None of these six had a test that would catch it. Each fix landed with one, on
`fix/m12-review-six`.

- [x] **1. Stopping a running analyst action does nothing** (confirmed). Fixed: the flag is
  read before the snapshot and again before `execute` (`docs/dev/analyst/actions.md`
  § Stopping the job).
  `backend/services/analyst_actions.py`'s `_job._run` and `_attempt` never read
  `job_queue.cancel_requested`, and neither does `create_snapshot`. The TopBar's × on a
  running job only calls `request_cancel` (`backend/routers/jobs.py`). So a "Delete
  duplicates" stopped during its snapshot still deletes, and a stopped `caption_uncaptioned`,
  `check_captions` or `score` still queues its child job, a paid run on a billed provider.
  Fix: check the flag after the snapshot and before `execute`, and record "stopped, nothing
  done". `NON_COOPERATIVE_GRACE` covers shutdown only.
- [x] **2. A provider's own privacy override survives a change of address** (confirmed).
  Fixed (`docs/dev/analyst/chat.md`).
  `update_provider` in `backend/routers/providers.py` clears the chats' `privacy`, both
  probes, `send_images` and `context_tokens` when `(base_url, billed)` changes, but not
  `analyst_privacy`. A "send everything" chosen for a local server carries to a hosted one.
  `docs/dev/analyst/chat.md` states the rule for a chat's override; the provider's has the
  same exposure. Fix: set it to None on that change unless the same request sets it.
- [x] **3. Moving a note does nothing after a note in its section was removed** (confirmed).
  Fixed: `edit_item` always goes through `_move` (`docs/dev/analyst/notes.md` § Routes).
  `frontend/src/components/health/NotesEditor.tsx` sends the list index as `position`;
  `edit_item` in `backend/services/notes_service.py` skips the move when it equals the
  stored `position`, which a soft delete never renumbers. Fix: compare against the item's
  index among its live siblings in `_move`, or renumber in `remove_item`.
- [x] **4. Two cards for one finding can caption the same images twice** (plausible).
  Fixed for the three actions that queue a job, `check_captions` included so the rule is
  one: a second action on the finding is refused while the first is in flight, at confirm
  and again in the job (`docs/dev/analyst/actions.md` § Two actions on one finding).
  A queue-a-job action's effect is deferred to its child job, so a second
  `caption_uncaptioned` action that runs before the first one's caption job still sees the
  images as uncaptioned and queues the same ids. `start_caption_job`
  (`backend/routers/captioning.py`) fixes its rows when queued and its save never re-checks.
  Every caption is overwritten and every call paid twice. `score` duplicates the same way
  (GPU time only); `check_captions`, `move_to_rejects` and the duplicate delete are safe.
  `docs/dev/analyst/actions.md`'s "Confirm recounts first, so its age is no risk" is wrong
  for these kinds and needs the same fix's wording.
- [x] **5. A finished analyst action leaves lists stale** (confirmed). Fixed
  (`docs/dev/frontend/invalidation.md`). Its journey stands in for `move_to_rejects`, whose
  flag findings need real scores: it files the image through the API and runs the score
  action.
  `frontend/src/components/layout/TopBar.tsx` gives `analyst_action` the generic image
  invalidations plus `["chat"]`, `["versions"]` and `["branches"]`. It does not refresh
  `["subfolders"]` after `move_to_rejects` (it does for `run_gate`), nor `["duplicates"]`,
  `["datasets"]` and the rest of `invalidateDatasetContentScope` after
  `delete_duplicate_copies`, as `frontend/src/pages/QualityPage.tsx`'s own resolve does.
- [x] **6. The chat's own buttons replace the chat pane** (confirmed). The user's ruling of
  2026-12-09: they open beside the chat. Fixed (`docs/dev/analyst/chat-ui.md` § Open beside). "Open in gallery" and the fix button
  (`frontend/src/components/health/useFindingActions.ts`) and "Versions"
  (`frontend/src/components/chat/ActionList.tsx`) call `usePaneNavigate().go`, which sets
  the view of the pane the chat sits in. The chat is gone, and reopening Analyst there shows
  the newest chat rather than the one being read.

## Smaller code items

### Backend

- [x] A `partial` action ends its job `completed` with no `result_data`, so the Logs page
  shows a clean success (`_job._run`, `backend/services/analyst_actions.py`; the PM-023
  class). It also contradicts "the job list agrees with the card" in
  `docs/dev/analyst/actions.md`. (confirmed)
  Fixed: `_note_partial` writes the two keys (`docs/dev/analyst/actions.md` § The job).
- [x] A caption job stopped while its last images wait for a provider slot ends
  `completed` with those images skipped and not counted: both loops in
  `backend/routers/captioning.py` `continue` on `SlotSkipped` and raise only when
  `calls.stopped`. `backend/services/caption_check.py` guards the same case with
  `stop_skipped`. In an automated run the stage then advances. (confirmed)
  Fixed: both loops note the skip, as the check does (`docs/dev/analyst/sending.md`
  § One limit per provider, shared with captioning).
- [x] The action-line regex is quadratic: `\s*(?::\s*|\s+)` in `_line_re`
  (`backend/services/analyst_actions.py`), same shape in `_TEXT`
  (`backend/services/note_proposals.py`). Timed on stdlib `re` with the GIL held: 3.6 s at
  20,000 spaces, 13.6 s at 40,000. Collapse to one separator or cap the line length.
  (confirmed)
  Fixed in `_line_re`, and in `_bare_re`, which had the same fault (`docs/dev/analyst/actions.md`
  § The block). `_TEXT` is not a fault: measured linear on 20,000 spaces, with a fuzz of 2,400
  lines through `note_proposals.parse`, so it is left as written.
- [x] `_DELIMITER_NAME_RE` in `backend/services/analyst_context.py` is `dataset\W*data`, and
  `_` is a word character, so `dataset_data` passes `_clean` unbroken. Use `[\W_]*`.
  (confirmed by running `_clean`)
  Fixed (`docs/dev/analyst/chat.md`).
- [x] `ToolCallBuffer.add` in `backend/ml/chat_stream.py` glues two whole tool calls into
  one when a server sends neither id nor index, or puts id-less calls on index 0. (read,
  reproduced by the reviewer)
  Fixed for id-less whole calls on one index: a name after whole-JSON arguments starts a new
  call (`docs/dev/analyst/tools.md`). With neither id nor index, a call sent with empty
  arguments still cannot be told from a name fragment, and is left as it was.
- [x] `usage_tokens` in `backend/ml/chat_stream.py` takes output as total minus prompt with
  no floor at 0, so a broken usage report can lower a billed budget's sum. (plausible)
  Fixed: neither number goes below 0 (`docs/dev/analyst/sending.md`).
- [x] Deleting a chat or its dataset while a send is inside `_start`'s opening awaits
  answers 500: `cancel_chat` and `cancel_dataset` look in `_runs`, not `_starting`
  (`backend/services/chat_runner.py`). No bad rows are left. (read)
  Fixed: both deletes wait for a send that is still starting, and a send that begins during
  the delete is refused with a 409 (`chat_runner.deleting`, `docs/dev/analyst/sending.md`
  § Cancel, delete and shutdown).
- [x] `mark_interrupted` in `backend/services/analyst_actions.py` tells the user to check a
  snapshot when `version_id` is NULL, for an action that was still queued at restart. (read)
  Fixed (`docs/dev/analyst/actions.md` § The job).
- [x] Confirm answers 422, not the 409 that refreshes the card, when the card's choice has
  gone: `_check_choice` runs before the detail comparison. (read)
  Not a fault, so not changed: the card reloads its preview after any answer (`onSettled` in
  `frontend/src/components/chat/ActionList.tsx`), a 422 included, and four tests pin the 422
  (`docs/dev/analyst/actions.md` § Preview, confirm, reject and undo).
- [x] `ActionConfirm` in `backend/schemas/chat.py` has no optional `label`, against
  CLAUDE.md's rule for job-creating routes. Add it, or record the exemption. (confirmed)
  Added, by the user's ruling of 2026-12-10.
- [x] `_dup_plan` runs the full duplicate-group scan about three times per card preview and
  three more on confirm, and every job end refetches each pending card's preview. (confirmed)
  Fixed for the scans: one per preview, per confirm and per job (`_one_scan`,
  `docs/dev/analyst/action-kinds.md` § `delete_duplicate_copies`). The refetch of every
  pending card at each job end is left: each is now one scan.
- [x] `strip_blocks` in `backend/services/note_proposals.py` is called only by tests.
  Delete it or use it. (confirmed)
  Deleted, with its test lines.
- [x] Two stale comments: `backend/requirements-ci.txt` says every app import of `openai` is
  lazy, while `backend/services/yes_no_call.py` imports it at module level (harmless, since
  `backend/requirements.txt` requires the package); and `backend/services/caption_setup.py`'s
  docstring says three hand-mirrors where `backend/tests/test_caption_setup.py` checks five.
  (confirmed)
  Both corrected.

### Frontend

- [x] A failed chat delete during a reply hides the reply until reload: `remove` in
  `frontend/src/pages/ChatPage.tsx` calls `forgetStream` before the DELETE, and `onError`
  never refetches the chat. (read)
  Fixed: `unforgetStream` refetches and resumes (`docs/dev/analyst/chat-stream.md` § The stream
  lives outside React). No journey covers the resumed reply.
- [x] A deleted chat stays mounted until the list refetch lands, with 404s from its detail
  and preview queries (`frontend/src/pages/ChatPage.tsx`). (read)
  Fixed, same section, with a journey.
- [x] A reply stream that stalls without erroring leaves the composer on "Stop" until
  reload: `openReplyStream` has no idle watchdog (`frontend/src/store/chatStore.ts`).
  (plausible)
  Fixed: a 60 s idle timer, by the user's ruling of 2026-12-10, under the stream's 15 s
  keep-alive (same section). No test.
- [x] Check mode's job label has no `maxLength`, while `CaptionCheckRequest.label` stops at
  200 (`frontend/src/components/captioning/CheckCaptionsMode.tsx`,
  `backend/schemas/caption_check.py`); and its `stop()` has no `.catch`, so a failed cancel
  leaves an optimistic "Stopped". (read)
  The label is fixed. The `stop()` half is not a fault: `jobsApi.cancel` swallows its own
  rejection on purpose (`frontend/src/api/jobs.ts`), so nothing there can reject.
- [x] A refused note edit loses the typed text: `save()` in
  `frontend/src/components/health/NotesEditor.tsx` closes the editor before the PATCH. (read)
  Fixed (`docs/dev/analyst/ui.md`).
- [x] A `?filter=` chip carrying `license_missing: false` overrides the License control,
  since `filterParams` spreads the link's spec last (`frontend/src/pages/GalleryPage.tsx`,
  `frontend/src/utils/filterLink.ts`). Latent: nothing emits `false` today.
  `docs/dev/gallery/state.md`'s "by construction they never overlap" falls with it. (read)
  Fixed: the control's `true` is spread after the chip (`docs/dev/gallery/state.md`).
- [x] The branch saves `captionedFilter: "all"` in `gallery-state-*`; `main`'s reader passes
  any non-null value through as the filter. It bites only when `main` reads a blob the branch
  wrote for the same dataset id (a rollback, or two installs on one browser origin with a
  copied database). (confirmed)
  Narrowed, not closed: `null` is saved when the Settings default is "any", and `"all"` only
  when a default would otherwise replace the choice, since an unconditional `null` brings
  back the bug `"all"` was added for (`docs/dev/gallery/state.md`). The user's ruling of
  2026-12-10 was to stop saving `"all"`, so the box stays open until they say whether the
  narrower fix stands. The user kept the narrower fix on 2026-12-10: `main` reads `"all"`
  once M12 merges, while the outright fix would bring the bug back for good.
- [x] The page's own Back in the first pane replaces rather than pops, leaving a duplicate
  browser history entry (`frontend/src/hooks/usePaneNavigate.ts`). (read)
  Not changed: the replace is deliberate (`docs/dev/panes-routing.md`, PR #214), and a pop
  through `navigate(-1)` leaves the app when the page was opened by a deep link or a reload.
  The user asked for a guarded pop on 2026-12-10. Fixed: `back` pops where the URL follows the
  page and React Router's `history.state.idx` shows an entry of the app's before it, and
  replaces otherwise; a deep link outside split view, which used to pop out of the app, now
  lands on the gallery (`docs/dev/panes-routing.md`).
- [x] `PAGE_LABELS` in `frontend/src/components/layout/TopBar.tsx` has no `chat`, so the
  breadcrumb reads "chat" on the Analyst page. (read)
  Fixed (`docs/dev/panes-routing.md`).

## Developer doc corrections

- [x] `CLAUDE.md` § Data flow: "Three places enqueue a job body that lives outside a
  router" is four; `confirm` in `backend/services/analyst_actions.py` enqueues `_job`.
  CLAUDE.md is at 6,478 of 6,500 words, so the wording has to fit. (confirmed) Fixed; CLAUDE.md is at 6,484 words.
- [x] `docs/dev/frontend/invalidation.md`: the `IMAGE_MODIFYING_JOB_TYPES` list lacks
  `analyst_action`. (confirmed) Added with fix 5.
- [x] `docs/dev/backend-tests.md` § The fake LLM server: the marker list lacks
  `context-full`, `overflow` and `check-action`; "Other paths are 404s" omits `/slots` and
  `/props`, answered once `slots_n_ctx` is set. Fixed.
- [x] `docs/dev/backend-infrastructure.md`: the startup sweep also runs
  `analyst_actions.mark_interrupted()`. (confirmed) Fixed.
- [x] `docs/dev/analyst/sending.md`: the "How a reply ends" table lacks the `budget` and
  `tools` error kinds, which `docs/dev/analyst/chat-ui.md` names; and `FIRST_TOKEN_S` ends on
  the first text *or tool-call* piece. Fixed.
- [x] `docs/dev/analyst/tools.md`: `stream_chat` now takes `tool_choice` (the loop's last
  round passes `"none"`); and `tools_ok` does not validate an entry, only
  `OpenAIProviderOut` does. Fixed.
- [x] `docs/dev/analyst/tool-registry.md`: "`list_snapshots` … takes no arguments"
  contradicts its own table, which lists the optional `limit`. Fixed.
- [x] `docs/dev/analyst/trials.md`: "§ What gets sent now" should be "§ What gets sent". Fixed.
- [x] `docs/dev/analyst/proposals.md`: `notes-malformed` has four lines, not five, in a
  block with no closing fence. Fixed.
- [x] `docs/dev/analyst/chat-ui.md`: `useOpenChatBeside()` takes no argument and returns a
  function of `datasetId`. Fixed.
- [x] `docs/dev/analyst/chat.md`: the hostname check is `_is_remote`. Fixed.
- [x] `docs/dev/analyst/health.md`: `ai_artifacts` has no matching setting, so its `numbers`
  is empty. Fixed.
- [x] `docs/dev/gallery/filters.md`: `_NULLS_LAST_SORT_FIELDS` also holds
  `caption_match_logodds`, the "Caption match ↑" sort is not mentioned, and the row's action
  group also shows a Subfolder button when the dataset has no subfolders. Fixed.
- [x] `docs/dev/menus-popovers.md`: the selection bar's More has eighteen entries in three
  groups with two headings, not three headings. Fixed, counting
  **Customize bar…** too: nineteen entries in three groups, two of them headed.
- [x] `docs/dev/persistence.md`: the list of e2e specs importing from `src/` is out of date,
  and `useDebouncedPersist` returns `rebaseline`, not `void`. Both predate the branch. Fixed: seven specs import from `src/`.

## User doc corrections

- [x] `docs/analyst.md`: "for now the Health page reminds you when there is none" predates
  the chat, which reads the goal under **Name and goal**. Fixed; the Health page's
  "No goal set" finding still stands, so the sentence keeps it.
- [x] `docs/captioning.md`: the button is **Run captioning** (or **Run Pipeline (N steps)**),
  not "Run"; **Unload model**, not "Model unload"; and § Prompt Preset Manager never says
  how to save or delete a preset chip. Fixed in the split that
  moved § Model management to `docs/caption-models.md`.
- [x] `docs/gallery.md`: the sort list lacks **Caption match ↑**. Fixed.
- [x] Six docs send the reader to a Detect, Remove WM or Upscale button on the selection
  bar, which now sits under **More** unless added with **Customize bar…**:
  `docs/detection.md`, `docs/editing.md`, `docs/scoring.md`, `docs/style-similarity.md`,
  `docs/labels.md`, `docs/compare.md`. One sentence in `docs/gallery.md` listing what starts
  under More would cover them. Only `docs/detection.md` and `docs/editing.md`
  needed it: the other four point at Score, Labels and Compare, which are on the bar by
  default. Both reworded, and `docs/gallery.md` lists what starts under More. The Opus read
  found three more the review missed, `docs/provenance.md`, `docs/tag-consolidation.md` and
  `docs/video-reextract.md`; fixed too.

Shipped, and not mentioned where a user would look:

- [x] `README.md`'s feature lists have no bullet for the Health page, the analyst chat, the
  Captioning page's Write and Check modes, the customizable selection bar or the Add images
  menu. The Docs table rows exist. Settled the other way: § Features was
  deleted (its queued split, the user's choice of 2026-12-10), since every bullet repeated a
  topic doc; the Workflow chain gained the caption check, and `docs/features.md` the rows.
- [x] `docs/features.md` has no row for checking captions. Added, with Write and Check modes,
  the selection bar and Add images.
- [x] `docs/gallery.md`'s detail-view bullet does not mention the caption check line and
  button, covered only in `docs/analyst.md`. Fixed.
- [x] `docs/analyst-chat.md` never says how to delete a chat. Fixed.

## Records

- [x] `docs/dev/roadmap.md` § Later says one docs seam is queued; `docs/dev/pending-splits.md`
  holds four (`README.md`, `docs/captioning.md`, `docs/dev/analyst/caption-check.md` and the
  roadmap itself). Fixed: this PR ran all but the roadmap's.
- Decision 21 still lacks the review pass's rulings. That is the roadmap's open wrap-up box,
  not drift.

## Checked and found sound

So the next review does not repeat it: the privacy filter (every string an LLM sees, tool
results and history included); the path gates on the delete and move actions; the idempotent
confirm and proposal claims; the limiter's slots under cancel; budget checks before every
round; route order; the `caption_match` snapshot mirror, restore, diff and copy paths;
safe rendering of model output (no raw HTML, scheme-checked links); query keys per chat and
per dataset; numeric bounds against the schemas; `filterLink`'s round trip; old
`gallery-state-*`, selection-bar and pane-layout blobs read by the new code; and the
Captioning, Gallery, selection-bar and pane-store refactors against `main`, where nothing
`main` had went missing.

## Not covered

- The assertions inside the backend tests and the e2e specs.
- `backend/scripts/caption_agreement.py`, a dev script, and its reports.
- The migrations other than `c7e5b2a9d4f1`, `e3a7c5d1f9b2`, `d4b8e2a6c1f9` and
  `a9c4e2f7b1d8` line by line (the drift check passes over all ten).
- Anything needing a real model, a real ComfyUI or Windows file locks.
