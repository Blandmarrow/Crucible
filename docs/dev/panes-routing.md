# Panes and routing: the app shell

This file covers the shell every page renders inside: the Sidebar's active-dataset rule, the
split-view pane manager (`paneStore`, `PaneContext`, the `pane/` components and their `App.tsx`
integration), and route-level code splitting including the six-site checklist a new routed page
must satisfy. The state a page itself uses is in `docs/dev/frontend/core.md` and its constants in `docs/dev/frontend/constants.md`,
job progress in `docs/dev/frontend/jobs.md`, job-completion cache invalidation in `docs/dev/frontend/invalidation.md`, and the CSS tokens and
modal conventions in `docs/dev/styling.md`.

### Layout

**Sidebar** (`240px`, constrained with `gridTemplateRows: "minmax(0, 1fr)"` on the root shell grid and `minHeight: 0; overflow: hidden` on `<aside>`) uses `useMatch("/datasets/:datasetId/*")` (not `useParams`) to detect the active dataset, because the Sidebar renders outside the `<Routes>` tree and `useParams` would always return `{}` there. In split view the URL follows the first pane (`FirstPaneUrl`, § Split view pane manager), so this is the first pane's dataset.

- **Global vs. Dataset contexts with fixed top/bottom landmarks:** Directly below the `49px` brand header sits a fixed `Datasets` link with count badge (identical Y in both views), and directly above the three stacked hardware meters (`CPU`, `RAM`, `GPU`) sits a pinned **Utility Dock** (`Booru · Files · Logs · Settings`, collapsing from 4 to 3 columns via `uiPrefsStore.showBooruInSidebar`; `Logs` shows a `--bad` dot when `errorCount > 0`). Both live inside `<nav aria-label="Primary navigation">` alongside the scrollable middle section so arrow-key navigation covers all links (with `isInOverlay(e)` guarding open popovers).
- **Global body:** `Recent datasets` (up to 6 MRU-opened datasets from `RECENT_DATASETS_KEY`, filled from most recently updated live datasets).
- **Dataset body:** A compact bordered **Dataset + Version switcher card** (Row 1: `usePopover` switcher navigating Pane 1 to the same sub-page, falling back to `gallery` from item detail; Row 2: embedded `SidebarVersionPanel` when a branch exists) followed by four lifecycle groups with uniform hairline dividers: **Curate** (`Gallery`, `Score images`, `Stats`, `Health` with error+warn count badge, `Analyst` with open-beside button and active pulse dot), **Refine** (`Captioning`, `Bulk Edit`, `Consolidate Tags`), collapsible **Automate** (`SIDEBAR_AUTOMATE_COLLAPSED_KEY`, active/paused dot when collapsed; `ComfyUI`, `Runs` with live/paused tail count — `hooks/useSidebarData.ts` keeps both live by polling `["runs", datasetId]` every 2 s while any run is `running`, invalidating `["runs", datasetId]` on `useJobStore` status changes for that dataset mirroring `RunsPage.tsx`, and refreshing `PAUSED_RUNS_KEY` when paused runs change), and **Ship & Iterate** (`Versions`, `Export`, `Training` with run count badge from `useSidebarData.ts`).
- **TopBar (`49px`):** `PAGE_LABELS` maps dataset route segments (`gallery`, `captioning`, `quality`, …, `runs`, `training`), while global routes (`Booru Browser`, `File Browser`, `Settings`, `Logs`, `Compare`, `Datasets`) are handled by explicit `useMatch(...)` branches in `Breadcrumbs()`. Beside ComfyUI's `Run paused` pill (`PausedRunsPill`), TopBar conditionally renders Analyst Plan pills (`PausedPlansPill`: `Plan paused · {reason}` / `{N} plans paused`, plus `Plan running · Step X/Y` from `GET /api/v1/plans`, syncing Pane 1 directly in split view on click) and a provider-agnostic urgent GPU pill (`GPU busy · {job}` / `Waiting for LLM slot` from `GET /api/v1/providers/runtime-status`, hidden when idle or remote-only). When paused plans or paused runs belong to one dataset, the plural pill links directly to that dataset's `Runs` page (`?tab=plans` for plans, `?tab=comfy` for ComfyUI runs); when they span multiple datasets, clicking opens a `usePopover` dialog (`topbar-paused-plans-popover` / `topbar-paused-runs-popover`) listing each paused item with its dataset name so none are hidden. `RunsPage` gates `?tab=plans` reads and writes to routed mode / Pane 1 (`firstLeafId`) so secondary split panes never leak or mutate Pane 1's URL.

### Split view pane manager

