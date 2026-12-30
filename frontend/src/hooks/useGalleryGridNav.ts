import {
  useState, useCallback, useEffect, useRef, useMemo,
  type Dispatch, type KeyboardEvent as ReactKeyboardEvent, type MutableRefObject, type SetStateAction,
} from "react";
import toast from "react-hot-toast";
import { imagesApi, type ImageFilterParams } from "../api/images";
import type { ImageListItem } from "../types";
import { usePaneContext } from "../contexts/PaneContext";
import { usePaneStore } from "../store/paneStore";
import { usePaneNavigate } from "./usePaneNavigate";
import { useSelectionStore } from "../store/selectionStore";
import { usePopover } from "./usePopover";
import { apiErrorDetail } from "../utils/apiError";
import { hasOpenModal, isInOverlay, isTextEntryTarget } from "../utils/keyboard";

export interface UseGalleryGridNavParams {
  datasetId: string | undefined;
  images: ImageListItem[];
  imagesRef: MutableRefObject<ImageListItem[]>;
  isPlaceholderData: boolean;
  page: number;
  setPage: Dispatch<SetStateAction<number>>;
  pageSize: number;
  activeSubfolder: string | undefined;
  totalCount: number | undefined;
  countIsStale: boolean;
  filterParams: ImageFilterParams;
  effectiveSort: string;
  effectiveOrder: string;
}

