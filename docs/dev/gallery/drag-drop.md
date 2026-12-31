# Gallery drag & drop: manual ordering and dragging onto subfolders

This file covers the base drag-and-drop wiring in `GalleryPage`: the `DndContext` spanning
the sidebar and the grid, the droppable-id namespaces, collision detection, the drag overlay,
dragging image cards onto subfolder rows, manual `sort_order` ordering, and dropping OS files
onto the grid to upload. Target-readability feedback, dragging a subfolder onto another, and
dropping cards onto a side-by-side analyst chat pane live in
`docs/dev/gallery/drag-gestures.md`. Selection, filters, sorting and the subfolder sidebar's
buttons and menus are elsewhere in the Gallery family; the hub, `docs/dev/gallery.md`, routes
from a code path to the file that owns it. The action modals the toolbar shares with this page
are in `docs/dev/frontend/core.md` § Frontend state (the `SelectionToolbar` bullets).

## Manual image ordering

`Image.sort_order: int | None` (nullable, default `NULL`) — stores the custom display position of an image within its `(dataset_id, subfolder)` scope. `NULL` means no custom order has been assigned; such images sort last (`NULLS LAST`) with `rowid ASC` (insertion order) as a tiebreak, as every gallery sort has (`docs/dev/gallery/filters.md`).

**Activation**: the gallery sort dropdown includes a **"Custom order"** option (`sort=sort_order`). When it is selected for the first time and no image in the current page has `sort_order` set, the frontend silently initialises order from the current page's arrangement by calling `PATCH /images/batch/reorder` with `pageOffset + index` values so that page 2+ images receive sort_orders starting at `(page-1)*pageSize` rather than 0.

**Drag-and-drop**: every card is a `SortableImageCard` in **every** sort mode — the entire card surface is the drag handle (listeners spread on the outer wrapper). The `DndContext` is likewise unconditional and spans the sidebar as well as the grid (see § Drag images onto subfolders); only `SortableContext` — and therefore reordering — is gated on "Custom order". `PointerSensor` with `activationConstraint: { distance: 8 }` lets short clicks still navigate to the detail page. In custom order, `handleDragEnd` falls through its subfolder branch and calls `arrayMove` for an immediate optimistic `qc.setQueryData`, then fires `reorderMutation` (`PATCH /images/batch/reorder`) to persist.

**Renumber Files button**: visible in the gallery toolbar only when "Custom order" is active. Opens a `ConfirmDialog`, then calls `POST /images/bulk-rename` with `sort_by_sort_order: true` — renames every image in the current subfolder to `{subfolder_slug}_001.ext`, `_002`, … in drag order. Useful before export to make filenames reflect training sequence.

**`PATCH /images/batch/reorder`** (`backend/routers/images.py`): accepts `{ dataset_id, updates: [{id, sort_order}] }`. Validates all IDs belong to `dataset_id`, then bulk-updates `sort_order` via `sa_update`. Returns `{ updated: int }`.

**Upload append**: new uploads are appended to the end of the custom order only when *every* existing image in that `(dataset_id, subfolder)` already has `sort_order` set (checked via `COUNT(id) == COUNT(sort_order)` + `MAX(sort_order)`). If any image lacks a `sort_order`, the subfolder is treated as unordered and new uploads receive `NULL`.

**Cross-operation behaviour**:
| Operation | `sort_order` effect |
|---|---|
| Upload to ordered subfolder | Appended at `MAX + 1` |
| Upload to unordered subfolder | `NULL` |
| Batch move subfolder (same dataset) | Preserved |
| Batch move dataset | Preserved in relative sequence, appended after target's max `sort_order`. If target is empty: starts from 0. If target has mixed ordering (some null): cleared to `NULL`. |
| Batch copy dataset | Preserved in relative sequence, appended after target's max `sort_order`. Same logic as move: empty target starts from 0, fully ordered target appends at max+1, mixed ordering clears to `NULL`. |
| Dataset duplicate | Copied from source (both live-copy and snapshot-copy paths) |
| Crop / upscale / LUT new-file | `NULL` (sorts last) |
| Export | Always ordered `sort_order ASC NULLS LAST, created_at ASC` |
| Snapshot create | Captured in `VersionImageState.sort_order` |
| Snapshot restore / branch checkout | Restored to `Image.sort_order` |
| Version diff | Compared; appears as a `sort_order` change entry when ordering changed between versions |

