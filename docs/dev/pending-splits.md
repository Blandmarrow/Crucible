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

## docs/analyst-chat.md

- **Moves:** § Plan-and-Run Auto Mode (372 words), § Live filters vs. fixed image sets (436 words), and § Showing the analyst images + § Attaching a gallery filter (488 words) — or extract Plan-and-Run Auto Mode into its own topic guide alongside § Live filters vs. fixed image sets once M14 adds training-loop plan steps
- **New file:** docs/analyst-plan-and-run.md (mirrors `docs/dev/analyst/plan-and-run.md`)
- **Why here:** `docs/analyst-chat.md` is at 2,819 / 2,500 words after M13 Phase 4 PR 3 added § Plan-and-Run Auto Mode; moving autonomous multi-step plans + fixed image sets (~808 words, plus any M14 training-iteration plan guidance) leaves interactive chat basics, model choice, attachments, and troubleshooting well below 60% of the 2,500-word user budget
- **Watch for:** `docs/analyst-tools.md`, `docs/analyst-context.md`, `docs/analyst-suggestions.md`, `docs/llm-providers.md`, and `docs/versioning.md` link to `#plan-and-run-auto-mode`; update those inbound links and add the new doc to `README.md` and `docs/features.md`

## docs/analyst.md

- **Moves:** § Checking captions against images (583 words) and § Dataset attributes and quota solver (332 words)
- **New files:** docs/caption-check.md (mirrors `docs/dev/analyst/caption-check.md`) and docs/attributes.md (mirrors `docs/dev/attributes.md`)
- **Why here:** `docs/analyst.md` is at 2,553 / 2,500 words and mixes Health findings & Notes with two distinct subsystems: Caption check lives on the Captioning page, and Dataset attributes + calibrated batch tagging + quota solver has its own Health tab and will grow in M13 Phase 4. Moving both leaves Health findings & Notes around ~1,600 words (re-measure before executing to confirm headroom under 60% of the 2,500-word user budget)
- **Watch for:** `docs/features.md`, `docs/gallery.md`, `docs/export.md`, `docs/image-detail.md`, `docs/analyst-tools.md`, `docs/analyst-context.md`, `docs/analyst-chat.md`, and `docs/captioning.md` link to `#checking-captions-against-images` and `#dataset-attributes-and-quota-solver` — update every inbound markdown link and anchor, and add the new topic docs to `README.md`'s Docs table and `docs/features.md`

## docs/dev/gallery/filters.md

- **Moves:** § Sorting (1,229 words)
- **New file:** docs/dev/gallery/sorting.md
- **Why here:** `docs/dev/gallery/filters.md` is at 3,509 / 3,500 words across two cleanly separated sections: Gallery filters (2,198 words, ~63% of budget) and Sorting (1,229 words, ~35% of budget), so moving § Sorting into the `docs/dev/gallery/` hub family gives both halves real headroom without touching `CLAUDE.md`
- **Watch for:** update the `docs/dev/gallery.md` hub routing table (`SORT_OPTIONS`, `_ALLOWED_SORT_FIELDS`, `video_order`, `rowid` tiebreak) and check inbound links to `docs/dev/gallery/filters.md` § Sorting from `docs/dev/gallery/state.md`, `docs/dev/analyst/caption-check.md`, and `docs/dev/video/`


