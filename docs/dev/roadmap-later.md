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
2026-11-14. The shape found when it was reviewed: a read-only report job. The `phash` scan
(`find_duplicates_sync` in `backend/ml/technical_scorer.py`) already scales; the duplicate
flag stays per dataset and the report writes none (CLAUDE.md § Key invariants, PM-022).

## Keyboard navigation

Keyboard navigation (issue #16), taken out of M11 and parked by the user on 2026-11-14
after a scope estimate for the whole app. Today there is almost no focus ring (one
`:focus-visible` rule), about 46 clickable `div`s in 13 files that Tab cannot reach
(gallery cards hold buttons, so they need `tabIndex` and a role, not `<button>`), and about
15 window `keydown` listeners whose text-field guards are spelled four ways (one helper
exists, `frontend/src/utils/keyboard.ts`). The phases proposed: a focus ring and one shared
guard; the file browser (arrows, Enter, Backspace); the clickable `div`s; gallery grid
arrows, the risky one (clashes with the detail page's arrows, the crop nudge,
`VideoStrip`, `ComfyPage`'s capture listener, and every key needing the active-pane check);
page shortcuts and a `?` help screen. Each phase adds Playwright key tests, since none
exist.

## Send a gallery filter to the analyst chat

Proposed by the user on 2026-12-18, while chatting with the analyst. Images already reach
the chat as attachments (**Ask the analyst**, or dragging cards onto a chat pane;
`docs/dev/analyst/images.md` § Attachments), but a filter only travels the other way: the
model hands out `[[filter:N]]` chips and the user has no way to send one
(`docs/dev/analyst/refs.md`). A pasted gallery link was considered and set aside, since the
model must see numbers, never ids or paths (refs.md's opening paragraph).

The shape discussed: an **Ask the analyst** button on the gallery's filter row turns the
current filter into a `FilterSpec`, numbers it with `analyst_refs.number_filter` and
attaches it to the next message, as images are attached. The chip shows
`describe_filter`'s words, so the user sees what was sent. Two things to settle first:

- **The vocabularies differ.** `ImageFilterParams` takes 44 filters and `FilterSpec` 20.
  File size, megapixels, aspect ratio, format, the score range and `score_filters`,
  source video, the detection score, count and mask-coverage ranges, caption words, the
  license list and the label match and missing options have no `FilterSpec` field. The
  cheap start sends only the filters that fit and names the rest (or disables the button
  until they are cleared); widening `FilterSpec` also needs `describe_filter`'s words,
  `ToolFilter`'s bounds and tests for each field, and gives the model those filters too.
  Content groups never reach the chat (decision 21, batch H's ruling 16), so a filter holding one
  is refused.
- **Privacy.** A subfolder name or search text goes to the model even in a chat with file
  names withheld. The user chose to send it, as with typed text, but the chip or the
  "What gets sent" preview should say so.

A small extra raised at the same time: pasting an image link into the composer could turn
it into an attachment chip, for copying from another pane.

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

## Content groups the user chooses

Today's grouping leaves the user no choice: spherical k-means over the stored CLIP vectors,
k from the count rule, names from the captions afterwards
([content-groups.md § The algorithm](analyst/content-groups.md#the-algorithm)). The groups
follow whatever CLIP finds the largest differences, often style, colour or setting, which
need not be the axis the user cares about. H1 left this open
([content-measurement.md § What it leaves open](analyst/content-measurement.md#what-it-leaves-open)).
The ways discussed with the user on 2026-12-18, most useful first:

1. **Typed groups.** The user types the group names; each image joins the phrase whose CLIP
   text vector is nearest, through `ml/clip_text.encode_text` as look for uses it. It needs
   a "none of these" bucket (a cosine floor or margin), or every image is forced into a
   group. Seconds once vectors exist, no LLM. CLIP alone is rough (G1: a mean 67% of the
   matches in the top 20%), so the groups would be loose.
2. **Example images.** The user picks a few images per group from a gallery selection and
   the rest join the nearest group's mean vector. Often more accurate than words, since an
   image says what is meant better than a phrase does.
3. **Pick the count.** A number in place of the count rule. The easiest change, but it sets
   only how fine the split is, not what it splits on; fewer groups is untried as well.
4. **Tags or captions as the axis**, such as WD14 tags for characters on an anime set.
   Strong where the tags are good, weak where they are not.

The pick discussed: 1 and 2 together, typed names with optional example images for a group
the words miss. Both reuse what exists (the stored vectors and look for's text encode).
**Measure before building**, as H1 did for the automatic groups: Warcraft's labels can
serve as the truth, though they are partial. Ruling 16 still holds: a chosen group is
CLIP's guess, so it is shown with its thumbnails and never stated as a fact.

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
and that breaks when controls move, the shape discussed has three light pieces:

- **A short first-run workflow checklist (4–5 steps)** covering one real pass through the
  app: Import, Score, Caption, Export, ideally with an optional tiny bundled sample dataset
  so new users can try the flow before importing their own images.
- **On-demand per-feature mini-guides**, triggered from a `?` control on each page (such as
  Runs, Health, Versions, or ComfyUI) to explain that one feature in plain language or walk
  through its controls when asked.
- **Helpful empty states** across pages that have no data yet, pairing a short explanation
  with one clear starting action.

## Low-friction install (Pinokio script and portable release)

Parked by the user on 2026-12-19 as a pre-advertising follow-up to remove the current
setup barrier (Git, Python venv, CUDA PyTorch prompt, and Node 20.19+/22.12+).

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
