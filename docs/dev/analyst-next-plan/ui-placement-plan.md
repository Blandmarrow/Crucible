# M13 UI Placement Pass & M14 Training UI Blueprint

**Status: transient (Passes A & B landed 2026-12-28; Section 4 M14 Training UI shipped 2026-12-31).**
Companion design document to [README.md](README.md) and archived in
[m13-autonomous-analyst.md](../roadmap-archive/m13-autonomous-analyst.md) and
[m14-lora-training-loop.md](../roadmap-archive/m14-lora-training-loop.md). Covers the completed
two-pass M13 UI placement refactor (**Pass A** — PR #321 — and **Pass B** — landed 2026-12-28)
and the completed **Section 4 M14 `Training` UI** (durable architecture lives in `docs/dev/training.md`
and `docs/training.md`).

## 1. Non-Negotiable 1:1 Visual & Architectural Invariants

Every change in Passes A, B, and M14 preserves Crucible's live geometry, CSS token
grammar (`frontend/src/index.css`, `docs/dev/styling.md`), and multi-pane routing
(`docs/dev/panes-routing.md`):

- **Shell & sidebar geometry:** Exact `--sidebar-w: 240px` sidebar beside `TopBar`
  (`49px`), optional `StartupWarningsBanner`, and `<PaneContainer />` / `<main>`.
  Brand header (`49px`, `padding: 14px 16px`) keeps the exact 5×5 `CrucibleMark`
  beside a stacked `Crucible` / `v{appVersion}` column. Bottom hardware footer keeps
  the 2-column `MeterRow` layout (`CPU`, `RAM`, `{gpu.name}`).
- **Dual-theme tokens (Dark & Studio Grey Light):** Zero hardcoded Tailwind palette
  colors or raw UI `rgba(...)` tints — always use CSS tokens and
  `color-mix(in srgb, var(--...) N%, transparent)`. Green text/links/icons use
  `--accent-text` (never bare `--accent`); text on emerald fills uses `--on-accent`.
  Thumbnail overlays (checkboxes, scores, flag icons, stale dots, hover actions)
  stay wrapped in `.on-media`; menus and popovers never wrap in `.on-media`.
- **Component grammar:** Preserve `.panel-h` / `.panel-b`, `.page-h`, `.btn.danger`
  (neutral at rest, `--bad-bg` on hover), `.badge.solid` (neutral elevated grey; use
  `.badge.good` or a dedicated `.badge.accent-fill` for emerald fills), pressable
  `.chip` pills (never repurpose `.chip` for compact card tags — use `.attr-tag`),
  underline `.tabs`, `ModalShell` / `useModalBehavior`, and `usePopover` /
  `useFixedPopover` (`role="dialog"` for form popovers, never `role="menu"`).
- **Provider-agnostic, local-first:** Never hardcode Strata or any single inference
  engine in labels or status indicators. GPU handoff and slot-wait states reflect
  the active local provider (`LM Studio`, `Strata`, `Ollama`, etc.) and disappear
  completely when idle or when using remote APIs (`OpenRouter`, OpenAI, Gemini,
  Anthropic).
- **Decision 27 compliance:** Follow [decision 27](../decisions/27-analyst-plan-and-run.md)
  and `docs/dev/analyst/plan-and-run.md` strictly: `tag_attributes`, `solve_quota`,
  and `visual_audit` are **Tier 0**; reversible `apply_action` steps are **Tier 1**
  with double opt-in (Settings toggle + unchecked per-plan checkbox); **Tier 2**
  destructive operations never appear inside a `PlanCard`; GPU handoff renders as a
  non-numbered phase divider on local providers with `llm_gpu_handoff` enabled;
  `VisualAuditReviewModal` inspects `1×1` or `4×1` frames (never low-res contact sheets).
- **0-axis dataset silence:** On datasets with `axes.length === 0`, Gallery's
  `Attributes (N)` trigger, `Stale` chip, `ImageCard` `.attr-tag` line, `ImageDetail`
  `AttributesPanel`, and M14's Attribute Mix bar stay completely hidden, while
  `SelectionToolbar`'s `Attributes` button stays visible but disabled (likewise when a
  selection spans multiple datasets).
