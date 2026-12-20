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

## docs/dev/gallery/drag-drop.md

- **Moves:** § Reading the drop target, § Dragging a subfolder onto another, § Dropping cards
  onto the analyst chat
- **New file:** docs/dev/gallery/drag-gestures.md, with a row in `docs/dev/gallery.md`'s
  routing table (the gallery family is hubbed, so no CLAUDE.md row)
- **Why here:** what stays is the base every gesture builds on: the one `DndContext`, the
  id namespaces, collision detection, the overlay, manual ordering and the file-upload drop.
  What moves is the gestures layered on it, each a second droppable kind with its own
  overlay chip. Measured 2026-12-12 at 3,563 words: about 1,800 stay and 1,740 move, both
  near 50%. F4 (the chat drop) tipped it over.
- **Watch for:** `docs/dev/gallery/subfolder-rename.md` and `docs/dev/analyst/images.md`
  (twice) cite the moving sections by name; collision detection's step list in § Drag
  images onto subfolders refers to "§ Dragging a subfolder onto another" and the chat step,
  and those pointers become cross-file. The hub's `GalleryPage.tsx` row names
  `drag-drop.md` "for the `DndContext` and every drop".

## docs/dev/analyst/sending.md

- **Moves:** § The context window (about 840 words) to one new file; § Budgets and § One
  limit per provider, shared with captioning (about 750 words together) to another. That
  leaves about 2,100.
- **New file:** docs/dev/analyst/context-window.md and docs/dev/analyst/budgets.md, each with
  a row in `docs/dev/analyst.md`'s routing table (the analyst family is hubbed, so no CLAUDE.md
  row)
- **While there:** § Events' `usage` line lists three keys; the event has carried
  `tokens_cached` too since 2026-12-17 (`docs/dev/analyst/request-cost.md`). It was left out
  of this file so that nothing was added to it before the split.
- **Why here:** 3,711 words on 2026-12-16, after the final review's fixes added the budget
  hold and the usage row that outlives its provider to § Budgets. The window is
  `context_window.py`, a module of its own that the preview and the notes rail also read;
  what a send may spend and how many run at once is `budget_status`, `_hold` and
  `llm_limiter`. What stays is the send itself: its order, the call, events, cancel.
- **Watch for:** `docs/dev/analyst/chat.md` points at § The context window three times, and
  `docs/dev/captioning/jobs.md` § Requests in flight at § One limit per provider; the hub's
  rows for `context_window.py` and `llm_limiter.py` move with them. § The order of a send
  refers to "a provider slot (below)" and "a budget (409, below)", which become cross-file.
  § Tests lists the budget and limiter tests in one bullet list: split it by file.

## docs/dev/analyst/tool-registry.md

- **Moves:** the per-tool notes and `analyst_breakdown.py` detail (`breakdown`'s eleven
  views, `generated`, `summary_line`, plus `source_stats` and `ToolFilter` / `sample_captions`
  notes — about 1,900 words of § The registry)
- **New file:** docs/dev/analyst/tool-catalog.md (or docs/dev/analyst/breakdown.md for
  `analyst_breakdown.py` + `summary_line`), with a row in `docs/dev/analyst.md`'s routing
  table (the analyst family is hubbed, so no CLAUDE.md row)
- **Why here:** 3,763 words on 2026-12-20 after Analyst expansion Parts A–C widened
  `ToolFilter` and grew `breakdown` from 7 to 11 views. What stays is the mechanism
  (`ContextItem`, `ImageItem`, `render_tool_result`, the `TOOLS` registry contract,
  `Adding a tool`, and the summary table); what moves is per-tool and per-view detail.
- **Watch for:** `docs/dev/analyst.md` routes `analyst_tools.py` and `analyst_breakdown.py`
  here; `docs/dev/analyst/chat.md`, `refs.md`, `content-groups.md`, and `tool-loop.md`
  reference `tool-registry.md`.

## docs/dev/roadmap.md

- **Moves:** older § Landed entries (the 2026-10 through 2026-12-17 milestones, releases,
  and handoff records up to v1.6.1 — about 1,400 words)
- **New file:** docs/dev/roadmap-archive/landed-2026-10-to-12.md (status `archive (landed
  2026-12-17)`), linked by one pointer line at the top of § Landed; no new CLAUDE.md Map row
  needed since it lives in `roadmap-archive/`
- **Why here:** `docs/dev/roadmap.md` crossed 3,500 words (3,584 on 2026-12-20) purely from
  § Landed growing to 1,593 words while the active sections (Next session, Now, Waiting,
  Later) stay ~1,680 words combined. Moving the older Landed log to `roadmap-archive/` leaves
  `roadmap.md` near ~2,150 words (~61% of budget) and keeps recent post-v1.6.1 entries inline.
- **Watch for:** check relative links inside moved Landed lines — links to `roadmap-archive/…`
  become sibling links (drop the `roadmap-archive/` prefix), and links to `decisions/…` or
  `postmortems/…` become `../decisions/…` and `../postmortems/…`. Refresh `CLAUDE.md`'s word
  count cell for `docs/dev/roadmap.md` after executing the split.
