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

## Next session (updated 2026-12-22, analyst visual search & custom content-group actions planned)

1. **Start building Analyst visual search and custom content-group actions**
   ([decision 24](decisions/24-analyst-custom-content-groups.md); five-stage plan in
   [analyst-content-groups-plan/README.md](analyst-content-groups-plan/README.md)):
   ask the user for go-ahead to cut a feature branch (e.g.
   `feat/analyst-custom-content-groups`) and begin Stage 1 (opt-in CPU CLIP text encoding
   setting `clip_text_on_cpu`), followed by Stage 2 (`breakdown` saved-config visibility +
   `ToolFilter` content groups + rank-ordered sampling), Stage 3 (`search_visual` read-only
   tool), Stage 4 (`update_content_groups` confirmed action + Undo), and Stage 5 (model
   trials on the previously tested models, Playwright e2e, and docs).
2. **Split `docs/dev/gallery/drag-drop.md` or `docs/dev/analyst/sending.md` first** when
   next appending to either (`pending-splits.md`).
3. **M7's Stage 3 stays open in Now**: dense features for prompt-free subject masks
   (untested, no design; starts with the user).
4. **Gemma 4 31B has no result** in batch F's trials: retry at a 32k context only with the
   GPU free and the user's go, timing one request first. (The advisory `backend-tests-windows`
   run 50006541531 from #271 also remains to check if not already reviewed.)

Earlier blocks: [roadmap-archive/handoff-2026-12-20.md](roadmap-archive/handoff-2026-12-20.md).

## Now

### Analyst visual search and custom content-group actions

Design and five-stage implementation plan ready in
[analyst-content-groups-plan/README.md](analyst-content-groups-plan/README.md); rulings in
[decision 24](decisions/24-analyst-custom-content-groups.md) (amends
[decision 23](decisions/23-analyst-content-groups.md)). Gate: all five stages landed with
unit tests (256-combination privacy sentinel matrix and GPU executor guard), Playwright e2e,
model trials on the previously tested models, and updated dev/user docs.

- [ ] Stage 1: Opt-in CPU CLIP text encoding (`ThresholdSettings.clip_text_on_cpu`) and
  Settings → Analyst toggle.
- [ ] Stage 2: Saved-config visibility in `breakdown(by="content")`, `ToolFilter`
  content-group filtering, and rank-ordered `view_images` / `sample_captions`.
- [ ] Stage 3: Read-only `search_visual` CLIP search tool.
- [ ] Stage 4: Confirmed `update_content_groups` patch action (`crucible-content-groups`),
  card choices (**Save & Regroup** / **Save only**), and Undo.
- [ ] Stage 5: Model trials (`scripts/analyst_trials.py`), Playwright e2e journey, and docs
  update + plan folder retirement.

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
- Two docs seams are queued in [pending-splits.md](pending-splits.md):
  `docs/dev/gallery/drag-drop.md` and `docs/dev/analyst/sending.md`.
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

## Landed

- **M1 — Drift check upgrade** (2026-10-29): the reference checker, CI on every PR, this
  roadmap and the decision log. Record:
  [roadmap-archive/m1-drift-check-upgrade.md](roadmap-archive/m1-drift-check-upgrade.md).
- **M2 — CLAUDE.md** (2026-10-29): a Verification section with one gate table, and CLAUDE.md
  back under budget at 5,399 words. Record:
  [roadmap-archive/m2-claude-md.md](roadmap-archive/m2-claude-md.md).
- **M3 — The split queue** (2026-10-30): every over-budget doc split, four families behind
  hubs, and README's budget raised to 4,000 rather than cut. Record:
  [roadmap-archive/m3-split-queue.md](roadmap-archive/m3-split-queue.md).
