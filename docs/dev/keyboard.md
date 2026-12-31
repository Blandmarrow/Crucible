# Keyboard navigation, focus rings & global shortcuts

This file covers the frontend's keyboard architecture: the global `:focus-visible` ring and
`--focus-ring` token, the shared guard helpers in `frontend/src/utils/keyboard.ts`, active-pane
focus routing, roving-tabindex navigation in `GalleryPage` and `FileBrowserPage`, global `g`
chords and `Backquote` pane cycling, and the `?` shortcuts modal. Modal focus trapping lives in
`docs/dev/styling.md` § Modal behavior; popover and menu keyboard rules live in
`docs/dev/menus-popovers.md`.

## Priority stack & shared guards

All global and element-level keyboard handlers share `frontend/src/utils/keyboard.ts` rather than
hand-rolling tag checks:

- `isTextEntryTarget(e, { includeVideo? })` — returns `true` for `INPUT`, `TEXTAREA`, `SELECT`,
  `isContentEditable`, and (when `includeVideo` is set) `VIDEO`. Deliberately matches **all**
  `<input>` types (including checkboxes) so `Space` on an inline checkbox never also toggles image
  selection (`docs/dev/menus-popovers.md` § `LabelPicker`).
- `hasOpenModal()` — checks `document.querySelector('[role="dialog"][aria-modal="true"]') !== null`.
  Every modal in the app uses `useModalBehavior` or `ModalShell`, so this single DOM check keeps
  background page and global shortcuts inert whenever any dialog is open.
- `isInOverlay(e)` — checks `target.closest('[role="menu"], [role="dialog"]')` so presses inside a
  non-modal popover (`FiltersPanel`, `AddImagesMenu`, `PageGuide`, `HelpTip`) or `ContextMenu` do
  not trigger page hotkeys.
- `isSelfActivationKey(e)` — returns `true` for unmodified `Enter` / `Space` only when
  `e.target === e.currentTarget`, so keyboard activation on a clickable container with nested
  controls (`DatasetsPage` cards, `GalleryPage` tiles) never fires when the user activates an inner
  button.
- `handleToolbarArrowKeys(e, { wrap?, onEscape? })` — moves focus across visible, enabled buttons
  and links in horizontal button strips (`TopBar`, `DatasetsPage` `.ds-row-actions`/`.ds-cat-actions`/`.phactions`,
  `SelectionToolbar`, `FileBrowserPage` toolbar, `PaneHeader` split buttons) with `ArrowLeft`/`ArrowRight`/`Home`/`End`,
  ignoring text inputs, `inert` measurement clones, and nested menus/dialogs.

## Focus rings & active-pane focus tracking

- **`--focus-ring`** in `frontend/src/index.css` maps to `var(--accent)` in dark mode and
  `var(--accent-text)` (`#03664a`) in light mode so outlines pass WCAG 3:1 contrast on light studio
  grey. A single `@layer base` `:where(...):focus-visible` rule styles every interactive element,
  leaving `@layer components` overrides (`.input:focus`, `.select:focus`) free of double rings.
  `.focus-inset` pulls the ring inward (`outline-offset: -2px`) inside `overflow: hidden` scrollers
  such as `FileBrowserPage` rows, and `[role="dialog"][tabindex="-1"]` / `[data-testid="pane-leaf"][tabindex="-1"]`
  suppress outlines on programmatic trap/routing containers.
- **Hover-only actions reveal on `:focus-within`**: `.ds-card-wrapper`, `.ds-list-row`,
  `.ds-cat-header` (`DatasetsPage.tsx`) and `PromptPresetManager.tsx` pair `:hover` with
  `:focus-within` / `focus-visible:opacity-100`.
