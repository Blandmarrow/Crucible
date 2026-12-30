# Gallery drag gestures: target feedback, subfolder re-nesting and chat drops

This file covers the layered drag gestures built on `GalleryPage`'s shared `DndContext`: how
the drag overlay keeps the drop target readable, dragging one subfolder row onto another to
re-nest the tree, and dragging image cards onto a side-by-side analyst chat pane. The base
`DndContext`, droppable-id namespaces, collision detection, manual `sort_order` ordering,
card-onto-subfolder drops and file-upload drops live in `docs/dev/gallery/drag-drop.md`. The
subfolder re-path endpoint and bookkeeping are in `docs/dev/gallery/subfolder-rename.md`, chat
attachments are in `docs/dev/analyst/images-chat.md`, and the Gallery family hub is
`docs/dev/gallery.md`.

## Reading the drop target

**The drag preview covers the row it is about to drop into.** `DragOverlay` sizes itself to
the dragged node, so an image card is card-sized while the sidebar is 180 px wide — the
preview lands squarely on top of the target row and whatever highlight it is wearing. The
row styling in `docs/dev/gallery/drag-drop.md` § Drag images onto subfolders is therefore only
half a fix; it is invisible under the card. Three things together make the target readable,
and none of them is redundant:

- **The preview fades to `opacity: 0.25` while over a folder row** (0.92 otherwise), so the
  row's accent fill and ring show through it. The fade is on an inner wrapper around
  `ImageCard`, *not* the outer positioned div, so the badges below stay at full strength.
- **A chip pinned to the centre of the preview names the target** — folder glyph plus the
  path, or `(root)` for the empty-string row. It is the unambiguous half: a fill and a ring
  say *a* row is targeted, the chip says *which*, and it is legible wherever the pointer is
  because it travels with the preview.
- **The "N images" badge stays outside the faded wrapper**, since the count is the other
  thing worth reading at the moment of dropping.

`dropTargetPath` holds it: `null` for "not over a folder row", `""` for the `(root)` row,
which is a real target — so the state is three-valued and `if (dropTargetPath)` is a bug
that silently drops the root case. It is set from `onDragOver`'s `e.over`, which
**collision detection has already narrowed** (step 0 in `docs/dev/gallery/drag-drop.md` § Drag
images onto subfolders rejects a self-or-descendant folder drop), so the chip reads dnd-kit's
decision rather than re-deriving it and the two can never disagree. `handleDragStart`,
`handleDragEnd` and `handleDragCancel` all clear it; a missed clear leaves a chip stuck on the
next drag's preview. Only the image branch of the overlay consumes it — a folder drag's
preview is a small pill that does not cover the row.

Verified by screenshot rather than by spec, for the reason § Dragging a subfolder onto
another gives: there is still no drag e2e idiom in the suite.

## Dragging a subfolder onto another

A subfolder row is *both* a droppable and a draggable, so the sidebar tree can be re-nested by dragging one row onto another. The drop re-paths the folder and its whole subtree through `PATCH /datasets/{id}/subfolders` — a pure DB label rewrite, no filesystem work — and shares one mutation with the context menu's **Move to…** and **Rename…**. See `docs/dev/gallery/subfolder-rename.md` § Renaming and moving a subfolder for the endpoint, the guards and the client-side bookkeeping a re-path requires.