Allows the main content area to be split into any number of nested panes, each independently showing any page with its own dataset selection.

**Data model** (`frontend/src/store/paneStore.ts`):

```
PaneLeaf  { type: "leaf"; id: string; view: PaneView }
PaneSplit { type: "split"; id: string; direction: "horizontal"|"vertical";
            sizes: [number, number]; children: [PaneTree, PaneTree] }
PaneView  { page: PageType; datasetId?: string; imageId?: string;
            videoId?: string; subfolder?: string; sourceVideoId?: string; filter?: string;
            exportSetId?: string; exportSetPart?: "keep" | "extra" | "runner_up";
            compareIds?: string[]; compareFrom?: "dups"; chatId?: string }
```

All tree mutations (`splitNode`, `closeNode`, `updateLeafView`, `updateSplitSizes`, `updateFirstLeaf`) are pure functions — the store holds a single immutable `layout: PaneTree` root. `syncFromRoute(view)` updates only the first leaf (left-to-top traversal) when URL navigation occurs, preserving all other panes.

**Context & hooks** (`frontend/src/contexts/PaneContext.tsx`, `frontend/src/hooks/`):

| Hook | Purpose |
|---|---|
| `usePaneDatasetId()` | Returns `ctx?.view.datasetId ?? useParams().datasetId` — works both inside and outside pane mode |
| `usePaneImageId()` | Same pattern for `imageId` |
| `usePaneVideoId()` | Same pattern for `videoId` |
| `usePaneGallerySubfolder()` | Same idea for `subfolder`, except the routed-mode source is `useSearchParams().get("subfolder")` rather than a route param — a subfolder is a filter, not an identity, so there is no route segment for it. **Not a `??` chain, unlike the three rows above**: inside a pane it returns `ctx.view.subfolder` and stops. `usePaneNavigate`'s `go` sets the pane view, and only the first pane's moves the URL, by path alone, so in split view the URL can still carry a query string routed before the split — falling through to it would apply one pane's deep link to its neighbour, and applying one resets that gallery to page 1. `""` is a real value (the dataset root); `undefined` means no link asked for anything. `GalleryPage` applies it once per *change* so a deep link never fights the sidebar — see `docs/dev/video/ui.md` |
| `usePaneGallerySourceVideo()` | The lineage sibling of the row above, with the same pane-wins-outright rule: `ctx.view.sourceVideoId` inside a pane, `useSearchParams().get("source_video_id")` outside. Gallery-only, a deep-link target for "every frame this video produced". Unlike `subfolder`, `""` carries no meaning — the value is an opaque uuid. `routeToView` parses the pathname only, which is exactly why the query string carries it in routed mode. See `docs/dev/video/ui.md` |
| `usePaneGalleryFilter()` | The gallery's `?filter=` deep link (M12) with the same pane-wins-outright rule — `ctx.view.filter` inside a pane, `?filter=` outside — plus `consume()`, which strips it from the URL (`replace`) or clears it from the view once applied. Unlike its two siblings it is consumed, because it replaces every gallery filter and would otherwise re-apply on the next mount. See `docs/dev/gallery/state.md` § The `?filter=` deep link |
| `usePaneExportSet()` | The Export page's one-shot fixed-set deep link (from Gallery's **Export this Set**), with the same pane-wins-outright + `consume()` contract: `ctx.view.exportSetId` / `ctx.view.exportSetPart` inside a pane, `?image_set=` / `?image_set_part=` outside. `ExportPage` consumes it once applied (after its `datasetId`-change reset) so clicking **Switch to full dataset** stays cleared in split view |
| `usePaneCompareIds()` | The Compare page's id list: `ctx.view.compareIds` inside a pane, the comma-separated `?ids=` outside, with the same pane-wins-outright rule as the two rows above. Unlike them it is the page's identity, not a one-shot deep link: `ComparePage` writes the list back as panes are removed or reordered. See `docs/dev/gallery/compare.md` |
| `useOpenBeside()` | Opens a page in the **neighbouring** pane, `neighbourLeafId(layout, paneId)`: the first leaf of the other half of the split holding the caller, which then becomes active. With one pane, or outside split view, it is `go`. Compare uses it so the gallery that asked stays on screen, and Compare's own Open button uses it for the detail view. With `opts.split` it never replaces the caller: no neighbour means a new pane through the store's `openBeside`. The analyst chat's own buttons use that (`docs/dev/analyst/chat-ui.md` § Open beside) |
| `usePaneNavigate()` | Returns `{ go(url, view, opts?), back(fallbackView) }`. **Inside a pane**: calls `paneStore.setView(paneId, view, opts)`; in the first pane the store also moves the URL (`FirstPaneUrl`, below), so `opts.replace` applies there and nowhere else, since the other panes have no history of their own. **Outside**: calls `navigate(url, { replace: opts?.replace })`. `ImageDetailPage`'s cross-page arrow navigation passes it so the browser history does not fill with one entry per image. **`back(fallbackView)` pops only where the URL follows the page and the entry before is the app's**: outside split view or in the first pane (`isRoutedPane`), with React Router's `history.state.idx` above 0. That number is 0 on the entry a deep link, typed URL or new tab loads and survives a reload, so a pop never leaves the app. Otherwise it shows `fallbackView` with `replace`: the other panes have no history to pop. It replaced, in the first pane, from PR #214 until the M12 review: that left the browser's own Back one press behind, on a duplicate entry. `frontend/e2e/detail-back.spec.ts` covers all four cases. All intra-app navigation that may occur inside a pane MUST use this hook; raw `navigate()` calls change the URL and trigger `RouteSyncer` which only updates pane 1. |