- **Real recursive Split View:** Every redesigned page works inside Crucible's
  `PaneContainer` (`react-resizable-panels`, `32px` `PaneHeader`s on every leaf
  pane, `400–600px` narrow-pane responsiveness). Never introduce `position: fixed`
  slide-over drawers that cover an adjacent Analyst pane.

## 2. Shell, Sidebar & TopBar (Locked Design)

### 2.1 Sidebar (`240px`, Global & Dataset Contexts)

The sidebar separates Global Context (`/datasets`, `/booru`, `/file-browser`,
`/logs`, `/settings`) from Dataset Context (`/datasets/:datasetId/*`, following
Pane 1's `FirstPaneUrl`) while keeping top and bottom landmarks in the exact same
screen coordinates:

- **Top landmark (identical Y across Global and Dataset views):** Directly below
  the `49px` stacked brand header sits a **flat native `Datasets` row** with count
  badge `{datasetCount}`. It never jumps position when entering or leaving a
  dataset.
- **Global view body:** Directly below `Datasets`, a `RECENT DATASETS` list (up to
  6 most recently opened datasets with truncated name and image-count badge) lets
  the user jump straight into a dataset's Gallery in Pane 1.
- **Dataset view body:**
  1. **Compact Dataset + Version switcher card** (`--surface-2`, bordered):
     - *Row 1 (Dataset switcher):* Active dataset name + chevron opening an anchored
       `usePopover` switcher listing all datasets + `All datasets →`. Switching
       navigates Pane 1 to the same sub-page on the chosen dataset.
     - *Row 2 (Version quick-switcher):* Live `SidebarVersionPanel` trigger
       (`{branch} · {headLabel}` + chevron), expanding inline for branch selection,
       recent snapshots (`Now` / `Restore`), and `View all →`. Hidden cleanly when
       versioning is off or no branch exists.
  2. **Four lifecycle groups with uniform `Line + bold` hairline dividers above ALL
     FOUR groups (including `CURATE`):**
     - **`CURATE`:** `Gallery` (image count badge), `Score images` (`/quality`),
       `Stats` (`/stats`), `Health` (`/health`, open finding count badge),
       `Analyst` (`/chat`, overlaid `<PanelRight />` open-beside button via
       `useOpenChatBeside`; subtle active pulse dot only while a stream or plan is
       actively running).
     - **`REFINE`:** `Captioning` (`/captioning`), `Bulk Edit` (`/bulk-edit`),
       `Consolidate Tags` (`/consolidate`).
     - **`AUTOMATE`** *(collapsible section header persisted in `localStorage`;
       shows a tiny active/paused indicator dot when collapsed and a ComfyUI run or
       Analyst plan is live)*: `ComfyUI` (`/comfy`), `Runs` (`/runs`, tail badge
       only when active or paused runs/plans exist).
     - **`SHIP & ITERATE`:** ordered chronologically as **`Versions`** (`/versions`)
       → **`Export`** (`/export`) → **`Training`** (`/training`, `+1` new item
       added in M14, NOT the M13 placement pass).
- **Consistent pinned bottom Utility Dock (identical on BOTH Global and Dataset
  views):** Pinned directly above the 2-column hardware meters in both contexts so
  workspace tools never shift position:
  - Default **4-slot dock** (`Booru · Files · Logs · Settings`), with **Booru ON by
    default**.
  - Opt-out toggle (`Show Booru Browser in sidebar`) in `Settings → UI Behavior`
    collapses the dock cleanly to **3 slots** (`Files · Logs · Settings`).
  - `Logs` shows a `6px` `--bad` dot when `errorCount > 0`. Clicking `Settings` or
    `Logs` steps outside split view (`isRoutedOnly`) while preserving the saved
    split layout.

### 2.2 TopBar (`49px`)

Keeps the exact 5 icon buttons (`Keyboard`, `Columns2`, Bell, `RefreshCw`, Power
`.icon-btn.danger`), live upload/job `.progress-pill`, queued jobs strip, ComfyUI
`Run paused` pill, and calm `Ready` idle state, adding three surgical upgrades:

1. **Complete `PAGE_LABELS` breadcrumbs:** Add labels for `bulk-edit` (`Bulk Edit`),
   `consolidate` (`Consolidate Tags`), `versions` (`Versions`), `runs` (`Runs`),
   `video` (`Video`), and — in M14 — `training` (`Training`).
2. **Conditional Analyst Plan status pill:** Amber `Plan paused · {reason}` pill
   (`calibration`, `audit`, `budget`, `error`) beside ComfyUI's `Run paused`
   (clicking navigates to that plan's chat, or `Runs → Analyst Plans` if multiple),
   plus a subtle running pill (`Plan running · Step X/Y`) while executing. Hidden
   when no plan is running or paused.
3. **Conditional urgent GPU contention / slot-wait pill:** Provider-agnostic status
   pill shown only during active contention or handoff wait (e.g.,
   `GPU busy · {job}`, `Waiting for LLM slot`). Completely hidden when idle or on
   remote APIs.

## 3. Page-by-Page Locked Spec (M13 Placement Pass)

### 3.1 Datasets Overview (`/datasets`)

Preserves the live `180px` category rail, search/sort/Grid-vs-Compact controls,
`GettingStartedCard`, 3-stat cards (`IMAGES`, `CAPTIONED %`, `SIZE`), and 6
`.on-media` hover actions 1:1. Optionally appends a quiet monospace counter
(`N axes · M runs`) in the card metadata footer when non-zero, and reserves a header
action slot (`Find duplicates` / `Tools ▾`) for future Cross-Dataset Duplicates (#9).

### 3.2 Gallery (`/datasets/:id/gallery`)

Preserves `page-h`, collapsible `VideoStrip`, `180px` Subfolder Rail, `Filters · N`
(`FiltersPanel`), `Look for…`, `Ask the analyst`, `SelectionToolbar`, and
Pagination, with five locked upgrades:

- **Active `Image Set` — ZERO vertical push:** Replace the buried inline link chip
  with an **inline emerald Toolbar Pill** (`● Quota Set #N · Keep (M) ▾ | ×`) that
  keeps the image grid at its exact vertical offset. Clicking opens an anchored
  **Set Scope Popover** (`usePopover`) containing:
  - `Keep` / `Runner-ups` switcher (or `Keep` / `Extra copies` for `near_dup`;
    omitted when `part=null`),
  - `Export this Set` (via `usePaneExportSet`, preserving `image_set_part`),
  - `Save as Label`, `Back to my filters` (when prior filters exist), and `Exit Set`.
- **Scalable attribute filters + chips (0-axis invisible):** Keep the shipped
  `AttributesFilterPopover` (`Attributes (N)`, supports up to 50 axes, operators
  `in | all | not_in | missing | present`, and staleness filter). Render each active
  attribute clause as a **removable active filter chip** on the filter bar, plus a
  conditional amber `● Stale (N)` toggle chip when `stale_image_count > 0 || attrStale === true`
  (staying visible at `Stale (0)` while active so it can be toggled off directly).
- **Restrained `ImageCard` tags:** Optional **1-line compact `.attr-tag`** summary
  above the dashed caption preview — **ON by default** when axes exist, toggleable
  in `Settings → Gallery`, and 100% hidden on 0-axis datasets (preserving footer
  height for future Rating stars). Add a compact `.on-media` amber `● Stale` dot on
  cards with stale attributes.
- **Card click & Split View:** Clicking a card opens full **`ImageDetailPage`** via
  `usePaneNavigate` (with **`Alt+click`** or right-click → `Open beside` in Split View,
  preserving `Shift+click` selection) — never a fixed slide-over drawer.
- **CLIP distinction & 5-Primitive Legend:** Style CLIP Content Groups with a dashed
  border and `CLIP est.` prefix inside `FiltersPanel` and active chips. Add a
  5-row **Organization Legend** (Subfolders, Labels, Structured Attributes, Content
  Groups, Image Sets) inside Gallery's non-blocking `? PageGuide`
  (`useFixedPopover`).

### 3.3 Image Detail (`/datasets/:id/image/:imageId`)

Preserves full editor canvas and Split View compatibility while elevating
`AttributesPanel` (directly below `LabelsPanel`, hidden on 0-axis datasets):

- Header displays axis coverage (`X / Y tagged`) and provenance summary.
- Inline amber **staleness reason callout** when stale (distinguishing pixel edits
  from rubric edits, with a `Mark verified` action).
- Per-axis rows show `AI` (with model/confidence) vs. `Manual` provenance badges and
  value buttons: on a **single-choice** axis, clicking a value sets it to `Manual` and
  clears staleness (clicking the active value clears it); on a **multi-choice** axis,
  clicking a value only adds or removes that one value as `Manual` while other values keep
  their `AI` provenance and stale state until per-axis `Verify` or bulk `Mark verified`.

### 3.4 Health (`/datasets/:id/health`) — 3-Tab Scaling Layout

Replaces temporary `.btn.sm` tab buttons with **3 underline `.tabs`** (zero extra
sidebar items, active tab persisted in `sessionStorage`):

1. **Tab 1 — `Findings`:** Keeps `NotesRail` on the right, all 5 summary tiles
   (including `Info` and dashed `Resolved since {snapshot}` / `N worse` deltas),
   `GoalCard`, `OutdatedFlagsBanner`, grouped collapsible `FindingCard`s, and
   `DismissedList`. Adds a **`Stale Attributes`** Warning finding (pixel-edited vs.
   rubric-changed breakdown; `Review in Gallery` deep-linking `attr_stale=true` and
   `Re-tag stale…` opening `BatchTaggerModal` pre-scoped to stale images). Moves
   `ContentSection` off Tab 1 into Tab 3.
2. **Tab 2 — `Attributes`:** Three **collapsible, internally bounded panels** built
   to scale cleanly to 12–50 axes and long run histories:
   - **Structured Axes:** Action bar (`+ New Axis`, `Batch Tag`, `Quota Solver`,
     `Ask Analyst`), search input, category filter, and **`Cards | Compact table`**
     view toggle, showing axis kind, values, coverage, and clickable stale counts.
   - **2D Cross-Axis Coverage Matrix:** Bounded scroll container with **sticky row
     and column headers**, `Row` × `Col` selectors + **`⇄ Swap`** button,
     **`Quota target shading`** toggle (calm `--good-bg`/`--warn-bg`/`--bad-bg`
     against target), **`Shortfalls only`** filter, `(untagged)` row/col, and
     click-through to filtered Gallery.
   - **Batch Tag & Calibration History:** Pins active, `calibration_ready`,
     `paused_budget`, and `paused_error` runs at the top (`Review Calibration`,
     `Promote to full`, `Resume`, `Delete`) and caps completed history with a
     **`Show all`** toggle.
3. **Tab 3 — `Content Groups`:** Dedicated tab for dashed **`CLIP est.`**
   unsupervised clusters (`border-style: dashed`, `Fast Unsupervised Estimate` badge)
   with **search**, **sort**, **`Auto | Custom`** mode switcher, `Recompute`,
   expandable cluster rows, thumbnail strips, Most/Least Typical switcher, and
   **bounded scroll**.

### 3.5 Analyst (`ChatPage` & Split Pane — `/datasets/:id/chat`)

Preserves thread list (hidden in narrow split panes), editable title, Provider and
`ModelPicker`, `What gets sent`, `ContextMeter`, and composer attachments, adding:

- **Conditional provider-agnostic GPU / Plan status strip** below the chat header:
  on local providers, shows degraded local GPU handoff state (`SHRUNK`, `UNLOADING`,
  `UNLOADED`), `Waiting for LLM slot`, or `GPU busy · {job}` on scoped `409`
  (`X-Crucible-Error-Code: gpu_busy`, auto-clearing once no GPU hold remains) — hidden on
  remote APIs; for **any** provider (local or remote), shows a compact plan token budget
  meter when a plan is active/paused in the thread. **Completely hidden when neither a local
  GPU state nor an active/paused plan is present.**
- **Decision 27 `PlanCard` polish:** Accurate `Tier 0 · Auto` and
  `Tier 1 · Reversible` badges, server-authored `details`, zero Tier 2 steps,
  automatic GPU handoff as a non-numbered phase divider (only on local providers with
  `llm_gpu_handoff` enabled), Tier 1 double opt-in footer
  (linking `Settings → Analyst` when disabled, unchecked per-plan checkbox when
  enabled), Calibration / Visual Audit (`VisualAuditReviewModal` using `1×1` or
  `4×1` frames) / Budget / Error pause wakeup cards, and completion footer
  (`Open in Gallery`, `Save as Label`, `Export this Set`, per-step Tier 1 `Undo`,
  pre-plan snapshot link).
- **Split View polish:** Verified inside `PaneContainer` with `32px` `PaneHeader`s
  on both panes and clean layout down to `400px` pane width.

### 3.6 Runs (`/datasets/:id/runs`)

Adds **2 underline `.tabs`**:

- **Tab 1 — `ComfyUI Runs`:** Preserves `StartRunForm`, `ActiveRun`, and
  `RunHistory` 1:1.
- **Tab 2 — `Analyst Plans`:** Dataset-wide list of active, paused, completed, and
  cancelled Analyst plans across all chat threads, backed by a new dataset-level
  `GET /api/v1/datasets/{id}/plans` list endpoint (alongside existing per-chat plan
  listing). Shows status badge, title, step progress, provider/model, token usage
  vs. cap, clickable `Image Set` pill, `Open in Chat` / `Resume / Review`, and a
  clean 0-plan empty state.

### 3.7 Export (`/datasets/:id/export`)

Preserves the 2-column builder and adds:

- **Aligned active `Image Set` scope header:** Matches Gallery's emerald set pill
  visual language when opened via `Export this Set` (`exportSetId` /
  `exportSetPart`), showing exact part label and one-click `Switch to full dataset`.
- **Recent Exports provenance card:** Compact collapsible card at the bottom of the
  right column listing recent `dataset_exports` rows (Export ID, timestamp, format,
  image count, linked Snapshot + clean/`dirty` badge, linked Image Set, and
  `.crucible-export.json` / `provenance_warning` status), backed by a new
  `GET /api/v1/datasets/{id}/exports` list endpoint.

### 3.8 Versions (`/datasets/:id/versions`)

Unchanged in this pass. Only its sidebar quick-switcher moves into Row 2 of the
Dataset + Version switcher card, and its navigation link moves under
`SHIP & ITERATE`.

### 3.9 Settings (`/settings`)

Preserves all 10 live tabs (`Gallery`, `Captioning`, `Labels`, `UI Behavior`,
`Quality Thresholds`, `Versioning`, `LLM Providers`, `Analyst`, `ComfyUI`,
`API Keys`) with three targeted additions:

- **`UI Behavior`:** `Show Booru Browser in sidebar` toggle (default **ON**;
  switches the bottom Utility Dock between 4 and 3 slots across Global and Dataset
  views).
- **`Gallery`:** `Show compact attribute summary on cards` toggle (default **ON**
  when axes exist; no effect on 0-axis datasets).
- **`LLM Providers`:** Live provider-agnostic handoff status readout beside
  `Local GPU Handoff` (plus a clarifying note under `Analyst` that Tier 1 also
  requires per-plan confirmation on each `PlanCard`).

## 4. M14 `Training` UI Blueprint (Ships in M14, Not M13 Pass)

Adds **`+1` sidebar item** (`Training`, `/datasets/:id/training`) at the end of
`SHIP & ITERATE` (`Versions → Export → Training`) in
`frontend/src/components/layout/SidebarDatasetNav.tsx` (and `SWITCHABLE_SUBPAGES` in
`frontend/src/components/layout/DatasetSwitcherRow.tsx`).

### 4.1 7-Site Pane/Routing Checklist + Analyst Context

When M14 lands `TrainingPage`, wire all 7 pane/routing sites from
`docs/dev/panes-routing.md` plus Analyst page awareness:

1. `frontend/src/pages/lazyPages.ts` — single `React.lazy` export for `TrainingPage`.
2. `frontend/src/App.tsx` — `<Route path="training" element={<TrainingPage />} />`.
3. `frontend/src/components/pane/PageRenderer.tsx` — `case "training"` (unkeyed,
   with `prevDatasetId` reset effect so active CLIP-check/import state resets on
   dataset switch).
4. `frontend/src/contexts/PaneContext.tsx` — add `"training"` to `PageType`.
5. `frontend/src/utils/paneRoute.ts` — add `/training` regex above generic dataset
   match + `viewToPath`.
6. `frontend/src/components/layout/topBarConstants.ts` — `training: "Training"` in
   `PAGE_LABELS`.
7. `frontend/src/components/pane/PaneHeader.tsx` — add `Training` to `PAGE_OPTIONS`
   and `NEEDS_DATASET`.
8. `backend/services/analyst_context/contracts.py` — add `Training` to `OTHER_PAGES`.

### 4.2 Surface Anatomy

- **Header & empty state:** `Training` header with `Ask Analyst`
  (`useOpenChatBeside`) and `+ Import Run` primary button. At 0 runs, render a calm
  empty-state panel explaining `.crucible-export.json` auto-linking and Generic
  Folder import, with `+ Import Run` and `Go to Export` links.
- **CLIP Memorization Alert:** Conditional red-bordered banner shown when any
  imported sample exceeds `cos > 0.92` against its linked training set, with a
  direct **`Inspect culprit in Gallery`** CTA jumping to the matched source image's
  `ImageDetailPage` (or opening beside in Split View).
- **Collapsible, filterable `Training Runs` panel:**
  - Search input, dynamic **base-model filter** populated from imported runs, status
    filter, and **`Cards | Compact table`** toggle with **1-click `A` / `B` compare
    pills** on each run.
  - Displays run name, lineage (`parent_run_id`), linked snapshot/export + amber
    `dirty` snapshot badge when `version_dirty` was true, normalized hyperparams,
    frozen **Attribute Mix** stacked bar (**cleanly hidden on 0-axis datasets**),
    optional CSV loss sparkline, inline editable Run Notes, collapsible `Raw Config`
    viewer badged `Local UI only — never sent to Analyst`, `Run CLIP Check`, and
    PM-021-safe `Delete` (unmount sample `<img>` nodes before calling DELETE).
- **Dynamic `Checkpoint Sample Comparison`:**
  - `.seg` toggle between **`Run A ⇄ Run B`** and **`Step progression`**, prompt
    search, and **`Flagged only (>0.92)`** filter.
  - Responsive grid (1–3 columns across narrow split panes and full width) showing
    aspect-preserving sample thumbnails, `{run} @ {step}`, and clickable CLIP
    nearest-neighbor cosine badges (`>0.92` jumps to culprit).
- **Preview-first `+ Import Run` modal (`ModalShell`):**
  - **`AI-Toolkit` mode:** Folder picker → safe YAML parse (`yaml.safe_load`) →
    `.crucible-export.json` auto-link receipt (Dataset, Export #, Snapshot +
    clean/`dirty`, Image Set), parsed hyperparams preview, and selective checkpoint
    checkboxes before any sample copy.
  - **`Generic Folder` mode:** Folder picker + live **step-regex tester**, manual
    Snapshot/Export linker, optional `parent_run_id` lineage selector, optional
    hyperparams/CSV loss inputs, and selective checkpoint checkboxes.

## 5. Future-Proofing Hooks

| Upcoming / Later Item | Reserved Hook (Zero Shell Churn) |
|---|---|
| **Compare Tray** | `TopBar` right status area stays quiet at rest (`Ready`), leaving room for a clickable `Compare (N)` badge only while items are staged; `SelectionToolbar` stays compact via `More · N`. |
| **Cross-Dataset Duplicates (#9)** | `Datasets` page header action cluster (`Find duplicates` / `Tools ▾`) — zero new global sidebar routes needed. |
| **Face Similarity (#90)** | Slots inside Gallery's modular `FiltersPanel` (beside Style Similarity) + `Score images` + `ImageDetailPage`. |
| **Rating (M4, held)** | Capping `ImageCard` attribute tags to 1 compact line preserves card height for a future slim 1–5 star row. |
| **Guided Onboarding & Walkthroughs** | Standardizes non-blocking `? PageGuide` (`useFixedPopover`) + `Datasets` `GettingStartedCard`. |
| **Toggle Thumbnails (#48)** | Slots into Gallery's uncluttered toolbar right cluster and `Settings → Gallery`. |

## 6. Two-Session Implementation Split (M13 UI Placement Pass)

Split the M13 placement pass into two focused, independently shippable sessions
ahead of M14:

### Pass A — Shell, TopBar, Settings, Runs & Export (Complete — PR #321, 2026-12-28)

1. **Sidebar refactor:** Exact `240px` shell, stacked brand header, flat native
   `Datasets` row at the same Y across Global and Dataset views, `RECENT DATASETS`
   in Global view, compact Dataset + Version switcher card, 4 lifecycle groups
   (`CURATE`, `REFINE`, collapsible `AUTOMATE`, `SHIP & ITERATE` ordered
   `Versions → Export` with `Training` reserved below `Export` for M14) with
   uniform `Line + bold` hairline dividers above all four groups (including
   `CURATE`), and the consistent pinned bottom Utility Dock
   (`Booru · Files · Logs · Settings`) on both Global and Dataset views.
2. **Settings additions:** `Show Booru Browser in sidebar` under `UI Behavior`
   (default ON, 4-to-3 dock collapse), `Show compact attribute summary on cards`
   under `Gallery`, and live provider-agnostic handoff readout under
   `LLM Providers`.
3. **TopBar upgrades:** Complete `PAGE_LABELS` breadcrumbs (`bulk-edit`,
   `consolidate`, `versions`, `runs`, `video`), conditional amber
   `Plan paused · {reason}` (and running plan) pill beside ComfyUI's `Run paused`,
   and conditional provider-agnostic urgent GPU contention / slot-wait pill (hidden
   when idle or on remote APIs).
4. **Runs → `Analyst Plans` tab:** Two underline `.tabs` (`ComfyUI Runs` |
   `Analyst Plans`) backed by a new dataset-level `GET /api/v1/datasets/{id}/plans`
   list endpoint.
5. **Export provenance card:** Aligned active `Image Set` scope header + compact
   **Recent Exports** provenance card (`dataset_exports` + `.crucible-export.json`
   status) backed by a new `GET /api/v1/datasets/{id}/exports` list endpoint.
6. **Verification & docs:** Backend pytest for the two new list endpoints, frontend
   `npm run build` + `npm run typecheck:e2e`, Playwright E2E coverage for sidebar/
   TopBar/Runs/Export, and same-change user docs updates (`docs/*.md`, `README.md`)
   + `scripts/check_docs.py`.

### Pass B — Curation Surfaces (Gallery, ImageDetail, Health 3-Tab Scaling & Analyst) (Complete — 2026-12-28)

1. **Gallery upgrades:** Zero-vertical-push inline emerald Toolbar Set Pill
   (`● Quota Set #N · Keep (M) ▾ | ×`) + anchored Set Scope Popover (`Keep /
   Runner-ups`, `Export this Set`, `Save as Label`, `Back to my filters`,
   `Exit Set`); removable active attribute filter chips + conditional amber
   `Stale (N)` chip; optional 1-line `.attr-tag` on `ImageCard` (ON by default when
   axes exist, 0-axis invisible) + `.on-media` stale dot; dashed `CLIP est.` group
   styling; 5-Primitive Legend inside `? PageGuide`.
2. **ImageDetail upgrade:** Elevated `AttributesPanel` with `AI`/`Manual` provenance
   badges, staleness reason callout (`Mark verified`), and 1-click manual override.
3. **Health 3-tab scaling:** Underline `.tabs` (`Findings` | `Attributes` |
   `Content Groups`, 0 extra sidebar items). Tab 1 adds `Stale Attributes` finding
   and keeps `NotesRail`, 5 tiles incl. `Info`, `GoalCard`, `OutdatedFlagsBanner`,
   snapshot deltas, and `DismissedList`. Tab 2 delivers the 3 collapsible internally
   bounded panels (`Structured Axes` with search/category/`Cards | Compact table`,
   sticky-header `2D Cross-Axis Coverage Matrix` with `⇄ Swap`/`Quota target
   shading`/`Shortfalls only`, and `Batch Tag & Calibration History` pinning
   active/review runs + `Show all`). Tab 3 hosts dashed `CLIP est.` `Content Groups`
   with search, sort, `Auto | Custom`, and bounded scroll.
4. **Analyst polish:** Conditional provider-agnostic local GPU handoff / plan token
   status strip (hidden when idle or on remote APIs), Decision 27 `PlanCard` polish,
   and narrow Split View (`32px` `PaneHeader`) verification.
5. **Verification & docs:** Frontend `npm run build` + `npm run typecheck:e2e`,
   Playwright E2E coverage for Gallery set popover/chips, ImageDetail attributes,
   Health 3 tabs, and Analyst status strip/PlanCard, plus same-change user docs
   updates (`docs/*.md`) + `scripts/check_docs.py`.
