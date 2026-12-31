# Gallery persisted state

What `GalleryPage` remembers between visits: the `gallery-state-*` blob, the debounce rules that
protect it, the save effect and its unmount flush, **Reset filters**, the `?filter=` deep
link that replaces it on arrival, and **Back to my filters**. The sibling key
`gallery-nav-*` — the ordered id list the detail view's arrows walk — is in
`docs/dev/gallery/nav.md`. The grid itself is in the rest of the Gallery family — the hub,
`docs/dev/gallery.md`, routes from a code path to the file that owns it — and the detail view
in `docs/dev/image-detail.md`.

## What the blob holds

`GalleryPage` persists it keyed by `datasetId`:

| Key | Storage | Contents | Purpose |
|---|---|---|---|
| `gallery-state-${datasetId}` | `localStorage` | `{ page, sortIdx, captionedFilter, qualityFilter, licenseFilter, labelFilter, labelMatch, labelMissing, search, detectionLabel, scoreFilters, scrollTop, activeSubfolder, frameVideoId, contentGroupId, contentTypical, contentSort, attrClauses, attrStale, expandedPaths, linkFilter, activeLinkSpec, previousFilters, pins, defaultPinsSeen }` | Restores page/sort/filter/scroll when returning from detail view — survives browser restart. `pins` is the filter keys pinned to the row (`docs/dev/gallery/filters.md` § The filter row), read through `hydratePins`, which drops unknown keys and turns on any `DEFAULT_PINS` entry (`["content"]`) not yet in `defaultPinsSeen` once until explicitly unpinned. `expandedPaths` is the subfolder tree's open branches, a `Set<string>` stored as `string[]` (see `docs/dev/gallery/subfolders.md` § Gallery subfolder sidebar). `attrClauses` (`AttrFilterClause[]`) and `attrStale` (`boolean | null`) hold the dataset attribute popover's state, re-validated on read by `sanitizeAttrClauses` (via `parseAttrFilter`) and `sanitizeAttrStale`, and bounds-checked during render once `datasetAxesData` loads for the active `datasetId` (dropping deleted axes, stripping pruned value keys and empty value-requiring clauses, clearing `attrStale` when zero axes remain, and resetting `page` / dropping scroll restore only when something is pruned — mirroring `labelFilter`). `scoreFilters` is the chip array **as the component holds it** — `{field, min, max}` with *string* bounds, where `""` means "no bound" and is not `0` — never the `score_filters` request param, which has already parsed those to numbers and collapsed that distinction; it is re-validated on read by `sanitizeScoreFilters` in `frontend/src/utils/galleryState.ts` (see `docs/dev/gallery/filters.md` § Gallery filters). `linkFilter` is a deep link's chip (§ The `?filter=` deep link), `null` when there is none, re-validated on read by `sanitizeFilterLink`. `activeLinkSpec` is the full `FilterSpec` of the last applied `?filter=` link, re-validated on read by `sanitizeFilterSpec` and cleared to `null` once nothing the link set remains active, on restore, or on reset (§ Back to my filters). `previousFilters` is the pre-link filter snapshot saved when a `?filter=` link replaces active user filters (§ Back to my filters), re-validated on read by `sanitizePreviousFilters`, `null` when none is waiting. `captionedFilter` is `true`/`false`, `"all"` for a remembered "any caption", or `null`: only `null` falls back to the Settings default caption filter. Writing `null` for "all" let the default replace a deliberate choice, and emptied a deep link's grid on the way back from the detail view. **`"all"` is written only when the Settings default is not "any"**; with the default at "any" the two mean the same and `null` is written, because `main`'s reader (before M12) passes any non-null value through as the filter, and reads a blob this branch wrote after a rollback or from a second install on the same browser origin. What is left of that exposure is a non-"any" default together with such a read. The cost on this side: "any" remembered under an "any" default is replaced if the default is changed later |