export function useGalleryGridNav({
  datasetId,
  images,
  imagesRef,
  isPlaceholderData,
  page,
  setPage,
  pageSize,
  activeSubfolder,
  totalCount,
  countIsStale,
  filterParams,
  effectiveSort,
  effectiveOrder,
}: UseGalleryGridNavParams) {
  const paneCtx = usePaneContext();
  const activePaneId = usePaneStore((s) => s.activePaneId);
  const { go: paneGo } = usePaneNavigate();
  const { selectMany, toggle, replaceRange, selectedIds, datasetByImageId } = useSelectionStore();

  const lastSelectedId = useRef<string | null>(null);
  const lastRangeEndId = useRef<string | null>(null);

  // ── Keyboard grid navigation (roving tabindex) ────────────────────────────
  const [focusedIndex, setFocusedIndex] = useState(0);
  const gridRef = useRef<HTMLDivElement>(null);
  const tileRefs = useRef<Map<string, HTMLDivElement>>(new Map());
  const pendingFocusGridRef = useRef(false);
  const safeFocusedIndex = images.length === 0 ? 0 : Math.min(focusedIndex, images.length - 1);
  const safeFocusedIndexRef = useRef(safeFocusedIndex);
  safeFocusedIndexRef.current = safeFocusedIndex;

  const registerTileRef = useCallback((id: string, el: HTMLDivElement | null) => {
    if (el) tileRefs.current.set(id, el);
    else tileRefs.current.delete(id);
  }, []);

  const handleTileFocus = useCallback((idx: number) => {
    setFocusedIndex(idx);
  }, []);

  useEffect(() => {
    setFocusedIndex(0);
  }, [page, activeSubfolder, datasetId]);

  useEffect(() => {
    if (!pendingFocusGridRef.current || isPlaceholderData || images.length === 0) return;
    pendingFocusGridRef.current = false;
    const el = tileRefs.current.get(images[0].id);
    el?.focus();
    el?.scrollIntoView({ block: "nearest" });
  }, [images, isPlaceholderData, page]);

  // Body/pane-leaf entry fallback: when nothing specific is focused inside this
  // active gallery pane, ArrowRight/ArrowDown moves focus onto the current tile
  // so keyboard browsing starts immediately without tabbing past the toolbar.
  useEffect(() => {
    const onWindowKeyDown = (e: KeyboardEvent) => {
      if (e.defaultPrevented) return;
      if (paneCtx && paneCtx.paneId !== activePaneId) return;
      if (e.ctrlKey || e.metaKey || e.altKey || e.shiftKey) return;
      if (e.key !== "ArrowRight" && e.key !== "ArrowDown") return;
      if (isTextEntryTarget(e) || hasOpenModal() || isInOverlay(e)) return;
      const active = document.activeElement as HTMLElement | null;
      const isIdleFocus =
        !active ||
        active === document.body ||
        active.getAttribute("data-testid") === "pane-leaf";
      if (!isIdleFocus) return;
      const list = imagesRef.current;
      if (list.length === 0) return;
      const target = list[Math.min(safeFocusedIndexRef.current, list.length - 1)];
      const el = target ? tileRefs.current.get(target.id) : undefined;
      if (!el) return;
      e.preventDefault();
      el.focus();
      el.scrollIntoView({ block: "nearest" });
    };
    window.addEventListener("keydown", onWindowKeyDown);
    return () => window.removeEventListener("keydown", onWindowKeyDown);
  }, [paneCtx, activePaneId, imagesRef]);

  // ── Select all matching filters ───────────────────────────────────────────
  // Whether *this page* is covered — which is a question about the visible ids,
  // never about `count`: the selection routinely runs past the page (the whole
  // filter set, or another subfolder's images gathered earlier), so comparing a
  // total against `images.length` would answer a different question.
  const pageAllSelected = images.length > 0 && images.every((i) => selectedIds.has(i.id));
  // The selection store is module-global, so in a split-pane setup it can hold
  // ids from another dataset — comparing its raw `count` to this view's total
  // would flip the row to "all selected" on someone else's selection.
  const selectedHere = useMemo(
    () => [...selectedIds].filter((id) => datasetByImageId.get(id) === datasetId).length,
    [selectedIds, datasetByImageId, datasetId]
  );
  // The row asserts *set identity* — that what is selected is exactly what the
  // filters match — and approximates it by cardinality. `===`, never `>=`:
  // filters do not clear the selection, so after taking the offer and then
  // narrowing to a subfolder the selection is a strict superset of the match
  // set, and `>=` would render "All 3 matching images selected" over a
  // selection of 8. Equality also reverts to the offer when a delete leaves
  // stale ids (9 selected vs 8 matching). Still an approximation: a
  // same-cardinality but different match set reads as complete. Every bulk
  // select being additive makes the superset case ordinary rather than rare —
  // gathering two subfolders in turn produces one — so the row offers again
  // instead of claiming, which is the honest branch of the two.
  const allMatchingSelected = totalCount !== undefined && totalCount > 0 && selectedHere === totalCount;
  const [selectingAll, setSelectingAll] = useState(false);

  const selectAllMatching = useCallback(() => {
    setSelectingAll(true);
    imagesApi
      .listIds({ ...filterParams, sort: effectiveSort, order: effectiveOrder })
      .then((r) => {
        selectMany(r.ids, datasetId ?? "");
        if (r.truncated) {
          toast(
            `Selected the first ${r.ids.length.toLocaleString()} of ${r.count.toLocaleString()} — ` +
            "too many to select at once",
            { icon: "⚠️" }
          );
        } else {
          toast.success(`Selected ${r.ids.length.toLocaleString()} image${r.ids.length !== 1 ? "s" : ""}`);
        }
      })
      .catch((err) => toast.error(apiErrorDetail(err, "Could not select all matching images")))
      .finally(() => setSelectingAll(false));
  }, [filterParams, effectiveSort, effectiveOrder, selectMany, datasetId]);

  // The toolbar button's caret menu. Only worth showing when the filters match
  // more than one page — with everything on screen, "all matching" and "this
  // page" are the same click.
  const hasMoreThanPage = totalCount !== undefined && totalCount > images.length;
  const {
    open: selectMenuOpen, setOpen: setSelectMenuOpen,
    anchorRef: selectMenuRef, triggerRef: selectMenuTriggerRef,
  } = usePopover<HTMLDivElement>();
  useEffect(() => { if (!hasMoreThanPage) setSelectMenuOpen(false); }, [hasMoreThanPage, setSelectMenuOpen]);

  const totalPages = totalCount !== undefined ? Math.max(1, Math.ceil(totalCount / pageSize)) : undefined;
  // Reachable by deleting the tail of a dataset while parked on its last page.
  // Gated on the count being current: with `keepPreviousData` a pane that has
  // just switched datasets briefly holds the *previous* dataset's total, and
  // clamping against that would yank the user to an unrelated page.
  useEffect(() => {
    if (countIsStale || totalPages === undefined) return;
    if (page > totalPages) setPage(totalPages);
  }, [countIsStale, totalPages, page, setPage]);

  // `handleSelect` reads the page through `imagesRef` so that it keeps one
  // identity across refetches: it is a prop of every memoized `ImageCard`, and a
  // new one would re-render the whole grid each time a live job refetches the
  // page, when TanStack's structural sharing has kept every unchanged row's
  // object as it was (M9 stage 11).
  const handleSelect = useCallback((id: string, shiftKey: boolean, isCheckbox: boolean) => {
    if (shiftKey && isCheckbox && lastSelectedId.current !== null) {
      const ids = imagesRef.current.map(i => i.id);
      const a = ids.indexOf(lastSelectedId.current);
      const b = ids.indexOf(id);
      if (a !== -1 && b !== -1) {
        const newRange = ids.slice(Math.min(a, b), Math.max(a, b) + 1);
        let toRemove: string[] = [];
        if (lastRangeEndId.current !== null) {
          const prevB = ids.indexOf(lastRangeEndId.current);
          if (prevB !== -1) {
            const oldRange = ids.slice(Math.min(a, prevB), Math.max(a, prevB) + 1);
            const newRangeSet = new Set(newRange);
            toRemove = oldRange.filter(rid => !newRangeSet.has(rid));
          }
        }
        replaceRange(newRange, toRemove, datasetId ?? "");
        lastRangeEndId.current = id;
        return; // anchor stays unchanged
      }
    }
    toggle(id, datasetId ?? "");
    // Update anchor only for non-shift clicks, or shift+checkbox when range couldn't apply.
    // Shift+card-body (!isCheckbox) is a plain toggle that must not move the anchor.
    if (!shiftKey || isCheckbox) {
      lastSelectedId.current = id;
      lastRangeEndId.current = null;
    }
  }, [datasetId, toggle, replaceRange, imagesRef]);

  const handleGridKeyDown = useCallback((e: ReactKeyboardEvent<HTMLDivElement>) => {
    if (isTextEntryTarget(e) || hasOpenModal() || isInOverlay(e)) return;
    const target = e.target as HTMLElement | null;
    if (!target || target.getAttribute("data-testid") !== "gallery-tile") return;

    // Ctrl/Cmd+A selects all images on this page (revealing the "Select all matching" banner).
    if ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === "a") {
      e.preventDefault();
      selectMany(images.map((i) => i.id), datasetId ?? "");
      return;
    }
    if (e.ctrlKey || e.metaKey || e.altKey) return;

    const curIdx = safeFocusedIndex;
    const curImg = images[curIdx];
    if (!curImg) return;

    const hasNextPage = totalPages !== undefined ? page < totalPages : images.length === pageSize;

    if (e.key === " ") {
      e.preventDefault();
      handleSelect(curImg.id, e.shiftKey, true);
      return;
    }
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      paneGo(`/datasets/${datasetId}/image/${curImg.id}`, {
        page: "image-detail",
        datasetId,
        imageId: curImg.id,
      });
      return;
    }
    if (e.key === "PageDown" && hasNextPage) {
      e.preventDefault();
      pendingFocusGridRef.current = true;
      setPage((p) => p + 1);
      return;
    }
    if (e.key === "PageUp" && page > 1) {
      e.preventDefault();
      pendingFocusGridRef.current = true;
      setPage((p) => p - 1);
      return;
    }

    let nextIdx: number | null = null;
    if (e.key === "ArrowRight") nextIdx = Math.min(images.length - 1, curIdx + 1);
    else if (e.key === "ArrowLeft") nextIdx = Math.max(0, curIdx - 1);
    else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      const cols = gridRef.current
        ? Math.max(1, getComputedStyle(gridRef.current).gridTemplateColumns.split(" ").filter(Boolean).length)
        : 1;
      nextIdx = e.key === "ArrowDown"
        ? Math.min(images.length - 1, curIdx + cols)
        : Math.max(0, curIdx - cols);
    } else if (e.key === "Home") nextIdx = 0;
    else if (e.key === "End") nextIdx = images.length - 1;

    if (nextIdx === null) return;
    e.preventDefault();
    if (e.shiftKey && nextIdx !== curIdx) {
      // Seed anchor on the starting card if none is on this page yet.
      const hasAnchorHere = lastSelectedId.current !== null && images.some((i) => i.id === lastSelectedId.current);
      if (!hasAnchorHere) {
        if (!selectedIds.has(curImg.id)) {
          handleSelect(curImg.id, false, true);
        } else {
          lastSelectedId.current = curImg.id;
          lastRangeEndId.current = null;
        }
      }
      handleSelect(images[nextIdx].id, true, true);
    }
    const clamped = Math.max(0, Math.min(images.length - 1, nextIdx));
    setFocusedIndex(clamped);
    const el = tileRefs.current.get(images[clamped].id);
    el?.focus();
    el?.scrollIntoView({ block: "nearest" });
  }, [images, page, pageSize, totalPages, safeFocusedIndex, handleSelect, selectMany, datasetId, paneGo, setPage, selectedIds]);

  return {
    focusedIndex, gridRef, tileRefs, pendingFocusGridRef, safeFocusedIndex,
    registerTileRef, handleTileFocus, handleGridKeyDown,
    pageAllSelected, selectedHere, allMatchingSelected,
    selectingAll, selectAllMatching, hasMoreThanPage,
    selectMenuOpen, setSelectMenuOpen, selectMenuRef, selectMenuTriggerRef,
    totalPages, handleSelect,
  };
}