- **A second id namespace.** `SUBFOLDER_DRAG_PREFIX = "folder-drag:"` with `subfolderDragId` / `isSubfolderDragId` / `subfolderFromDragId`, in `constants/galleryOptions.ts` beside the drop-id helpers (same `react-refresh/only-export-components` reason). It has to clear **both** `"subfolder:"` and `SIDEBAR_DROP_ID` (`"subfolder-sidebar"`), which are already only one character apart — hence a wholly different word rather than a longer `subfolder…` prefix. A row therefore carries two ids at once: `subfolder:{path}` as a droppable and `folder-drag:{path}` as a draggable.
- **`canDropFolderOn(src, dest)`** — `dest !== src && !dest.startsWith(src + "/")`, i.e. a folder may not be dropped on itself or on any of its own descendants. Lives in the same module and is used in three places: collision detection, the drag-end re-check, and `MoveSubfolderModal`'s list.
- **`SubfolderRowDnd`** (`components/gallery/SubfolderRowDnd.tsx`) is a render-prop wrapper running *both* `useDroppable({id: dropId})` and `useDraggable({id: dragId})` and yielding a memoized combined `setNodeRef` (the same merge `useSortable` does internally) plus `setActivatorNodeRef`, `listeners`, `attributes`, `isOver`, `isDragging`. `useDroppable` and `useDraggable` must run inside the `DndContext` that `GalleryPage` renders, and `SubfolderSidebarRow` wraps each named row in `SubfolderRowDnd` to keep both hooks and their merged ref in one place. Both ids are required props: the `(root)` row and the sidebar sentinel keep plain `DropZone`, so there is no disabled-draggable branch to get wrong. `DropZone.tsx` itself is untouched.
- **Collision detection short-circuits on a folder drag**, as step (0) in `docs/dev/gallery/drag-drop.md` § Drag images onto subfolders, and this is what keeps `isOver` honest: it returns the single `pointerWithin` hit that is a subfolder droppable **and** passes `canDropFolderOn`, else `[]`. Guarding only at drag end would let a self-or-descendant row light up with the accent ring and then refuse the drop. The early return also stops a folder drag ever resolving to a grid card — today `pointerWithin` over the grid returns a card, which survives only because `findIndex` returns `-1`, luck rather than design — and bypasses the sidebar sentinel entirely, since a folder drag has no reorder to guard against.
- **`handleDragEnd`'s folder branch goes first**, before the existing `isSubfolderDropId(over.id)` branch, which assumes `active.id` is an image id. It resolves the destination parent from the drop id (`""`, the `(root)` row, meaning top level), re-checks `canDropFolderOn` as defence in depth, returns silently when the folder is already in that parent, and otherwise fires `repathSubfolderMutation` with `kind: "move"`. It is deliberately a **separate mutation** from `moveImagesTo` — the latter's `clear()` touches the module-global selection store and must never fire for a folder drag.
- **Dropping on `(root)` means "move to top level."** It is the only un-nest gesture available by drag, since the sidebar background is swallowed by the sentinel, and it is symmetric with dragging *images* onto `(root)`. That row needs no change to support it — it is already a `subfolder:` droppable with an empty path.
- **Listeners go on the label button, not on the row.** `setNodeRef` sits on the row so dnd-kit measures the whole thing and the droppable rect stays put; `setActivatorNodeRef` + `listeners` + `attributes` sit on the label button inside it. Two reasons, both worth keeping in mind before "simplifying" them onto the row: the four hover buttons (`+`, move, copy, `×`) are *siblings* of the activator, so a pointerdown on `×` never reaches the drag listeners — and `PointerSensor.activators` has **no** interactive-element filter, so row-level listeners would turn a press-and-slide on `×` into a drag. The label's own `onClick` still fires because of the 8 px `activationConstraint`, the same contract the image cards rely on. The row gets `opacity: isDragging ? 0.4 : 1`.
- **The overlay needs its own branch.** `activeDragImage` looks up `images` only, so a folder drag would render an empty `DragOverlay`; a sibling branch renders a small pill (folder glyph + label derived from the drag id) styled off the sidebar row. `activeDragCount` is gated to 0 for a folder drag so the "N images" badge cannot appear.
- **Right-click never starts a drag**: `@dnd-kit/core`'s `PointerSensor.activators` bails on `event.button !== 0`, so the row's context menu and its draggable coexist with no special handling.