**Components** (`frontend/src/components/pane/`):

- `PaneContainer` — recursive renderer; splits use `react-resizable-panels` `Group`/`Panel`/`Separator` with `orientation` prop. Installed version exports `Group`, `Panel`, `Separator` — NOT `PanelGroup`/`PanelResizeHandle`. `onLayoutChanged` receives `{ [panelId]: number }` keyed by `id` prop on each `<Panel>`. Pass explicit `"%"` strings (`defaultSize={`${node.sizes[0]}%`}`, `minSize="15%"`), never bare numbers: `react-resizable-panels` v4 treats bare numbers as pixels, which set `flex-basis: 62px` on the first render before `Group`'s layout effect ran and made warm-cache children like `ImageDetailPage`'s caption textarea measure at ~30 px wide. The leaf content wrapper is `display: flex; flexDirection: column` so that pages whose root div uses `flex: 1, overflowY: "auto"` (StatsPage, QualityPage, CaptioningPage, ExportPage, DatasetsPage) correctly fill the pane height and show a scrollbar. Pages that use `height: "100%"` instead (GalleryPage, FileBrowserPage) also work because `height: 100%` resolves against the flex container's definite height.
- `PaneHeader` — 32 px header per pane: page-type `<select>`, dataset `<select>` (for pages in `NEEDS_DATASET`), split-H / split-V / close buttons.
- `PageRenderer` — switch over `view.page` → renders the matching lazy page component from `pages/lazyPages.ts`, wrapped in its own `<Suspense>` (see § Route-level code splitting).

#### A pane's dataset is part of a page's identity

Two gestures change a page's dataset **without unmounting it**: switching a pane's dataset in
`PaneHeader` (updating `view.datasetId`), and switching datasets from the Sidebar's Dataset
switcher in routed mode (updating `:datasetId` on the same `<Route>` element). A page seeding
per-dataset state in `useState` initializers therefore keeps the *previous* dataset's state,
while any persist effect with `datasetId` in its dep array happily re-fires and writes that
state under the **new** dataset's key. The old dataset's remembered state is destroyed and the
new one's is never read.

Three pages carry `key={view.datasetId}` in `PageRenderer` — and the exact same three routes
in `App.tsx` are wrapped in `DatasetKeyedRoute` (`<ErrorBoundary key={datasetId}><Component /></ErrorBoundary>`
keying on `useParams().datasetId`) — so a dataset change arrives as a fresh mount in both split
view and routed mode:

| Page | What leaked without the key |
|---|---|
| `GalleryPage` | the whole `gallery-state-${datasetId}` blob — page, sort, every filter |
| `TagConsolidatePage` | dataset A's analyzed tag-merge mapping, appliable to B (data corruption) |
| `VersionsPage` | A's branch id written under B's key, and A's snapshot left in an open confirm dialog while the mutation targets B |

**The other dataset pages must not be keyed.** `CaptioningPage`, `QualityPage`, `StatsPage`,
`ExportPage`, `BulkEditPage`, and `ComfyPage` already re-seed through a `prevDatasetId` effect
(e.g. `ExportPage.tsx` ~L338-367), and `RunsPage` keeps its per-dataset plan/folder in
`perDataset[datasetId]` while resetting transient rewrite/dry-run state on dataset switch —
a remount would *harm* them: each holds an `activeJobId`/`detectJobId` in local state with no
re-adoption path, so keying them drops a running job's progress bar and the
`invalidateQueries` its completion fires. `TrainingPage` stays unkeyed as well, resetting its
transient filters, selections, banners, and modals in `useTrainingPageState.ts` via a
`prevDatasetId` effect (its live CLIP check progress comes from `jobStore`).
`ImageDetailPage`/`VideoDetailPage` seed nothing per-dataset and must not be keyed either —
their arrow navigation changes `imageId` under a constant `datasetId`.

