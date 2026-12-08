# Pending documentation splits

A handoff queue, not a topic file — it has no Documentation Map row and nothing reads it
to learn about a subsystem. One entry per doc that needs restructuring, naming the seam.

It exists because the two halves of a split want opposite conditions. **Choosing** the
seam is best done by whoever just worked the file and can see which section stopped
belonging — knowledge that evaporates when the session ends. **Executing** the split is
an exhaustive sweep (move sections, update every inbound reference, fix `§` pointers, add
a Map row) that wants a fresh context and goes wrong in a long one. So the seam is
recorded here at the end of the session that trips the budget, and executed at the start
of the next session that would append to that file.

Nothing here is ever a reason to compress prose to get back under budget. See the
`doc-maintenance` skill, § Splitting an oversized doc.

**Before the next split that adds a Map row:** CLAUDE.md is at ~98% of its budget on
`feat/analyst` (6,395 words; 6,199 on `main`, 2026-12-05, after the frontend and models
hubs), and the room is spoken for: M12 phase 4 is expected to add a key invariant on
`feat/analyst`, which already carries phase 2's. A split *inside* a hubbed family adds a row to its hub instead. Past that, the
next hub candidates are pairs rather than families: styling and menus-popovers, persistence
and app-stored-data, export and export-licensing, statistics and statistics-panels. A pair
saves little, since a hub row costs about as much as one of the rows it replaces, so the
next real choice is a budget decision. Re-measure each queued seam before executing it,
and check both halves land under 60% of budget: two of the five seams split on 2026-11-12
had to be re-cut on execution.

## How entries work

The heading is the file's repo-relative path, exactly as `scripts/check_docs.py` prints
it — the checker matches on it in both directions.

```markdown
## docs/dev/example.md

- **Moves:** § Section A, § Section B
- **New file:** docs/dev/example-detail.md (mirrors docs/example.md)
- **Why here:** the two sections are about the router; the rest is the service layer
- **Watch for:** § Section A is referenced from docs/dev/other.md
```

`Watch for` is the field worth spending time on — it carries what the next session cannot
cheaply rediscover. The checker catches broken paths and anchors after the fact; it
cannot tell you which seam was the right one.

**Write a proposed new filename as plain text, never in `backticks`.** The file does not
exist yet, and an inline-code path that does not resolve is a check FAIL — an entry that
breaks CI is worse than no entry.

Three bands govern an entry's lifetime. A file **over budget** with no entry is a WARN
(record one). A file with an entry that has since dropped **under 60%** of budget is a
WARN the other way (the split evidently happened — delete the entry). Between the two is
the working band: entry recorded, split pending, no warning. A file that is a dumping
ground while sitting *below* that 60% floor — so it would read as already-split — takes a
`## docs/dev/example.md (structural)` heading, whose trailing marker exempts it from the
staleness sweep while still recording the seam.

## Queue

CLAUDE.md → the frontend and models hubs was executed on 2026-12-05 on
`docs/hub-frontend-models`, the user's choice over a budget raise, to make room for M12
phase 4. Both families were the candidates recorded above, and both **held as recorded**.
Seven Map rows became two and CLAUDE.md went from 6,304 to 6,199 words on `main`. The
bodies moved word for word into `docs/dev/frontend/` (`core.md`, `constants.md`, `jobs.md`,
`invalidation.md`) and `docs/dev/models/` (`lifecycle.md`, `residency.md`, `registry.md`),
under new hubs at `docs/dev/frontend.md` and `docs/dev/models.md`, and both folders went
into `SPLIT_INDEXES`. No hub took an old path, so every stale reference was a check FAIL
rather than a silent pointer to the hub. A script did the repoint, recomputing relative
links from each file's new folder; history lines keep the old name unquoted with a pointer.
The Opus review caught what the script could not: two postmortem lines quoting what the
old file *said* (history, so the old name stays), a hub row claiming every
`frontend/src/constants/` module when six have owners elsewhere, two code paths in the
models hub that named the wrong file, and three Map keywords whose loss sent a task to
another row first. Those keywords were fixed with pointers from the rows that now win
(captioning, `backend-infrastructure.md`, `workspace.md`) rather than words in CLAUDE.md.

