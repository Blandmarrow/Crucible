# Roadmap

**Status: living.** The *sequencing* layer: the order work happens in and what blocks what.
It owns **order and dependencies only**. The *what* is in the linked files, the *why* in
[decisions.md](decisions.md) and the postmortems.

**Keeping this current:** when a task lands, the same session ticks it here and adds the
next one, the same way it runs the drift check. When a milestone completes, the next one
gets expanded into ordered tasks, and the finished milestone shrinks to a one-line "Landed"
entry linking its record in [roadmap-archive/](roadmap-archive/) (status
`archive (landed DATE)`). Archive eagerly, as soon as only open follow-ups remain; any open
box moves to Waiting or Later here.

**Detail is tiered:** the milestone under Now is checkbox-level; later ones are one-line
destinations until the work before them teaches us their shape.

A feature with its own design plan keeps that plan in a transient folder (`TRANSIENT_DIRS`
in `scripts/check_docs.py`); this file names the plan and its place in the order, and never
restates its stages.

**The sections are fixed, in this order:**

1. **Next session**: dated, **at most five items and about 250 words**, only what the next
   session needs to start. Each session *replaces* the block rather than adding to it. A
   closed item moves word for word to a handoff record in `roadmap-archive/`; an open one
   moves to the section below that fits it.
2. **Now**: the one milestone being worked on.
3. **Waiting**: work blocked on the user's decision or on something outside the repo. Each
   entry says what unblocks it.
4. **Later**: open findings and parked designs with no milestone yet, one line each,
   linking the record that holds the full text; where no other record holds it, that is
   [roadmap-later.md](roadmap-later.md).
5. **Landed**: one line per finished milestone or handoff record.

## Next session (updated 2026-12-25, Decision 25 Step 16 complete on `feat/analyst-step-16-thresholds-and-closeout`)

1. **M7's Stage 3 is open in Now**: dense features for prompt-free subject masks
   (untested, no design; starts with the user).
2. **Next release notes reminder**: include Step 5's change that gallery `search` now also
   matches `Image.filename` (renamed images and extracted video frames), so "select all"
   after a search can include more images than before.
3. **Unblocked housekeeping in Waiting**: M5 cleanup (delete legacy browser-storage import
   code and [server-state-plan/](server-state-plan/README.md)) and upgrading `eslint` /
   `typescript-eslint` to remove the `minimatch` override in `frontend/package.json`.
4. **Split `docs/dev/gallery/drag-drop.md` or `docs/dev/analyst/images.md` first** when next
   appending to either (`pending-splits.md`).
5. **Gemma 4 31B has no result** in batch F's trials: retry at a 32k context only with the
   GPU free and the user's go, timing one request first. (The advisory `backend-tests-windows`
   run 50006541531 from #271 also remains to check if not already reviewed.)

Earlier blocks: [roadmap-archive/handoff-2026-12-22.md](roadmap-archive/handoff-2026-12-22.md).

## Now

### M7 — Style embedding

