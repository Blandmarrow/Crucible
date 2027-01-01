# Frontend storage keys

This file is the registry of every statically named `localStorage`/`sessionStorage` key the frontend uses, declared in `frontend/src/constants/storage.ts`: one table row per key (its storage, value shape, owner and why it is browser-side), the five documented component-local exceptions, `getGalleryPageSize()` and the rule for adding a key. The `loadPersisted`/`useDebouncedPersist` helpers, the three persistence shapes and the workflow/filters page-state pattern are in `docs/dev/persistence.md`. The other shared `constants/` modules are in `docs/dev/frontend/constants.md`, the stores that read these keys are in `docs/dev/frontend/core.md`, and user-written data that follows the install rather than the browser is in `docs/dev/app-stored-data.md`.

## `constants/storage.ts` — the key registry

Every *statically named* storage key is declared here rather than inline in a component. One row per key; the five documented exceptions are listed below the table.

| Key | Storage & value | Read / written by | Notes |
|---|---|---|---|
| `CONFIRM_DEFAULT_KEY` | `localStorage`, `"cancel" \| "confirm"` | `ConfirmDialog` (reads on mount), `SettingsPage` (reads/writes on toggle) | The user's delete-confirmation default-button preference |
| `THEME_KEY` | `localStorage` (`"crucible-theme"`), `"dark" \| "light" \| "system"`; absent means dark | Read before first paint by the inline script in `frontend/index.html` and by `scripts/splash.html`, both of which spell the literal themselves; read and written by `utils/theme.ts`, which `SettingsPage` calls | The Appearance choice (`docs/dev/styling.md` § Two themes). Per-browser UI state, not something the user wrote, so it stays out of `/app-data`, and a server round trip could not land before first paint anyway. A dev and a production install on the same `localhost:8000` share one origin and so share this choice |
| `ONBOARDING_DISMISSED_KEY` | `localStorage` (`"onboarding-checklist-dismissed"`), `"true"` when dismissed | Read and written via `utils/onboarding.ts` by `DatasetsPage` | Whether the first-run workflow checklist (`GettingStartedCard`) was dismissed in this browser |
| `ONBOARDING_DONE_STEPS_KEY` | `localStorage` (`"onboarding-done-steps"`), JSON `string[]` | Read and written via `utils/onboarding.ts` by `DatasetsPage`, `QualityPage`, and `ExportPage` | Records completed checklist steps that have no `Dataset` summary counter (`"score"`, `"export"`) or manual toggles |
| `BRANCH_SNAPSHOT_KEY` | `localStorage`, `"ask" \| "auto"` | Read by `BranchSelector` before checkout and branch creation; written by `SettingsPage` | Branch/checkout snapshot behavior |
| `VERSIONS_BRANCH_KEY` | `sessionStorage` prefix (`"versions-branch"`); append `-${datasetId}` | Written by `VersionsPage.handleBranchSelect` and `SidebarVersionPanel`'s `onSelect` after checkout; read by `VersionsPage` on mount | Last-browsed branch on `VersionsPage` |
| `VIDEO_STRIP_COLLAPSED_KEY` | `localStorage` prefix (`"gallery-videos-collapsed"`); append `-${datasetId}` via `datasetScopedKey()` | Read and written by `components/gallery/VideoStrip.tsx` | Whether the gallery's video strip is collapsed, per dataset (see `docs/dev/video/ui.md`) |
| `COMFY_BLUEPRINT_SECTIONS_KEY` | `localStorage` prefix (`"comfy-blueprint-sections"`); append `-${planId}`. JSON `{axes, variations, scenarios}` of booleans, all open by default | `BlueprintPanel` (`loadPersisted` at init, `savePersisted` on each toggle, synchronous); `ComfyPage` clears it when the plan is deleted | Which Blueprint editor sections are open, per plan. Browser-side on purpose: it is per-viewer UI state, not something the user wrote (see `docs/dev/comfyui/blueprint-tab.md` § The layout) |
| `COMFY_LIBRARY_VIEW_KEY` | `localStorage` key (`"comfy-library-view"`), global. JSON `{closed}` of category paths | `ComfyLibraryPanel` (`loadPersisted` at init, `savePersisted` on each toggle and when a category rename or move re-points a closed path) | Which categories are collapsed in the ComfyUI page's library panel. Global like the library itself, not per dataset. Stored as *closed* paths so a new category is open (see `docs/dev/comfyui/library-dnd.md` § The library panel) |
| `COMFY_ROWS_VIEW_KEY` | `localStorage` prefix (`"comfy-rows-view"`); append `-${planId}`. JSON `{closedFolders, closedGroups}` of paths | `usePlanRowsView` in `components/comfy/rowsView.ts` (loads on a plan switch, saves on each toggle and on a folder rename's `repath`); `ComfyPage` clears it when the plan is deleted | Which folders are collapsed in the Rows tab's folder tree and as group headers in its table, per plan. Stored as *closed* paths so a folder nobody touched is open (see `docs/dev/comfyui/rows-tab.md` § Persistence) |
| `OTHER_CAPTIONS_KEY` | `localStorage` key (`"detail-other-captions"`), global. JSON `{open, by}`; closed on Shared tags by default | `OtherCaptionsPanel` (`loadPersisted` at init, `savePersisted` on each toggle and mode switch, synchronous) | Whether the detail page's *Other captions* section is open, and on which mode. Global, not per dataset: it is how the user likes the panel, not a fact about one dataset (see `docs/dev/captioning/editor.md` § Other captions panel) |
| `COMPARE_PREFS_KEY` | `localStorage` key (`"compare-prefs"`), global. JSON `{mode, abHow, matchPixels, pixelated, gridColumns, sheet}`; Side by side, Swipe, both toggles off, Auto columns and a 256 px dark PNG sheet by default | `ComparePage` (`loadPersisted` at init, `savePersisted` on each change, synchronous) | The Compare page's last mode (Side by side or A/B; Grid is never stored, since it is what a set of more than four opens in), how A/B shows B, its two view toggles, the grid's columns and the export dialog's options. Global, not per dataset: a comparison spans datasets, and how to draw panes is a habit, not a fact about the images (see `docs/dev/gallery/compare-viewer.md` § The pane, and `docs/dev/gallery/contact-sheet.md` for why Grid is never stored) |
| `GALLERY_PAGE_SIZE_KEY` | `localStorage`, `25 \| 50 \| 100 \| 200` | `GalleryPage`, `ImageDetailPage` (prefetch limit and end-of-page detection), `SettingsPage` | Images per page; read via `getGalleryPageSize()` (below) |
| `SUBFOLDER_RENAME_KEY` | `localStorage`, `"on" \| "off"` | Read by `SelectionToolbar` at mutation time; written by `SettingsPage` | Subfolder auto-rename preference |
| `GALLERY_CHECKBOX_SIZE_KEY` | `localStorage`, px | **Never read or written directly by a component** — owned by `uiPrefsStore`, which hydrates via `getGalleryCheckboxSize()` and writes back on set | Gallery selection-checkbox edge length. `clampGalleryCheckboxSize(v)` bounds it to `GALLERY_CHECKBOX_SIZE_MIN`/`MAX` (14/32) on both read and write, so a hand-edited entry can't produce a checkbox that covers the thumbnail; `GALLERY_CHECKBOX_SIZE_DEFAULT` is 18 |
| `GALLERY_LICENSE_BADGE_KEY` | `localStorage`, `"true" \| "false"`, **off** by default | Also owned by `uiPrefsStore` (`getGalleryLicenseBadge()`), never read directly by a component | Per-card license badge. Store ownership is what keeps a Settings pane and a gallery pane open side by side in step |
| `GALLERY_STYLE_METER_KEY` | `localStorage`, `"true" \| "false"`, **on** by default | Also owned by `uiPrefsStore` (`getGalleryStyleMeter()`), never read directly by a component | Per-card style-match percentile meter. On by default, so the getter reads `!== "false"` and not `=== "true"` — the absent key must mean on, the `CAPTION_DEFAULT_STRIP_REFS_KEY` precedent. It also gates `useStyleDistribution`'s `enabled`, so switching it off stops the request, not just the render |
| `GALLERY_CARD_ATTRIBUTES_KEY` | `localStorage`, `"true" \| "false"`, **on** by default | Owned by `uiPrefsStore` (`getGalleryCardAttributes()`), toggled in `SettingsPage` → Gallery, read by `ImageCard` | Controls the per-card compact 1-line `.attr-tag` summary on datasets with attribute axes (hidden on 0-axis datasets); store-backed so open gallery panes follow Settings immediately |
| `SIDEBAR_SHOW_BOORU_KEY` | `localStorage`, `"true" \| "false"`, **on** by default | Also owned by `uiPrefsStore` (`getSidebarShowBooru()`), toggled in `SettingsPage` → UI Behavior, read by `Sidebar` | Controls whether the pinned bottom Utility Dock shows 4 slots (`Booru · Files · Logs · Settings`) or collapses to 3 (`Files · Logs · Settings`) |
| `SIDEBAR_AUTOMATE_COLLAPSED_KEY` | `localStorage`, `"true" \| "false"`, expanded by default | Read and written by `frontend/src/hooks/useSidebarData.ts` (`getSidebarAutomateCollapsed()`) | Whether the Dataset sidebar's `Automate` group (`ComfyUI`, `Runs`) is collapsed |
| `RECENT_DATASETS_KEY` | `localStorage`, JSON `string[]` (up to 6 dataset IDs) | Read and written by `frontend/src/hooks/useSidebarData.ts` (`getRecentDatasetIds()` / `recordRecentDatasetId()`) | MRU-opened dataset IDs powering the Global sidebar's `Recent datasets` quick-jump list (pruned against live datasets and filled up to 6 from most recently updated) |
| `LABEL_HOTKEYS_KEY` | `localStorage`, `"true" \| "false"`, **on** by default | Also owned by `uiPrefsStore` (`getLabelHotkeysEnabled()`), never read directly by a component | Whether single-key label hotkeys are live in the image detail view. On by default, so the getter reads `!== "false"` — the `GALLERY_STYLE_METER_KEY` precedent. In the store rather than read at render time so toggling it in Settings reaches an already-mounted detail pane in split view. See `docs/dev/labels/ui.md` § Hotkeys |
| `SYNONYMS_ENABLED_KEY` | `localStorage`, `"true" \| "false"`, **off** by default | Also owned by `uiPrefsStore` (`getSynonymsEnabled()`), never read directly by a component | Whether selecting a word in the caption editor opens the synonym card (#52). Off by default because turning it on downloads the dictionary. In the store so a detail pane already open in split view follows Settings. The dictionary itself is server-wide; see `docs/dev/captioning/dictionary.md` |
| `GALLERY_DEFAULT_SORT_KEY` | `localStorage`, sort index | Read at `GalleryPage` init time via `getGalleryDefaultSort()` | Gallery default |
| `GALLERY_DEFAULT_CAPTION_KEY` | `localStorage`, `"all" \| "captioned" \| "uncaptioned"` | Read at `GalleryPage` init time via `getGalleryDefaultCaptionFilter()` | Gallery default |
| `GALLERY_DEFAULT_QUALITY_KEY` | `localStorage`, flag key or `""` | Read at `GalleryPage` init time via `getGalleryDefaultQualityFilter()` | Gallery default |
| `CAPTION_DEFAULT_MODEL_KEY`, `CAPTION_DEFAULT_STYLE_KEY`, `CAPTION_DEFAULT_SCOPE_KEY`, `CAPTION_DEFAULT_DELIMITER_KEY`, `CAPTION_DEFAULT_STRIP_REFS_KEY`, `CAPTION_DEFAULT_RENAME_KEY`, `CAPTION_DEFAULT_SAVE_BACKUP_KEY` | `localStorage` | Read at `CaptioningPage` init time | Captioning defaults; serve as first-run fallbacks (see `docs/dev/persistence.md` § Persistent page state pattern) |
| `CAPTION_CHECK_CHOICE_KEY` | `localStorage` key (`"caption-check-choice"`), global. JSON `{providerId, model}` | `useCheckChoice` (`loadPersisted` at init, `savePersisted` on each pick, synchronous), used by `CheckCaptionsMode`, `CheckCaptionsDialog` and `CaptionCheckButton` | The caption check's last provider and model. Per browser, like the captioning defaults, not on the server: it is which model this machine reaches, and a provider no longer offered falls to the first (see `docs/dev/analyst/caption-check-panel.md` § The panel) |
| `CAPTION_CHECK_SCOPE_KEY` | `localStorage` key (`"caption-check-scope"`), global. `"needs" \| "selected" \| "no" \| "all"`, `"needs"` when absent or unknown | `CheckCaptionsMode` (read at init, written on each pick) | The Captioning page's Check mode "Which images" option (`docs/dev/analyst/caption-check-panel.md` § The panel) |
| `CAPTIONING_MODE_KEY` | `localStorage` key (`"captioning-mode"`), global. `"write" \| "check"`, Write when absent | `CaptioningPage` (read at init, written on each switch, and synced live via `CAPTIONING_MODE_EVENT`); `CaptionCheckButton` and `useFindingActions` write it through `utils/captioningIntent.ts` (`requestCaptioningOpen`) before opening the page | Which mode the Captioning page opens in (`docs/dev/captioning/execution.md` § The page's two modes) |
| `CAPTIONING_SECTIONS_KEY` | `localStorage` key (`"captioning-sections"`), global. JSON `{[section]: boolean}`; a section it does not name takes `FOLD_DEFAULTS` in `CaptioningPage.tsx` | `hooks/useFoldState.ts` (read at init, written on each toggle, synchronous) | Which of the Captioning page's fold sections are open, both modes in one blob |
| `PANE_LAYOUT_KEY` | `localStorage` (`"pane-layout"`), JSON `{v, enabled, layout, activePaneId}` | `paneStore`, read when the store is created and written 250 ms after each change | Split view and its panes, restored on reload. One-shot deep-link fields are left out and a tree that fails its check is dropped (`docs/dev/panes-routing.md` § The layout survives a reload) |
| `EXPORT_WORKFLOW_KEY`, `QUALITY_WORKFLOW_KEY`, `BULK_EDIT_WORKFLOW_KEY`, `TAG_CONSOLIDATE_WORKFLOW_KEY`, `DATASETS_UI_KEY` | `localStorage`, JSON blob | Their owning page | Global "workflow" blobs — one value shared across all datasets. `DATASETS_UI_KEY` holds DatasetsPage collapse / density / rail selection (see `docs/dev/datasets-page.md`) |
| `CAPTIONING_FILTERS_PREFIX`, `EXPORT_FILTERS_PREFIX`, `QUALITY_FILTERS_PREFIX`, `BULK_EDIT_FILTERS_PREFIX`, `STATS_FILTERS_PREFIX` | `localStorage` prefix, JSON blob; append `-${datasetId}` via `datasetScopedKey()` | Their owning page | Per-dataset "filters" blobs |
| `COMFY_PAGE_STATE_PREFIX` | `localStorage` prefix (`"comfy-page"`); append `-${datasetId}` via `datasetScopedKey()`. JSON `{planId, section, libOpen, libTab}` | `ComfyPage` (loaded at init and on a pane's dataset switch; saved whenever the shown plan, the tab or the library panel changes) | The ComfyUI page's last plan and tab, and whether the library panel is open on which tab (M6 §8c), per dataset. The plan id is checked against the plan list before use, so a deleted plan falls back to the first (see `docs/dev/comfyui/page.md` § Frontend) |

**Component-local keys — the five sanctioned exceptions.** The first four are storage owned
end-to-end by one component and read nowhere else, so a registry row would buy nothing; three
of those have a key computed per entity, which is why it cannot be a static constant, while
`STATS_VIS_KEY` is exempt for the other reason — its key *is* static, and single-owner locality
is what earns it the exemption. The last is an exception to the single-owner rule itself,
because a hand-off needs two ends:

- `` `comfy-genprompts-job-${planId}` `` (`components/comfy/GeneratePromptsModal.tsx`) — the
  re-attachable job id, keyed by plan. See `docs/dev/comfyui/prompts.md`.
- `` `video-extract-job-${videoId}` `` (`hooks/useVideoExtractJobs.ts`, via the exported
  `videoExtractJobKey`) — the re-attachable `video_extract` job id, keyed by video because a
  batch runs one job per video. It is what lets `VideoDetailPage` show a live bar for its own
  video with no modal open, and what survives a reload. Read by the hook's **recovery**
  effect, which is declared before its persist effect so the stored id is seen before the
  write can clear it. Retired with `clearPersisted` — never rewritten as `{jobId: null}`,
  which reads the same to every consumer but leaves one dead entry per video ever extracted —
  at all four sites: the persist effect when the live job id becomes `null`, the recovery
  effect when the fetched job is already terminal, that same effect's `.catch` on a 404, and
  deleting the video.
  Pass 2's re-extract dialog deliberately has **no** counterpart key: it emits per frame, so it
  re-attaches by adopting live jobs from `jobStore` instead. See
  `docs/dev/video/extract-ui.md` and `docs/dev/video/reextract-ui.md`.
- `STATS_VIS_KEY` (`"stats-visibility-v1"`, `pages/StatsPage.tsx`) — owned end-to-end by the
  `useStatsVisibility` hook and never read elsewhere. See `docs/dev/statistics.md`.
- `` `stats-hist-edges-{metric}-${datasetId}` `` (`pages/StatsPage.tsx`) — one per editable
  histogram, thirteen of them, passed to `HistPanel` as a `storageKey` and read/written there
  with raw `localStorage` calls. Keyed by metric *and* dataset, so custom bucketing on one
  metric never leaks to another. Not part of the `STATS_FILTERS_PREFIX` blob, which some prose
  used to imply. See `docs/dev/statistics-panels.md` § Bucket drill-down (Editable histograms).
- `` `gallery-state-${datasetId}` `` (`localStorage`) and `` `gallery-nav-${datasetId}` ``
  (`sessionStorage`) — the gallery↔detail hand-off pair, and the reason this list is not four
  entries long. `GalleryPage` owns both, but `ImageDetailPage` is the other end: it rewrites
  the `page`/`scrollTop` of the first and reads and rewrites the second. A registry row would
  be honest here; they are listed as exceptions rather than promoted because the shapes are
  documented where they are used, in `docs/dev/gallery/state.md` and
  `docs/dev/gallery/nav.md`. `gallery-state-*` is still
  page-private; `gallery-nav-*` no longer is — its shape, its read/write pair and the
  `injectNavId`/`removeNavId` mutators live in `frontend/src/utils/galleryNav.ts`, because
  three independent inline casts of it let the writer drop filters the reader needed.

Anything else belongs in `storage.ts` with a row above.

`getGalleryPageSize(): number` — shared helper that reads `GALLERY_PAGE_SIZE_KEY`, guards against `NaN`, and returns the default `100` on parse failure. Use this everywhere the page size is read; never inline the `parseInt` + fallback pattern.

The workflow and filters blobs are all loaded via `loadPersisted` (and reset via `clearPersisted`) from `utils/persistentState.ts`, and saved via `useDebouncedPersist` from `hooks/useDebouncedPersist.ts`. **Add new storage keys here rather than defining them inline in components.**