CLAUDE.md → the detection and file-browser hubs was executed on 2026-11-18 on
`docs/hub-detection-file-browser` (PR #182), the user's choice over a budget raise, to make room for
M12 phase 2's `build_context` invariant. The seam **held as recorded** (detection's four rows,
the file browser's three). Seven Map rows became two and CLAUDE.md went from 6,396 to 6,301 words. The bodies
moved word for word into `docs/dev/detection/` (`endpoints.md`, `inference.md`, `crop.md`,
`inpaint.md`) and `docs/dev/file-browser/` (`listing.md`, `move.md`, `rename-delete.md`),
and both folders went into `SPLIT_INDEXES`; only the two bodies that gave up their path to a
hub got new H1s. Every inbound path pointed at whole files, so each old path mapped to
exactly one new one, and no `§` pointer had to change file. The history lines that named a
full path, here and in `docs/dev/roadmap-archive/m3-split-queue.md`, keep it unquoted with a
pointer to the new one. What the mechanical repoint could not decide, the Opus review
caught: two pointers meaning the whole family (`ml-models.md`, `environment-setup.md`)
belong on the hub rather than `endpoints.md`, `mask_utils.py` and `detection_service.py`
have owners outside the family (`bulk-image-jobs.md`, `export.md`,
`versioning/mirrors.md`), and the Map row needed `crop_to_detection` and `batch_inpaint`
back, or a task named by its job type routes to the bulk-jobs or LaMa row first.

CLAUDE.md → the captioning and labels hubs was executed on 2026-11-15 on
`docs/hub-captioning-labels`, the user's choice over a budget raise, and the seam **held as
recorded**, with one addition: `docs/dev/captioning/dictionary.md` joined the captioning
family, since the synonym card it serves sits in the caption panel. Eight Map rows became two
and CLAUDE.md went from 6,506 to 6,396 words. The bodies moved word for word into
`docs/dev/captioning/` (`jobs.md`, `failures.md`, `model-picker.md`, `editor.md`,
`dictionary.md`) and `docs/dev/labels/` (`backend.md`, `consumers.md`, `ui.md`), and both
folders went into `SPLIT_INDEXES`. The entry's Watch-for was right that only `§` pointers
into the two hub paths would go stale; it missed that four of them wrap across a line break
(`decisions/16`, `throughput-plan/README.md`, `routers/captioning.py`,
`test_pipeline_scope.py`), which a one-line grep cannot see, and that
`docs/dev/workspace.md` already cited a § Captioning job execution that the 2026-11-12 split
had removed. That pointer now aims at `docs/dev/captioning/failures.md` § What a failed job
counts.

`docs/dev/image-detail.md` → docs/dev/caption-editor.md (now `docs/dev/captioning/editor.md`) was executed on 2026-11-14 on
`feat/m11-check-tags`, at the start of #50's branch, and the seam **held as recorded**:
§ ImageDetailPage caption panel (1,106 words) and § Other captions panel (427) moved word for
word with their headings unchanged. That left 2,044 (image-detail) and 1,631
(caption-editor), 58% and 47%. The entry's Watch-for was right; it missed
`frontend/e2e/caption-edit.spec.ts`'s comment and the roadmap's #45 line, which cited the
moved sections too. The Map row fit without a hub or a budget change, because the caption
words came out of the image-detail row: CLAUDE.md went from 6,455 to 6,467 words, so the
**next** split that needs a Map row still needs the decision noted at the top.

`docs/scoring.md` → `docs/reading-scores.md` was executed on 2026-11-13 on
`docs/split-scoring`, the session after § After the CLIP fix tripped it at 2,621 words, and
the seam **held as recorded**. Re-measured, the three sections were 238 (Quality flags), 428
(Stale scores) and 591 (Choosing the aesthetic model with After the CLIP fix) words, not the
~1,080 the entry estimated, and they moved word for word with their headings unchanged, so
every anchor kept its slug. That left 1,378 (scoring) and 1,336 (reading-scores), 55% and
53%. The entry's Watch-for was right except that it missed `docs/duplicates.md`, which links
`#choosing-the-aesthetic-model` too, and `docs/dev/quality/scores-stale.md`'s "Users see"
pointer, which the checker cannot tell is now aimed at the wrong half. Being a user doc, the
new file needed no Map row, only a README Docs-table row and a place in `docs/features.md`.

Five splits were executed on 2026-11-12 on `docs/split-queue-2026-11-12`, ahead of M10 T5.
`docs/dev/quality/scoring.md` → `docs/dev/quality/scoring-job.md` held as recorded (1,749 +
2,048), and so did `docs/dev/comfyui/queue.md` → `docs/dev/comfyui/rows-api.md` (1,997 +
1,713). Two were **re-cut on execution**. docs/dev/captioning.md → docs/dev/caption-failures.md (now `docs/dev/captioning/failures.md`):
the recorded bullets would have left 2,302 words (66%), so § Requests in flight's 429 and
failed-job-counts bullets and § Ollama timeout went too, all failure counting; § Captioning
job execution then had no reason to exist, and its three staying bullets joined
§ Captioning post-processing (2,093 + 1,614). `docs/dev/comfyui/page.md` →
`docs/dev/comfyui/rows-tab.md`: the recorded seam would have left ~2,617 (75%), so the rows
table, its Folder column, `SetRowFolderModal` and `SaveToLibraryModal` went with the rail
and selection bar (1,990 + 2,101). The page and queue splits ran in one pass, because three
moved pointers changed both file and target. `docs/dev/styling.md` → `docs/dev/menus-popovers.md`
had no entry; it was taken at 96% of budget, before its next edit tripped it. The two
non-hub splits left CLAUDE.md at ~99% of `MAX_CLAUDE_WORDS` by the user's choice, so the
**next split that needs a Map row needs a decision first**: put a family behind a hub
(captioning, at four files, qualifies under decision 2) or raise the budget.

`docs/dev/statistics.md` → `docs/dev/statistics-panels.md` was executed on 2026-11-11 on
`docs/split-database-statistics`, and was **re-cut on execution**. The recorded seam (§ The raw lists load on
demand, § CSV export, § Bucket drill-down) measured 484 + 294 + 368 = 1,146 words of 3,458, which
would have left ~2,310 behind, 66% of budget. § Category panels (429 words) went too: it is the same
browser-side surface (the Detections & Masks and Licenses panels click through into `FilteredImagesModal`, and
`downloadCsv` emits their sections), so the new file took the name `statistics-panels.md` rather than the
recorded `statistics-histograms.md`. That left ~1,960 (statistics) and ~1,630 (statistics-panels). The
entry's Watch-for was right; it missed that a paragraph about `activeSubfolder` persistence sat under
§ The raw lists load on demand without belonging to it, so it was left in § Frontend page, and
the `detection.md`, `image-filters.md` and `persistence.md` pointers at the moved sections.

`docs/dev/database.md` → `docs/dev/dataset-folders.md` was executed on 2026-11-11 on
`docs/split-database-statistics`, and was **re-cut on execution**. The recorded seam (the five
dataset-folder paragraphs) measured 880 words of 3,297, which would have left ~2,420 behind,
69% of budget. § The datasets root's one spelling (~560 words) went with it: it is the same
folder-on-disk subsystem, the sweep's case fold and refusal point into it, and it was already
half cross-referencing the moved paragraphs. That left ~2,050 (database) and ~1,440
(dataset-folders). The entry's Watch-for was right; it missed `docs/dev/shared-utilities.md`
(the `on_disk_spelling` entry), `docs/dev/postmortems/PM-034-sqlite-like-is-case-blind.md`,
`docs/dev/roadmap-archive/m6-comfy-automation.md` and the roadmap's pending-splits count, all
of which named the root-spelling section.

A batch of thirteen splits was executed on 2026-11-04 on `feat/m6-comfy-automation`, after
an audit found ten files at 90%+ of budget with no entry here. Four had recorded seams
(`docs/dev/comfyui/automation.md`, `docs/runs.md`, `docs/dev/quality/style-similarity.md`,
`docs/dev/image-processing-models.md`), and **all four were re-cut on execution**, because
the recorded seam moved too little to reach 60%. automation.md needed § The stages out as
well (`docs/dev/comfyui/run-stages.md`) and took the whole Runs page into
`docs/dev/comfyui/run-start.md`. runs.md also gave up § Repeating until every folder is
full (`docs/repeating-runs.md`). style-similarity's § Other models measured 754 words, not
the ~950 recorded, so the other measurement sections went with it into
`docs/dev/quality/style-evaluation.md`. image-processing-models' five job paragraphs were
867 words, not ~1,250, so the output-mode paragraphs, LUT job lines and the ImageDetailPage
outcome bullet joined them in `docs/dev/image-edit-job.md`. The unrecorded seams:
run-loop.md → `docs/dev/comfyui/run-gate.md` + `docs/dev/comfyui/run-budgets.md` (the seed
check went with the budgets, not the gate); provenance → `docs/dev/provenance-api.md` and
`docs/licenses.md`; frontend-core → frontend-constants.md (now
`docs/dev/frontend/constants.md`); frontend-jobs → job-invalidation.md (now
`docs/dev/frontend/invalidation.md`) (moving invalidation out beat moving reporting out, which
only reached 62%); environment-setup → `docs/dev/server-start.md` (remainder accepted at
64%); the video hub → `docs/dev/video/storage.md`; and datasets-page, which first gained
`##` headings, → `docs/dev/dataset-operations.md`. `MAX_CLAUDE_WORDS` went to 6,500 for the
six new Map rows. The lesson matches the earlier re-cuts: a recorded word count goes stale
as fast as the file grows, so re-measure the seam before moving anything.

The old flat docs/dev/comfy-structured.md → `docs/dev/comfyui/structured-llm.md` **and**
`docs/dev/comfyui/structured-expansion.md` was executed on 2026-11-03 on
`feat/m6-comfy-automation`, ahead of M6 §3, and was **re-cut on execution**. Re-measured at
3,160 words, the recorded seam (§ The outline call, 575 words) would have left ~2,585 behind,
74% of budget. So § The spec and § Expansion went too, along the module line: the pure
`blueprint_expand.py`, with no DB and no HTTP, against the blueprint tables, fill accounting,
orphans, Apply and Top up that stayed. The recorded filename held for the LLM half, which
§3's rewrite pass joins. With eight ComfyUI files the family also went behind a hub in the
same change (decision 2's "past about three files"): `docs/dev/comfyui.md` became the hub and
its old content `docs/dev/comfyui/queue.md`, and the five other files moved into
`docs/dev/comfyui/` under shorter names. The entry's Watch-for was right; it missed only
`backend/services/blueprint_expand.py`'s docstring and `backend/ml/prompt_generator.py`'s
banner comment, which now point at the two new halves.

`docs/workspace.md` → `docs/server.md` **and** `docs/file-browser.md` was executed on 2026-10-29
as an M3 task, the second of the user-docs queue, and was **re-cut on execution**, taking the
entry's own fallback. Re-measured at 2,696 words, the recorded seam (§ Starting up,
§ Restarting & shutting down and § Database backups out to `docs/server.md`) would have left
~1,670 behind, 67% of budget, so § File Browser went to its own page as well, mirroring
docs/dev/file-browser.md (now `docs/dev/file-browser/listing.md`). That left ~1,150 (workspace), ~1,110 (server) and ~610 (file
browser). The entry's Watch-for was right but missed CLAUDE.md's `§ Restarting & shutting
down` pointer, which the checker cannot see; the re-cut added the `#file-browser` links in
README, `docs/datasets.md` and `docs/features.md`.

`docs/gallery.md` → `docs/datasets.md` **and** `docs/subfolders.md` was executed on 2026-10-29
as an M3 task, the first of the user-docs queue, and was **re-cut on execution**. Re-measured at
3,227 words rather than the 2,580 the entry assumed, the recorded seam (§ Datasets and
§ Getting images in out to `docs/datasets.md`) would have left ~1,980 behind, 79% of budget.
So § Organising into subfolders, with its rename/re-nest subsection, went to its own page as
well: its two bold lead-ins became `##` headings and its `###` rename subsection was
promoted to `##`. It is the
subfolder sidebar, a subsystem of its own, mirroring `docs/dev/gallery/subfolders.md`.
§ Sorting and § Manual Image Ordering stayed with the grid, so README's
`gallery.md#manual-image-ordering` anchor still holds. That left ~1,300 (datasets), ~1,340
(gallery) and ~740 (subfolders). The entry's Watch-for was right except for
`docs/duplicates.md`, which no longer linked here.

`docs/dev/bulk-image-jobs.md` → docs/dev/detection-crop.md **and** docs/dev/inpaint.md (now `docs/dev/detection/crop.md` and `docs/dev/detection/inpaint.md`) was
executed on 2026-10-29 as an M3 task, with the seam as recorded and the remap bullets promoted
to their own `##` in the staying half. The entry's word counts were stale: re-measured at
3,946 words, the split left ~1,970 behind (56%, so little headroom; the next move out is
§ Rebuilding thumbnails), ~900 and ~1,250.

`docs/video.md` → `docs/video-extraction.md` **and** `docs/video-reextract.md` was executed on
2026-10-29 as an M3 task, taking the entry's own fallback. Re-measured at 2,723 words, the
recorded seam would have left ~1,740 in the new file, so § Re-extracting at full resolution
went to its own page rather than staying behind: pass 2 is about *curated frames*, and README
already described it in its own bullet. `docs/video.md` kept the intro, § Adding videos and
§ Browsing them (~900), and § Optional packages went with the dialog into
`docs/video-extraction.md` (~1,400). No `video.md#…` anchor existed anywhere, so the sweep
was about which of the page-level links wanted a moved half.

`docs/dev/gallery.md` → the Gallery hub and its `docs/dev/gallery/` folder was executed on
2026-10-29 as an M3 task, and was **re-cut on execution**. The recorded seam assumed 4,335
words and moved the three subfolder sections out; the file had reached 6,017, so taking only
that seam would have left ~3,100 behind. Every section moved instead: § Gallery image
selection to `docs/dev/gallery/selection.md`; the recorded seam's three sections, cut once
more at the UI/endpoint line because together they came to ~2,860, to
`docs/dev/gallery/subfolders.md` (the sidebar and its context menu) and
`docs/dev/gallery/subfolder-rename.md` (the re-path endpoint and its client bookkeeping); and
§ Gallery filters with § Sorting to `docs/dev/gallery/filters.md`. gallery-dnd.md,
gallery-state.md and gallery-nav.md moved in, with only their intros and pointers edited, as `docs/dev/gallery/drag-drop.md`,
`docs/dev/gallery/state.md` and `docs/dev/gallery/nav.md`, and `docs/dev/gallery.md` became the
family hub. Selection's recorded second seam (select-all + count key + pagination, versus the
shift-click range model) still stands, but at ~1,280 words it is not needed.