- **M5 — App-stored prompts** (2026-10-30, PR #101): saved prompts moved from the browser to
  the database in five stages. Its cleanup waits a release, under Waiting. Record:
  [roadmap-archive/m5-app-stored-prompts.md](roadmap-archive/m5-app-stored-prompts.md).
- **M6 — ComfyUI per-row folders and automation** (2026-11-07, PR #110): per-row output
  folders, blueprints with the outline call, Top up and the rewrite pass, automated runs with
  the goal loop, gate, budgets, dry run, snapshot and recipes, the ComfyUI page rework, and two
  installs sharing a 16 GB card. Record:
  [roadmap-archive/m6-comfy-automation.md](roadmap-archive/m6-comfy-automation.md).
- **M8 — Structural cleanup** (2026-11-08, PRs #114 to #117 and #120): the four bugs and
  most of their follow-ups, a shared image-scope helper, a shared upscale and LUT job loop, the
  `DatasetsPage` dialogs and the coverage config. What is left waits on M4, under Waiting.
  Record:
  [roadmap-archive/m8-structural-cleanup.md](roadmap-archive/m8-structural-cleanup.md).
- **M9 — Scale and data safety** (2026-11-12, PRs #124 to #143): a unique tie-breaker for
  every gallery sort and the index it cost, an orphan sweep that moves folders aside, scoring
  that commits per chunk and can be retried, Stats lists fetched on demand, paged style
  similarity, the paid-call cap counting caption calls, the hot-path wins, three rounds of
  measurement up to 1M rows, and [decision 15](decisions/15-big-columns-stay-in-the-row.md):
  no side table yet, and the Stats scans pinned to their index with a plan guard. Record:
  [roadmap-archive/m9-scale-and-data-safety.md](roadmap-archive/m9-scale-and-data-safety.md).
- **M10 — Job throughput** (2026-11-12, PRs #145 to #149): the technical scorer on 4
  cores, concurrent remote caption requests
  ([decision 16](decisions/16-concurrent-caption-requests.md)), parallel import with one
  decode per file, the decode share timed on two cards, and the GPU checks preparing
  images ahead, 2.3× to 3.6× faster with identical scores. T6 parked. Record:
  [roadmap-archive/m10-job-throughput.md](roadmap-archive/m10-job-throughput.md).
- **Handoff notes, 2 to 9 November 2026**: the closed items of this file's Next session
  block (M6's loose ends, the M7 port, M8's follow-ups, PRs #131 and #132, Copy from plan),
  moved out on 2026-11-09. Record:
  [roadmap-archive/handoff-2026-11.md](roadmap-archive/handoff-2026-11.md).
- **Handoff notes, 10 to 13 November 2026**: the Next session block of 2026-11-12 and the
  "Porting the unmerged branches" section, moved out on 2026-11-13 when this file was given
  fixed sections. Record:
  [roadmap-archive/handoff-2026-11-13.md](roadmap-archive/handoff-2026-11-13.md).
- **Handoff notes, 14 November 2026**: the pipeline scope bug's Next session items and
  Later line, closed by its fix, PR #160
  ([PM-038](postmortems/PM-038-pipeline-scope-field-nothing-read.md)), and the
  empty-selection bug's, closed by PR #161.
  Record: [roadmap-archive/handoff-2026-11-14.md](roadmap-archive/handoff-2026-11-14.md).
- **Handoff notes, 15 November 2026**: #52's Next session item, closed when it merged as
  PR #165. Record: [roadmap-archive/handoff-2026-11-15.md](roadmap-archive/handoff-2026-11-15.md).
- **Release versioning and v1.4.0** (2026-11-15): three-number semantic versions tagged
  `vX.Y.Z` ([decision 19](decisions/19-release-versioning.md)), the version in
  `backend/version.py` and shown in Settings, and the `release` skill
  (`.claude/skills/release/SKILL.md`). v1.4.0 carries M11 Tier 1 to 3 and the fixes since
  `Version-1.3.0`.
- **v1.5.0** (2026-11-15): the Compare page, #130 (PRs #169 to #172), opening it from an
  image's own page (#173), and the selection toolbar's wrap fix (#174).
- **M11 — Open enhancement issues** (2026-11-13 to 2026-11-15, PRs #157 to #172): caption
  clearing, re-captioning with the existing caption, light mode, the three caption helpers and
  the Compare page. #129 became M12; #48 waits on its reporter, under Waiting. Record:
  [roadmap-archive/m11-open-enhancements.md](roadmap-archive/m11-open-enhancements.md).
- **M12 — Dataset analyst** (2026-11-18 to 2026-12-16, PRs #178 to #270, to `main` as
  PR #271): the health report with goals, notes and dismissals; the analyst chat with its
  privacy filter, budgets, read-only tools and images; suggestions and thirteen actions
  behind Confirm; the caption check, look for and content groups; and the gallery's filter
  row and docked selection bar, the Captioning page's two modes and the saved pane layout.
  Record: [roadmap-archive/m12-dataset-analyst.md](roadmap-archive/m12-dataset-analyst.md),
  its follow-up batches in
  [roadmap-archive/m12-dataset-analyst-followups.md](roadmap-archive/m12-dataset-analyst-followups.md).
- **Handoff notes, 18 November 2026**: the Next session block of 2026-11-15, closed when
  #129 was designed. Record:
  [roadmap-archive/handoff-2026-11-18.md](roadmap-archive/handoff-2026-11-18.md).
- **Handoff notes, 19 November 2026**: the Next session block of 2026-11-18 (phase 1 done),
  closed when phase 2 started with PR #183. Record:
  [roadmap-archive/handoff-2026-11-19.md](roadmap-archive/handoff-2026-11-19.md).
- **Handoff notes, 5 December 2026**: the Next session blocks of 2026-12-05, closed when
  phase 4 was planned and when 4a went to review. Record:
  [roadmap-archive/handoff-2026-12-05.md](roadmap-archive/handoff-2026-12-05.md).
- **Handoff notes, 6 December 2026**: the Next session block of 2026-12-05 (4a in review),
  closed when #198 merged and 4b went to review. Record:
  [roadmap-archive/handoff-2026-12-06.md](roadmap-archive/handoff-2026-12-06.md).
- **Handoff notes, 7 December 2026**: the Next session block of 2026-12-06 (5a in review),
  closed when 5b was planned. Record:
  [roadmap-archive/handoff-2026-12-07.md](roadmap-archive/handoff-2026-12-07.md).
- **Handoff notes, 8 December 2026**: the Next session block of 2026-12-07 (5b-2 in
  review), closed when #207 merged and 5b-3 went to review. Record:
  [roadmap-archive/handoff-2026-12-08.md](roadmap-archive/handoff-2026-12-08.md).
- **Handoff notes, 9 December 2026**: the Next session block of 2026-12-08 (context meter
  built), closed when #212 merged and the five doc splits went to review. Record:
  [roadmap-archive/handoff-2026-12-09.md](roadmap-archive/handoff-2026-12-09.md).
- **Handoff notes, 10 December 2026**: the Next session block of 2026-12-10 (six fixes in
  review), closed when #221 merged, and its successor, closed when #222 merged and the doc
  corrections went to review. Record:
  [roadmap-archive/handoff-2026-12-10.md](roadmap-archive/handoff-2026-12-10.md).
- **Handoff notes, 11 December 2026**: the Next session blocks of 2026-12-10 to 2026-12-15
  (the follow-up batches A to H in review, one after another). Record:
  [roadmap-archive/handoff-2026-12-11.md](roadmap-archive/handoff-2026-12-11.md).
- **Handoff notes, 16 December 2026**: the Next session block of 2026-12-16 (the final
  review done), closed when M12's final PR, #271, was opened. Record:
  [roadmap-archive/handoff-2026-12-16.md](roadmap-archive/handoff-2026-12-16.md).
- **What a chat request costs to resend** (2026-12-17, PR #272): the cached input a
  provider reports, recorded and shown; the chat history cut in steps; the context ordered
  from its steadiest section to the one that changes most (decision 21's rulings 21 to
  23). Topic file: `docs/dev/analyst/request-cost.md`.
- **ComfyUI prompts and the workflow dialog** (2026-12-17, PR #274): the prompt read from
  the sampler's own positive and negative inputs, run-time (LLM) parts named rather than
  shown as prompt text, a once-per-version startup re-read, and the workflow in a dialog
  with a node graph. Topic file: `docs/dev/image-detail.md` § ComfyUI prompts.
- **Handoff notes, 17 December 2026**: the Next session block of 2026-12-17 (M12's final
  PR open), closed when #271 and #272 merged. Record:
  [roadmap-archive/handoff-2026-12-17.md](roadmap-archive/handoff-2026-12-17.md).
- **v1.6.0** (2026-12-17): M12, the dataset analyst (PR #271); what a chat request costs
  to resend (#272); the running version in the sidebar (#176); and the security updates
  (#195, and Vite 8.3.8 for GHSA-p4f5-76q4-ffq7). The first release whose version bump was
  one commit to `main`, not a PR (the `release` skill, step 7).
- **v1.6.1** (2026-12-17): ComfyUI prompts read from the sampler's own inputs, and the
  workflow in a window with a node graph (PR #274). The first patch to carry a small
  addition that serves its fix (decision 19's 2026-12-17 amendment).
- **The local history limit as a setting** (2026-12-18, PR #275): the 96,000-character cap
  on a free provider's chat history became `analyst_local_history_chars`, and Settings →
  Analyst and "What gets sent" give both history limits in tokens, stored in characters.
  Topic file: `docs/dev/analyst/chat.md` § Sizing to the window.
- **The window-sized history named in "What gets sent"** (2026-12-18, PR #276): the line
  names the model's window and, with tools offered, that history gets half the room, so a
  figure far below the Settings limit no longer reads as a fixed cap. Topic file:
  `docs/dev/analyst/chat.md` § Sizing to the window.
- **A dataset's caption token limit** (2026-12-18, PR #277): `Dataset.caption_token_limit`
  (blank = CLIP's 77) drives the caption editor's counter, the `long_captions` finding, the
  Stats token buckets and the analyst's context, for datasets whose model reads 256 or 512
  tokens. The analyst can propose it (`set caption_token_limit`), prompted by the finding's
  hint at the default. Topic files: `docs/dev/analyst/health.md`,
  `docs/dev/analyst/proposals.md`.
- **Other checked models shown in Settings** (2026-12-18, PR #278): Check vision and Check
  logprobs on LLM Providers list the models checked besides the default (a chat's own
  model, the Captioning picker's), as the Analyst tab's tools row already did, through one
  shared `OtherModelsChecked`. Topic file: `docs/dev/analyst/images.md` § The vision check.
- **Check and look-for cards name the missing logprobs check** (2026-12-18, PR #279): the
  chat cards blamed Send images even where local providers already sent them; the refusal
  now names the logprobs probe when that is the gap, and a probe verdict or a saved
  provider refreshes pending cards. Topic file: `docs/dev/analyst/action-kinds.md`.
- **User-chosen content groups** (2026-12-19, `feat/custom-content-groups`, PR #280,
  [decision 22](decisions/22-user-chosen-content-groups.md)): 1–20 custom groups with
  separate names, CLIP match phrases (batched `encode_texts`), and optional example images
  blended 50/50 after global modality z-scoring; scale-free `Other / Unmatched` strictness
  (`Off` / `Loose` / `Balanced` / `Strict`); saved per-dataset `content_custom_configs`
  surviving Auto regroups; shared Auto/Custom modal (`ContentGroupsModal` +
  `ExamplePickerPanel`), pinnable Gallery **Content group** filter, Selection bar **Group
  examples**, and Health overview updates. Topic file: `docs/dev/analyst/content-groups.md`.
- **In-app help popovers, onboarding checklist, and US-English UI copy cleanup** (2026-12-19,
  `feat/ui-copy-and-onboarding`, PR #281): `? Guide` header popovers (`PageGuide`) on the 17
  main feature pages, inline `?` control tips (`HelpTip`), first-run **Getting started**
  workflow checklist (`GettingStartedCard`) on Datasets, and US-English UI/backend copy
  cleanup across 60+ files. Topic file: `docs/dev/menus-popovers.md`.
- **User documentation rewrite** (2026-12-19, `docs/user-docs-rewrite`, PR #282): all 42
  user docs (`README.md` and 41 `docs/*.md`) rewritten to match PR #281's UI wording and
  consistent US English.
- **Handoff notes, 19 December 2026**: the Next session items for PR #280 (`8b050ce9`),
  PR #281 (`e3afaf4d`), and PR #282 (`ecd8ca3f`), closed when all three merged to `main`.
  Record: [roadmap-archive/handoff-2026-12-19.md](roadmap-archive/handoff-2026-12-19.md).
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
- **Handoff notes, 20 December 2026**: the closed Steps 1–4b of the 2026-12-20 Next session
  block, moved out on 2026-12-22 once shipped in `v1.7.0`. Record:
  [roadmap-archive/handoff-2026-12-20.md](roadmap-archive/handoff-2026-12-20.md).