Accepted costs of the three keys: a rescan or import started from the gallery loses its
completion toast if the dataset switches away mid-job (without the key those effects fire
against the *wrong* dataset, so the key is a strict improvement); `autoRescannedRef` resets,
so auto-rescan-on-open can re-fire when returning to a dataset in the same pane, which is
already what visiting via `DatasetsPage` does; an in-flight `tag_consolidate` analyze is
orphaned rather than applied to the wrong dataset.

Outside the page routes, `components/layout/SidebarDatasetNav.tsx` also keys `SidebarVersionPanel` on `datasetId` so
switching datasets unmounts its expanded state, open restore modal, and `BranchSelector`'s
in-flight checkout job state rather than letting checkout state cross datasets.
`frontend/e2e/gallery-restore.spec.ts` (split-view pane switcher) and
`frontend/e2e/ui-placement-pass-a.spec.ts` (Sidebar dataset switcher on Gallery and
Consolidate Tags) pin this isolation.

**App integration** (`frontend/src/App.tsx`):

- `MainContent` renders `<PaneContainer node={layout}>` when `paneStore.enabled`, otherwise the normal `<Routes>` tree.
- `RouteSyncer` (child of `BrowserRouter`) uses `useEffect` on `location.pathname` to call `syncFromRoute()` when pane mode is active — keeps the primary pane in sync with sidebar/URL navigation.
- `FirstPaneUrl` is the other direction. When the store changes the first pane's view (`setView` on it, from a click inside the pane, its header's pickers or a page's own update, or `closePane` making another pane first), it calls the navigator `FirstPaneUrl` registers with `setFirstPaneNavigator`, which moves the URL to `viewToPath(view)` (on the same path it only replaces a changed
  query, Compare's ids). `RouteSyncer` skips the one path change the navigator just made
  (`paneEcho`): the pane already shows it, and a sync would strip a deep link before the
  page applied it, or seed the routed chat over the one the pane picked when closing the
  first pane promotes a chat pane. `usePaneNavigate`'s `back` pops the history entry when the one
  before is the app's, and otherwise replaces it (the hook's row above). The Sidebar reads the active dataset from the URL (§ Layout), and before this `usePaneNavigate`'s `go` only set the pane's view and never moved the URL, so a dataset opened inside the first pane left the Sidebar on the previous one, and a reload put the pane back there (review pass ruling 1, PR #214). `routeToView` and `viewToPath` live together in `utils/paneRoute.ts`.
- Toggle: `<Columns2>` icon button in `TopBar` calls `paneStore.toggleEnabled()`.

#### The layout survives a reload

`paneStore` saves `enabled`, the tree and the active pane under `PANE_LAYOUT_KEY`
(`docs/dev/frontend/storage-keys.md`), debounced 250 ms because a divider drag updates the sizes on
every frame and flushed on `pagehide`, so a change just before a reload or a Restart is
kept. It restores them when the store is created. It was added for M12 phase 2e,
so a chat pinned beside the work comes back after a reload (`docs/dev/analyst/chat-ui.md`
§ Open beside). Three rules:

- **One-shot deep-link targets are not saved**: `subfolder`, `sourceVideoId`, `filter`,
  `exportSetId`, and `exportSetPart` (`ONE_SHOT` in `paneStore.ts`)
  are each applied once per change, so restoring one would re-apply it over what the user
  has chosen since. Identities are saved: `datasetId`, `imageId`, `videoId`,
  `compareIds`, `chatId`.
- **A saved tree is checked node by node and dropped whole if anything is off**: each
  node's shape, the id fields' types, `compareIds` as a list of strings, and a page this
  build does not know (`isPageType`, whose record of every `PageType` fails the
  build when a new page is missing). A dev and a production install on one origin share the
  key, and may not know the same pages.
- **The first pane still follows the route.** `RouteSyncer` overwrites the first leaf from
  the URL as usual, so after a reload it shows what the address bar says, and the other
  panes show what they did. The route carries only the path, so when the sync leaves the
  leaf where it is (same page, dataset, image and video) `updateFirstLeaf` keeps what is the
  page's identity, its `chatId` and Compare's ids, and drops the one-shot targets, as a
  reload does: kept, a remounted gallery would apply its link again (PM-012). A `chatId`
  the sync brings still wins, and `RouteSyncer`
  seeds it from `chatStore.openChat` for the routed chat page as split view turns on.

**Settings and Logs step outside split view.** They have no `PageType`, so with split
view on they could not be reached at all (`routeToView` maps them to Datasets), and a
restored layout would keep it that way across reloads. `MainContent` renders the routed
tree for `/settings` and `/logs` whatever `enabled` says (`isRoutedOnly`), and `RouteSyncer`
does not sync from them; the panes are back on the next dataset page.

A saved dataset that has since been deleted, or one from another install sharing the
origin, is the page's to handle, as when a dataset is deleted under an open pane. The pane
header's dataset select shows "— missing dataset —" for it rather than the first name in
the list, and a dataset switch clears the pane's `chatId`, since a chat belongs to one
dataset.

`openBeside(fromPaneId, view)` is the store's "show this next to that" action: the
neighbouring pane (`neighbourLeafId`) when there is one, otherwise a new pane split off
`fromPaneId` at 62/38, and with split view off it turns it on with a placeholder left pane
that `RouteSyncer` fills from the route. That placeholder is only for a layout of one pane:
panes the user arranged before turning split view off are kept by the toggle, so they come
back as they were and the view opens beside the first of them, as with split view on. A
fresh two-pane split there threw the arrangement away, and the save overwrote it 250 ms
later (the final review of 2026-12-16). `useOpenChatBeside` looks through those kept panes
for the dataset's chat too, the first pane's aside, since the route is about to take that
one. It returns the pane it used. **It never uses the
first pane**: the sidebar drives that one, so anything opened there would be replaced by
the next click. With no `fromPaneId` (a caller outside any pane, like the sidebar) it opens
beside the first pane, not the active one; a neighbour that is the first pane means a split
instead. `useOpenBeside`
predates it and only reuses or replaces, unless called with `split`, when it falls back
to this action; `useOpenChatBeside` is its first caller.

### Route-level code splitting

Every page is `React.lazy`-loaded through **one** module, `frontend/src/pages/lazyPages.ts`, so each page ships as its own chunk instead of being pulled into the initial bundle. Its module docstring carries the full rationale.

Two rules, neither of which any tool enforces:

- **Add a page by adding a line to `lazyPages.ts`** — never by importing the page directly in a consumer. A direct `import GalleryPage from "./pages/GalleryPage"` compiles, lints and tests clean while silently folding that page back into the index chunk. The only symptom is a fatter `index` bundle in `npm run build` output.
- **Both consumers import from that module**, never from a second copy. `App.tsx` (single-view `<Routes>`) and `components/pane/PageRenderer.tsx` (split view) must resolve a given page to the *same* lazy component identity, or toggling a pane between single- and split-view remounts the page from a second chunk and loses its state.

**A *routed* page touches six sites**, not just `lazyPages.ts` — the checklist, as `video-detail` exercised it: `pages/lazyPages.ts`; `App.tsx`'s lazy import and its `<Route>`; `PageRenderer`'s switch; `contexts/PaneContext.tsx` (the `PageType` union, plus any id the page needs — `videoId`); `routeToView` in `utils/paneRoute.ts`, where a `/datasets/:id/…` sub-route regex must sit **above** the generic dataset-page match, which would otherwise also match (and `viewToPath` beside it, the reverse, for a page whose URL is not `/datasets/:id/<page>`); and the id accessor, `usePaneVideoId` in `hooks/usePaneDatasetId.ts`. Miss one and the page works in single view but not in a pane, or the reverse. One more site fails more quietly, and belongs on the same checklist: `PAGE_LABELS` in `components/layout/topBarConstants.ts` names the page in the breadcrumb, and a page without an entry shows its raw id (`chat` did, until the M12 review).

A page that must also be **pickable** from a pane's page selector touches a seventh:
`PaneHeader`'s `PAGE_OPTIONS` (and `NEEDS_DATASET`, if it takes one) — which is why
`docs/dev/workspace.md` names `PaneHeader` as a site for `BooruPage`. The checklist gets away
with six because `video-detail` and `image-detail` are deliberately absent from both: you
reach them by clicking a card, never by choosing them from a dropdown with no id to hand.
`compare` is the third such page, and the first routed page outside `/datasets/…` that
is not pickable either. `PaneHeader` shows all three as a **disabled** current option
(`UNPICKABLE_LABELS`), so a pane's selector names its page rather than displaying its
first option, "Datasets". A new unpickable page adds its label there.

Each consumer owns its own `<Suspense>`: `App.tsx` wraps the whole `<Routes>` tree, while `PageRenderer` wraps per pane — a per-pane boundary is deliberate, so a pane still fetching its chunk shows its own fallback instead of blanking a sibling pane that is already rendered.
