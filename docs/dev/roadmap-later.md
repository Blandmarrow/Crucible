# Roadmap: Later, in full

**Status: living.** The full text of the roadmap's longer **Later** entries: open findings
and parked designs with no milestone yet. Each `##` here is one entry, and the
[roadmap](roadmap.md#later) keeps a one-line summary that links it, with any issue number.
When an entry is picked up, its text goes into the plan or milestone that takes it on, and
its section here and its line in the roadmap are deleted. Short entries, and those whose
full text already lives in a milestone record or a parked plan, stay in the roadmap alone.

## Crop box and EXIF orientation in PNG and WebP

The detail page's crop box takes its frame from the browser's `naturalWidth`. An EXIF
orientation tag in a PNG or WebP, which Pillow honours, is not confirmed to be applied
by every browser; one that ignores it would crop the wrong region
(`docs/dev/image-detail.md` § The crop box, PR #156).

## Four routes widen an empty id list

Four routes still widen `image_ids: []` to the whole dataset: `/captioning/run` and
`/captioning/pipeline` (`if body.image_ids:`), the quality scoring start
(`backend/routers/quality.py`) and `caption_service.find_replace_captions`. Their
docstrings warn of it and `backend/tests/test_caption_start_scope.py` pins it, so each
caller's own frontend is the only guard; `services/image_scope.py`, detection, inpaint,
upscale and LUT read `[]` as nothing. The user chose on 2026-11-14 to fix only the
Captioning page's empty *Selected* scope (PR #161) and leave the routes as they are.

## An Add to compare tray

An **Add to compare** tray filled while browsing, for "Compare with…" on the ComfyUI page
and a third entry in the detail page's Compare menu (`docs/dev/gallery/compare.md`
§ Not built). The menu's other two entries, **With selection** and **With neighbours**,
landed on 2026-11-15 (PR #173); the user asked for detail-page entry points that day,
after #130.

## Technical-only scoring still needs torch

A technical-only scoring run (`POST /quality/score` with only `run_technical`) still
needs torch: the job imports `backend/ml/aesthetic_scorer.py` before checking which
scorers were asked for, so it fails without torch even though the technical scorer is
CPU-only OpenCV. Found when #130's Keep e2e failed on CI (PR #172), which now stages its
duplicate group instead.

## No guard against fixed palette colours

No check stops a new fixed Tailwind palette class (`text-gray-500`, `border-gray-700`…) or
a hard-coded UI colour from coming back, and each one is wrong in light mode. A grep-based
guard in CI would hold the line (`docs/dev/styling.md` § Two themes). Found in the
light-mode change, 2026-11-14.

## The accent tint generates no CSS

`bg-accent/10`, the tint on a selected model row in `ImageDetailPage` and
`SelectionToolbar` (ten uses), generates no CSS: Tailwind 3 cannot apply an opacity
modifier to a colour defined as a bare `var()`. It was already the case on `main`; the fix
is `color-mix` or an `<alpha-value>` colour definition. Found 2026-11-14.

## Duplicates across datasets

Duplicates across datasets (issue #9), taken out of M11 and parked by the user on
2026-11-14; slotted last in the pre-advertising sequence (2026-12-20, optional before launch
or first post-launch feature). The shape found when it was reviewed: an on-demand, read-only
report job across 2+ selected datasets (or all datasets). The `phash` scan
(`find_duplicates_sync` in `backend/ml/technical_scorer.py`) already scales linearly and
just filters to groups spanning more than one dataset. The duplicate flag stays per dataset
and the report writes none (CLAUDE.md § Key invariants, PM-022); any resolution action
(delete/move) refreshes stats, prunes per-dataset duplicate flags, and checks `dataset_busy`
per touched dataset (PM-029).

## Keyboard navigation

Keyboard navigation (issue #16), taken out of M11 and parked by the user on 2026-11-14
after a scope estimate for the whole app; queued as step 3 of the pre-advertising sequence
(2026-12-20). Today there is almost no focus ring (one `:focus-visible` rule), about 46+
clickable `div`s across 13+ files that Tab cannot reach (plus newer M12 and content-group
controls; gallery cards hold buttons, so they need `tabIndex` and a role, not `<button>`),
and about 15 window `keydown` listeners whose text-field guards are spelled four ways (one
helper exists, `frontend/src/utils/keyboard.ts`). Staged rollout: (1) consistent
`:focus-visible` ring, shared text-input guard, and active-pane routing; (2) Tab-reachable
clickable cards, rows, chips, and modals; (3) File Browser arrows/Enter/Backspace, Gallery
grid arrows + Space/Shift/Enter (the risky phase — clashes with detail arrows, crop nudge,
`VideoStrip`, and `ComfyPage`'s capture listener, all needing the active-pane check),
sidebar/page shortcuts, and a `?` cheat-sheet modal; (4) Playwright keyboard E2E tests per
stage.

## "Not this" in the look-for ranking

Raised by the user on 2026-12-18. A look-for run's "not this" reaches only the question
(`LOOK_FOR_EXCLUDE`); `order_rows` ranks by the phrase's CLIP cosine alone
([look-for.md § The order](analyst/look-for.md#the-order)). So lookalikes of the excluded
thing still rank high and take trial places, and the model then answers no for them.
Letting "not this" lower an image's place could fill a trial with more real matches. It is
unmeasured, and it can go wrong three ways:

- **An image holding both** scores high on both phrases. A plain subtraction buries it,
  though the question may still answer yes for the phrase.
- **Related words have close CLIP text vectors**, so subtracting one also takes away much
  of the other's signal, and the ranking may get worse overall.
- **The weight is touchy.** Cosines sit in a narrow band (about 0.15 to 0.35), so a small
  change in the weight reorders a lot, and the right weight likely differs per phrase pair.

The gentler form to try first: demote an image only where "not this" clearly outscores the
phrase (CLIP's two-label zero-shot choice), which leaves an image holding both in place.
**Measure before building**: G1's harness (`backend/scripts/look_for.py`) already scores
how many true matches land in the top 20%; run it with and without the negative on a few
phrase pairs with known truth. G2d's "glowing magic effects" against "glowing eyes or
glasses" on `test2` and Warcraft is one ready pair
([look-for-measurement.md § The "not this" check (G2d)](analyst/look-for-measurement.md#the-not-this-check-g2d)),
though a ranking test needs truth for every image, not only G1's yeses. A ranking change
only matters to trials and to how soon matches turn up: a full run still asks every image.

## Face similarity

Face similarity (issue #90), researched 2026-11-13 and parked by the user. The pick is
YuNet to find faces and SFace to compare them. Both are built into OpenCV, so there is no
new dependency, and their weights are MIT and Apache-2.0. InsightFace was rejected because
its weights are for non-commercial use only. In a trial on LFW, a standard set of face
photos, SFace separated each of six people perfectly from 1,500 others. On this
dataset's anime frames it could not tell the characters apart, though YuNet still found
the faces. The plan follows style similarity's two steps: store the face vectors in a
scoring job, then run a fast pass against reference faces.

## In-app onboarding guide and per-feature walkthroughs

Proposed by the user on 2026-12-19 to make the app less intimidating for newcomers before
advertising it more widely. Rather than a long mandatory first-launch tour that users skip
and that breaks when controls move, the work splits into two stages:

- **Shipped in PR #281 (`feat/ui-copy-and-onboarding`) and PR #282 (`docs/user-docs-rewrite`):**
  a short first-run workflow checklist (Add images, Score quality, Write captions, Export for
  training), shared on-demand `?` popovers (`HelpTip` for controls and `PageGuide` for
  per-feature mini-guides), clearer empty states, and a US-English UI and user-docs copy
  cleanup across all 42 user docs.
- **Parked for follow-up:** an optional tiny bundled sample dataset and a real interactive
  guided walkthrough built on top of it, so new users can try the full flow before importing
  their own images.

## Low-friction install (Pinokio script and portable release)

Parked by the user on 2026-12-19 and queued as step 4 of the pre-advertising sequence
(2026-12-20, paired with quick-win polish fixes: `Technical-only scoring still needs torch`
and `The accent tint generates no CSS`) to remove the current setup barrier (Git, Python
venv, CUDA PyTorch prompt, and Node 20.19+/22.12+).

- **Pinokio script (`pinokio.json`):** Low barrier to publish (no core PR gate), gives
  one-click installs across Windows/macOS/Linux and directory discovery with no code-signing
  cost.
- **Portable GitHub release archive (`.zip`/`.7z`):** Bundles portable Python and the
  pre-built `frontend/dist` assets so Windows users can unzip and run `Crucible.bat`
  without installing Node.js or Git, and without paying for a code-signed `.exe` installer
  to avoid Windows SmartScreen warnings.
- **Later options:** A **Stability Matrix** package PR (curated C# repo, good fit once
  Crucible has broader adoption) or a **Docker** image for Linux/macOS and studio setups.
  If a standalone `.exe` is ever desired, free signing options to look at are SignPath.io
  (for qualifying open-source projects) or a free Microsoft Store MSIX package.

## Scale and performance pass 2 (post-M9 features)

Agreed on 2026-12-20 as step 2 of the pre-advertising sequence. `backend/scripts/bench_scaling.py`
covers M9's endpoints up to 1M rows, but features shipped after M9 are unmeasured at scale.
Measure first at 20k and 100k rows with query plans (`EXPLAIN QUERY PLAN`), then fix only
real bottlenecks:

- **Custom and Auto content groups:** `regroup_custom` (in-request memory, 20-group z-score
  matrix, chunked member swap), `GET /content-groups/candidates`, `content_group` /
  `content_typical` filters, and `sort=content_group_rank`'s correlated `rank_subquery`.
- **Analyst and Health queries:** `health_service.caption_summary`, `analyst_breakdown`
  (especially `edits` via `json_each(processing_history)`), `build_context` stratified
  sampling, and any new analyst filter/context queries added in step 1.
- **Newer gallery paths:** `label_filter` (especially `label_match="all"`), `caption_match`,
  `look_for_run`, `/images/similar-captions`, and frontend responsiveness (`ExamplePickerPanel`,
  large label/group filter lists).