It waited on M12, which grew out of M11's #129, by the user's ordering of 2026-11-13 (M11
ahead of M7's Stage 3). M12 went to `main` in PR #271, so nothing blocks it. Stage 3 is not
designed: it is expanded into boxes here, with the user, before any code.
Gate: the layer and blend change merged with its docs, then the remaining stages expanded here
in their plan's order. Plan: [style-embedding-plan/README.md](style-embedding-plan/README.md).
Stage 2 there (DINOv3) is not built, by
[decision 6](decisions/06-layer-7-default-and-no-new-style-model.md). Does not wait for M4 ([decision 5](decisions/05-m7-goes-ahead-without-m4.md)).

- [x] Test DINOv3, Kaloscope 3.0, CSD and PE-Core (2026-11-02 to 2026-11-03, no app code):
  none adopted, and the layer 7 default stands
  ([decision 6](decisions/06-layer-7-default-and-no-new-style-model.md)). Results:
  `docs/dev/quality/style-evaluation.md` § Other models were measured and not adopted.
  Reopening a model needs a superseding entry, then an adoption plan: licence, its own
  embedding column and discriminator, residency.
- [x] Port from `style-embedding-measurement`: merged 2026-11-03 as PR #108.
- The full text of these boxes, with the run results and commit hashes, is in
  [roadmap-archive/handoff-2026-11-13.md § M7's done boxes](roadmap-archive/handoff-2026-11-13.md#m7s-done-boxes).
- [x] Stage 2b: stop the layer labels asserting things nobody measured
  (`DINO_LAYER_LABELS`). Merged 2026-11-08 as PR #119. Detail:
  [style-embedding-plan/README.md § Stage 2b](style-embedding-plan/README.md#stage-2b--stop-the-layer-labels-asserting-things-nobody-measured).
- [x] Plan and build the CLIP QuickGELU fix (2026-11-13, `fix/clip-quickgelu`,
  [decision 17](decisions/17-clip-quickgelu-fix.md)): one builder with QuickGELU, and a
  migration that clears old vectors and watermark results and re-labels old LAION scores.
  Measured shift: `docs/dev/quality/style-evaluation.md` § The CLIP QuickGELU fix.
- [x] Merge `fix/clip-quickgelu`: PR #154, 2026-11-13. The migration and the re-score flow
  were run end to end on a throwaway instance (decision 17 § How it's verified). After the
  merge, the real migration over seeded old-build rows was run on another throwaway
  instance, and the "LAION (old build — re-score)" label was seen in a headless browser on
  the Quality page's coverage line and the Stats page's Aesthetic tile, with no page errors.
- [ ] Stage 3: dense features for prompt-free subject masks. Untested; separate from style
  scoring.

## Waiting

### M4 — Rating feature (held)

Waits on the user's decision to ship it. Gate: the rating column and head phase 0 shipped
with their user docs, and the learned head either shipped or ruled out by phase 0's numbers.
Build order and stage detail:
[rating-plan/README.md § Sequencing](rating-plan/README.md#sequencing), which the port brings up
to date. Open rulings go in the decision log as they are made.

- [x] Token UI (§6) and the aesthetic model picker (§2), both shipped 2026-08-02.
- [x] The rating column (§1) and head phase 0 (the rating event log and metrics page), with rebindable rating keys and old snapshots
  leaving ratings alone. Ported 2026-11-02 on `feat/m4-rating-port` (67ac441, 9004f18,
  4233da1, ce0c788), every gate green. The user chose not to ship it yet, so PR #106 was
  closed; the source branch, `feat/scoring-arc`, is deleted.
- [ ] Merge `feat/m4-rating-port` once the user decides to ship the feature:
  1. **Until it is rebased past M9 stage 2, do not start the branch on a real datasets
     folder**: its startup sweep has no dot-skip and deletes `.orphaned` with everything
     parked there (`docs/dev/dataset-folders.md` § Two known costs).
  2. Rebase onto `main` and re-run the gates. Its migrations end at `e7c4a1b9d2f6`;
     re-parent its first, `c3b8e1d7a52f`, onto whatever `main`'s head is at the time.
  3. Resolve the overlap with M7, six files in all
     ([decision 5](decisions/05-m7-goes-ahead-without-m4.md)), among them
     `SelectionToolbar.tsx`, `queryKeys.ts` and `ImageDetailPage.tsx`; and M9's, listed in
     [scale-plan/README.md § Interaction with the other milestones](scale-plan/README.md#interaction-with-the-other-milestones).
  4. Check every path added to `main` since the branch was cut. A clean port only
     reconciles lines that clash, and a missed mirror or rebuild path fails silently.
     Since the CLIP fix, the unrebased branch builds CLIP the old way: never run it on a
     database migrated past `f3a8d1c6b9e2`, or it writes old-build vectors and `laion`
     scores again ([decision 17](decisions/17-clip-quickgelu-fix.md)).
  5. Port its doc changes by hand into `main`'s layout: decision 4 (rating keys and old
     snapshots, unaffected; `main`'s next new decision is 17), the rebuilt
     `rating-plan/README.md`, and its ticks onto this file's sections.
  6. Since Decision 25 Step 4b moved the gallery filter and ordering helpers out of
     `backend/routers/images.py`, the branch's rating filter and sort now go into
     `backend/services/image_filters.py`.
- [ ] The learned head (§3, phases 1+). Needs the port and re-ratings to measure. Not built if
  phase 0 shows an existing scorer already near its ceiling.
- DINOv3 (§5) stays deferred, the lowest priority. M7's plan supersedes §5, so it is settled
  there.

### Unblocked when M4 merges

M8's open items, each needing M4's rewrite of the files it touches. Detail:
[cleanup-plan/README.md](cleanup-plan/README.md); record:
[roadmap-archive/m8-structural-cleanup.md](roadmap-archive/m8-structural-cleanup.md).

- [ ] Item 9's remainder: chunk batch move and copy to another dataset.
- [ ] Follow-up 15: commit the row before the thumbnail in `images.py`'s single-image copy
  crop and `crop_upscale`'s new-file worker, as follow-up 14 did for the batch paths.
- [ ] Stage 5: `SelectionToolbar` dialogs into forms.
- [ ] Stage 6: the detail page's inline tools onto those forms.
- [ ] Stage 7: `StatsPage` into files.
- [ ] Stage 8: split `images.py` by section.

### M5 cleanup

- [ ] One release after PR #101: delete the legacy keys, the import code and the plan
  folder, [server-state-plan/](server-state-plan/README.md). Waits on a release so browsers
  have copied their data over. **Unblocked**: #101 shipped in `Version-1.2.2`, and
  `Version-1.3.0` followed. Its release notes say "update to 1.3 or later first"
  ([decision 19](decisions/19-release-versioning.md)). Record:
  [roadmap-archive/m5-app-stored-prompts.md](roadmap-archive/m5-app-stored-prompts.md).

### M11's last box

Waits on the issue's reporter. M11 itself is archived:
[roadmap-archive/m11-open-enhancements.md](roadmap-archive/m11-open-enhancements.md).

- [ ] #48 Toggle thumbnails: ask the reporter what the problem is first. The likely fix is a
  thumbnail size setting (today `thumbnail_size = 256` in `backend/config.py`, set only by
  environment variable) plus the existing Rebuild thumbnails job. Full resolution in the
  gallery as an opt-in at most; thumbnails stay on, since other views depend on them.

### Upstream

- [ ] Remove the `minimatch` override in `frontend/package.json` (PR #111, for
  GHSA-g3hv-75wg-m249) once `eslint` and `typescript-eslint` depend on `minimatch ^11`
  themselves. Check with `npm view eslint dependencies.minimatch`. **Unblocked** (checked
  2026-12-05): their latest releases ask for `^11.0.5` and `^11.0.1`, but the installed
  `eslint` 10.7.0 and `typescript-eslint` 8.64.0 still ask for `^10`, so upgrade both
  first. PR #195 raised the override to `^11.0.10` for GHSA-cf2h-pxjq-68xw meanwhile.

## Later

Each line links the record that holds the full text.

- `test_gpu_executor_guard.py` cannot see a direct GPU call made on the event-loop thread,
  and wants a rule for direct calls
  ([m10-job-throughput.md § Left open](roadmap-archive/m10-job-throughput.md#left-open)).
- `/pipeline` refuses `save_backup` and `rename_on_caption`; wiring them up is parked, and
  how is in `CaptionPipelineRequest`'s docstring (`backend/routers/captioning.py`)
  ([m10-job-throughput.md § Left open](roadmap-archive/m10-job-throughput.md#left-open)).
- Not checked by hand: M9 stage 11's index and gallery changes in a browser, stage 4's
  polling against a real job, and the Stats page under the pin in a browser
  ([m9-scale-and-data-safety.md § Left open](roadmap-archive/m9-scale-and-data-safety.md#left-open)).
- Parked, each with a trigger, in [scale-plan/README.md](scale-plan/README.md): the side
  table ([decision 15](decisions/15-big-columns-stay-in-the-row.md)), stage 4's full design,
  the small-subfolder score sort, stage 11's cache header and style scoring's sort per page.
- Parked: M10's T6, a first-run weight download stalling the GPU thread
  ([throughput-plan/README.md § T6](throughput-plan/README.md#t6--fetch-model-weights-off-the-gpu-thread-parked)),
  and the plan's untimed
  [open questions](throughput-plan/README.md#open-questions-for-later).
- Queued doc seams live in [pending-splits.md](pending-splits.md) (`drag-drop.md`,
  `images.md`).
- `model_manager._load_aesthetic_sync`'s first-run check looks for CLIP in
  `openai/clip-vit-large-patch14`, but open_clip loads it from
  `timm/vit_large_patch14_clip_224.openai`. Only the "Downloading…" progress message is
  affected. Found while planning the CLIP fix (2026-11-13).
- The detail page's crop box trusts the browser to apply EXIF orientation in PNG and WebP
  ([details](roadmap-later.md#crop-box-and-exif-orientation-in-png-and-webp)).
- Four routes still widen `image_ids: []` to the whole dataset, left as they are by the
  user's choice of 2026-11-14
  ([details](roadmap-later.md#four-routes-widen-an-empty-id-list)).
- An **Add to compare** tray, for "Compare with…" on the ComfyUI page and a third entry in
  the detail page's Compare menu
  ([details](roadmap-later.md#an-add-to-compare-tray)).
- No check stops a fixed Tailwind palette class or hard-coded colour from coming back
  ([details](roadmap-later.md#no-guard-against-fixed-palette-colours)).
- Duplicates across datasets (issue #9), parked 2026-11-14; step 5 of the pre-advertising
  sequence (optional before launch or first post-launch feature)
  ([details](roadmap-later.md#duplicates-across-datasets)).
- Face similarity (issue #90), researched 2026-11-13 and parked by the user
  ([details](roadmap-later.md#face-similarity)).
- Let look-for's "not this" lower an image's CLIP rank, not only shape the question; to
  measure before building, raised by the user on 2026-12-18
  ([details](roadmap-later.md#not-this-in-the-look-for-ranking)).
- Interactive guided walkthrough and optional tiny bundled sample dataset (follow-up after
  PR #281 and PR #282), parked by the user on 2026-12-19
  ([details](roadmap-later.md#in-app-onboarding-guide-and-per-feature-walkthroughs)).
- Additional low-friction install channels (Pinokio script, Stability Matrix, Docker);
  Windows portable `.zip` and WPF GUI launcher built in Step 4b
  ([details](roadmap-later.md#low-friction-install-pinokio-script-and-additional-channels)).
- Measure real prompt token counts when viewing images across our trial models
  (`IMAGE_TOKENS = 1,000` is currently a fixed estimate), raised by the user on 2026-12-23
  ([details](roadmap-later.md#measure-real-image-token-counts-across-the-trial-models)).

## Landed

- **Earlier landed milestones, releases, and handoffs (2026-10 to 2026-12-19, pre-v1.7.0)**:
  archived in [roadmap-archive/landed-2026-10-to-12.md](roadmap-archive/landed-2026-10-to-12.md)
  (records: [M1](roadmap-archive/m1-drift-check-upgrade.md),
  [M2](roadmap-archive/m2-claude-md.md), [M3](roadmap-archive/m3-split-queue.md),
  [M6](roadmap-archive/m6-comfy-automation.md),
  [M12](roadmap-archive/m12-dataset-analyst.md),
  [M12 follow-ups](roadmap-archive/m12-dataset-analyst-followups.md); handoffs
  [11-09](roadmap-archive/handoff-2026-11.md),
  [11-14](roadmap-archive/handoff-2026-11-14.md),
  [11-15](roadmap-archive/handoff-2026-11-15.md),
  [11-18](roadmap-archive/handoff-2026-11-18.md),
  [11-19](roadmap-archive/handoff-2026-11-19.md),
  [12-05](roadmap-archive/handoff-2026-12-05.md),
  [12-06](roadmap-archive/handoff-2026-12-06.md),
  [12-07](roadmap-archive/handoff-2026-12-07.md),
  [12-08](roadmap-archive/handoff-2026-12-08.md),
  [12-09](roadmap-archive/handoff-2026-12-09.md),
  [12-10](roadmap-archive/handoff-2026-12-10.md),
  [12-11](roadmap-archive/handoff-2026-12-11.md),
  [12-16](roadmap-archive/handoff-2026-12-16.md),
  [12-17](roadmap-archive/handoff-2026-12-17.md),
  [12-19](roadmap-archive/handoff-2026-12-19.md)).
- **Executed doc splits** (2026-12-09): the history of every split carried out from
  `pending-splits.md`'s queue, moved out of that file when it went over budget. Record:
  [roadmap-archive/splits-executed.md](roadmap-archive/splits-executed.md), its splits
  before 2026-11-14 in
  [roadmap-archive/splits-executed-2026-11.md](roadmap-archive/splits-executed-2026-11.md).
- **v1.7.0** (2026-12-20): Windows Portable Zip and WPF desktop launcher (`Crucible.bat`,
  PR #288); user-chosen custom content groups (PR #280); full keyboard navigation, `g`
  chords, and `?` shortcuts modal (PR #286); Analyst expansion with gallery filter
  attachment, all 44 filters, content groups, and live snapshot diffs (PR #283);
  per-dataset caption token limit (PR #277); in-app `? Guide` popovers and onboarding
  checklist (PR #281); local chat history limit in tokens (PR #275); scale and performance
  pass 2 (PR #285); and UI/scoring/Analyst fixes (PRs #276, #278, #279, #287).
- **v1.7.1** (2026-12-21): relocatable installs with in-place `venv` repair and automatic
  startup dataset-path relocation (`11d4a113`, `12b7a565`); hardened update recovery,
  pre-migration SQLite backups, single-instance Windows launcher guard, Linux Python 3.12+
  venv check fix, and in-app skipped-relocation warnings; plus Gallery toolbar menu order
  and **Filters** button polish (`dcf5c997`).
- **Custom content group editor and Independent mode** (2026-12-22,
  `feat/custom-content-groups-editor`, PR #289,
  [decision 22](decisions/22-user-chosen-content-groups.md)): master-detail
  `ContentGroupsModal` with per-group pause, delete and **Clear active groups**, optional
  Independent matching (an image can match several groups), and the cap raised from 20 to
  100 groups. Topic file: `docs/dev/analyst/content-groups.md`.
- **Analyst visual search and custom content-group actions** (2026-12-22,
  `feat/analyst-custom-content-groups`, PR #290,
  [decision 24](decisions/24-analyst-custom-content-groups.md)): opt-in CPU CLIP text
  encoding (`ThresholdSettings.clip_text_on_cpu`), saved/paused custom-group visibility in
  `breakdown(by="content")`, `ToolFilter` content-group filtering with rank-ordered
  sampling, read-only `search_visual` tool, confirmed `update_content_groups` patch action
  (`crucible-content-groups`) with **Save & Regroup** / **Save only** and Undo, 50/52 model
  trials across five models, and torch-free Playwright E2E. Topic files:
  `docs/dev/analyst/content-groups.md`, `docs/dev/analyst/content-group-actions.md`,
  `docs/dev/analyst/tool-catalog.md`, `docs/dev/analyst/tool-sets.md`.
- **Handoff notes, 20 December 2026**: the closed Steps 1–4b of the 2026-12-20 Next session
  block, moved out on 2026-12-22 once shipped in `v1.7.0`. Record:
  [roadmap-archive/handoff-2026-12-20.md](roadmap-archive/handoff-2026-12-20.md).
- **Handoff notes, 22 December 2026**: the closed item 1 of the 2026-12-22 Next session
  block (PR #290). Record:
  [roadmap-archive/handoff-2026-12-22.md](roadmap-archive/handoff-2026-12-22.md).
- **v1.7.2** (2026-12-22): redesigned master-detail Custom content groups editor with
  per-group pause, **Clear active groups**, optional **Independent** matching mode, and a
  100-group limit (PR #289); Analyst read-only CLIP visual search, content-group filtering,
  confirmed custom content-group patch actions with Undo, and opt-in CPU CLIP text queries
  (PR #290); plus Windows **Crucible Launcher** upstream commit detection on Git installs
  (`8042c6d0`).
- **Decision 25 — Analyst reliable replies, image sets, and wider actions** (2026-12-22 to
  2026-12-25, 19 steps, PRs #291–#307 + Step 16 on `feat/analyst-step-16-thresholds-and-closeout`,
  [decision 25](decisions/25-analyst-tool-limits-and-near-duplicates.md)): wrap-up
  reliability and stream leak guard, tool-call digest and dropped-action/invalid-ref
  feedback, configurable local (`12 / 10 / 16`) vs. billed (`4 / 5 / 8`) loop limits,
  `image_filters.py` service extraction and import guard, multi-score/filename/narrowing
  filters, fixed `ChatImageSet` storage and Gallery chip, CPU CLIP `find_near_duplicates`,
  `make_set`, Gallery **Back to my filters**, wider scoped actions (`score`,
  `move_to_rejects`, `check_captions`, `move_to_folder`, `recaption`, `set_threshold`),
  filtered `breakdown` counts per group, ordered browsing (`list_images` + `video_order`),
  re-flagging from stored scores (`reflag_service.py` + `ReflagModal`), and faster custom
  content groups. Record: [roadmap-archive/decision-25-analyst-loop.md](roadmap-archive/decision-25-analyst-loop.md).
