import { useState, useCallback, useEffect, useRef, useMemo, type MutableRefObject } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import toast from "react-hot-toast";
import {
  closestCenter, pointerWithin, PointerSensor, useSensor, useSensors,
  type DragEndEvent, type DragStartEvent, type DragOverEvent, type CollisionDetection,
} from "@dnd-kit/core";
import { arrayMove } from "@dnd-kit/sortable";
import { imagesApi } from "../api/images";
import type { ImageListItem } from "../types";
import { apiErrorDetail } from "../utils/apiError";
import { useSelectionStore } from "../store/selectionStore";
import { MAX_ATTACHED, useChatStore } from "../store/chatStore";
import { chatDropZones, chatZoneAt, type ChatZone } from "../components/chat/chatDrop";
import { SUBFOLDER_RENAME_KEY } from "../constants/storage";
import {
  SORT_OPTIONS, canDropFolderOn, isSubfolderDragId, isSubfolderDropId,
  subfolderFromDragId, subfolderFromDropId, SIDEBAR_DROP_ID,
} from "../constants/galleryOptions";

export interface UseGalleryDndParams {
  datasetId: string | undefined;
  images: ImageListItem[];
  imagesRef: MutableRefObject<ImageListItem[]>;
  imagesQueryKey: readonly unknown[];
  page: number;
  pageSize: number;
  sortIdx: number;
  prevSortIdxRef: MutableRefObject<number>;
  isCustomOrder: boolean;
  activeSubfolder: string | undefined;
  onRepathSubfolder: (params: { path: string; newPath: string; kind: "rename" | "move" }) => void;
}