**The blob is read only in `useState` initializers, so only a remount re-seeds it** — which for the one gesture that changes `datasetId` under a live page (a pane's dataset `<select>`) is guaranteed by `PageRenderer`'s `key={view.datasetId}`; see `docs/dev/panes-routing.md` § A pane's dataset is part of a page's identity.

## The debounce rules

**A debounced input effect on this page must bail when its input already equals the committed value.** The search box and the detection-label box each debounce into a committed state (`searchInput` → `search`, `detectionLabelInput` → `detectionLabel`) and then call `setPage(1)` + `dropScrollRestore()` (the shared suppressor — every filter change lands at the top of the new list; see `docs/dev/video/ui.md` § Frame lineage and the gallery deep link). Written as a plain `useEffect` on `[searchInput]` alone, that timer also fires **once on mount** — 350ms after the user comes back from the detail view — and resets `page` to 1, discarding the page just restored from `gallery-state-*`; the save effect below then writes `page: 1` back, so the loss is permanent rather than a flicker. The guard is an equality check at the top of each effect (`if (searchInput === search) return;`, with the committed value in the dependency array), which also covers typing a query and deleting it again before the timer: nothing changed, so nothing should move. `frontend/e2e/gallery-restore.spec.ts` is the regression test — two cases, each asserting the restored page **one second after** Back, not just on arrival, because the broken version restores correctly and then throws it away. See PM-012 in `docs/dev/postmortems.md`.

**The restore side of that same rule: a restored committed value must seed its `*Input` mirror.** Both halves of each pair take one restored value (`const restoredSearch = typeof saved?.search === "string" ? saved.search : ""`, passed to both `useState`s), because the guard above is an *equality* check — seeding `search` alone leaves the pair unequal, which is precisely the state that makes the mount timer fire. So persisting one of these filters without seeding its draft input does not merely fail to fix the round trip; it re-creates PM-012. The same pairing applies to every writer: **Reset filters**, **Clear all**, the Objects chip's × and the inputs' × buttons clear both halves synchronously, or 350 ms later the debounce re-commits the value that was just cleared. Only the **committed** values are persisted, never the drafts — a persisted draft would force the restore to choose between applying a filter the user never committed and seeding the pair unequally; the accepted consequence is that keystrokes typed inside the 350 ms before clicking a tile are still lost. The two hard-coded `350`s are deliberately not `PERSIST_DEBOUNCE_MS`: input-commit latency and the blob-write window happen to share a value, and coupling them would let a future persist-window change silently retune typing.

## The save effect and the unmount flush

The main save effect is a 350ms-debounced write on `[datasetId, page, sortIdx, captionedFilter, qualityFilter, licenseFilter, labelFilter, labelMatch, labelMissing, search, detectionLabel, scoreFilters, activeSubfolder, frameVideoId, contentGroupId, contentTypical, contentSort, attrClauses, attrStale, expandedPaths, linkFilter, activeLinkSpec, previousFilters, pins]` changes (to `localStorage`), through `writeSavedState`, the blob's one writer (the unmount flush, Reset, link consume, and "Back to my filters" restore/dismiss use it too). **That array is not optional bookkeeping**: `applyScoreFilter` calls `resetPage()`, a no-op on `page` when it is already 1, so adding the first score chip moves no *other* dep — without `scoreFilters` listed, the write is only ever scheduled by some unrelated later change or by the unmount flush, and a browser reload (this page has no `pagehide` listener) drops it.

A separate unmount-only effect rewrites the **whole** key from a live-state ref plus `scrollTop: lastScrollTopRef.current`, which is tracked continuously via `GalleryGrid`'s `onScroll` callback (seeded from `saved?.scrollTop ?? 0` and kept in sync by `dropScrollRestore` and the scroll-restore effect) so React 19's pre-cleanup ref detachment and StrictMode double-mount never clobber `scrollTop` to `0`. `writeSavedState` does not read or merge the existing entry, so a field missing from its literal is silently dropped on every write, not preserved; `GalleryViewState` types the writer's input, so a field missing from `liveStateRef` or the debounced save's object is a compile error instead. Kept separate because `scrollTop` changes on every scroll event with no tracked state, and debouncing it into the main effect would thrash localStorage. This pair is deliberately **not** on `useDebouncedPersist`: that hook's `value` is computed during render, while `scrollTop` is read from `lastScrollTopRef` at flush time. See `docs/dev/persistence.md` (§ Three persistence shapes) — this effect is the prior art the hook generalized from.

## Reset filters

**Reset filters button**: since the M12 review pass, **Reset sort and filters** in the Filters panel's footer (`docs/dev/gallery/filters.md` § The filter row). Follows the per-page "Reset to defaults" pattern — see Persistent page state in `docs/dev/persistence.md`.

- **What it resets.** `handleResetFilters` delegates to `applyViewState(buildResetGalleryState(expandedPaths, pins))`, resetting `page`, `sortIdx`, `captionedFilter`, `qualityFilter`, `licenseFilter`, `labelFilter`/`labelMatch`/`labelMissing`, `search`/`searchInput`, `detectionLabel`/`detectionLabelInput`, `scoreFilters`, `activeSubfolder`, `frameVideoId`, `contentGroupId`/`contentTypical`/`contentSort`, `attrClauses`/`attrStale`, `linkFilter`, `activeLinkSpec` and `previousFilters` to their Settings-configured defaults (`licenseFilter`, `contentGroupId`, and `attrClauses`/`attrStale` have no setting — they reset to "no filter", and `contentSort` resets to `"most"`); `applyViewState` calls `dropScrollRestore()` to skip the restore, syncs `prevSortIdxRef.current = s.sortIdx` so resetting to a Custom-order default never initializes `sort_order` against outgoing tiles, and additionally zeroes `scrollTop` on the spot, because a direct gesture wants feedback now rather than when the new page renders.
- **What it leaves alone.** `expandedPaths` and `pins` ride in the same blob and are deliberately left alone — the subfolder tree's open branches and the row's pins are layout, not filters. The score form's drafts `showAddScore`/`draftField`/`draftMin`/`draftMax` are left alone for the mirror-image reason, being form state rather than a filter.
- **It writes the cleared blob at once, never removes it.** `buildResetGalleryState(expandedPaths, pins)` (in `frontend/src/utils/galleryState.ts`) builds the reset state as one `GalleryViewState` carrying the live `expandedPaths` and `pins`; `applyViewState` writes it immediately with `writeSavedState` and a zero `scrollTop`, then sets each piece of state from it via `applyControls`. It used to `removeItem` the key and leave the debounced save to write it back 350 ms later; a reload inside that window found no blob at all and lost the pins and the open branches with the filters. `frontend/e2e/gallery-filter-row.spec.ts` reloads straight after Reset to cover it.
- **A filter this handler forgets is worse than unreset once it is persisted**: the debounced write puts it straight back 350 ms later, so Reset visibly undoes itself. The last three were exactly that oversight while they were still unpersisted, when the omission was merely cosmetic. `frontend/e2e/gallery-restore.spec.ts` guards it by asserting the cleared state twice — immediately and a debounce window later — alongside a case for the search box's × (which clears both halves of its pair synchronously, bypassing the debounce rather than racing it).

## The `?filter=` deep link

`?filter=<encoded>` opens the gallery on "the images this filter selects" (M12): today a
Health finding's **Open in gallery**, later the analyst's buttons. `utils/filterLink.ts`
encodes a `FilterLink`, `{label, spec}`, where `spec` is a `FilterSpec` (the closed subset of
`GET /images/` params a finding carries, `docs/dev/analyst/health.md`), as base64url JSON.
Inside a pane it rides on `PaneView.filter` instead, with the same pane-wins-outright rule as
`subfolder` (`usePaneGalleryFilter` in `hooks/usePaneDatasetId.ts`).

**Validated whole.** `sanitizeFilterLink` checks every key against `FILTER_SPEC_KINDS` (own
keys only, so `__proto__` finds nothing) and its value: booleans, bounded integers, finite
numbers, and for `quality_flag` and `score_field` the backend's own allowlists, since a value
outside them is a 400 that would leave the grid empty with the chip still on. One bad key
rejects the whole link, since an ignored key would show more images than the link promised. A
rejected link changes nothing and says so in a toast: the first `FilterSpec` key a later build
adds is exactly such a link. The same validator reads `linkFilter` back from the blob with
`asChip`, which also refuses a key a toolbar control owns, since the chip is spread last and
would override the control silently.

**Content groups use the first-class control (Decision 22).** `content_group` and
`content_typical` are in `CONTROL_KEYS`, so `?filter=` links from Health's **Show in gallery**
populate `contentGroupId`/`contentTypical` and default `contentSort` (`"least"` when
`content_typical === "least"`, otherwise `"most"`) rather than leaving a separate
`linkFilter` chip (`docs/dev/analyst/content-groups-ui.md`). Content Group controls, section
badges, and unpinned chips carry `.clip-est-dashed` and `CLIP est.` labeling to distinguish
probabilistic CLIP estimates from structured attributes. When `content` is unpinned and
active, the filter row renders its `FilterChip` alongside an inline **Typical** select
(while group-rank sorting stays in the main **Sort** dropdown); when a regroup elsewhere replaces the stored group id, the render-phase bounds check
against `contentGroupsApi.summary` clears it and shows a toast.

**Inline Toolbar Set Pill (`SetScopePill.tsx`), attribute chips, and PageGuide legend:** When
`linkFilter` targets a fixed `image_set`, `GalleryPage` renders `components/gallery/SetScopePill.tsx`
(`.gallery-set-pill`, preserving `data-testid="link-filter"`, `data-set="true"`, and
`data-set-gone` with zero vertical grid shift). Clicking the pill opens an anchored `usePopover`
`role="dialog"` popover (`data-testid="image-set-popover"`) backed by
`GET /api/v1/datasets/{id}/image-sets/{set_id}`, which now returns live
`part_counts: dict[str, int]` (`backend/schemas/chat.py::ImageSetInfoOut`,
`backend/routers/chats.py::get_image_set_info`): it switches **Keep / Runner-ups**
(`quota_set`) or **Keep / Extra copies** (`near_duplicates`) with live counts, and houses
**Export this Set**, **Save as Label**, **Back to my filters** (when `previousFilters` is
set), and **Exit Set**. On datasets with axes (`axes.length > 0`), each active `attrClauses`
entry also renders a removable `FilterChip` (`data-testid="attr-filter-chip-${axis}"`), and
when `datasetAxesData.stale_image_count > 0 || attrStale === true` the row adds a conditional
amber `Stale (N)` toggle chip (`data-testid="gallery-attr-stale-chip"`, staying visible at
`Stale (0)` while active so it can be toggled off directly). Gallery's `? PageGuide`
(`constants/pageGuides.ts` + `components/common/PageGuide.tsx`) includes a 5-primitive
**How organization works** legend (`data-testid="page-guide-legend"`).

**Applied once, during render, as a replacement.** Like `subfolder` and `source_video_id`, it is
applied in a render-phase block guarded by the last applied value, so the previous view's images
are never fetched first. Unlike them it clears every other filter (captions, flags, licence,
labels, search, detection label, score chips, subfolder, source video, content group, attributes), because a finding
promised exactly its images. Keys a toolbar control can show go into that control: `captioned`,
`search`, `quality_flag` (always one of the select's flags, by the validator),
`license_missing: true`, `attr_filter` (parsed via `parseAttrFilter` into `attrClauses`), and
`attr_stale` (into `attrStale`) — both attribute keys are in `CONTROL_KEYS` and `LINK_CONTROL_KEYS`
so they populate the Attributes popover directly and are restored or cleared cleanly by **Back to my filters**. The
rest (`in_rejects: false`, which a flag finding's link carries, among them) stay as `linkFilter`, one removable chip in the toolbar, **spread last into
`filterParams`**, so the grid, the count, select-all and the `writeNavContext` arrows describe
the same set. Last, because a control's `undefined` would otherwise erase a link key. The apply block
keeps the two sets apart with one exception: a link may carry `license_missing: false`,
which the block leaves in the chip. So the License control's `license_missing: true` is
spread after the chip, and wins. Nothing writes that `false` today. **Reset filters** clears
the chip too.

**Subfolder, labels and the detection class.** Three more keys, added for the analyst chat's
links. `subfolder` goes into `activeSubfolder` (sent to `GET /images/` as it is: `""` is the top-level folder only, since
`sql_subtree` matches `subfolder == ""`, and a non-empty value is that folder and everything
below it, exact and case-sensitive; a value with a `..` segment or a leading `/` or `\\` is refused,
since it becomes a path filter). It does not touch `appliedSubfolder`, so the pane's
`linkedSubfolder` machinery is left alone, and the sidebar owns the folder afterwards. A link
with no `subfolder` still clears it. `label_filter` goes into `labelFilter` with `labelMatch`
"any"; its kind, `labelIds`, is a string that parses (`parseLabelIds`) as a JSON array of 1 to
50 non-empty strings of at most 64 characters, the wire form `GET /images/` takes, and anything
else rejects the whole link. **A link whose labels have all been deleted is refused too**
(`usableLink`), with the labels known when it arrives: the bounds check that drops a deleted
id from `labelFilter` would otherwise leave no label filter at all and show every image, the
opposite of what the link promised (the review of 2026-12-11). When the labels load only
after the link applied, that bounds check toasts as it empties the filter. Both are in
`CONTROL_KEYS`, so a chip restored from the blob never carries them. `detection_label_exact` is a plain `str` that rides the chip like the other
leftovers, spread into `filterParams`.

**Then consumed.** `subfolder` and `source_video_id` stay in the URL harmlessly, since applying
them again is idempotent. This link resets every filter, so left in place it would be applied
again on the next mount (back from the detail view) over what the user has since chosen. An
effect therefore flushes `writeSavedState(datasetId, liveStateRef.current, 0)` (when the link
was valid, so an immediate reload cannot lose the link or `previousFilters` inside the 350 ms
debounce window) and strips the link with `setSearchParams(..., {replace: true})` (no history
entry), or clears `PaneView.filter`. A consumed link reads `undefined`, which resets the
applied value, so the same finding opened again later applies again. `frontend/e2e/health.spec.ts`
covers the chip, its removal, the strip surviving a reload, a malformed link, and the subfolder
and label links (a bad `label_filter` is refused with the toast).

### Back to my filters

Because every `?filter=` link replaces the gallery's current filters (Decision 25 Step 9),
applying a valid link captures the user's pre-link filter state (`PreviousGalleryFilters`: every
filter field plus `page`, `sortIdx`, and any prior `linkFilter`, excluding layout
`expandedPaths` and `pins`) into `previousFilters` when the current view belongs to the user
and at least one filter is active (`hasAnyFilter`).

To tell a user's own filters from a previous link's view — including control-only links such as
`{captioned: false}` that render no chip — the blob also persists `activeLinkSpec` (the last
applied link's full `FilterSpec`, validated via `sanitizeFilterSpec`). `isLinkSpecStillActive`
compares `activeLinkSpec`'s keys against the current controls and `linkFilter` chip:

- **Still on a link's view** (at least one constraint from `activeLinkSpec` is still in force,
  even if the user narrowed it with extra filters): the next `?filter=` link leaves
  `previousFilters` untouched. Opening consecutive links from an unfiltered gallery therefore
  saves nothing (no spurious button), and clicking several links in a row after a real user
  filter still returns to the user's original filters.
- **Back to the user's own view** (once nothing `activeLinkSpec` set remains in force, for
  example after removing its chip and clearing any link-set controls): `activeLinkSpec` clears
  to `null` during render so later manual edits are not mistaken for the old link. When the next
  link arrives, active filters replace `previousFilters` with the newer snapshot; if no filter
  is active, any older `previousFilters` save is kept so nothing is lost.

When `previousFilters` is set on a live fixed image set (`linkFilter` targeting an
`image_set`), **Back to my filters** renders inside `SetScopePill`'s **Set Scope Popover**
(with no separate **×** dismiss button there); on all other links, the filter row renders
**Back to my filters** beside the `linkFilter` chip (and in the same slot for control-only
links that render no chip), alongside a small **×** dismiss button. Narrowing a link's results
keeps the saved filters intact; they clear only when restored, dismissed, or cleared by
**Reset sort and filters**. Subfolder
renames (`repathSubfolderMutation`, which also rewrites `activeLinkSpec.subfolder`), deletes
(`deleteSubfolderMutation`), and cross-dataset moves (`moveSubfolderToDatasetMutation`, matching
exact level `prev.activeSubfolder === moved` to match `batchMoveDataset`'s one-level contract)
update or prune `previousFilters.activeSubfolder` in place; deleted labels, source videos, or
replaced content groups are caught by the existing render-phase bounds checks on restore.

`handleRestorePreviousFilters` passes `buildRestoredGalleryState(previousFilters, expandedPaths, pins)` (with `previousFilters: null`, `activeLinkSpec: null`, and live `expandedPaths`/`pins`) into the same `applyViewState` helper, which writes the restored `GalleryViewState` immediately through `writeSavedState`, syncs `prevSortIdxRef.current = s.sortIdx` before `setSortIdx` so restoring into **Custom order** never triggers the custom-order initializer against the outgoing link's tiles in `imagesRef`, and seeds **both halves** of each debounced text filter synchronously (`search`/`searchInput` and `detectionLabel`/`detectionLabelInput`) via `applyControls` so PM-012 cannot reset `page` 350 ms later. Inside the serialized snapshot, `captionedFilter` is always
written as `boolean | "all"` (never `null`) so restoring "All images" never falls back to a
non-"any" Settings default. `frontend/e2e/gallery-restore.spec.ts` covers full restore with
`page` + `search` + `subfolder` across reloads and the debounce window, control-only and
consecutive links (both filtered and unfiltered), narrowing guard, replacing vs. keeping saves
after clearing, Custom order restore without `sort_order` writes, cross-dataset subfolder move
pruning, and dismissal.

The render-phase block calls `dropScrollRestore`, which reads a ref during render, like the two
deep-link blocks above it; `react-hooks` lint reports all three (the lint backlog, which never
blocks CI).
