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
`feat/analyst` (6,478 words; 6,199 on `main`, 2026-12-09), with M12's key invariants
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

## README.md

- **Moves:** § Features in full — the eight `###` capability groups under it (~1,150 words),
  every one of which already ends in a `→ [details](docs/…)` link
- **New file:** none. The prose does not move to a sibling; it is *deleted* and replaced by
  a short paragraph pointing at the Docs table already sitting further down the file.
- **Why here:** README was over budget (3,027 against 2,500) until the budget was raised
  to 4,000 on 2026-10-30, deferring this cut rather than dropping it; the overflow is a
  second index. § Features restates, one bullet at a time, what the twelve rows of the Docs table
  already point at — the deletion rule's "duplicated in a sibling file, replace it with a
  cross-reference" case, not a compression. It grows by a bullet every time a feature ships
  (watermark removal was the latest), so it will trip again on the next one. What must stay
  is what a README is *for* and no topic doc carries: the one-paragraph pitch, Quick Start,
  Prerequisites, the Workflow chain, Configuration and the Docs table.
- **Watch for:** the Workflow chain's numbered steps also carry `→ [details]` links and read
  as a narrative rather than an index — keep those. Check `docs/features.md` before deleting:
  it is the index doc for the same material, so anything § Features says that the topic docs
  do not is a fact to move *there* rather than lose. A handful of Features bullets name
  things with no topic doc at all (verify each against the Docs table before cutting).

## docs/captioning.md

- **Moves:** the preamble (the model table, the picker note and § JoyCaption styles, about
  570 words), § When images come back uncaptioned and § Model management
- **New file:** docs/caption-models.md, "Caption models: which to pick, and what to do when
  one returns nothing"
- **Why here:** those parts are about the models; what stays is the page and the job (the
  two modes, scope, merge, pipeline, presets). Tripped on 2026-12-09 by § The Captioning
  page (review-pass step 4).
- **Watch for:** the rest lands near 1,560 words, just over 60%; re-measure, and if it is
  still over, move § Building on the current caption too. `README.md` and
  `docs/features.md` link the model table's anchors; `docs/llm-providers.md` and
  `docs/settings.md` link `captioning.md` sections.

## docs/dev/analyst/caption-check.md

- **Moves:** § The job and § The logprobs probe to one file; § The panel and § The live
  check to another
- **New file:** docs/dev/analyst/caption-check-job.md and docs/dev/analyst/caption-check-panel.md,
  each a row in the `docs/dev/analyst.md` hub (a hubbed family, so no CLAUDE.md row)
- **Why here:** one seam cannot get both halves under 60% (§ The job and § The panel are
  about 950 and 900 words); the storage, stale rule, filter, snapshots and providers stay
  as the subsystem's core. Tripped on 2026-12-09 by Check mode's scope options
  (review-pass step 4).
- **Watch for:** "§ The panel" is cited from `docs/dev/captioning/jobs.md`,
  `docs/dev/frontend/storage-keys.md` and `docs/dev/roadmap.md`; "§ The job" from the
  action docs. Update the `§` pointers, which the checker cannot see.

## docs/dev/analyst/chat-ui.md

- **Moves:** § The stream lives outside React (about 780 words) to one file; § Settings →
  Analyst and § Controls that save as you use them (about 600 together) to another; each
  takes its own paragraphs of § Tests
- **New file:** docs/dev/analyst/chat-stream.md and docs/dev/analyst/chat-settings.md, each a
  row in the `docs/dev/analyst.md` hub (a hubbed family, so no CLAUDE.md row)
- **Why here:** the stream section is about `chatStore` and `openReplyStream`, which no
  component owns, and the two settings sections are about another page; what stays is the
  chat page itself (files, routing, Open beside, rendering, the meter, tool calls). One seam
  cannot get there: without the stream alone the file is still near 2,750 words. Tripped on
  2026-12-10, about 70 words over, by the idle timer and the failed-delete resume (the M12
  review's smaller code items).
- **Watch for:** `docs/dev/analyst/sending.md` and `docs/dev/analyst/actions.md` cite
  "§ Open beside" and the stream's rules by section name; `docs/dev/roadmap.md` cites
  "§ Open beside" too. The stream section's "(below)" and "(above)" pointers to `resumed`
  and to § Tests become cross-file.

## docs/dev/roadmap.md

- **Moves:** § Now's M12 checklist (about 965 words) to a new `docs/dev/roadmap-archive/` record
  for M12, leaving one Landed line, as the file's own archive rule says once M12 lands.
- **New file:** docs/dev/roadmap-archive/m12-dataset-analyst.md (status `archive (landed DATE)`)
- **Why here:** 4 words over on 2026-12-09 (PR #216's tick), on `feat/analyst` only; M12's
  record is the one section that is history in waiting. The review pass has three steps
  left, each adding a ticked line, so archive at the final PR to `main` rather than now.
- **Watch for:** if it is still over after that, § Waiting's M4 entries (about 500 words with
  "Unblocked when M4 merges") are the next seam, into the M4 rating plan's own folder.
