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

## docs/dev/analyst/action-kinds.md

- **Moves:** § `score`, § `move_to_rejects`, § `delete_duplicate_copies`, § `upscale`, and
  their matching test paragraphs in § Tests (`test_chat_file_actions.py`,
  `test_chat_upscale_action.py`) — about 1,550 words
- **New file:** docs/dev/analyst/action-image-jobs.md, with a row in `docs/dev/analyst.md`'s
  routing table (the analyst family is hubbed, so no CLAUDE.md row)
- **Why here:** 3,509 words on 2026-12-22 after adding the terse `## update_content_groups`
  pointer. Moving the four image/file-level actions (scoring, rejects, duplicate deletion,
  upscaling) leaves the LLM-provider caption/check jobs and label actions (~1,960 words,
  56%) in `action-kinds.md` and puts the image/file actions (~1,550 words, 44%) in
  `action-image-jobs.md`, giving both halves headroom under 60%.
- **Watch for:** `docs/dev/analyst.md` routes `caption_setup.py` to
  `action-kinds.md § caption_uncaptioned` (stays); grep for `action-kinds.md` across
  `docs/dev/analyst/` and `docs/dev/roadmap-archive/` to repoint any citations of `score`,
  `move_to_rejects`, `delete_duplicate_copies`, or `upscale`.

## docs/dev/analyst/trial-runs.md

- **Moves:** the pre-2026-12-20 dated M12 batch runs (2026-11 through Batch G, before the
  2026-12-20 expansion and full sweep) — about 2,100 words
- **New file:** docs/dev/analyst/trial-runs-m12.md, with a row in `docs/dev/analyst.md`'s
  routing table (the analyst family is hubbed, so no CLAUDE.md row)
- **Why here:** 3,580 words on 2026-12-22 after adding Stage 5's 50/52 runs across five
  models. Moving the earlier M12 batch runs leaves the recent full sweep and post-M12 runs
  (~1,480 words, 42%) in `trial-runs.md` while keeping the historical M12 records in one
  sibling file (~2,100 words, 60%).
- **Watch for:** `docs/dev/analyst/trial-results.md` and `docs/dev/analyst/trials.md` cite
  `trial-runs.md § Batch G` and `§ Batch F, images`; grep for `trial-runs.md` across
  `docs/dev/analyst/` and `scripts/analyst_trials.py` comments to repoint moved batch
  anchors.

## docs/dev/analyst/actions.md

- **Moves:** § Preview, confirm, reject and undo (including § The snapshot setting, about
  1,000 words) and § Tests (about 370 words, or the preview/confirm/undo half of it) — about
  1,350 words
- **New file:** docs/dev/analyst/action-lifecycle.md, with a row in `docs/dev/analyst.md`'s
  routing table (the analyst family is hubbed, so no CLAUDE.md row)
- **Why here:** 3,566 words on 2026-12-22 after clarifying `content_groups`'s `committed_claim`
  and detail-before-choice rules. What stays is the action definition model (the block grammar,
  registry contract, scopes, and store-time filtering, ~2,200 words); what moves is the runtime
  request lifecycle (preview, confirm order, reject, undo, and the snapshot setting, ~1,350 words).
- **Watch for:** `docs/dev/analyst/chat-settings.md` cites `actions.md § The snapshot setting`,
  and `docs/dev/analyst/action-job.md` / `action-card.md` / `content-group-actions.md` link to
  `actions.md`; grep `actions.md` across `docs/dev/analyst/` to repoint lifecycle anchors.
