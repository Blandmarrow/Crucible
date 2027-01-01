# Styling: the Tailwind/CSS design system, the brand mark & shared dialogs

This file covers the frontend's visual layer plus the shared dialog layer: CSS custom-property tokens, the reusable component classes in `@layer components`, the `CrucibleMark` brand mark and its export/drift constraints, `ConfirmDialog`, and the `useModalBehavior` hook every modal spreads. The non-modal overlays (`ContextMenu`, `usePopover`, `MenuButton`, `LabelPicker`) live in `docs/dev/menus-popovers.md`. Component and state conventions live in `docs/dev/frontend/core.md`.

### Design tokens and component classes

Tailwind CSS v3 with two themes, dark (the default) and light (§ Two themes below). Color tokens are CSS custom properties defined in `index.css` (`:root { --bg, --surface-1/2/3, --accent, --line, --fg, --warn, --bad, --info }`) and aliased in `tailwind.config.js` through `tokenColor()` so both solid classes (`bg-accent`, `text-fg`, … → bare `var(--...)`) and slash-opacity classes (`bg-accent/10`, `bg-accent/30`, … → `color-mix(in srgb, var(--...) N%, transparent)`) emit real CSS across both themes without duplicating tokens into `--*-rgb` triplets (Tailwind v3 silently drops `/N` modifiers on bare `var(--...)` strings). Geist/Geist Mono fonts are loaded via Google Fonts in `index.html`. Reusable component classes are defined in `frontend/src/index.css` under `@layer components`:

