# Executed documentation splits

**Status: living.** *Record for the split-history line in the
[roadmap](../roadmap.md#landed); each executed split adds a paragraph to its top.*

How each queued split in [pending-splits.md](../pending-splits.md) was carried out: what
moved, the measured word counts, whether the recorded seam held or was re-cut, and what the
entry's Watch-for missed. Newest first. These paragraphs were written in that file, so
"recorded above" in them means its intro and its queue entries. The lessons a future split
needs are in the `doc-maintenance` skill, § Splitting an oversized doc.
Splits executed before 2026-11-14 are in
[splits-executed-2026-11.md](splits-executed-2026-11.md).

## December 2026

One user split ran 2026-12-29 during the README and user-doc refresh:
`docs/analyst-suggestions.md` (2,511 words) → `docs/analyst-actions.md` (1,266 words, 51%,
moving `§ Available actions`), leaving `docs/analyst-suggestions.md` at 1,368 words (55%
of the 2,500-word user budget). Both halves landed well below the 60% target and the
recorded seam held cleanly. Keeping `§ Suggested actions` as a pointer section in
`analyst-suggestions.md` preserved confirmation/snapshot links (`analyst-chat.md`,
`analyst-plan-and-run.md`, `llm-providers.md`, `versioning.md`), while action-specific
references were repointed to `analyst-actions.md` across `captioning.md`, `look-for.md`,
and `caption-check.md` (missed by Watch-for), plus `analyst.md`, `docs/dev/analyst.md`,
`docs/features.md`, and `README.md`.

One user split ran 2026-12-28 on `feat/m13-ui-placement-pass-b`: `docs/analyst.md` (2,584)
→ `docs/caption-check.md` (647, 26%, § Checking captions) and `docs/attributes.md` (514,
21%, § Dataset attributes), leaving 1,699 words (68%). Seam held; Watch-for missed
`README.md`, `analyst-suggestions.md`, `analyst-plan-and-run.md`, `llm-providers.md`,
`look-for.md`, `docs/dev/analyst.md`.

One user doc split ran on 2026-12-28 on `feat/m13-phase4-plan-ui` ahead of expanding
Plan-and-Run Auto Mode user documentation after the PR 3 review.
`docs/analyst-chat.md` (2,819 words) → `docs/analyst-plan-and-run.md` (1,834 words, 73%
including the expanded Plan-and-Run review guidance, moving `§ Plan-and-Run Auto Mode` and
`§ Live filters vs. fixed image sets`), leaving `docs/analyst-chat.md` at 2,078 words (83%
of the 2,500-word user budget): the subsystem seam held cleanly (leaving interactive chat
image/filter attachments inside `analyst-chat.md` rather than mixing them into Plan-and-Run,
though the queued entry's arithmetic had under-estimated the remaining chat body). Inbound
links and anchors were repointed across `docs/analyst-tools.md`, `docs/analyst-context.md`,
`docs/analyst-suggestions.md`, `docs/llm-providers.md`, `docs/versioning.md`, plus
`docs/export.md` and `docs/gallery.md` (which linked `#live-filters-vs-fixed-image-sets`
and were missed by Watch-for), `docs/analyst.md`, `docs/dev/analyst.md`, `README.md`, and
`docs/features.md`.

One gallery doc split ran on 2026-12-26 during pre-M13 housekeeping.
`docs/dev/gallery/drag-drop.md` (3,563 words) → `docs/dev/gallery/drag-gestures.md` (1,849
words, 53%, moving `§ Reading the drop target`, `§ Dragging a subfolder onto another`, and
`§ Dropping cards onto the analyst chat`), leaving `drag-drop.md` at 1,858 words (53%): the
recorded seam held as written, registered in `docs/dev/gallery.md`, with inbound pointers
updated across `docs/dev/gallery.md`, `docs/dev/gallery/drag-drop.md`,
`docs/dev/gallery/subfolder-rename.md`, `docs/dev/gallery/subfolders.md`,
`docs/dev/analyst/images-chat.md`, `docs/dev/frontend/constants.md`,
`docs/dev/roadmap-archive/m12-dataset-analyst-followups.md`, and
`frontend/e2e/gallery-subfolders.spec.ts` (Watch-for had not listed
`docs/dev/gallery/subfolders.md`, `docs/dev/frontend/constants.md`,
`docs/dev/roadmap-archive/m12-dataset-analyst-followups.md`, or the e2e spec comment).

One analyst doc split ran on 2026-12-26 on `feat/measure-image-tokens` ahead of adding
per-model `image_tokens` measurement in Check vision.
`docs/dev/analyst/images.md` (3,536 words) → `docs/dev/analyst/images-chat.md` (2,320
words, 66%, moving `§ Attachments`, `§ view_images`, and their matching live-check and test
paragraphs, plus the new per-model token budgeting and Round 2+ safety-net notes), leaving
`images.md` at 2,038 words (58%, including Check vision's `max_image_px` drawing, 256 px
retry, and `image_tokens_for`/`image_tokens_for_size` notes): the recorded seam held cleanly, registered in `docs/dev/analyst.md`,
with inbound `§` pointers updated across `analyst.md`, `chat.md`, `chat-ui.md`,
`context-window.md`, `refs.md`, `tool-catalog.md`, `tool-loop.md`, `tool-registry.md`,
`docs/dev/frontend/core.md`, `docs/dev/gallery/drag-drop.md`, `docs/dev/pending-splits.md`,
`backend/models/chat.py`, `backend/alembic/versions/c2e8a4f6d1b3_chat_message_attachments.py`,
`backend/alembic/versions/d4f1a7c3e9b2_chat_tool_call_images.py`, and
`frontend/src/components/chat/chatDrop.ts` (note: `trials.md` cited only `§ The vision check`,
which stayed in `images.md`).

One analyst doc split ran on 2026-12-25 on `feat/analyst-step-16-thresholds-and-closeout`
ahead of Decision 25 Step 16.
`docs/dev/analyst/chat.md` (3,681 words) → `docs/dev/analyst/chat-history.md` (1,579
words, 45%, moving `§ History`, `§ Sizing to the window`, and the history/sizing/memory
entries from `§ Tests`), leaving `chat.md` at 2,274 words (65%): the recorded seam
held cleanly, registered in `docs/dev/analyst.md`, with inbound `§` pointers updated across
all Watch-for files plus `frontend/src/components/settings/AnalystPanel.tsx` and
`frontend/e2e/chat-history-size.spec.ts` (which Watch-for had not listed).

One analyst doc split ran on 2026-12-25 on `feat/analyst-step-15b-faster-content-groups`
during Step 15b review fixes.
`docs/dev/analyst/content-groups.md` (3,546 words) → `docs/dev/analyst/content-groups-ui.md`
(1,908 words, 55%, including the new Step 15b tests in § Tests), leaving `content-groups.md`
at 1,846 words (53%): the recorded seam held as written — moving `§ The routes`,
`§ The gallery filter`, `§ The shared modal, Health overview and Gallery filter`, `§ Tests`,
and `§ The live check (H2c)` into `content-groups-ui.md` registered in `docs/dev/analyst.md`,
with inbound pointers updated across `docs/dev/analyst.md`, `docs/dev/analyst/content-groups.md`,
`docs/dev/gallery.md`, `docs/dev/gallery/filters.md`, plus `docs/dev/analyst/ui.md`,
`docs/dev/image-filters.md`, `docs/dev/gallery/state.md`, and
`backend/routers/content_groups.py` (which Watch-for had not listed).

One analyst doc split ran on 2026-12-24 on `feat/analyst-step-14-ordered-browsing` ahead of
Step 14 of [Decision 25](decision-25-analyst-loop.md).
`docs/dev/analyst/trial-runs.md` (3,945 words) → `docs/dev/analyst/trial-runs-2026-12.md`
(2,578 words, 74% — frozen historical pre-Step-5 record for 2026-12-20 through Steps 2–4),
leaving `trial-runs.md` at 1,654 words (47%, including Step 14's `ordered-browse` run): the
recorded chronological seam held as written, registered in `docs/dev/analyst.md`, with
inbound pointers updated across `analyst.md`, `tool-loop.md`, `trials.md`,
`trial-results.md`, `trial-runs-m12.md`, the then-active Decision 25 plan, `roadmap.md`, and
`backend/services/tool_leak_guard.py` (which Watch-for had not listed).

Two analyst doc splits ran on 2026-12-24 on `feat/analyst-step-13-counts-per-group` ahead of
Step 13 of [Decision 25](decision-25-analyst-loop.md).
`docs/dev/analyst/tool-catalog.md` (3,623 words) → `docs/dev/analyst/tool-sets.md` (1,519
words, 43%), leaving `tool-catalog.md` at 2,211 words (63%): the recorded seam held as
written — moving `§ Combining filters and building sets (make_set)`, `§ Visual search
(search_visual)`, `§ Near-duplicate search (find_near_duplicates)`, and their matching test
bullets into `tool-sets.md` registered in `docs/dev/analyst.md`, with inbound pointers
repointed across `analyst.md`, `tool-registry.md`, `refs.md`, `content-groups.md`,
`make_set_service.py`, and `near_duplicate_service.py`.
`docs/analyst-context.md` (2,551 words) → `docs/analyst-tools.md` (1,215 words, 49%),
leaving `analyst-context.md` at 1,432 words (57%): the recorded seam held as written —
moving `§ Tools` and `§ Images and filters in a reply` into `docs/analyst-tools.md`, adding
rows in `README.md` and `docs/features.md`, and repointing `#tools` anchors across
`docs/analyst-chat.md`, `docs/analyst.md`, `docs/duplicates.md` (missed by Watch-for),
`docs/llm-providers.md`, and `docs/dev/analyst.md`.

One analyst doc split ran on 2026-12-24 on `feat/analyst-step-10-scoped-actions` ahead of
Step 10 of [Decision 25](decision-25-analyst-loop.md).
`docs/dev/analyst/action-kinds.md` (3,509 words) → `docs/dev/analyst/action-image-jobs.md`
(1,579 words, 45%), leaving `action-kinds.md` at 2,062 words (59%): the recorded seam held
as written — moving `§ score`, `§ move_to_rejects`, `§ delete_duplicate_copies`, `§ upscale`,
and their test paragraphs gave both halves clean headroom under 60%, with inbound citations
repointed across `analyst.md`, `actions.md`, `action-lifecycle.md`,
`image-processing-models.md`, `m12-dataset-analyst-followups.md`, and the two test docstrings.

Three analyst doc splits ran on 2026-12-22 on `docs/analyst-step-0-splits` as Step 0 of
[Decision 25](decision-25-analyst-loop.md), ahead of Steps 1–4 appending
to all three.
`docs/dev/analyst/sending.md` (3,711 words) → `docs/dev/analyst/context-window.md` (974
words, 28%) and `docs/dev/analyst/budgets.md` (952 words, 27%), leaving `sending.md` at
2,021 words (58%): the recorded three-way seam held cleanly, `context-window.md`'s four bold
lead-ins were promoted to `##` headings, `sending.md § Events` gained the deferred
`tokens_cached` key note, and `§ Tests` split cleanly across all three files.
`docs/dev/analyst/trial-runs.md` (3,639 words) → `docs/dev/analyst/trial-runs-m12.md` (2,741
words, 78% — frozen historical M12 record, 2026-11 through Batch G), leaving `trial-runs.md`
at 946 words (27%) for 2026-12-20 onward: the chronological seam held despite markdown table
pipes inflating `trial-runs-m12.md` past the ~2,100-word estimate, because nothing appends to
the finished M12 archive; both files also dropped the single umbrella `## Results` nesting by
promoting batch `###` headings to `##`.
`docs/dev/analyst/actions.md` (3,566 words) → `docs/dev/analyst/action-lifecycle.md` (1,640
words, 47%), leaving `actions.md` at 2,070 words (59%): **the seam was re-cut** because the
recorded seam left `actions.md` around 2,250 words (64%); moving `inline` and `undo` (~236
words) out of `§ The registry` into `action-lifecycle.md § Inline execution and Undo` put
runtime execution beside preview/confirm/reject/undo and brought both halves under 60%.
What Watch-for missed: adding four hub rows to `docs/dev/analyst.md` pushed it past
`CLAUDE.md`'s `~2100` `MAP_WORDS` tolerance, `docs/dev/backend-infrastructure.md` still had a
stale `actions.md` pointer for `mark_interrupted` (repointed to `action-job.md` and
`action-lifecycle.md`), and ten backend/frontend comments and docstrings carried moved `§`
pointers.

Two splits ran on 2026-12-22 on `feat/analyst-custom-content-groups`, before Stage 5c
appended the visual-search and custom content-group action docs.
`docs/dev/analyst/tool-registry.md` (3,742 words) → `docs/dev/analyst/tool-catalog.md`:
the seam held as recorded — `ContextItem`, `ImageItem`, `render_tool_result`, the `TOOLS`
registry contract, the 11-tool summary table, `Adding a tool`, and the sentinel-matrix
tests stayed in `tool-registry.md` (1,841 words, 53% of budget), while per-tool notes,
`ToolFilter`, `search_visual`, and `analyst_breakdown.py`'s eleven views and `summary_line`
moved to `tool-catalog.md` (1,921 words, 55% of budget), registered in `docs/dev/analyst.md`
(hubbed family). Inbound references in `docs/dev/analyst/chat.md` (`sources` row) and
`docs/dev/analyst/health.md` (`FilterSpec` filters) were repointed to `tool-catalog.md`.
`docs/dev/roadmap.md` (3,787 words) → `docs/dev/roadmap-archive/landed-2026-10-to-12.md`:
re-cut slightly past v1.6.1 to include the 2026-12-18 to 2026-12-19 pre-v1.7.0 entries
because v1.7.0, v1.7.1, PR #289, and the Decision 24 `Now` block had landed after the seam
was queued; the archive took ~1,615 words (46% of budget) and `roadmap.md` dropped to
~2,270 words (65% of budget, keeping the living Executed doc splits pointer, compact links
to the archived records required by `SPLIT_INDEXES`, and post-v1.7.0 entries inline), with
relative links inside the archived entries rewritten to sibling / `../decisions/` /
`../postmortems/` paths and `CLAUDE.md`'s Map word count refreshed. What Watch-for missed:
`docs/dev/roadmap-archive/` is a `SPLIT_INDEXES` folder indexed by `docs/dev/roadmap.md`,
so the archive pointer line must still link every archived file not linked elsewhere in
`roadmap.md`.

`docs/gallery.md` was split on 2026-12-19 on `feat/custom-content-groups`, before adding user
docs for the Gallery's Content group filter. As the entry recorded, the "Per-image detail
view" bullet (with its five sub-bullets) and the "Generation Metadata" bullet (with its three
sub-bullets) moved to `docs/image-detail.md` (mirroring `docs/dev/image-detail.md`). The seam
held cleanly, with both halves well under the 2,500-word user-doc budget (~1,640 words in
`docs/gallery.md`, ~1,040 words in `docs/image-detail.md`). `docs/features.md` was updated at
both its workflow row and its By-page row, and `README.md` gained a Docs-table row for
`docs/image-detail.md`.

`docs/dev/roadmap.md` was split on 2026-12-16 on `feat/analyst`, in the commit that archived
M12 for its final PR to `main` (#271), as the entry recorded: § Now's M12 section moved word
for word to `docs/dev/roadmap-archive/m12-dataset-analyst.md`, leaving one Landed line, and
M7 moved from Waiting into Now in its place. The entry's size was long out of date: it
recorded "about 965 words" on 2026-12-09, and the section was 3,407 by the time it moved,
after the review pass, the follow-up batches and the final review. So the seam held and the
record did not fit: at 3,531 words it was over the budget it was written to relieve. It was
cut in two as it was made, at the one box that is half of it: the follow-up batches A to H
went to `docs/dev/roadmap-archive/m12-dataset-analyst-followups.md` (1,788 words) and the
rest stayed (1,895), each near half the budget. The roadmap is at about 2,700 words, 77% of
budget and past the 60% target, with the entry's next seam, § Waiting's M4 entries, still
there if it grows again. Lesson: re-measure a queued seam's destination as well as its
source, since an archive record counts against the same budget.

`docs/dev/analyst/trial-results.md` was split on 2026-12-15 on `feat/analyst-g2d`, as the
first step of G2d, which was about to add the `look_for` trials to it. As the entry recorded,
§ Results with its per-batch sections moved word for word to
`docs/dev/analyst/trial-runs.md`, and § Observations stayed. The seam held: 1,274 words stayed
(36% of the 3,500-word budget) and 2,424 moved (69% of it), past the 60% target on the moving side, as the entry foresaw:
the dated runs grow by a section per batch, so `trial-runs.md` is the file the next split
will be, by batch age. The links that named a batch section were repointed (`caption-edits.md`,
`images.md` twice, `trials.md` twice, decision 21's batch D amendment and three M12 roadmap
boxes); the ones citing § Observations kept their target. The hub got a row for the new file.

This record was itself split on 2026-12-12 on `feat/analyst-f0-design`, as the first step of
follow-up batch F, which was about to add this paragraph to it. As the entry asked, it first got
`##` headings per month, then the paragraphs for splits executed before 2026-11-14 moved word for
word to `docs/dev/roadmap-archive/splits-executed-2026-11.md`, with a `# Title`, a status line and
an intro, linked from this record's intro. The seam held: 1,724 words stayed (49%, this paragraph
excluded) and 2,115 moved (60.4%, about 80 more than the entry measured, which is the new file's
header). No link pointed into the moved paragraphs, so nothing was repointed; the roadmap,
`docs/dev/pending-splits.md` and the `doc-maintenance` skill name this record, which kept its path.

Three splits ran on 2026-12-11 on `feat/analyst-e0-splits`, as the first step of follow-up batch
E, which was about to append to all three. `docs/dev/analyst/trials.md`: § Results (with § Batch D,
four runs each) and § Observations moved word for word to `docs/dev/analyst/trial-results.md`, with a
`# Title`, a status line and an intro, and a row in `docs/dev/analyst.md`'s routing table; 1,488 words
stayed and about 2,450 moved (70%, over the 60% target, as the entry foresaw; the wide per-date table
is the next seam). The seam held, and four `§ Observations` and `§ Batch D` pointers became
cross-file. `docs/dev/decisions/21-dataset-analyst.md`: **the seam was re-cut.** The entry measured the
follow-up amendments at about 1,500 words, but they had grown to 2,267 by then (65%), so they went to
two files along subsystem lines: the review of 2026-12-10 with batches A, B and C (what the chat sees)
to `21-dataset-analyst-followups.md` (1,810 words), and batch D, then E (what the chat does) to
`21-dataset-analyst-followup-actions.md` (658 before E's amendment). The record kept 1,401 words and
one pointer line, and `docs/dev/decisions.md`'s § 21 links both. No doc cited the moved amendments by
path. `docs/analyst-chat.md`: § What gets sent, § Tools, § How full the context is and § Budgets moved
to `docs/analyst-context.md` ("What the Analyst Sees", 1,550 words, 62%), leaving 1,218 and a short
pointer section; the four inbound anchors the entry named were repointed, plus a `§ What gets sent`
pointer in the trial results it did not name, and a README Docs row added.

`docs/dev/analyst/actions.md` was split on 2026-12-11 on `feat/analyst-d2-scopes-labels`, as the
first step of follow-up batch D2, which was about to add scopes, inline actions and Undo to it. § The
job with § Stopping the job and § Two actions on one finding moved word for word to
`docs/dev/analyst/action-job.md` (its subsections became `##` headings), with the Tests paragraph on
the stop and in-flight tests; § The card moved to `docs/dev/analyst/action-card.md`. Both got a
`# Title`, a status line and an intro, and a row each in `docs/dev/analyst.md`'s routing table rather
than CLAUDE.md, which sits at its budget. The measured counts were 2,010 words left in `actions.md`
(under the 2,100 target, as the entry foresaw), 1,313 for the job and 658 for the card. The seam held.
Three intra-file `§` pointers became cross-file ones, and the Watch-for's list of citing files was
right; it missed the roadmap's live records (PRs #199, #221, #222, #226), the e2e spec's and
`ActionList.tsx`'s header comments, and `docs/dev/frontend/invalidation.md`, all found by grepping
`actions.md` with each moved heading. The roadmap archive's older handoffs were left as written.

`docs/dev/decisions/21-dataset-analyst.md` was split on 2026-12-10 on `feat/analyst-proposals`, as
the first step of follow-up batch C, which was about to amend it again. The Amendments field's three
built-phase entries (phase 3 of 2026-11-19, phase 4 of 2026-12-05 and 06, phase 5 of 2026-12-06 to 08)
moved word for word, with their "ruling N" numbers, to `docs/dev/decisions/21-dataset-analyst-phases.md`
(a `# Title`, a status line, an intro and a link back), leaving one pointer line in the record and a
link in `docs/dev/decisions.md`'s § 21. The measured counts were 2,087 words for the record, as the
entry foresaw (about 50 under the 2,100 target, so it holds only one more short amendment before the
context meter's entry is the next thing to move) and 1,554 for the new file. The seam held and was
not re-cut. The entry's Watch-for named the four docs and the script that cite "phase 4 amendment" or
"phase 5 amendment"; it missed that the citations are mostly "decision 21's amendment of 2026-12-05"
and "of 2026-11-19" in the docs, tests and `docs/dev/analyst/tools.md`, so a grep on the phase phrases
alone would not have found them. The inbound links and path citations were repointed; prose that only
names an amendment stayed.

Four splits were executed on 2026-12-10 on `docs/m12-corrections`, off `feat/analyst`, with
the M12 review's doc corrections, by the user's choice to clear the queue before the final PR
to `main`; the last two had not yet been tripped by an append. `docs/captioning.md` →
`docs/caption-models.md` was **re-cut on execution** as its Watch-for foresaw: § Building on
the current caption went too (1,511 + 1,376, the page half at 60.4%). Its Watch-for named
README, `docs/features.md`, `docs/llm-providers.md` and `docs/settings.md` as linking moved
anchors; none did, and it missed the two that do, `docs/run-setup.md` and
`docs/dev/captioning/failures.md`. `README.md`'s § Features was deleted rather than moved
(3,680 → 2,119): nothing in it was missing from a topic doc, and it was about 1,620 words, not
the 1,150 recorded. `docs/dev/analyst/caption-check.md` held as recorded (1,047 + 1,341 job +
1,388 panel); its Watch-for missed `docs/dev/backend-infrastructure.md`'s link labelled with the
old file, and about ten code comments. `docs/dev/analyst/chat-ui.md` was **re-cut**: the recorded
seam left about 60%, so § The context meter went to `chat-stream.md` with the stream (1,803 +
1,296 stream + 775 settings); its § Tests paragraphs had to be cut by sentence, and
`sending.md` and `actions.md` turned out to cite only sections that stayed.

Five splits were executed on 2026-12-09 on `docs/split-five` (PR #213), off `feat/analyst`, by the
user's choice not to wait for `main`: every overflow came from M12 work, and `main` held
all three dev files under budget with no commits touching them. `docs/settings.md` →
`docs/llm-providers.md` was **re-cut on execution**: § LLM Providers alone would have left
75%, so § Analyst went too, both being per-provider settings (1,581 + 1,104). The two
headings stay behind as pointers, so their anchors still resolve. `docs/analyst-chat.md` →
`docs/analyst-suggestions.md` held as recorded (1,738 + 1,107), the chat half at 70% by the
user's choice rather than moving § Tools away from the chat it belongs to; the Watch-for
missed `docs/captioning.md` and `docs/versioning.md`, which link `#suggested-actions` too.

`docs/dev/persistence.md` → `docs/dev/frontend/storage-keys.md` held as recorded (1,494 +
2,136): nineteen citations meant one key and moved, seven meant the helpers or the shapes
and stayed. `docs/dev/roadmap.md` → `docs/dev/roadmap-later.md` was **re-cut on
execution**, and renamed from the recorded parked-designs.md, since half its entries are
open findings rather than designs. The five recorded entries would have left 99%, so all
nine long entries moved (3,279 + 777). The roadmap stays near budget (96% once this
branch's own Landed lines were in) until M12's ~800 words
under Now become a Landed line at the final PR, and the new file joined
`NON_TOPIC_DEV_DOCS` rather than taking a Map row. Last, this file's history moved out of
`docs/dev/pending-splits.md` into this record.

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
## November 2026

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
`docs/dev/versioning/mirrors.md`), and the Map row needed `crop_to_detection` and `batch_inpaint`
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
(`decisions/16`, `docs/dev/throughput-plan/README.md`, `routers/captioning.py`,
`test_pipeline_scope.py`), which a one-line grep cannot see, and that
`docs/dev/workspace.md` already cited a § Captioning job execution that the 2026-11-12 split
had removed. That pointer now aims at `docs/dev/captioning/failures.md` § What a failed job
counts.