**Coverage gap, deliberate.** `frontend/e2e/gallery-subfolders.spec.ts` covers the *menu* routes to rename and move; **no committed spec drives the drag**. An 8 px `activationConstraint` needs a multi-step `mouse.move` dance and there was no existing drag spec to copy the idiom from, so the drop was verified against a throwaway spec instead — nesting, un-nesting onto `(root)`, the self-and-descendant refusal, and a press-and-slide on `×` not becoming a drag, each run three times clean. If a drag spec is ever wanted, that is the list it should cover. The idiom now exists: `dragTo` in `frontend/e2e/comfy-dnd.spec.ts` (M6 §8c), whose notes in `docs/dev/comfyui/library-dnd.md` § Testing cover the viewport trap.

## Dropping cards onto the analyst chat

M12 batch F4 (ruling 5 of decision 21's batch F amendment): an image card dragged onto an
analyst chat pane beside the gallery attaches to the chat's next message
(`docs/dev/analyst/images-chat.md` § Attachments). The chat pane is another pane's React tree,
so it cannot be a dnd-kit droppable, and lifting the `DndContext` to the shell was not
needed: the `DragOverlay` is already portaled to the body, so the card travels over the
chat. Only the target is new, found by hit-testing the pointer.

- **Zones.** `ChatPage`'s root carries `data-chat-drop` (its dataset) and `data-chat-pane`
  (its pane). `handleDragStart` measures them once with `chatDropZones()`
  (`components/chat/chatDrop.ts`), for image drags only, since panes do not move mid-drag.
- **The pointer is read in one place**: collision detection hit-tests dnd-kit's
  `pointerCoordinates` and stores the zone in `chatHitRef`, which `handleDragMove` and
  `handleDragEnd` read, so the chip, the ring and the drop always agree. Not the activator
  event's point plus `delta`: dnd-kit's `delta` adds how far the grid has scrolled since
  the drag began, so once the grid autoscrolled the point drifted off the chat and a drop
  on it did nothing (the F4 review traced it in dnd-kit 6.3.1).
- **No autoscroll over a chat**: `DndContext`'s `autoScroll` is `canScroll: () =>
  !chatHitRef.current`. dnd-kit scrolls the grid whenever the pointer's y is in its
  container's top or bottom band, whatever its x, and a side-by-side chat's composer sits in
  that band, so without it the grid raced away under a card held over the chat.
- **`handleDragEnd`'s chat branch comes first**, before the `!over` guard. A chat on this
  dataset gets `chatStore.attach(datasetId, dragIdsFor(id))`, the same selection rule as a
  subfolder drop, capped at 8 with the selection bar's message. Another dataset's chat is
  refused with a toast, and so are images of a selection that spans datasets: `dragIdsFor`
  keeps this dataset's, and the toast counts the rest (ruling 5; the selection bar refuses
  such a selection outright). Because it returns before the reorder, a drop on the chat can
  never reorder the grid, whatever `over` is.
- **Collision detection's chat step** returns `[]` while the pointer is over a chat zone,
  after the folder short-circuit. The outcome does not depend on it (the branch above
  already returns), but in Custom order it stops the grid's cards shuffling toward the
  nearest card while the pointer is over the chat.
- **Reading the target**, as § Reading the drop target does for folders: the preview fades
  to 0.25 and a centre chip (`drag-chat-chip`) reads "Ask the analyst", or "Another
  dataset's chat". The pane lights up through `chatStore.dropHover`, only for this
  dataset's chat, with the folder rows' fill and ring. `endChatDrag` clears both on every
  ending, as `dropTargetPath` is cleared, and an unmount mid-drag clears the ring too,
  since `dropHover` is global.

Covered by `frontend/e2e/chat-drop.spec.ts` (one card, a selection, another dataset's chat,
Custom order unchanged, a scrolling gallery, Escape), with `comfy-dnd.spec.ts`'s drag
idiom. The scrolling journey hovers in the grid's autoscroll band on purpose: with the
`autoScroll` guard disabled the grid scrolled 1,044 px and it failed, which is what makes it
a test of the guard. In Custom order the drop's outcome does not depend on the collision
step (the drag-end branch returns first); that journey guards the branch's order.
