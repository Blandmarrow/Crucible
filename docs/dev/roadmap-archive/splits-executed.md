# Executed documentation splits

**Status: living.** *Record for the split-history line in the
[roadmap](../roadmap.md#landed); each executed split adds a paragraph to its top.*

How each queued split in [pending-splits.md](../pending-splits.md) was carried out: what
moved, the measured word counts, whether the recorded seam held or was re-cut, and what the
entry's Watch-for missed. Newest first. These paragraphs were written in that file, so
"recorded above" in them means its intro and its queue entries. The lessons a future split
needs are in the `doc-maintenance` skill, § Splitting an oversized doc.
Splits executed before 2026-11-14 are in
[splits-executed-2026-11.md](splits-executed-2026-11.md); splits from 2026-11-15 through
2026-12-19 are in [splits-executed-2026-12.md](splits-executed-2026-12.md).

## January 2027

One user split ran on 2027-01-02 ahead of refining the CLIP potential-memorization copy:
`docs/training-inspection.md` (2,551 words, over the 2,500-word user budget) →
`docs/training-samples-clip.md` (1,281 words, 51%, moving `§ Checkpoint Sample Comparison`,
`§ CLIP memorization check`, and `§ Working with the Dataset Analyst`), leaving
`docs/training-inspection.md` at 1,465 words (59%, promoting `§ What Changed (A → B)`,
`§ Loss Curve Comparison`, and `§ CLIP Trajectory` to `##` headings). The queued seam held
cleanly; `README.md`, `docs/features.md`, `docs/training.md` (including its
`#clip-memorization-check` and `#working-with-the-dataset-analyst` anchors),
`frontend/src/constants/docsCatalog.ts`, `docs/dev/training.md`, and
`docs/dev/training/ui.md` were updated.

One dev split ran on 2027-01-01 on `feat/caption-hygiene-and-verify-loop` ahead of fixing
review doc findings: `docs/dev/captioning/jobs.md` (3,794 words, over the 3,500-word dev
budget) → `docs/dev/captioning/execution.md` (1,765 words, 50%, moving `§ Requests in
flight`, `§ Job queuing`, `§ Which job the CaptioningPage panel shows`, and `§ The page's
two modes`), leaving `docs/dev/captioning/jobs.md` at 2,108 words (60%). The queued seam
held cleanly inside the `docs/dev/captioning/` hub family (`docs/dev/captioning.md` and
inbound pointers across `docs/dev/analyst/`, `docs/dev/captioning/failures.md`,
`docs/dev/llm-providers.md`, `docs/dev/shared-utilities.md`,
`docs/dev/frontend/storage-keys.md`, and `docs/dev/decisions/` updated; `CLAUDE.md`
refreshed `captioning.md` to `~600`).

One dev split ran on 2027-01-01 on `feat/m14-1-batch3-trajectories-analyst` ahead of
documenting the M14.1 Batch 3 Analyst training fields: `docs/dev/analyst/tool-registry.md`
(3,541 words, over the 3,500-word dev budget) → `docs/dev/analyst/tool-summary-table.md`
(1,809 words, 52%, moving the 22-tool reference table and `§ Adding a tool`), leaving
`docs/dev/analyst/tool-registry.md` at 1,881 words (54%). The queued seam held cleanly
inside the `docs/dev/analyst/` hub family (`docs/dev/analyst.md` updated, zero `CLAUDE.md`
impact).

One user split ran on 2027-01-01 on `feat/m14-1-batch2-verdicts-telemetry` ahead of fixing
M14.1 Batch 2 review doc findings: `docs/training.md` (3,116 words, over the 2,500-word
user budget) → `docs/training-inspection.md` (1,559 words, 62%, moving `§ Loss curve and
sample comparison`, `§ CLIP memorization check`, and `§ Working with the Dataset Analyst`),
leaving `docs/training.md` at 1,643 words (66%). The queued seam held cleanly; `README.md`,
`docs/features.md`, `frontend/src/constants/docsCatalog.ts`, and `docs/dev/training/`
pointers were updated, and no broken inbound `#anchor` links existed.

## December 2026

Two splits ran on 2026-12-31 on `fix/pre-v1.11.0-review` ahead of documenting the
pre-`v1.11.0` M14 fixes.
First, this record (`docs/dev/roadmap-archive/splits-executed.md`, 3,579 words) rolled
older entries from 2026-11-15 through 2026-12-19 (2,240 words, 64% — closed archive) into
`docs/dev/roadmap-archive/splits-executed-2026-12.md`, leaving ~1,530 words (44% including
this entry) in `splits-executed.md`, updating the intro link, and adding the archive to
`docs/dev/roadmap.md` § Archive index (`SPLIT_INDEXES` coverage).
Second, `docs/dev/training.md` (3,501 words) converted into a family hub (~360 words with
`§ The family` and `§ Where things live`, registered in `scripts/check_docs.py::SPLIT_INDEXES`)
plus four detail files under `docs/dev/training/`: `ingestion.md` (2,083 words, 60%),
`storage.md` (1,259 words, 36%), `analyst.md` (938 words, 27%), and `ui.md` (899 words,
26%), including all Wave 1 M14 fixes. Inbound references were updated in `CLAUDE.md`,
`docs/dev/analyst.md`, `docs/dev/analyst/chat.md`, `docs/dev/analyst/tool-catalog.md`,
`docs/dev/database.md`, `docs/dev/settings.md`, and `docs/dev/pending-splits.md`.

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
