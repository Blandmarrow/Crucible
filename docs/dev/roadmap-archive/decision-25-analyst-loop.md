# Decision 25 — Analyst reliable replies, image sets, and wider actions

**Status: archive (landed 2026-12-25).** *Record for the Decision 25 line in the
[roadmap](../roadmap.md#landed).*

The 19-step build plan ([decision 25](../decisions/25-analyst-tool-limits-and-near-duplicates.md))
that took Analyst Chat from basic single-filter lookups to reliable multi-step tool loops,
fixed image sets, near-duplicate search, wider scoped actions, re-flagging from stored
scores, faster custom content groups, and confirmed threshold suggestions. The transient
`docs/dev/analyst-loop-plan/` folder was retired in Step 16 once every step landed.

## Build record (Steps 0–16)

- **Step 0 — Plan merged & doc splits** (2026-12-22, `3cb24e7a` & `docs/analyst-step-0-splits`):
  merged the 17-step plan (Steps 4b and 15b were added later) and split `sending.md`, `trial-runs.md`, and `actions.md`.
- **Step 1 — Trial conversations & "before" baseline** (2026-12-22, PR #291): added 5
  lazily seeded multi-step conversations (`go-on`, `near-dupes-video`, `build-a-set`,
  `look-for-combine`, `ordered-browse`), `ReplyMetrics`, and `--probe-wrapup`; proved
  `tool_choice="none"` disables tool-call parsing on Strata and LM Studio and recorded the
  38-conversation baseline (`trial-runs-2026-12.md`).
- **Step 2 — Loop reliability** (2026-12-22, PR #292): `tool_leak_guard.py` stream/history
  leak filter, trailing-`tool` wrap-up notice under `tool_choice="auto"` with single refusal
  fallback, pre-round `images_fitting_window`, per-call turn-cap enforcement, and
  `first_token_limit(cfg)` (`docs/dev/analyst/tool-loop.md`).
- **Step 3 — Memory and feedback** (2026-12-22, PR #293): migration `b7e3f1a9c4d2`, pure
  `[Tools used: ...]` digest, `[Crucible note: ...]` feedback for dropped/adjusted actions
  and unissued refs, `## Actions in this chat`, and reply-scoped `refs_ceiling`
  (`docs/dev/analyst/chat-history.md`, `docs/dev/analyst/actions.md`).
- **Step 4 — Loop limits as settings & "after" sweep** (2026-12-23, PR #294): migration
  `c4e8a2f1b9d6`, local (`12 / 10 / 16`) vs. billed (`4 / 5 / 8`) tool-loop limits in
  Settings → Analyst (`1..10,000`), dynamic `view_images` limits with 8-image upfront
  reserve, and 0/120 leaked replies across all three trial models (`trial-runs-2026-12.md`).
- **Step 4b — Image filters into a service** (2026-12-23, PR #295): extracted gallery
  filter/ordering helpers into `backend/services/image_filters.py` with 44-field HTTP
  coverage, SQL/real-DB parity checks, and `test_router_import_guard.py`
  (`docs/dev/image-filters.md`).
- **Step 5 — Better filters & "after" sweep** (2026-12-23, PR #296): `Image.filename` in
  `search`, multi-score `ToolFilter.scores`, `count_images(filter_number, filter)` narrowing,
  numbered look-for `"no"` filters, and 39-conversation sweep (`trial-runs.md`).
  *Release-notes note:* gallery `search` now matches `Image.filename` (renamed images and
  extracted video frames), so "select all" after a search can include more images than before.
- **Step 6 — Set storage and the gallery chip** (2026-12-23, PR #297): migration
  `d8f2a6c4e1b9` (`chat_image_sets`, `chat_image_set_members`), `image_set_service.py`,
  `image_set` / `image_set_part` filter keys, fixed-set Gallery chip, and `search_visual`
  numbering its full match (`docs/dev/analyst/refs.md`, `docs/dev/analyst/tool-sets.md`).
- **Step 7 — `find_near_duplicates`** (2026-12-23, PR #298): pure-NumPy CPU CLIP
  near-duplicate grouping (`near_duplicate_service.py`), default `0.96` calibrated on
  `Anime-2000s` (9,952 frames) and `test2` (804 images), chaining-drift warnings, and 3/3
  pass on `near-dupes-video` (`docs/dev/analyst/tool-sets.md`, `trial-runs.md`).
- **Step 8 — `make_set` & "after" sweep** (2026-12-23, PR #299): boolean set algebra
  (`all_of`/`any_of`/`none_of`), look-for `"not"` safeguard, midrank percentile ranking,
  deterministic shuffle, `take`/`take_percent`, `per` grouping, live-filter fast path,
  single-copy `_FILTER_SCHEMA` (`sample_captions` inline `filter` dropped), and 39/39 on
  Qwen 4 Q8 + 37/39 on Gemma 4 12B (`docs/dev/analyst/tool-sets.md`, `trial-runs.md`).
- **Step 9 — "Back to my filters"** (2026-12-24, PR #300): gallery link restoration
  (`PreviousGalleryFilters` + `activeLinkSpec` in `gallery-state-*`, PM-012-safe debounce
  seeding, reload survival; `docs/dev/gallery/state.md`).
- **Step 10 — Existing actions on any filter** (2026-12-24, PR #301): split
  `action-kinds.md` → `action-image-jobs.md`; extended `score` (6-check picker +
  conditional `aesthetic_model`), `move_to_rejects` (`ANALYST_REJECT_REASON`, never `all`),
  and `check_captions` (`needs_check` narrowing on unchecked datasets) to filter, set,
  images, and `all` scopes (`docs/dev/analyst/action-image-jobs.md`, `action-kinds.md`).
- **Step 11 — `move_to_folder`** (2026-12-24, PR #302): inline virtual subfolder move
  behind `file_names`, route-matching guards (`normalize_subfolder`, blocking `rejects/`),
  and `chat_action_changes` Undo leaving user-moved images untouched
  (`docs/dev/analyst/action-image-jobs.md`).
- **Step 12 — `recaption`** (2026-12-24, PR #303): dedicated `crucible-recaption` multi-line
  prompt block (`{previous_caption}`), prompt-taking model filter, unconditional snapshot
  asking, 5-image trial review + **Run the rest** (`docs/dev/analyst/action-kinds.md`).
- **Step 13 — Counts per group** (2026-12-24, PR #304): `filter_number` on all eleven
  `breakdown` views (`matching` of `total` per group, filtered score spreads, filtered
  duplicate groups; `docs/dev/analyst/tool-catalog.md`).
- **Step 14 — Ordered browsing** (2026-12-24, PR #305): `video_order` in
  `_apply_image_ordering`, `sort_by`/`sort_order` on `view_images`, cap-aware `list_images`,
  and 2/2 pass on `ordered-browse` (`docs/dev/analyst/tool-catalog.md`, `trial-runs.md`).
- **Step 15 — Re-flag from stored scores** (2026-12-25, PR #306): migration `e1a9c5b3d7f2`
  (`Image.flag_thresholds`, mirrored on `VersionImageState`), `reflag_service.py`, Health
  out-of-date banner and `ReflagModal` with user-toggleable snapshots (`docs/dev/quality/scoring.md`).
- **Step 15b — Faster custom content groups** (2026-12-25, PR #307): `meta`-device CLIP
  loading (`2.4 s -> 0.5 s`), device-keyed phrase LRU cache (`0.0 ms` warm), one-pass
  covering-index `_grouping_stats` (`4.1 s -> 0.27 s`), and `executemany` bulk member writes
  (`6.7 s -> 2.2 s`; `docs/dev/analyst/content-groups.md`, `content-groups-ui.md`).
- **Step 16 — Threshold suggestions, final loop limits, and plan closeout** (2026-12-25,
  `feat/analyst-step-16-thresholds-and-closeout`): `set_threshold` confirmed action with
  exact before/after count preview, global-scope warning, inline Undo, and **Re-flag this
  dataset…** (`ReflagModal`) follow-up; confirmed final loop-limit defaults (`12 / 10 / 16`
  local, `4 / 5 / 8` billed, keeping all six settings); split `chat.md` → `chat-history.md`;
  completed end-of-branch doc audit and retired `docs/dev/analyst-loop-plan/`.

## Deliberately left outside this plan

- Export, copying to another dataset, cropping, detection, and multi-step plans run from
  one confirm (several still have job bodies inside routers and need a service start
  function first).