- **Active pane on keyboard focus**: `PaneContainer.tsx` attaches `onFocusCapture` and
  `onMouseDownCapture` alongside `onClick` so tabbing into a split pane updates `activePaneId`
  immediately (`paneStore.setActivePaneId` is a no-op when unchanged to avoid unnecessary renders
  and layout-save timers). Every pane-scoped key listener (`ImageDetailPage`, `VideoDetailPage`,
  `ComparePage`, `SelectionToolbar`, `VideoStrip`, `ABView`, `frontend/src/hooks/useGalleryGridNav.ts`'s body fallback for `GalleryPage`) checks
  `if (paneCtx && paneCtx.paneId !== activePaneId) return;`. `ImageDetailPage`, `VideoDetailPage`,
  and `ComparePage` also bind `Backspace` (outside text fields/overlays) to their Back handler so
  users can step back from detail/compare views in any pane.

## Roving tabindex in Gallery and File Browser

- **`GalleryPage` + `ImageCard`**:
  - `SortableImageCard` strips `@dnd-kit`'s default `tabIndex` and `role` from `attributes` (the
    gallery uses `PointerSensor` only) so there is one focus stop per tile instead of a dead wrapper.
  - Only the focused tile carries `tabIndex={0}` (`isFocusedTile` boolean prop preserves
    `ImageCard`'s `memo` optimization — moving focus re-renders at most two cards). The inner
    checkbox wrapper stays `tabIndex={-1}` because `Space` on the tile toggles selection directly.
  - `handleGridKeyDown` sits on `[data-testid="gallery-grid"]`, computes the live CSS column count
    via `getComputedStyle(gridRef.current).gridTemplateColumns`, and handles arrows, `Shift+Arrow*`
    range selection (seeding `lastSelectedId` and calling `handleSelect(..., true, true)`), `Space`,
    `Enter`, `Ctrl/Cmd+A` (selects current page), and `PageUp`/`PageDown`. `Escape` deliberately
    leaves gallery selection intact.
  - A pane-guarded `window` listener lets `ArrowRight`/`ArrowDown` jump into the grid when focus is
    idle on `document.body` or `[data-testid="pane-leaf"]`.
  - The subfolder sidebar handles `ArrowUp`/`ArrowDown`/`Home`/`End` across `[data-subfolder-nav="true"]` buttons.
- **`DatasetsPage` & `Sidebar`**:
  - `DatasetsPage` handles `ArrowLeft`/`ArrowRight`/`ArrowUp`/`ArrowDown`/`Home`/`End` across
    `[data-dataset-id]` cards/rows (computing live grid columns in grid view, ±1 in list view) plus
    the same idle-focus `ArrowRight`/`ArrowDown` entry fallback, and `ArrowUp`/`ArrowDown` across
    the category rail (`.ds-rail-row`).
  - `Sidebar.tsx` handles `ArrowUp`/`ArrowDown`/`Home`/`End` (wrapping) across both `nav a[href]`
    links and primary sidebar `<button>` controls (dataset switcher, version toggle, collapsible
    Automate header), skipping overlaid secondary icon buttons (`data-sidebar-roving="skip"`).
- **`FileBrowserPage`**:
  - Rows (`role="option"`, `data-testid="fs-row"`) use roving `tabIndex` inside the `role="listbox"`
    container. `ArrowUp`/`ArrowDown`/`Home`/`End` move focus and live-preview media files without
    entering folders; `Enter` enters folders; `Backspace` calls `goUp()`; `F2` starts inline rename
    (keeping PM-021's `released` preview guard active and restoring row focus on Escape); `Delete`
    opens `DeleteConfirm`; `Shift+F10` / `ContextMenu` opens `ContextMenu` anchored to the row.

## Global shortcuts & `?` cheat sheet

- **`frontend/src/constants/shortcuts.ts`** is the single declarative source for `GO_CHORD_TARGETS`
  and `SHORTCUT_GROUPS` (rendered by `KeyboardShortcutsModal.tsx` with `<kbd className="kbd">`).
- **`frontend/src/hooks/useGlobalShortcuts.ts`** mounts once inside `App.tsx`'s `<BrowserRouter>`:
  - `?` opens/closes `KeyboardShortcutsModal` (also reachable from the `<Keyboard>` button in
    `TopBar.tsx`).
  - Physical `e.code === "Backquote"` (`§` on Nordic/ISO layouts, `` ` `` on US — the key above
    `Tab`) cycles `activePaneId` through `listLeafIds(layout)` (`Shift` reverses) and focuses
    `[data-pane-id="<id>"]` when 2+ split panes are open.
  - Two-key `g` chords (800 ms window) route to global pages, routed-only `/settings` & `/logs`, or
    active-dataset pages (reading the active pane's `datasetId` in split view). The first `g` arms
    on `window` bubble — after `document`-level handlers such as `ImageDetailPage`'s label hotkeys
    have had a chance to call `e.preventDefault()` — while the second key of an already-armed chord
    resolves on `window` capture so `g f` always beats a label hotkey bound to `f`, with no
    reserved-key blocklist.

## Tests

- `frontend/e2e/keyboard-nav.spec.ts` covers focus rings, `:focus-within` card actions, newly
  migrated modals, File Browser keyboard flow, Gallery roving grid + range selection, split-pane
  `Backquote` cycling and arrow isolation, `?` modal, `g` chords, and text-input guards.
- `frontend/e2e/modal-a11y.spec.ts` and `frontend/e2e/labels.spec.ts` cover modal stacking and
  label-hotkey / `isTextEntryTarget` invariants.
