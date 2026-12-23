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


## docs/dev/analyst/trial-runs.md

- **Moves:** § Analyst expansion (Parts A–C), § Full 29-conversation sweep (2026-12-20),
  § Analyst visual search and custom content groups (2026-12-22), and Decision 25's Steps 1–4
  subsections (Wrap-up probe, Full 38-conversation "before" sweep, and Steps 2–4 "after"
  sweep) — about 2,450 words
- **New file:** docs/dev/analyst/trial-runs-2026-12.md, with a row in `docs/dev/analyst.md`'s
  routing table (the analyst family is hubbed, so no CLAUDE.md row)
- **Why here:** 3,789 words on 2026-12-23 after adding Decision 25 Step 8's "after" sweep.
  Archiving the Dec 20–23 pre-Step-5 runs (~2,450 words, ~65%) leaves the active Decision 25
  Step 5+ runs (Steps 5, 7, 8, and upcoming steps) at ~1,335 words (~38%), giving both
  halves clean headroom under 60%.
- **Watch for:** `docs/dev/analyst.md`, `docs/dev/analyst/trials.md`,
  `docs/dev/analyst/trial-results.md`, `docs/dev/analyst/tool-loop.md`,
  `docs/dev/analyst/trial-runs-m12.md`, `docs/dev/analyst-loop-plan/README.md`, and
  `docs/dev/roadmap.md` link to `trial-runs.md`; repoint any section links into the archived
  sweeps when executing.


## docs/analyst-context.md

- **Moves:** § Tools (including § Images and filters in a reply) — about 1,155 words
- **New file:** docs/analyst-tools.md, with a row in `README.md` (Docs table) and
  `docs/features.md` if appropriate, and a cross-reference from `docs/analyst-context.md`
- **Why here:** 2,551 words on 2026-12-23 after adding Decision 25 Step 8's `make_set`
  entry and `per` privacy rules. Moving the read-only lookup tools guide (~1,155 words,
  46%) into docs/analyst-tools.md leaves privacy toggles, context window sizing, history
  trimming, prompt caching, and token budgets (~1,395 words, 56%) cleanly separated, with
  both halves under 60%.
- **Watch for:** `docs/analyst-chat.md`, `docs/analyst.md`, `docs/analyst-suggestions.md`,
  `docs/llm-providers.md`, `docs/dev/analyst.md`, and `README.md` link to
  `analyst-context.md` (check `#tools` anchors in particular and repoint them to the new
  file).


## docs/dev/analyst/tool-catalog.md

- **Moves:** § Combining filters and building sets (`make_set`), § Visual search
  (`search_visual`), § Near-duplicate search (`find_near_duplicates`), and their matching
  test bullets in § Tests — about 1,350 words
- **New file:** docs/dev/analyst/tool-sets.md, with a row in `docs/dev/analyst.md`'s
  routing table (the analyst family is hubbed, so no CLAUDE.md row)
- **Why here:** 3,623 words on 2026-12-23 after updating Decision 25 Step 8's `make_set`
  safeguards, source-rank rules, and overlapping `per` behavior. Moving the three
  fixed-set tools (`make_set`, `search_visual`, `find_near_duplicates`, ~1,350 words, 39%)
  leaves `ToolFilter` and sampling, `breakdown`'s eleven views, and the remaining read-only
  tools (~2,100 words, ~60%) cleanly separated along subsystem lines.
- **Watch for:** `docs/dev/analyst.md`, `docs/dev/analyst/tool-registry.md`,
  `docs/dev/analyst/refs.md`, `docs/dev/analyst/content-groups.md`, and docstrings in
  `backend/services/make_set_service.py` and `backend/services/near_duplicate_service.py`
  cite `tool-catalog.md` (and `§ Visual search` / `§ Near-duplicate search` / `§ Combining
  filters and building sets`); grep across `docs/dev/` and `backend/` before splitting.