`docs/dev/image-detail.md` → `docs/dev/gallery/state.md` **and** `docs/dev/gallery/nav.md`
(then gallery-state.md and gallery-nav.md, moved into the Gallery family on 2026-10-29) was
executed on 2026-08-10, at the start of the session that would have appended the live-refresh
fixes to it. The seam was **re-cut on execution**: the recorded seam moved the persistence half
out and left the nav half behind, but between recording and execution the file grew 3,781 →
4,664 words and every one of those ~880 words landed in the *nav* half — so cutting only the
recorded seam would have left ~3,360 words behind and bought nothing. Both seams the entry
named were therefore taken at once, the recorded one and the fallback second seam (the crop
tool + caption panel + generation metadata sections, "unrelated to navigation entirely"), which
is what put all three files under the 60% target. The lesson for the next entry: a recorded
seam predicts where the *next* words will land, and when they land on the other side of it the
seam has to be re-chosen rather than executed as written.

`docs/scoring.md` → `docs/duplicates.md` was executed on 2026-08-02, at the start of the
session that appended the style-similarity percentile material to § Style similarity — the
seam held as recorded, and the staying half landed at ~2,100 words. That half is still over
the 2,500 user budget's 60% target, so its recorded second seam stood: § Style similarity
was the largest section and a separate CPU-only workflow with its own concepts. That seam
was executed on 2026-10-29 into `docs/style-similarity.md`, together with the dev side's
Quality hub.

