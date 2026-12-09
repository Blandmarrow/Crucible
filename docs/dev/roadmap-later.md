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

## Face similarity

Face similarity (issue #90), researched 2026-11-13 and parked by the user. The pick is
YuNet to find faces and SFace to compare them. Both are built into OpenCV, so there is no
new dependency, and their weights are MIT and Apache-2.0. InsightFace was rejected because
its weights are for non-commercial use only. In a trial on LFW, a standard set of face
photos, SFace separated each of six people perfectly from 1,500 others. On this
dataset's anime frames it could not tell the characters apart, though YuNet still found
the faces. The plan follows style similarity's two steps: store the face vectors in a
scoring job, then run a fast pass against reference faces.