export function useGalleryDnd({
  datasetId,
  images,
  imagesRef,
  imagesQueryKey,
  page,
  pageSize,
  sortIdx,
  prevSortIdxRef,
  isCustomOrder,
  activeSubfolder,
  onRepathSubfolder,
}: UseGalleryDndParams) {
  const qc = useQueryClient();
  const { clear, selectedIds, datasetByImageId } = useSelectionStore();

  const [showRenumberConfirm, setShowRenumberConfirm] = useState(false);
  const sensors = useSensors(useSensor(PointerSensor, { activationConstraint: { distance: 8 } }));
  const [activeDragId, setActiveDragId] = useState<string | null>(null);
  // `null` = not over a folder row; `""` = the (root) row, which is a real target.
  const [dropTargetPath, setDropTargetPath] = useState<string | null>(null);
  // The analyst chat panes on screen, measured when an image drag starts, and the one
  // the pointer is over: a drop there attaches the images (batch F4, `chatDrop.ts`).
  const chatZonesRef = useRef<ChatZone[]>([]);
  // The zone under the real pointer, written by collision detection from dnd-kit's
  // `pointerCoordinates` and read by every handler, so the chip, the ring and the drop
  // can never disagree. Not `activatorEvent + delta`: dnd-kit's `delta` adds how far the
  // grid has scrolled, so it drifts off the pointer once the grid autoscrolls (the F4
  // review).
  const chatHitRef = useRef<ChatZone | null>(null);
  const [chatTarget, setChatTarget] = useState<ChatZone | null>(null);
  // Never autoscroll the grid under a drag that is over a chat pane.
  const autoScroll = useMemo(() => ({ canScroll: () => !chatHitRef.current }), []);
  // A gallery unmounted mid-drag (a pane switched, the back button) leaves no chat lit.
  useEffect(() => () => {
    if (chatZonesRef.current.length) useChatStore.getState().setDropHover(null);
  }, []);

  // closestCenter alone is wrong once the 180px sidebar rows are droppables (a card
  // dragged near the grid's left edge can be "closest" to a row), but pointerWithin
  // alone makes reordering feel dead in the gutters between cards. Compose the two.
  const collisionDetection = useCallback<CollisionDetection>((args) => {
    const pointer = pointerWithin(args);
    // A folder drag short-circuits everything below. Filtering *here* rather than only
    // guarding at drag end is what keeps `isOver` honest — otherwise a self-or-descendant
    // row lights up with the accent ring and then refuses the drop. It also stops a folder
    // drag ever resolving to a grid card (pointerWithin over the grid hands back a card,
    // which survives today only because findIndex returns -1) and bypasses the sidebar
    // sentinel, which exists to guard a reorder a folder drag can never do.
    if (isSubfolderDragId(args.active.id)) {
      const src = subfolderFromDragId(args.active.id);
      const hit = pointer.find(
        c => isSubfolderDropId(c.id) && canDropFolderOn(src, subfolderFromDropId(c.id))
      );
      return hit ? [hit] : [];
    }
    // Over an analyst chat pane: no gallery target, so a drop there attaches the images
    // and can never fall through to closestCenter and reorder a card (batch F4).
    const p = args.pointerCoordinates;
    chatHitRef.current = p ? chatZoneAt(chatZonesRef.current, p.x, p.y) : null;
    if (chatHitRef.current) return [];
    // A sidebar row under the pointer always wins — rows never overlap cards.
    const folderHit = pointer.find(c => isSubfolderDropId(c.id));
    if (folderHit) return [folderHit];
    // Inside the sidebar but not on a row ("All", the header, the create form, the
    // padding below the last row): swallow the drop. Falling through would hand
    // closestCenter — which scores by the dragged card's rect, not the pointer — a grid
    // card, silently reordering an image the user was only trying to file away.
    if (pointer.some(c => c.id === SIDEBAR_DROP_ID)) return [];
    if (pointer.length > 0) return pointer;
    // Gutters between cards: fall back to the nearest card, never a folder row or the
    // sidebar sentinel (a 180px-wide rect would often out-score a card).
    return closestCenter({
      ...args,
      // Sentinel check first: `isSubfolderDropId` is a `id is string` predicate, so a
      // leading `!isSubfolderDropId(...)` narrows `c.id` to `number` and the sentinel
      // comparison stops compiling.
      droppableContainers: args.droppableContainers.filter(
        c => c.id !== SIDEBAR_DROP_ID && !isSubfolderDropId(c.id)
      ),
    });
  }, []);

  const reorderMutation = useMutation({
    mutationFn: (updates: { id: string; sort_order: number }[]) =>
      imagesApi.reorderImages(datasetId!, updates),
    onError: () => toast.error("Failed to save order"),
  });

  // Mirrors SelectionToolbar's moveSubfolderMutation so the drag path and the toolbar
  // path can't diverge — same rename preference, same invalidations, same toast.
  const moveToSubfolderMutation = useMutation({
    mutationFn: (p: { ids: string[]; target: string }) =>
      imagesApi.batchMoveSubfolder(p.ids, p.target, localStorage.getItem(SUBFOLDER_RENAME_KEY) !== "off"),
    onSuccess: (data, vars) => {
      qc.invalidateQueries({ queryKey: ["images", datasetId] });
      qc.invalidateQueries({ queryKey: ["subfolders", datasetId] });
      // Only for multi-moves — dragging a single unselected card must not wipe
      // an unrelated selection.
      if (vars.ids.length > 1) clear();
      if (data.moved > 0) {
        toast.success(`Moved ${data.moved} image${data.moved !== 1 ? "s" : ""} to "${data.subfolder || "(root)"}"`);
      }
      // Same report as SelectionToolbar's move: a rename that failed leaves the
      // image where it was, and a 200 must not read as a clean move.
      if (data.failed > 0) {
        toast.error(`${data.failed} image${data.failed !== 1 ? "s" : ""} could not be renamed and stayed where they were`);
      }
    },
    onError: (err) => {
      // Per-image commits: a request that failed partway still moved some.
      qc.invalidateQueries({ queryKey: ["images", datasetId] });
      qc.invalidateQueries({ queryKey: ["subfolders", datasetId] });
      toast.error(apiErrorDetail(err, "Move failed"));
    },
  });

  // Images to move for a drag starting on `draggedId`: the whole selection if the
  // dragged card is part of it, otherwise just that card.
  const dragIdsFor = useCallback((draggedId: string) => {
    // The selection store is module-global, so in a split-pane setup it can hold ids
    // from another dataset. A drop lands in *this* dataset's subfolder, and the
    // endpoint refuses a mixed-dataset request outright (it once renamed the other
    // dataset's files into this dataset's folder), so only this pane's ids go.
    return selectedIds.has(draggedId)
      ? [...selectedIds].filter(id => datasetByImageId.get(id) === datasetId)
      : [draggedId];
  }, [selectedIds, datasetByImageId, datasetId]);

  const activeDragImage = useMemo(
    () => (activeDragId ? images.find(i => i.id === activeDragId) ?? null : null),
    [images, activeDragId]
  );
  // A folder drag has no image behind it, so the overlay needs its own branch or it
  // renders nothing — and the "N images" badge must not appear for one either.
  const activeDragFolder = isSubfolderDragId(activeDragId) ? subfolderFromDragId(activeDragId) : null;
  const activeDragCount = activeDragId && !activeDragFolder ? dragIdsFor(activeDragId).length : 0;

  const moveImagesTo = useCallback((draggedId: string, target: string) => {
    if (!datasetId) return;
    const ids = dragIdsFor(draggedId);
    if (!ids.length) return;

    // The backend does not filter out images already in the target, and with
    // rename_on_move they'd be pointlessly renamed to a fresh unique stem.
    const known = new Map(images.map(i => [i.id, i.subfolder]));
    const toMove = ids.filter(id => (known.get(id) ?? null) !== target);
    if (!toMove.length) {
      toast(`Already in "${target || "(root)"}"`);
      return;
    }
    moveToSubfolderMutation.mutate({ ids: toMove, target });
  }, [datasetId, dragIdsFor, images, moveToSubfolderMutation]);

  const renumberMutation = useMutation({
    mutationFn: () => {
      const stem = activeSubfolder ? (activeSubfolder.split("/").pop() || "image") : "image";
      return imagesApi.bulkRename(datasetId!, {
        newStem: stem,
        subfolder: activeSubfolder,
        sortBySortOrder: true,
      });
    },
    onSuccess: (data) => {
      qc.invalidateQueries({ queryKey: ["images", datasetId] });
      toast.success(`Renamed ${data.affected} file${data.affected !== 1 ? "s" : ""}`);
      setShowRenumberConfirm(false);
    },
    onError: () => toast.error("Rename failed"),
  });

  // When switching TO custom order for the first time, initialize sort_order from current page order.
  useEffect(() => {
    const wasCustom = SORT_OPTIONS[prevSortIdxRef.current]?.sort === "sort_order";
    prevSortIdxRef.current = sortIdx;
    const nowCustom = SORT_OPTIONS[sortIdx]?.sort === "sort_order";
    if (!wasCustom && nowCustom && datasetId) {
      const current = imagesRef.current;
      if (current.length === 0) return;
      const anyHasSortOrder = current.some(img => img.sort_order != null);
      if (!anyHasSortOrder) {
        const pageOffset = (page - 1) * pageSize;
        imagesApi.reorderImages(datasetId, current.map((img, idx) => ({ id: img.id, sort_order: pageOffset + idx })))
          .then(() => qc.invalidateQueries({ queryKey: ["images", datasetId] }))
          .then(() => toast.success("Custom order initialized"))
          .catch(() => toast.error("Failed to initialize order"));
      }
    }
  }, [sortIdx, datasetId]); // eslint-disable-line react-hooks/exhaustive-deps

  // Leaving a drag, however it ends: no chat pane stays lit or measured.
  const endChatDrag = useCallback(() => {
    chatZonesRef.current = [];
    chatHitRef.current = null;
    setChatTarget(null);
    useChatStore.getState().setDropHover(null);
  }, []);
  const handleDragStart = useCallback((e: DragStartEvent) => {
    setActiveDragId(String(e.active.id));
    setDropTargetPath(null);
    // Image drags only: a folder has nothing to attach. Panes do not move mid-drag.
    chatZonesRef.current = isSubfolderDragId(e.active.id) ? [] : chatDropZones();
    chatHitRef.current = null;
    setChatTarget(null);
  }, []);
  const handleDragCancel = useCallback(() => {
    setActiveDragId(null);
    setDropTargetPath(null);
    endChatDrag();
  }, [endChatDrag]);
  // After collision detection has placed the pointer (`chatHitRef`).
  const handleDragMove = useCallback(() => {
    const zone = chatHitRef.current;
    setChatTarget(prev => (prev?.pane === zone?.pane ? prev : zone));
    // Only a chat on this dataset lights up: another dataset's would refuse the drop.
    useChatStore.getState().setDropHover(zone && zone.datasetId === datasetId ? zone.pane : null);
  }, [datasetId]);
  // Which folder row the pointer is currently over, for the overlay's drop-target chip.
  // `over` is already narrowed by `collisionDetection`, so this reads the decision rather
  // than re-deriving it — a row that lights up and a chip that names it can never disagree.
  const handleDragOver = useCallback((e: DragOverEvent) => {
    const id = e.over?.id;
    setDropTargetPath(id !== undefined && isSubfolderDropId(id) ? subfolderFromDropId(id) : null);
  }, []);

  const handleDragEnd = useCallback((event: DragEndEvent) => {
    const { active, over } = event;
    const zone = chatHitRef.current;
    setActiveDragId(null);
    setDropTargetPath(null);
    endChatDrag();

    // Dropped on an analyst chat pane: attach the images to its next message (batch F4).
    // Before the `!over` guard, since collision detection leaves `over` null there.
    if (zone && datasetId && !isSubfolderDragId(active.id)) {
      if (zone.datasetId !== datasetId) {
        toast.error("That chat is about another dataset. Drop images on this dataset's chat.");
        return;
      }
      const draggedId = String(active.id);
      const ids = dragIdsFor(draggedId);
      // The selection store is module-global: images selected in another dataset's pane
      // are refused, as the selection bar refuses them (ruling 5), and the toast says so.
      const foreign = selectedIds.has(draggedId) ? selectedIds.size - ids.length : 0;
      const store = useChatStore.getState();
      const before = (store.attached[datasetId] ?? []).length;
      const left = store.attach(datasetId, ids);
      const added = (useChatStore.getState().attached[datasetId] ?? []).length - before;
      const notes = [
        left > 0 ? `${MAX_ATTACHED} images fit in one message; ${left} were not attached.` : "",
        foreign > 0 ? `${foreign} selected image${foreign === 1 ? " is" : "s are"} from another dataset and ${foreign === 1 ? "was" : "were"} not attached.` : "",
      ].filter(Boolean).join(" ");
      if (notes) toast(added > 0 ? `Attached ${added} image${added === 1 ? "" : "s"}. ${notes}` : notes);
      else if (added > 0) toast.success(`Attached ${added} image${added === 1 ? "" : "s"} to the chat.`);
      else toast("Already attached to the chat.");
      return;
    }
    if (!over || !datasetId) return;

    // A dragged *folder* — must come before the branch below, which assumes active.id
    // is an image id. Dropping on the `(root)` row means "move to top level"; it is the
    // only un-nest gesture drag offers, since the sidebar background is the sentinel.
    if (isSubfolderDragId(active.id)) {
      if (!isSubfolderDropId(over.id)) return;
      const src = subfolderFromDragId(active.id);
      const destParent = subfolderFromDropId(over.id);
      if (!canDropFolderOn(src, destParent)) return;  // defence in depth
      const label = src.split("/").pop()!;
      const currentParent = src.includes("/") ? src.slice(0, src.lastIndexOf("/")) : "";
      if (destParent === currentParent) return;
      onRepathSubfolder({
        path: src,
        newPath: destParent ? `${destParent}/${label}` : label,
        kind: "move",
      });
      return;
    }

    // Dropped on a sidebar subfolder row → move rather than reorder.
    if (isSubfolderDropId(over.id)) {
      moveImagesTo(String(active.id), subfolderFromDropId(over.id));
      return;
    }

    // Reorder — only meaningful in custom-order mode.
    if (!isCustomOrder || active.id === over.id) return;
    const cached = qc.getQueryData<ImageListItem[]>(imagesQueryKey) ?? [];
    const oldIndex = cached.findIndex(img => img.id === active.id);
    const newIndex = cached.findIndex(img => img.id === over.id);
    if (oldIndex === -1 || newIndex === -1) return;
    const newOrder = arrayMove(cached, oldIndex, newIndex);
    qc.setQueryData(imagesQueryKey, newOrder);
    const pageOffset = (page - 1) * pageSize;
    reorderMutation.mutate(newOrder.map((img, idx) => ({ id: img.id, sort_order: pageOffset + idx })));
  }, [qc, imagesQueryKey, datasetId, page, pageSize, reorderMutation, isCustomOrder, moveImagesTo, onRepathSubfolder, endChatDrag, dragIdsFor, selectedIds]);

  return {
    sensors, collisionDetection, autoScroll,
    activeDragId, dropTargetPath, chatTarget,
    activeDragImage, activeDragFolder, activeDragCount,
    reorderMutation, moveToSubfolderMutation, renumberMutation,
    showRenumberConfirm, setShowRenumberConfirm,
    dragIdsFor, moveImagesTo,
    handleDragStart, handleDragCancel, handleDragMove, handleDragOver, handleDragEnd,
  };
}
