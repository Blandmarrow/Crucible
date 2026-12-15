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

**Before the next split that adds a Map row:** CLAUDE.md is at ~99% of its budget on
`feat/analyst` (6,484 words on 2026-12-10; 6,199 on `main`, 2026-12-09), with M12's key invariants
already in it. A split *inside* a hubbed family adds a row to its hub instead. Past that, the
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

## CLAUDE.md

- **Moves:** nothing yet: this is the budget decision the note above foresaw, and it is the
  user's. CLAUDE.md went 26 words over (6,526) on 2026-12-15, on `feat/analyst` only, when G2a
  added one sentence to the join-table invariant: `look_for_results` is not such a table.
- **New file:** none proposed.
- **Why here:** the sentence guards an invariant every sweep reads, so it belongs in
  CLAUDE.md rather than only in `docs/dev/analyst/look-for.md`, which says it too.
- **Watch for:** the two candidates are a raised budget (decision 2's route, as on
  2026-11-04) or moving § Key invariants' M12 analyst bullets (the `build_context` and
  confirmed-action rules, about 150 words) into `docs/dev/analyst.md`'s hub with a one-line
  pointer left behind. Ask before either; never trim the invariants' prose to fit.

## docs/dev/roadmap.md

- **Moves:** § Now's M12 checklist (about 965 words) to a new `docs/dev/roadmap-archive/` record
  for M12, leaving one Landed line, as the file's own archive rule says once M12 lands.
- **New file:** docs/dev/roadmap-archive/m12-dataset-analyst.md (status `archive (landed DATE)`)
- **Why here:** 4 words over on 2026-12-09 (PR #216's tick), on `feat/analyst` only; M12's
  record is the one section that is history in waiting. The review pass has three steps
  left, each adding a ticked line, so archive at the final PR to `main` rather than now.
- **Watch for:** if it is still over after that, § Waiting's M4 entries (about 500 words with
  "Unblocked when M4 merges") are the next seam, into the M4 rating plan's own folder.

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

## docs/dev/analyst/trial-results.md

- **Moves:** § Results' per-batch tables and their notes (§ Batch D, § Batch E, § Batch F,
  and the earlier runs above them)
- **New file:** docs/dev/analyst/trial-runs.md, with a row in `docs/dev/analyst.md`'s table
- **Why here:** queued before it trips (3,446 of 3,500 words on 2026-12-12, after batch F);
  the next batch's results would push it over. It tipped over at 3,613 the same day, with
  the correction of the Gemma finding to § Batch F. What stays is § Observations, what the
  runs taught (about 1,250 words); what moves is the dated run records, about 2,200 words,
  which grow by a section per batch, so the new file is the one that will need the next
  split, by batch age.
- **Watch for:** `docs/analyst-chat.md` quotes these pass counts for users;
  `docs/dev/analyst/trials.md` links "the results" here; the M12 roadmap boxes cite
  `trial-results.md` § Batch E.
