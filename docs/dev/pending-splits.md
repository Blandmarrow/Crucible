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


## docs/dev/analyst/chat.md

- **Moves:** § History, § Sizing to the window — about 1,300 words
- **New file:** docs/dev/analyst/chat-history.md, with a row in `docs/dev/analyst.md`'s
  routing table (the analyst family is hubbed, so no CLAUDE.md row)
- **Why here:** 3,515 words on 2026-12-22 after adding Decision 25 Step 3's tool-call digest,
  Crucible feedback notes, and past-actions context summary. Moving history assembly
  (withholding, steps, tool digest, reply feedback) and window sizing (~1,300 words, 37%) into
  `chat-history.md` leaves the chat tables, privacy layers, `build_context` categories, routes,
  and tests (~2,215 words, 63% — or move § Routes + § Tests to land under 60%) cleanly separated.
- **Watch for:** `docs/dev/analyst/chat-settings.md`, `docs/dev/analyst/context-window.md`,
  `docs/dev/analyst/images.md`, `docs/dev/analyst/sending.md`, `docs/dev/analyst/tool-loop.md`,
  `docs/dev/analyst/tool-registry.md`, `docs/dev/analyst/trials.md`,
  `docs/dev/decisions/21-dataset-analyst-followups.md`,
  `docs/dev/roadmap-archive/landed-2026-10-to-12.md`,
  `docs/dev/roadmap-archive/m12-dataset-analyst-followups.md`,
  `docs/dev/roadmap-archive/m12-dataset-analyst.md`, and comments in
  `backend/services/analyst_context.py`, `backend/tests/test_context_sizing.py`,
  `frontend/src/api/chats.ts`, and `frontend/src/components/chat/ContextDialog.tsx` cite
  `chat.md § History` or `chat.md § Sizing to the window` (`request-cost.md` does not); grep
  again before splitting and repoint every cross-file `§` pointer.


## docs/dev/analyst/images.md

- **Moves:** § Attachments, § view_images, and their matching paragraphs of § The live check
  (2026-12-12) and § Tests — about 1,750 words
- **New file:** docs/dev/analyst/images-chat.md, with a row in `docs/dev/analyst.md`'s
  routing table (the analyst family is hubbed, so no CLAUDE.md row)
- **Why here:** 3,536 words on 2026-12-24 after adding Decision 25 Step 14's `sort_by` /
  `sort_order` notes on `view_images`. What stays is the shared image-sending layer: the gates
  (`image_gate`), the per-model vision probe (`vision_probe.py`), and the pixel payload
  (`encode_for_chat`, ~1,750 words, 50%). What moves is how chat turns carry images — user
  attachments and `view_images` (~1,780 words, 51%) — putting both halves near 50% of budget.
- **Watch for:** `docs/dev/analyst.md`, `docs/dev/analyst/chat.md`,
  `docs/dev/analyst/context-window.md`, `docs/dev/analyst/refs.md`,
  `docs/dev/analyst/tool-registry.md`, `docs/dev/analyst/tool-catalog.md`,
  `docs/dev/analyst/tool-loop.md`, `docs/dev/analyst/chat-ui.md`,
  `docs/dev/analyst/trials.md`, `docs/dev/frontend/core.md`,
  `docs/dev/gallery/drag-drop.md`,
  `backend/models/chat.py`,
  `backend/alembic/versions/c2e8a4f6d1b3_chat_message_attachments.py`,
  `backend/alembic/versions/d4f1a7c3e9b2_chat_tool_call_images.py`, and
  `frontend/src/components/chat/chatDrop.ts` cite `images.md § view_images` or
  `images.md § Attachments`; grep `images.md` before splitting and repoint every cross-file
  `§` pointer.


## docs/dev/analyst/content-groups.md

- **Moves:** § The routes, § The gallery filter, § The shared modal, Health overview and
  Gallery filter, § Tests, and § The live check (H2c) — about 1,720 words
- **New file:** docs/dev/analyst/content-groups-ui.md, with a row in `docs/dev/analyst.md`'s
  routing table (the analyst family is hubbed, so no CLAUDE.md row)
- **Why here:** 3,546 words on 2026-12-25 after adding Step 15b's phrase LRU cache, one-pass
  covering-index `_grouping_stats`, and driver-level `executemany` notes. What stays is the
  grouping engine, custom scoring math, storage schema, and request lifecycle (~1,780 words,
  51%). What moves is the HTTP routes, gallery filter, Health/Gallery modal surfaces, tests,
  and live check (~1,720 words, 49%) — putting both halves near 50% of budget.
- **Watch for:** `docs/dev/analyst.md`, `docs/dev/analyst/content-group-actions.md`,
  `docs/dev/analyst/tool-sets.md`, `docs/dev/gallery.md`, `docs/dev/gallery/filters.md`, and
  `backend/services/content_groups_service.py` reference `content-groups.md`; grep for
  `content-groups.md` and `§` pointers before splitting and repoint any cross-file section
  references.