A re-path of the enclosing subfolder (rename or re-nest) does not touch `sort_order` at all — it rewrites `Image.subfolder` and nothing else, so the scope moves with its images intact. See `docs/dev/gallery/subfolder-rename.md` § Renaming and moving a subfolder.

## Drag images onto subfolders

A single `DndContext` in `GalleryPage` wraps **both** the subfolder sidebar and the image grid (the `flex` row containing them), so cards can be dragged from one into the other. `handleDragEnd` branches on the drop target's id before the reorder logic.

- **Droppable ids** are namespaced `subfolder:{path}` (`subfolder:` alone = root) via `subfolderDropId` / `isSubfolderDropId` / `subfolderFromDropId` in `frontend/src/constants/galleryOptions.ts`, plus the non-namespaced `SIDEBAR_DROP_ID` sentinel. Image ids are UUIDs so the prefix cannot collide. The helpers live in the constants module rather than beside the component because `react-refresh/only-export-components` rejects a component file that also exports plain functions.
- **`DropZone`** (`components/gallery/DropZone.tsx`) is a render-prop wrapper around `useDroppable` taking a raw `id`. `useDroppable` only registers when it runs *inside* the `DndContext` that `GalleryPage` renders, and `SubfolderSidebar` uses `DropZone` for its two separate droppables (the sidebar sentinel and the `(root)` row) below its early-return guard. It yields `{ setNodeRef, isOver }`; `isOver` fills the row with `var(--accent-glow)` and layers `inset 0 0 0 2px var(--accent)` over it. **A drop target must not share a colour with the selected row.** Both used to paint the same neutral `var(--surface-3)`, leaving a 1px ring as the only thing distinguishing "this is where the images land" from "this is the folder you are filtering by" — on a row the drag preview was sitting on top of. See `docs/dev/gallery/drag-gestures.md` § Reading the drop target.
- **Cards are draggable in every sort mode.** `SortableImageCard` takes a `sortable?: boolean` prop (default `true`) passed to `useSortable`'s `disabled` as `{ draggable: false, droppable: !sortable }`. Outside custom order the card is still draggable but is not a drop target, so `over.id` can only ever be a subfolder id. **`useSortable` outside a `SortableContext` is safe** — the sortable context has a default value and `useSortable` reads it with a plain `useContext`; with `activeIndex`/`overIndex` at `-1` the sort transform stays `null` and it degrades to a plain draggable. `SortableContext` itself is still gated on `isCustomOrder`.
- **Collision detection** is a composed function that resolves in four steps: (0) a **folder** drag short-circuits everything — see `docs/dev/gallery/drag-gestures.md` § Dragging a subfolder onto another (and its § Dropping cards onto the analyst chat for the chat-zone step right after it); (1) a subfolder row under the pointer always wins; (2) otherwise, if the pointer is inside the **sidebar sentinel** (below), return `[]`; (3) otherwise use the `pointerWithin` hits, falling back to `closestCenter` **with folder rows and the sentinel filtered out** so gutter drops between cards still reorder. Plain `closestCenter` is wrong here — a 180 px row's center can beat a card's when dragging near the grid's left edge.
- **The sidebar container is a sentinel droppable** (`SIDEBAR_DROP_ID`) — never a move target, only a way to answer "is the pointer in the sidebar?". Step (2) returning `[]` makes `over` `null`, so `handleDragEnd`'s existing `!over` guard no-ops. Without it, a drop on sidebar chrome — the "All" row, the header, the create form, the padding below the last row — reaches the `closestCenter` fallback, which scores against `collisionRect` (the **dragged card's** rect, not the pointer) and therefore returns a grid card; in custom-order mode that silently reordered the image and persisted it via `PATCH /images/batch/reorder`. Two constraints on the filter in step (3): the sentinel must be excluded too, or a gutter drop could resolve to the 180 px sidebar rect instead of a card; and the sentinel comparison must come **before** `!isSubfolderDropId(...)`, because that is an `id is string` predicate whose negation narrows `c.id` to `number` and stops the comparison compiling. Note `SIDEBAR_DROP_ID` (`"subfolder-sidebar"`) is deliberately outside the `"subfolder:"` namespace — one character apart, so do not widen the prefix.
- **`DragOverlay`** is portaled to `document.body`. This is required, not cosmetic: the grid's scroll container is `overflow-y: auto`, so without it the dragged card is clipped the moment it crosses into the sidebar. A consequence is that reorder drags now dim the source card in place rather than moving it. A multi-image drag shows an "N images" badge.
- **Selection semantics**: dragging a card that is in the current selection moves the whole selection; dragging an unselected card moves only it. `clear()` is gated on `vars.ids.length > 1` so a single-card drag can't wipe an unrelated selection — note that counts images *actually moved* (post no-op filter), not images dragged, so dragging a 5-image selection of which 4 are already in the target moves one and leaves the selection standing. The selection store is module-global, so ids are filtered by `datasetByImageId.get(id) === datasetId` before sending: a drop lands in *this* dataset's subfolder, and `POST /images/batch/move-subfolder` answers 400 to ids from more than one dataset (it used to take the first row's dataset for every row, renaming another pane's files into this dataset's folder — see `docs/dev/image-files.md`).
- **No-op guard**: the backend does *not* filter out images already in the target, and with `rename_on_move` they would be pointlessly renamed to a fresh unique stem. `moveImagesTo` drops those ids client-side against the current page cache (`ImageListItem.subfolder`) and toasts "Already in …" when nothing remains. Ids absent from the cache are sent through — their subfolder is unknown.
- The mutation mirrors `SelectionToolbar`'s `moveSubfolderMutation` on the parts that must not diverge: same `SUBFOLDER_RENAME_KEY` read, same two invalidations, same success toast. It deliberately differs in two places — `clear()` is conditional (above) where the toolbar's is unconditional, and `onError` surfaces the server's `detail` where the toolbar shows a flat "Move failed". No optimistic update: `rename_on_move` changes `filename`/`file_path`/`thumbnail_path` server-side. See `docs/dev/frontend/core.md` § Frontend state (the `SelectionToolbar` bullets) for the toolbar side.

- **`VideoStrip` is mounted outside this `DndContext`** (and outside the grid's scroll container) on purpose: inside it, the strip's cards would join the collision detection above and the subfolder droppables, and inside the container they would sit under the drag-to-upload handler. See `docs/dev/video/ui.md`.

**Known gaps** (deliberate, not bugs): the sidebar does not auto-scroll during a drag — dnd-kit only auto-scrolls the *dragged* element's ancestors — so a target below the fold must be scrolled to first, and that applies to a dragged **folder** as much as to a dragged card. Collapsed parent rows are themselves valid drop targets; there is no spring-loaded expand-on-hover, though a folder drop re-points `expandedPaths` and adds the destination's ancestors, so a folder dropped into a collapsed parent is at least revealed where it landed. In custom-order mode, only the sidebar is sentinel-guarded: a drop anywhere else `pointerWithin` finds nothing — the toolbar, the filter bar, the pagination row, past the window edge — still reaches the `closestCenter` fallback and reorders to the nearest card. That predates the drag-to-subfolder work; guarding it would mean a second sentinel around the grid column.

## Dropping files onto the grid to upload

`frontend/src/components/gallery/GalleryGrid.tsx` accepts files dropped onto the grid (`onDragEnter`/`onDragLeave`/`onDrop` sit on its scroll container), forwarding to `handleUpload` in `frontend/src/hooks/useGalleryIngest.ts`, which reports through `utils/uploadToast.ts` (`docs/dev/image-files.md` § Upload reporting). This is file-upload drag, distinct from the dnd-kit gestures above (file drags expose `"Files"` in `dataTransfer.types`). The dataset-card equivalent, `handleCardDrop` on `DatasetsPage`, is in `docs/dev/datasets-page.md`.