| Class | Purpose |
|---|---|
| `.btn` + variants — both compound (`.btn.primary`, `.btn.ghost`, `.btn.danger`, `.btn.sm`) and hyphenated (`.btn-primary`, `.btn-secondary`, `.btn-ghost`, `.btn-danger`, `.btn-sm`) forms are defined; the hyphenated forms are the more common outside the comfy components. **A hyphenated colour variant is named in the variant rule itself** (`.btn.primary, .btn-primary { … }`), never reached through `@apply btn primary`: Tailwind can only rewrite a compound selector into another compound one, so from 2026-05 to 2026-11 a lone `btn-primary`/`btn-ghost`/`btn-danger` rendered as the grey base. The legacy `@apply btn` block sits *above* the variants, whose rules it ties on specificity. `.btn-sm` still goes through `@apply btn sm`, so a lone `btn-sm` keeps the 30px base height unless `.btn` is also on the element | Button variants |
| `.link-btn` | Action that reads as a link inside a sentence — inherits `font: inherit` rather than being a `.btn` variant, so it sits on the embedding line's baseline. The gallery's select-all-matching offer |
| `.input`, `.select`, `.checkbox` | Form controls |
| `.panel`, `.panel-h`, `.panel-b` | Card container with header/body sections |
| `.form-row` | 2-col grid (200px label + 1fr control) used in CaptioningPage and ExportPage |
| `.chip`, `.chip.on` | A pressable pill: a prompt preset, a skip flag. `.on` is the pressed state, with `aria-pressed` on the button |
| `.seg` | A segmented switch between two or three modes, `role="tablist"` with `aria-selected` tabs (the Captioning page's Write / Check) |
| `.fold-h`, `.fold-b` | `FoldSection`'s header button and body |
| `.cap-cols`, `.cap-settings`, `.cap-rail` | The Captioning page's settings column and run rail. The rail is sticky; below 875px of `.cap-cols` (a container query) it moves first, full width, rather than wrapping under every section |
| `.model-row` | Radio-style model selector row with name, description, and VRAM label |
| `.stat-card` | Metric card with large value, label, and optional delta |
| `.hist` / `.hist-axis` | CSS grid bar chart; set `--cols` and `gridTemplateRows: "1fr"` inline; bars use percentage `height` |
| `.flag-card` | 3-col grid (icon, label/desc, count) for quality flags |
| `.badge`, `.badge.dot`, `.badge.good/warn/bad/info/solid/accent-fill` | Semantic badge variants (`.badge.solid` stays neutral elevated grey; `.badge.accent-fill` uses `--accent` / `--on-accent` for emerald fills) |
| `.attr-tag-row`, `.attr-tag`, `.attr-tag-more` | Compact 1-line attribute tags on `ImageCard` (never repurpose pressable `.chip` pills for card tags) |
| `.gallery-set-pill`, `.gallery-set-popover` | Inline emerald Toolbar Set Pill + anchored Set Scope Popover (`SetScopePill.tsx`) with zero vertical grid shift |
| `.clip-est-dashed` | Dashed border styling distinguishing probabilistic CLIP-estimated filters and Health Content Groups from structured attributes |
| `.health-panel-scroll`, `.matrix-wrap`, `.matrix-table`, `.matrix-cell-good/warn/bad` | Bounded scroll panels and sticky-header 2D cross-axis coverage matrix on Health's Attributes and Content Groups tabs |
| `.health-findings-wrap`, `.health-notes-rail`, `.note-pill`, `.note-row`, `.note-row-actions` | Sticky bounded-height Notes rail (`--health-view-h`, `@container (max-width: 919px)` stack), section pills, 3-line clamped note rows, and hover/focus-reveal row controls on Health's Findings tab |
| `.chat-status-strip`, `.chat-threads-toggle`, `.plan-phase-divider` | Conditional Analyst status strip, `@container (max-width: 560px)` narrow split-pane thread drawer, and non-numbered GPU handoff divider on `PlanCard` |
| `.icon-btn` | 30×30 ghost icon button |
| `.sel-bar` | Sticky bottom pill bar for selection actions |
| `.crumbs` | Breadcrumb navigation |
| `.nav-section`, `.nav-tail` | Sidebar section header and count badge |
| `.tabs`, `.tab` | Tab bar with accent underline active state. **Wraps** (`flex-wrap: wrap`) — Settings carries nine tabs and Bulk Edit eight, and either strip spilled past its own underline in a split pane. A page whose tab strip has grown wants its `maxWidth` checked too: Settings sits at 980 and Bulk Edit at 900 for exactly that reason, and anything beside the strip (Bulk Edit's *Reset to defaults*) belongs in the page header, not next to two rows of tabs |
| `.dialog-bg`, `.dialog` | Fixed full-screen dimmer (z-index 60) + centered modal panel (max-width 420px). Used by the Datasets page's modals (`components/datasets/`); `ConfirmDialog` predates these and uses its own Tailwind utilities instead |
| `.kbd`, `.focus-inset` | Monospace keycap pill (used by `ABView` and `KeyboardShortcutsModal`) and inset `:focus-visible` ring helper (`outline-offset: -2px`) for `overflow: hidden` rows. Global focus rings use `--focus-ring` (`docs/dev/keyboard.md`) |
| `.ds-flash` | 2s accent `box-shadow` pulse marking a newly created dataset (`box-shadow`, not `border`, so nothing reflows) |

### Two themes

Light mode ("Studio grey", issue #19) is a second set of colour tokens under
`:root[data-theme="light"]` in `index.css`; bare `:root` keeps the dark values, so a page with
no `data-theme` is dark. Only colour tokens change. The user picks Dark, Light or Match system
in Settings → UI Behavior, stored under `THEME_KEY` (`docs/dev/frontend/storage-keys.md`).

- **The theme is set before first paint** by a blocking inline `<script>` in
  `frontend/index.html`, which reads the key, resolves "system" through `matchMedia` and writes
  a concrete `data-theme` plus `<meta name="theme-color">`. `utils/theme.ts` holds the same
  logic for later changes (`setThemePref`, `applyTheme`), and `watchTheme()`, installed in
  `main.tsx`, follows the OS setting while the choice is "system" and a change made in another
  tab. The inline script spells the key `"crucible-theme"` itself, since it runs before any
  module, so renaming `THEME_KEY` means editing both. `scripts/splash.html` carries a third
  copy, with fill overrides that recolour the mark's cells for a light page without touching
  the substituted markup. e2e: `settings.spec.ts` (applies at once, survives a reload, follows
  the OS, set before parsing ends).
- **Green as text is its own token.** `--accent` is a fill colour, and bright emerald on a light
  surface is 2.5:1. Text, links and icons drawn in green use `--accent-text` (Tailwind
  `text-accent-text`; hover shade `--accent-text-2`), which equals `--accent` in dark. Keep
  `--accent` for fills, borders, rings and bars.
- **`--on-accent`** is text or a mark drawn on an `--accent` fill (the primary button, a checked
  box); near-black in both themes. `--good` is likewise dark green in light mode.
- **No fixed Tailwind palette classes for UI** (`text-gray-500`, `border-gray-700`,
  `text-red-400`, `hover:text-white`…): they ignore the theme. Use the token classes (`text-fg`,
  `text-fg-mute`, `text-fg-dim`, `text-fg-soft`, `border-line`, `text-bad`, `text-warn`,
  `text-info`, `text-orange`). A hover that brightens text already at `--fg` uses
  `hover:text-fg-strong` (white in dark, black in light); `hover:text-fg` there is a no-op.
  `orange` replaces Tailwind's own orange scale in `tailwind.config.js`. Tints
  are `color-mix(in srgb, var(--warn) 10%, transparent)`, not a hard-coded `rgba`, and popover
  shadows use `--shadow-lg`.
- **What stays the same in both themes, on purpose:** modal backdrops (`.dialog-bg`,
  `bg-black/60`, `rgba(0,0,0,.55)`), and everything drawn *over an image or video* — the dark
  chips on gallery thumbnails, the detection overlay, the crop matte, the lightbox buttons —
  plus user label colours and `BBOX_COLORS`. A dark scrim reads on either page, and an overlay
  answers to the image under it, not to the page.
- **`.on-media`** goes on the container of such an overlay. It pins the text, status and
  surface tokens to their dark values, so a chip that reads `var(--fg)` or `var(--good)` on
  its fixed dark background stays legible in light mode; in dark mode it changes nothing.
  Missing it is the failure this change hit twice (the video duration chip and the gallery
  score chip went dark on dark). Don't put it around anything that opens a menu or popover in
  place, which would inherit the dark tokens on a light panel.
- **License badges** take a `lic-*` class from `constants/licenses.ts`'s `badge` field, defined
  in `index.css` with a light-mode override each. A colour carried in a `.ts` constant is
  invisible to a `.tsx`-only search, which is how they were missed by the first sweep.

### The brand mark

**`CrucibleMark`** (`frontend/src/components/common/CrucibleMark.tsx`) — the brand mark: a 5×5 contact sheet that curates down to a C. Props: `size` (px, default 22), `animated`, `className`, `label`. Renders 25 rounded rects on a 64-unit viewBox; the `KEPT` set is the C, `BRIGHT` the four `--accent-2` cells, everything else the dropped grid at `--accent-dim`. Used at 22px in the Sidebar brand and 132px (animated) in the TopBar restart overlay. The **component** is token-driven — no hardcoded hex — so palette changes carry through automatically; both current callsites are decorative so the mark defaults to `aria-hidden`, and a callsite that stands alone should pass `label` to get `role="img"` + `aria-label`. The **app icon is not token-driven**: `frontend/public/favicon.svg` (a copy of `docs/images/crucible-icon.svg`) and the favicon/apple-touch PNGs hardcode the palette, because a standalone icon file is never in the document's CSS scope. On a palette change these must be re-exported by the designer and re-copied into `frontend/public/` — the CSS token change alone will not touch them.

The designer's exports are the source of truth for the geometry and live in `docs/images/` (`crucible-mark.svg` static, `crucible-icon.svg` the app-icon variant, `Crucible Logo Animated.html` animated, `icons/*.png` rasters, `icons/crucible.ico` multi-size Windows icon, `README.txt` brand notes). **If you change the mark, change it there and in the component** — they are independent transcriptions of the same design and will silently diverge. `scripts/check_mark.py` diffs the component against the exports (cell roles, bright cells, per-cell animation variant, and the app-icon C shape), validates `docs/images/icons/crucible.ico` against `crucible-icon-256.png`, and byte-compares the `frontend/public/` favicons against their `docs/images/` sources, failing on any drift. It runs in CI (`.github/workflows/check-mark.yml`).

The launcher's startup splash is the one copy that is **not** a transcription: `scripts/splash_server.py` substitutes `Crucible Logo Animated.html`'s keyframes and `<svg>` into `scripts/splash.html` when it serves the page, so it cannot drift by construction. What can break is the substitution itself — a renamed export, a reworked `<style>` block, a placeholder edited out of the template — which fails silently as a splash with no mark on it, so `check_mark.py` renders the page through `build_page()` and diffs that. See `docs/dev/server-start.md` (§ Startup splash).

**Class names in `@layer components` must appear verbatim in the source.** Tailwind only emits a rule from `@layer components` if its selector is found as literal text when scanning `content` files, so a dynamically assembled class name (``className={`cm-keep-${variant}`}``) type-checks, renders, and is then **purged from the bundle** — the element carries a class that no CSS matches. This fails silently and only in a production build; the symptom is an element rendering unstyled with no error. Always write the full class name out (`variant === "a" ? "cm-keep-a" : "cm-keep-b"`), as `CrucibleMark` and `.pp-fill-indeterminate` do. `scripts/check_mark.py` asserts the built CSS still contains the mark's rules when `frontend/dist` is present.

`animated` attaches the `.cm-keep-a/b` and `.cm-drop-a/b` classes whose keyframes live in `index.css`. One 9.2s cycle: the grid flickers as if sampling, non-C cells shrink to dots and return, then vanish, leaving the C. The A/B split is a checkerboard (`(indexOf(x) + indexOf(y)) % 2`) so neighbouring cells fire on offset timelines. A `prefers-reduced-motion: reduce` block resolves the mark to its static form rather than freezing it mid-cycle.

**`--accent-dim` (`#0f6e4e`; `#8fc7ae` in light mode, where the unlit cells must be *lighter* than the C to recede)** exists specifically for the mark's unresolved grid cells. It is *not* interchangeable with `--accent-deep` (`#064e3b`): at `--accent-deep` the dropped cells are dark enough that the C is already legible on frame one, which spoils the animation's reveal. Static cells use `--accent-dim` at `opacity .09` — the value the animation resolves to, and a near-exact match for `--accent-deep` once composited on `--bg`, which is why the static mark looks right either way and the difference only shows in motion.

### ConfirmDialog

**`ConfirmDialog`** (`frontend/src/components/common/ConfirmDialog.tsx`) — shared modal for destructive confirmations. It takes its dialog role, focus restore and Escape-closes behavior from `useModalBehavior` (§ Modal behavior below), passing `autoFocus: false` so the focus rules below stay authoritative, and never enabling backdrop-click close — a destructive confirm must be answered, not dismissed by a stray click. Escape maps to Cancel. Keyboard-aware: auto-focuses Cancel on mount by default (safe default for destructive actions), ArrowLeft/ArrowRight switch focus between Cancel and the confirm button, Enter fires the focused button natively. When adding any global `keydown` listener that handles ArrowLeft/ArrowRight, suppress it while a `ConfirmDialog` is open to avoid background navigation competing with dialog focus — see `showDeleteConfirm` guard in `ImageDetailPage`'s arrow-key effect. Accepts an optional `defaultFocus?: "cancel" | "confirm"` prop to override the focused button per-callsite. When `danger=true` and no `defaultFocus` is provided, the component reads `localStorage.getItem(CONFIRM_DEFAULT_KEY)` (from `constants/storage.ts` — see `docs/dev/frontend/storage-keys.md`) to respect the user's preference set in Settings → UI Behavior.

One sanctioned exception to the focus-Cancel rule: `DeleteBranchPrompt` (in `frontend/src/components/versioning/BranchSelector.tsx`) is destructive but keeps `useModalBehavior`'s default `autoFocus: true`, landing focus on its branch `<select>`. Choosing the branch *is* the dialog's task, and a `<select>` cannot be Enter'd into a deletion — the confirm button is a separate stop away. Do not "fix" this to match `ConfirmDialog`.

### Modal behavior

**`useModalBehavior`** (`frontend/src/hooks/useModalBehavior.ts`) — the single source of modal keyboard/ARIA behavior. Returns `{ overlayProps, panelProps }` to spread onto the overlay and the panel `<div>`; it adds no markup and no styles, which is why it is a hook first — the modals span Tailwind overlays, inline-styled panels and three z-index tiers. `ModalShell` (below) is the thin wrapper for the inline case. Options: `onClose`, `label` (accessible name), `closeOnBackdrop` (default off), `autoFocus` (default on). It gives the panel `role="dialog"`, `aria-modal`, `tabIndex={-1}`, restores focus to whatever opened the modal (unless that element is gone, as after a delete), and handles Escape and Tab/Shift+Tab cycling (focusables re-queried per keydown).

Four details are load-bearing. The handlers sit on the **panel**, not on `window`, so a stacked modal's Escape closes only the top one and the one underneath stays inert; Escape also calls `stopPropagation()`, which keeps a page's window-level Escape handler from firing behind an open dialog. The overlay's `onMouseDown` cancels the default focus change when the press lands on the backdrop — otherwise that click blurs the panel and Escape silently stops working — and records whether the press originated on the backdrop so `closeOnBackdrop` ignores drags that start inside the panel and release over the overlay. A panel handler cannot fire once focus is lost to `<body>`, which is what a focused control unmounting does (closing `DirPickerModal`'s inline new-folder row), so a narrow `document`-level Escape fallback covers it, gated on *nothing* being focused and on this panel being the last `[role="dialog"]` in the document — that gate is what keeps stacking correct. And the mount-focus target is resolved once into a ref: React applies `autoFocus` during commit, before effects run, so the hook moves focus only when nothing inside the panel has it, and the ref keeps StrictMode's dev-only remount from landing focus elsewhere.

Adopted by every extracted modal in `common/`, `gallery/`, `versioning/`, `comfy/` and `video/` (including `MoveSubfolderModal`, `FilteredImagesModal`, `ImageLightbox`, and `KeyboardShortcutsModal`), plus `BranchSelector`'s two inline dialogs; elsewhere it is a spread on the existing divs, so never hand-roll Escape or focus handling again. Enable `closeOnBackdrop` only where that affordance already existed, never on a destructive confirm; give any nested control with its own Escape a `stopPropagation()` — `DirPickerModal`'s new-folder row, and `PromptPresetManager`'s save-name row, which sits inside the gallery's Caption dialog. `frontend/e2e/modal-a11y.spec.ts` covers Escape, stacking, focus restore and the backdrop rules.

**`ModalShell`** (`frontend/src/components/common/ModalShell.tsx`) is the answer for a dialog written inline in a long-lived parent. The hook has to mount with the dialog — called in a parent that stays mounted, it traps focus for as long as the parent lives — which used to mean extracting a component first, and is why those overlays stayed bare. `ModalShell` *is* that component: it calls the hook and renders the overlay and panel, so the inline JSX wraps in it and keeps all its state in the parent. Props are `label`, `onClose`, `closeOnBackdrop`, `overlayClassName`/`className`/`style`, `children`. It adds no visuals, so each call site passes its classes and keeps its z-index tier: the defaults are `.dialog-bg`/`.dialog` (z-index 60), and `SelectionToolbar` passes its `TOOLBAR_OVERLAY` (`z-50`, `ConfirmDialog`'s tier — the toolbar's `anyModalOpen` Delete-key guard keeps the two from stacking). `onClose` must do what the dialog's Cancel does: the Datasets page's dialogs (`components/datasets/`) discard the draft by unmounting, as Cancel does, and the toolbar's five job dialogs (upscale, LUT, crop, remove-WM, thumbnails) ignore Escape while their form reports a running job through `onRunningChange` — the same moment those forms disable Cancel, since closing unmounts the watcher that reports the result. Its users are the Datasets page's five dialogs in `components/datasets/` and `SelectionToolbar`'s ten (GPT-029), each named after its heading, with labels bound to inputs by `useId()` + `htmlFor`.

**All app modals now use `useModalBehavior` or `ModalShell`** (the last 12 bare overlays — `ImageDetailPage`'s detection/crop/inpaint modals, `GalleryPage`'s generation-metadata modal, `FileBrowserPage`'s `ImportModal`/`MkdirModal`/`DeleteConfirm`, `StatsPage`'s `SettingsDrawer`, `FilteredImagesModal` + `ImageLightbox`, and `ComfyDefaultsStrip`/`ComfyRowsTable`'s inline editors — were migrated in the keyboard navigation work, `docs/dev/keyboard.md`). Not dialogs, and correctly without the hook: `TopBar`'s full-screen restart overlay, and `ImportFolderModal`'s transparent click-catcher behind its subfolder dropdown (which intercepts `Escape` to close only the dropdown).

### CSS hist bars

The `.hist` class sets `display: grid; align-items: end; height: 90px`. For percentage `height` on bar children to resolve, you must also set `gridTemplateRows: "1fr"` as an inline style on the `.hist` div. Without this the single implicit row has no definite height and percentage heights collapse to 0.
