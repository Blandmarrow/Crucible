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

## No guard against fixed palette colours

No check stops a new fixed Tailwind palette class (`text-gray-500`, `border-gray-700`…) or
a hard-coded UI colour from coming back, and each one is wrong in light mode. A grep-based
guard in CI would hold the line (`docs/dev/styling.md` § Two themes). Found in the
light-mode change, 2026-11-14.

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

## Low-friction install (Pinokio script and additional channels)

Parked by the user on 2026-12-19; the **portable Windows `.zip`** and shared Windows WPF
GUI launcher (`Crucible.bat` → `scripts/launcher.ps1`, `scripts/build_portable.py`,
`.github/workflows/release-portable.yml`) were split out and built as Step 4b on
2026-12-20, while Pinokio and other channels stay parked here:

- **Pinokio script (parked 2026-12-20, researched):** Gives one-click installs across
  Windows, macOS, and Linux using a tiny separate wrapper GitHub repo (e.g.
  `Blandmarrow/crucible-pinokio`) holding `pinokio.js`, `install.js`, `torch.js`,
  `start.js`, `update.js`, and `icon.png` that clones `Blandmarrow/Crucible` into `app/`.
  Three sharing tiers: (1) direct URL install via Pinokio's *Download from URL* (no
  Pinokio account needed); (2) community listing on the `pinokio.co` Registry (free
  account, repo stays owned by us); (3) official *Verified / Featured* Discover badge
  (requires verification via `@cocktailpeanut`, joining the `pinokiofactory` GitHub org,
  and transferring/freezing only the small wrapper repo there — never the main Crucible
  repo). Policies to note: Pinokio's `Bluefairy` guard enforces a ~72-hour minimum release
  age on `npm`/`uv`/`bun` packages, scripts must stay inside their app folder, and
  `CRUCIBLE_ALLOWED_HOSTS` should be checked if Pinokio proxies through a custom local
  hostname.
- **Later options:** A **Stability Matrix** package PR (curated C# repo, good fit once
  Crucible has broader adoption) or a **Docker** image for Linux/macOS and studio setups.
  If a standalone `.exe` is ever desired, free signing options to look at are SignPath.io
  (for qualifying open-source projects) or a free Microsoft Store MSIX package.

## M7 Stage 3 — Dense features for prompt-free subject masks

Deprioritized on 2026-12-26 (likely cut or far backlog). Earlier stages of M7 (layer-7
DINOv2 style default, QuickGELU CLIP fix, layer-label cleanup) all landed in November 2026
([decision 6](decisions/06-layer-7-default-and-no-new-style-model.md),
[decision 17](decisions/17-clip-quickgelu-fix.md),
[style-embedding-plan/README.md](style-embedding-plan/README.md)). Only Stage 3 — dense
features for prompt-free subject masks — remained untested and undesigned.

## M4 — Rating feature (`feat/m4-rating-port`) and dependent M8 cleanup

Held and deprioritized on 2026-12-26 (likely cut or far backlog). Token UI (§6) and the
aesthetic model picker (§2) shipped on 2026-08-02. The rating column (§1) and head phase 0
(rating event log and metrics page, rebindable keys, old snapshots leaving ratings alone)
were ported onto `feat/m4-rating-port` (`67ac441`, `9004f18`, `4233da1`, `ce0c788`; PR #106
closed unmerged). Plan: [rating-plan/README.md](rating-plan/README.md#sequencing).

If `feat/m4-rating-port` is ever revived and merged, follow every safeguard below:

1. **Do not start the unrebased branch on a real datasets folder** before rebasing past
   M9 stage 2: its startup sweep has no dot-skip and deletes `.orphaned`
   (`docs/dev/dataset-folders.md` § Two known costs).
2. Rebase onto `main`, re-run all gates, and re-parent its first migration
   (`c3b8e1d7a52f`, ending at `e7c4a1b9d2f6`) onto `main`'s migration head.
3. Resolve overlaps with M7 (six files including `SelectionToolbar.tsx`, `queryKeys.ts`,
   `ImageDetailPage.tsx`; [decision 5](decisions/05-m7-goes-ahead-without-m4.md)) and M9
   ([scale-plan/README.md](scale-plan/README.md#interaction-with-the-other-milestones)).
4. Audit every path added to `main` since the branch was cut (mirrors, rebuild paths, and
   QuickGELU CLIP — never run the unrebased branch on a DB migrated past `f3a8d1c6b9e2`,
   [decision 17](decisions/17-clip-quickgelu-fix.md)).
5. Port its doc updates by hand (decision 4, `rating-plan/README.md`).
6. Put the rating filter and sort into `backend/services/image_filters.py` (extracted out
   of `backend/routers/images.py` in Decision 25 Step 4b).

**Learned head (§3, phases 1+)** and **DINOv3 (§5, superseded by M7)** stay deferred.

**M8 structural cleanup items that waited on M4** ([cleanup-plan/README.md](cleanup-plan/README.md),
[roadmap-archive/m8-structural-cleanup.md](roadmap-archive/m8-structural-cleanup.md)):
chunk cross-dataset batch move/copy (item 9 remainder); commit row before thumbnail in
single-image copy crop / `crop_upscale` (follow-up 15); `SelectionToolbar` dialogs into
forms (stage 5); detail page inline tools onto those forms (stage 6); split `StatsPage`
into files (stage 7); split `images.py` by section (stage 8).

## Toggle thumbnails (#48)

M11's one remaining issue ([roadmap-archive/m11-open-enhancements.md](roadmap-archive/m11-open-enhancements.md)),
waiting on the issue reporter and moved to the far backlog on 2026-12-26. Likely fix if
reopened: expose a thumbnail size setting (currently `thumbnail_size = 256` in
`backend/config.py`) plus the existing Rebuild thumbnails job; full resolution in the
gallery as an opt-in at most, since other views depend on thumbnails.
