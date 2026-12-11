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

## docs/dev/roadmap.md

- **Moves:** § Now's M12 checklist (about 965 words) to a new `docs/dev/roadmap-archive/` record
  for M12, leaving one Landed line, as the file's own archive rule says once M12 lands.
- **New file:** docs/dev/roadmap-archive/m12-dataset-analyst.md (status `archive (landed DATE)`)
- **Why here:** 4 words over on 2026-12-09 (PR #216's tick), on `feat/analyst` only; M12's
  record is the one section that is history in waiting. The review pass has three steps
  left, each adding a ticked line, so archive at the final PR to `main` rather than now.
- **Watch for:** if it is still over after that, § Waiting's M4 entries (about 500 words with
  "Unblocked when M4 merges") are the next seam, into the M4 rating plan's own folder.

## docs/analyst-chat.md

- **Moves:** § What gets sent, § How full the context is, § Budgets and § Tools
- **New file:** docs/analyst-context.md, "What the analyst sees": what reaches the model up
  front, what it can look up, and how much of either fits
- **Why here:** 31 words over on 2026-12-11, after the model line named the local trials.
  The four sections are all about what is sent and how much (about 1,470 words); the rest is
  using the chat: starting one, which model, when a reply goes wrong, suggestions (about
  1,040). Both halves land under 60%.
- **Watch for:** four inbound anchors move with it: `docs/llm-providers.md` links
  `#tools`, `#how-full-the-context-is` and `#how-much-of-the-conversation-is-sent` (a
  heading inside § What gets sent), and `docs/analyst-suggestions.md` links
  `#what-gets-sent`. § Which model to use names **Check tool support**, so it wants a link
  to the new file's § Tools. Add a README Docs-table row.

## docs/dev/analyst/actions.md

- **Moves:** § The job, with § Stopping the job and § Two actions on one finding (about
  1,090 words), to `action-job.md`; § The card (about 600) to `action-card.md`
- **New file:** docs/dev/analyst/action-job.md, "The action job": what runs between Confirm
  and the outcome; docs/dev/analyst/action-card.md, "The action card": how the chat shows
  and refreshes an action. Both rows go in `docs/dev/analyst.md`'s routing table, not
  CLAUDE.md, which sits at its own budget.
- **Why here:** 347 words over on 2026-12-11, after batch D1's § The snapshot setting and its review. What
  stays (the block, the registry, preview and confirm, the setting, tests) is the contract an
  action is written against, about 2,050 words, under 60%. The job alone leaves about 2,650,
  which is not. Batch D2 appends scopes, inline actions and Undo here, so split first, at
  D2's start.
- **Watch for:** `§ The job`, `§ Stopping the job`, `§ Two actions on one finding` and
  `§ The card` are cited from `action-kinds.md`, `chat-ui.md` and the code's comments and
  docstrings; grep `actions.md` and `§` before and after. The tests paragraph names the stop
  and in-flight tests, which then belong with the job.