`docs/dev/gallery.md` → `docs/dev/gallery/drag-drop.md` (then gallery-dnd.md) was executed on
2026-08-03, at the start of
the session that added subfolder rename and re-nesting — the seam held as recorded, and
both § Manual image ordering and § Drag images onto subfolders moved together. The staying
half landed at ~2,900 words before that session's own additions, above the ~2,100 target
rather than the ~2,540 the entry predicted, because § Gallery image selection kept growing;
its recorded second seam therefore still stands.

The six entries previously recorded here were executed on 2026-07-31: `bulk-ops.md` →
`bulk-image-jobs.md`, `versioning.md` → `versioning-service.md` (since moved into
`docs/dev/versioning/`), `export.md` → `export-licensing.md`, `detection.md` →
`detection-inference.md`, `statistics.md`'s misfiled `GET /images/` filter table → `image-filters.md`, and CLAUDE.md § Shared
utilities → `docs/dev/shared-utilities.md`.

## docs/dev/pending-splits.md

- **Moves:** every paragraph under § Queue that records a split already executed (from
  "CLAUDE.md → the frontend and models hubs was executed" down to "The six entries
  previously recorded here"), word for word
- **New file:** docs/dev/roadmap-archive/splits-executed.md (status archive), newest first,
  with a line here pointing at it
- **Why here:** this file is a queue of seams waiting to be cut, and nothing reads it for the
  history; the history is what fills it (about 2,400 of 3,585 words). The lessons a future
  split needs — re-measure the seam, check the 60% floor, hubs before a budget raise — are
  already in the intro and in the `doc-maintenance` skill. Tripped on 2026-12-06 by the
  roadmap's entry below, on `feat/analyst`.
- **Watch for:** do it in the same `main` branch as the roadmap split, which adds its entry
  here and deletes it; some history paragraphs are cited from `docs/dev/roadmap-archive/`
  records by section, so grep `pending-splits` before moving.

## docs/dev/roadmap.md

- **Moves:** the long entries under § Later — keyboard navigation (#16), face similarity
  (#90), duplicates across datasets (#9), the four routes that widen `image_ids: []`, and
  the Add to compare tray — each to its own record, leaving one line and a link each
- **New file:** docs/dev/parked-designs.md (status living), one `##` per parked design,
  holding the paragraphs word for word
- **Why here:** the roadmap's header already says Later is "one line each, linking the record
  that holds the full text"; these entries hold the full text themselves, so the move puts
  them where the header says they belong rather than compressing them. Tripped on 2026-12-06
  by 15 words, from M12 5a's Next session block, on `feat/analyst`.
- **Watch for:** the split belongs on `main`, where the Later entries live too; do it on a
  branch off `main` and merge `main` into `feat/analyst` after, or the two copies drift.
  Several entries are quoted by issue number in GitHub comments; keep the numbers in the
  one-liners.

## docs/dev/persistence.md

- **Moves:** § `constants/storage.ts` — the key registry, whole: the table and the six
  sanctioned exceptions under it (~2,030 words), word for word
- **New file:** docs/dev/frontend/storage-keys.md, a row in the `docs/dev/frontend.md` hub's
  routing table, with a one-line pointer left under the old heading
- **Why here:** the registry is a lookup table that grows a row with every stored key, and
  the rest of the file (helpers, the three shapes, the page-state pattern, ~1,470 words) is
  the pattern a reader needs before adding one. Both halves land under 60%. Tripped on
  2026-12-08 by 6 words, from M12 5b-3's `CAPTION_CHECK_CHOICE_KEY` row, on `feat/analyst`.
- **Watch for:** put it in the frontend hub's folder, not at `docs/dev/`, since CLAUDE.md has
  no room for a Map row. The hub's routing row for `frontend/src/constants/storage.ts`
  points at `persistence.md` and should point at the new file. About twenty topic files
  cite `docs/dev/persistence.md` for one key: grep them and repoint the ones that mean the
  registry. Do it on a branch off `main` and merge into `feat/analyst`, where this row lives
  until M12 lands, or carry the row across by hand.

## README.md

- **Moves:** § Features in full — the eight `###` capability groups under it (~1,150 words),
  every one of which already ends in a `→ [details](docs/…)` link
- **New file:** none. The prose does not move to a sibling; it is *deleted* and replaced by
  a short paragraph pointing at the Docs table already sitting further down the file.
- **Why here:** README was over budget (3,027 against 2,500) until the budget was raised
  to 4,000 on 2026-10-30, deferring this cut rather than dropping it; the overflow is a
  second index. § Features restates, one bullet at a time, what the twelve rows of the Docs table
  already point at — the deletion rule's "duplicated in a sibling file, replace it with a
  cross-reference" case, not a compression. It grows by a bullet every time a feature ships
  (watermark removal was the latest), so it will trip again on the next one. What must stay
  is what a README is *for* and no topic doc carries: the one-paragraph pitch, Quick Start,
  Prerequisites, the Workflow chain, Configuration and the Docs table.
- **Watch for:** the Workflow chain's numbered steps also carry `→ [details]` links and read
  as a narrative rather than an index — keep those. Check `docs/features.md` before deleting:
  it is the index doc for the same material, so anything § Features says that the topic docs
  do not is a fact to move *there* rather than lose. A handful of Features bullets name
  things with no topic doc at all (verify each against the Docs table before cutting).

## docs/analyst-chat.md

- **Moves:** § Suggested notes, § Suggested actions
- **New file:** docs/analyst-suggestions.md, "Notes and actions the analyst suggests"
- **Why here:** the two sections are what a reply proposes and how you accept it; the rest
  is having the conversation (what gets sent, models, tools, context, budgets, failures).
  Tripped on 2026-12-08 by § How full the context is (2,670 words), on `feat/analyst`
- **Watch for:** `docs/settings.md` and `docs/analyst.md` link `analyst-chat.md#…`
  anchors; grep them, and the e2e specs are not affected. The split must land on
  `feat/analyst`, since this file does not exist on `main` until M12's final PR

## docs/settings.md

- **Moves:** § LLM Providers
- **New file:** docs/llm-providers.md (mirrors docs/dev/llm-providers.md)
- **Why here:** one tab's eight long bullets, the provider form, are a quarter of the file
  and grow with every provider field (Send images, Context size); the other tabs are short.
  Tripped on 2026-12-08 by Context size (2,550 words), on `feat/analyst`
- **Watch for:** links to `settings.md#llm-providers` from `docs/analyst-chat.md`,
  `docs/captioning.md` and others; a README Docs-table row for the new file
