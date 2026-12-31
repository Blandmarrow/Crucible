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

**Before the next split that adds a Map row:** CLAUDE.md was at ~99% of its budget on
`feat/analyst` (6,484 words on 2026-12-10; 6,199 on `main`, 2026-12-09). On 2026-12-15, at the
user's call, M12's two analyst invariants moved to `docs/dev/analyst.md` § Invariants, leaving
a one-line pointer. A split *inside* a hubbed family adds a row to its hub instead. Past that, the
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

Executed splits, and what each one taught, are recorded newest first in
[roadmap-archive/splits-executed.md](roadmap-archive/splits-executed.md). Executing a split
deletes its entry below and adds a paragraph to the top of that record.

## docs/dev/training.md

- **Moves:** § Analyst training tools (Phase 5b) (535 words) and § Training page UI (Phase 5c) (447 words)
- **New file:** docs/dev/training-ui-and-analyst.md (or convert `docs/dev/training.md` into a hub with docs/dev/training/backend.md and docs/dev/training/ui.md)
- **Why here:** `docs/dev/training.md` reached 3,501 / 3,500 words after documenting the Phase 5c UI polish (`CheckpointNotesPanel.tsx`, `TrainingLossSparkline.tsx`, zoom keyboard navigation); separating backend ingestion/storage/memorization (~2,370 words) from Analyst tools + Training page UI (~980 words) keeps both halves well under budget
- **Watch for:** update the `docs/dev/training.md` Documentation Map row in `CLAUDE.md` (if converting to a hub, zero new Map rows are needed) and check cross-references from `docs/dev/analyst/tool-registry.md` and `docs/dev/export.md`

## docs/dev/analyst/tool-registry.md

- **Moves:** the 21-row tool summary table inside § The registry (~1,600 words) and § Adding a tool (~100 words)
- **New file:** docs/dev/analyst/tool-summary-table.md
- **Why here:** `docs/dev/analyst/tool-registry.md` reached 3,545 / 3,500 words after documenting the M14 Phase 5b training tool counts and updated `compare_training_runs` privacy fields; moving the 21-row tool reference table into a sibling file inside the `docs/dev/analyst/` hub family leaves `tool-registry.md` (~1,850 words, ~53%) focused on the `ContextItem`/`ImageItem`/`SampleImageItem` contract, `render_tool_result`, schema/budget counts, and tests, with both halves under 60% of budget and zero impact on `CLAUDE.md`
- **Watch for:** add a hub row in `docs/dev/analyst.md` and check inbound links to `docs/dev/analyst/tool-registry.md` from `docs/dev/training.md`, `docs/dev/analyst/tool-catalog.md`, and `docs/dev/analyst/tool-sets.md`

## docs/dev/roadmap-archive/splits-executed.md

- **Moves:** § November 2026 (351 words) and the older half of § December 2026 (~1,600+ words, chronological cutoff around mid-December)
- **New file:** docs/dev/roadmap-archive/splits-executed-2026-12.md (matching the existing `splits-executed-2026-11.md` archive roll-over)
- **Why here:** Adding the 2026-12-29 `docs/analyst-suggestions.md` split record pushed `splits-executed.md` to 3,579 / 3,500 words; rolling older entries into a dated archive file keeps the living log well under 60% of budget with room for upcoming splits
- **Watch for:** Update the archive-history link in the intro of `docs/dev/roadmap-archive/splits-executed.md` (which currently points only to `splits-executed-2026-11.md`); no Documentation Map row is needed because `roadmap-archive/` is indexed from `docs/dev/roadmap.md`

## docs/dev/gallery/filters.md

- **Moves:** § Sorting (1,229 words)
- **New file:** docs/dev/gallery/sorting.md
- **Why here:** `docs/dev/gallery/filters.md` is at 3,509 / 3,500 words across two cleanly separated sections: Gallery filters (2,198 words, ~63% of budget) and Sorting (1,229 words, ~35% of budget), so moving § Sorting into the `docs/dev/gallery/` hub family gives both halves real headroom without touching `CLAUDE.md`
- **Watch for:** update the `docs/dev/gallery.md` hub routing table (`SORT_OPTIONS`, `_ALLOWED_SORT_FIELDS`, `video_order`, `rowid` tiebreak) and check inbound links to `docs/dev/gallery/filters.md` § Sorting from `docs/dev/gallery/state.md`, `docs/dev/analyst/caption-check.md`, and `docs/dev/video/`

## docs/dev/captioning/jobs.md

- **Moves:** § Requests in flight (741 words), § Job queuing (115 words), § Which job the CaptioningPage panel shows (232 words), and § The page's two modes (535 words)
- **New file:** docs/dev/captioning/execution.md
- **Why here:** `docs/dev/captioning/jobs.md` reached 3,508 / 3,500 words; moving concurrency, queuing, and `CaptioningPage` UI/mode mechanics into a sibling file inside the `docs/dev/captioning/` hub family leaves `jobs.md` (~1,850 words, ~53%) focused on post-processing, `{previous_caption}`, artifacts/gates, and sidecar writes, and the new file (~1,650 words, ~47%) on execution and UI, both under 60% of budget without touching `CLAUDE.md`
- **Watch for:** update `docs/dev/captioning.md`'s hub table and `Where things live` rows (`InOrderCalls`, `CaptioningPage.tsx`), and check inbound `§ Requests in flight` / `§ The page's two modes` pointers in `docs/dev/llm-providers.md`, `docs/dev/settings.md`, and `docs/dev/analyst/caption-check-panel.md`


