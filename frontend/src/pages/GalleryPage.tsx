import { useEffect, useMemo, useRef, useState } from "react";
import { DndContext } from "@dnd-kit/core";
import toast from "react-hot-toast";
import { usePaneDatasetId, usePaneGalleryFilter, usePaneGallerySourceVideo, usePaneGallerySubfolder } from "../hooks/usePaneDatasetId";
import { useLabels } from "../hooks/useLabels";
import { useGalleryQueries } from "../hooks/useGalleryQueries";
import { useGalleryIngest } from "../hooks/useGalleryIngest";
import { useGallerySubfolders } from "../hooks/useGallerySubfolders";
import { useGalleryDnd } from "../hooks/useGalleryDnd";
import { useGalleryGridNav } from "../hooks/useGalleryGridNav";
import { decodeFilterLink, parseLabelIds, sanitizeFilterLink, sanitizeFilterSpec, type FilterLink } from "../utils/filterLink";
import {
  buildResetGalleryState, buildRestoredGalleryState, decodeFilterLinkToControls, hasAnyFilter,
  isLinkSpecStillActive, loadSavedState, sanitizeAttrClauses, sanitizeAttrStale,
  sanitizePreviousFilters, sanitizeScoreFilters, writeSavedState,
  type DecodedFilterLinkControls, type GalleryViewState, type PreviousGalleryFilters,
} from "../utils/galleryState";
import { buildGalleryFilterDefs, formatPreviousFiltersTooltip, pruneInvalidAttrClauses } from "../utils/galleryFilterSummary";
import { ancestorPaths } from "../utils/subfolderTree";
import type { FilterSpec } from "../api/health";
import type { ContentSort, ContentSummary, ContentTypical } from "../api/contentGroups";
import type { AttrFilterClause } from "../api/attributes";
import type { ImageListItem } from "../types";
import { useSelectionStore } from "../store/selectionStore";
import { getGalleryDefaultCaptionFilter, getGalleryDefaultQualityFilter, getGalleryDefaultSort, getGalleryPageSize, PERSIST_DEBOUNCE_MS } from "../constants/storage";
import { isKnownLicenseValue } from "../constants/licenses";
import { FILTER_KEYS, hydratePins, MISSING_LICENSE, SORT_OPTIONS, type FilterKey, type QualityFilter, type ScoreFilter } from "../constants/galleryOptions";
import PageGuide from "../components/common/PageGuide";
import SelectionToolbar from "../components/gallery/SelectionToolbar";
import VideoStrip from "../components/gallery/VideoStrip";
import GalleryFilterBar from "../components/gallery/GalleryFilterBar";
import GalleryActiveChips from "../components/gallery/GalleryActiveChips";
import GalleryActionButtons from "../components/gallery/GalleryActionButtons";
import SubfolderSidebar from "../components/gallery/SubfolderSidebar";
import GalleryGrid from "../components/gallery/GalleryGrid";
import GalleryDragOverlay from "../components/gallery/GalleryDragOverlay";
import GalleryModals from "../components/gallery/GalleryModals";
import type { SetPart } from "../components/gallery/SetScopePill";

export default function GalleryPage() {
  const datasetId = usePaneDatasetId();
  const { selectMany, deselectMany, clearDataset, selectedIds, datasetByImageId } = useSelectionStore();
  const pageSize = useMemo(getGalleryPageSize, []);

  // ── Unified PM-012 persisted state, debounce & deep-link lifecycle ────────
  const saved = useMemo(() => (datasetId ? loadSavedState(datasetId) : null), [datasetId]);
  const scrollRef = useRef<HTMLDivElement>(null);
  const lastScrollTopRef = useRef(saved?.scrollTop ?? 0);
  const hasRestoredScroll = useRef(false);
  const pendingScrollTop = useRef(false);
  const dropScrollRestore = () => {
    hasRestoredScroll.current = true;
    pendingScrollTop.current = true;
    lastScrollTopRef.current = 0;
  };
  const [page, setPage] = useState(saved?.page ?? 1);
  const resetPage = () => { setPage(1); dropScrollRestore(); };
  const withReset = <T,>(fn: (v: T) => void) => (v: T) => { fn(v); resetPage(); };
  const [sortIdx, setSortIdx] = useState(saved?.sortIdx ?? getGalleryDefaultSort());
  const [captionedFilter, setCaptionedFilter] = useState<boolean | undefined>(
    saved?.captionedFilter == null ? getGalleryDefaultCaptionFilter()
      : saved.captionedFilter === "all" ? undefined : saved.captionedFilter,
  );
  const [licenseFilter, setLicenseFilter] = useState(() => {
    const restored = String(saved?.licenseFilter ?? "");
    return restored === MISSING_LICENSE || isKnownLicenseValue(restored) ? restored : "";
  });
  const [labelFilter, setLabelFilter] = useState<string[]>(() =>
    Array.isArray(saved?.labelFilter) ? saved!.labelFilter.filter((x) => typeof x === "string") : [],
  );
  const [labelMatch, setLabelMatch] = useState<"any" | "all">(saved?.labelMatch === "all" ? "all" : "any");
  const [labelMissing, setLabelMissing] = useState<boolean>(saved?.labelMissing === true);
  const { labels: allLabels, byId: labelsById, isLoaded: labelsLoaded } = useLabels();

  if (labelsLoaded && labelFilter.some((id) => !labelsById.has(id))) {
    const kept = labelFilter.filter((id) => labelsById.has(id));
    setLabelFilter(kept);
    if (!kept.length) {
      toast.error("The labels this filter named have been deleted, so it no longer filters by label.", { id: "labels-deleted" });
    }
    resetPage();
  }

  const [qualityFilter, setQualityFilter] = useState<QualityFilter>(
    (saved?.qualityFilter ?? getGalleryDefaultQualityFilter()) as QualityFilter,
  );
  // Both halves of each debounced pair take the restored value so mount timers bail (PM-012).
  const restoredSearch = typeof saved?.search === "string" ? saved.search : "";
  const [searchInput, setSearchInput] = useState(restoredSearch);
  const [search, setSearch] = useState(restoredSearch);
  const restoredDetectionLabel = typeof saved?.detectionLabel === "string" ? saved.detectionLabel : "";
  const [detectionLabelInput, setDetectionLabelInput] = useState(restoredDetectionLabel);
  const [detectionLabel, setDetectionLabel] = useState(restoredDetectionLabel);
  const [scoreFilters, setScoreFilters] = useState<ScoreFilter[]>(() => sanitizeScoreFilters(saved?.scoreFilters));
  const [genMetaImage, setGenMetaImage] = useState<ImageListItem | null>(null);
  const [activeSubfolder, setActiveSubfolder] = useState<string | undefined>(
    saved?.activeSubfolder == null ? undefined : saved.activeSubfolder,
  );
  const linkedSubfolder = usePaneGallerySubfolder();
  const [appliedSubfolder, setAppliedSubfolder] = useState<string | undefined>(undefined);
  const [frameVideoId, setFrameVideoId] = useState<string | undefined>(saved?.frameVideoId || undefined);
  if (linkedSubfolder !== undefined && appliedSubfolder !== linkedSubfolder) {
    setAppliedSubfolder(linkedSubfolder);
    setActiveSubfolder(linkedSubfolder);
    setFrameVideoId(undefined);
    resetPage();
  }
  const linkedVideo = usePaneGallerySourceVideo();
  const [appliedVideo, setAppliedVideo] = useState<string | undefined>(undefined);
  if (linkedVideo !== undefined && appliedVideo !== linkedVideo) {
    setAppliedVideo(linkedVideo);
    setFrameVideoId(linkedVideo);
    setActiveSubfolder(undefined);
    resetPage();
  }
  const [contentGroupId, setContentGroupId] = useState<string>(() =>
    typeof saved?.contentGroupId === "string" ? saved.contentGroupId : "",
  );
  const [contentTypical, setContentTypical] = useState<"" | ContentTypical>(() =>
    saved?.contentGroupId && (saved.contentTypical === "most" || saved.contentTypical === "least") ? saved.contentTypical : "",
  );
  const [contentSort, setContentSort] = useState<ContentSort>(() => {
    if (!saved?.contentGroupId) return "most";
    if (saved.contentSort === "most" || saved.contentSort === "least" || saved.contentSort === "gallery") return saved.contentSort;
    return saved.contentTypical === "least" ? "least" : "most";
  });
  const [showContentModal, setShowContentModal] = useState(false);
  const [showLookFor, setShowLookFor] = useState(false);
  const [showImport, setShowImport] = useState(false);
  const [attrClauses, setAttrClauses] = useState<AttrFilterClause[]>(() => sanitizeAttrClauses(saved?.attrClauses));
  const [attrStale, setAttrStale] = useState<boolean | null>(() => sanitizeAttrStale(saved?.attrStale));
  const [linkFilter, setLinkFilter] = useState<FilterLink | null>(() => sanitizeFilterLink(saved?.linkFilter, { asChip: true }));
  const [activeLinkSpec, setActiveLinkSpec] = useState<FilterSpec | null>(() =>
    saved?.activeLinkSpec !== undefined
      ? sanitizeFilterSpec(saved.activeLinkSpec)
      : sanitizeFilterLink(saved?.linkFilter, { asChip: true })?.spec ?? null,
  );
  const [previousFilters, setPreviousFilters] = useState<PreviousGalleryFilters | null>(() =>
    sanitizePreviousFilters(saved?.previousFilters),
  );
  const [expandedPaths, setExpandedPaths] = useState<Set<string>>(
    () => new Set(Array.isArray(saved?.expandedPaths) ? saved.expandedPaths : []),
  );
  const [pins, setPins] = useState<FilterKey[]>(() => hydratePins(saved?.pins, saved?.defaultPinsSeen));

  const applyControls = (c: DecodedFilterLinkControls) => {
    setCaptionedFilter(c.captionedFilter);
    setSearchInput(c.search); setSearch(c.search);
    setQualityFilter(c.qualityFilter);
    setLicenseFilter(c.licenseFilter);
    setLabelFilter(c.labelFilter); setLabelMatch(c.labelMatch); setLabelMissing(c.labelMissing);
    setDetectionLabelInput(c.detectionLabel); setDetectionLabel(c.detectionLabel);
    setScoreFilters(c.scoreFilters);
    setActiveSubfolder(c.activeSubfolder);
    setFrameVideoId(c.frameVideoId);
    setContentGroupId(c.contentGroupId); setContentTypical(c.contentTypical); setContentSort(c.contentSort);
    setAttrClauses(c.attrClauses); setAttrStale(c.attrStale);
    setLinkFilter(c.linkFilter);
  };

  const stillOnLink = activeLinkSpec !== null && isLinkSpecStillActive(activeLinkSpec, {
    captionedFilter, qualityFilter, licenseFilter, labelFilter, labelMissing,
    search, detectionLabel, scoreFilters, activeSubfolder, frameVideoId,
    contentGroupId, attrClauses, attrStale, linkFilter,
  });
  if (activeLinkSpec !== null && !stillOnLink) setActiveLinkSpec(null);

  const { encoded: linkedFilter, consume: consumeLinkedFilter } = usePaneGalleryFilter();
  const [appliedFilter, setAppliedFilter] = useState<string | undefined>(undefined);
  const usableLink = (encoded: string): FilterLink | null => {
    const link = decodeFilterLink(encoded);
    if (!link || link.spec.label_filter === undefined || !labelsLoaded) return link;
    return (parseLabelIds(link.spec.label_filter) ?? []).some((id) => labelsById.has(id)) ? link : null;
  };
  if (linkedFilter !== undefined && appliedFilter !== linkedFilter) {
    setAppliedFilter(linkedFilter);
    const link = usableLink(linkedFilter);
    if (link) {
      if (!stillOnLink) {
        const snapshot: PreviousGalleryFilters = {
          page, sortIdx, captionedFilter, qualityFilter, licenseFilter, labelFilter,
          labelMatch, labelMissing, search, detectionLabel, scoreFilters, activeSubfolder,
          frameVideoId, contentGroupId, contentTypical, contentSort, attrClauses, attrStale, linkFilter,
        };
        if (hasAnyFilter(snapshot)) setPreviousFilters(snapshot);
      }
      applyControls(decodeFilterLinkToControls(link));
      setActiveLinkSpec(link.spec);
      resetPage();
    }
  }
  if (linkedFilter === undefined && appliedFilter !== undefined) setAppliedFilter(undefined);

  const sortOpt = SORT_OPTIONS[sortIdx];
  const useContentSort = contentGroupId !== "" && contentSort !== "gallery";
  const effectiveSort = useContentSort ? "content_group_rank" : sortOpt.sort;
  const effectiveOrder = useContentSort ? (contentSort === "least" ? "desc" : "asc") : sortOpt.order;
  const isCustomOrder = effectiveSort === "sort_order";

  const liveState: GalleryViewState = {
    page, sortIdx, captionedFilter, qualityFilter, licenseFilter, labelFilter, labelMatch, labelMissing,
    search, detectionLabel, scoreFilters, activeSubfolder, frameVideoId, contentGroupId, contentTypical,
    contentSort, attrClauses, attrStale, expandedPaths, linkFilter, activeLinkSpec, previousFilters, pins,
  };
  const liveStateRef = useRef<GalleryViewState>(liveState);
  liveStateRef.current = liveState;
  const prevSortIdxRef = useRef(sortIdx);
  const imagesRef = useRef<ImageListItem[]>([]);

  useEffect(() => {
    if (linkedFilter === undefined || appliedFilter !== linkedFilter) return;
    if (!usableLink(linkedFilter)) {
      toast.error("That link's filter could not be applied; showing the gallery as it was.");
    } else if (datasetId) {
      writeSavedState(datasetId, liveStateRef.current, 0);
    }
    consumeLinkedFilter();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [linkedFilter, appliedFilter, consumeLinkedFilter, datasetId]);

  useEffect(() => {
    if (searchInput === search) return;
    const t = setTimeout(() => { setSearch(searchInput); setPage(1); dropScrollRestore(); }, 350);
    return () => clearTimeout(t);
  }, [searchInput, search]);

  useEffect(() => {
    if (detectionLabelInput === detectionLabel) return;
    const t = setTimeout(() => { setDetectionLabel(detectionLabelInput); setPage(1); dropScrollRestore(); }, 350);
    return () => clearTimeout(t);
  }, [detectionLabelInput, detectionLabel]);

  // Selecting a folder opens it, and opens everything above it: the path itself is what makes
  // picking a folder show what is filed under it, the way every other tree behaves, and the
  // ancestors are what make the row visible at all.
  //
  // The path *itself* goes in only when the selection actually changed since the last run,
  // which a dep array alone does not give you: an effect fires on **mount** whether or not
  // its dep moved, and GalleryPage unmounts on every trip to the image detail view. Without
  // `seenSubfolder` the return trip re-added `activeSubfolder`, re-opening a folder the user
  // deliberately collapsed while standing in it — the persisted blob had it right and this
  // effect overrode it. Four traps, each load-bearing:
  //
  //  - It remembers the *value*, not a `useRef(true)` first-run flag. StrictMode
  //    double-invokes mount effects in dev, so a flag flipped by run #1 makes run #2 look
  //    like a real change and the bug comes back — only under `npm run dev`, since the e2e
  //    suite serves the production bundle where StrictMode is inert. A value makes both runs
  //    decide the same thing.
  //  - The seed is `undefined` when a link named a subfolder, so the effect sees a change and
  //    opens it: a deep link is an arrival, not a restore. `usePaneGallerySubfolder` returns
  //    `undefined` for "no link asked for anything" and `""` for a real link to the dataset
  //    root, so the test is `!== undefined` and never truthiness.
  //  - Ordering holds: the render-phase apply block above runs before the commit, so on a
  //    deep-linked mount the effect already sees the linked value.
  //  - The ref is written *before* the `!activeSubfolder` bail. Arriving with
  //    `?source_video_id=` clears the selection; a stale value left behind would make the
  //    user's next click on that same folder look like a no-op and not open it.
  //
  // Ancestors go in on every run, by design: they are what make the row *reachable*, and
  // `activeSubfolder` arrives from three places that know nothing about the tree's shape (the
  // restored blob, the deep link applied during render, and a sidebar click), the first two of
  // which can name a folder nested inside closed branches. So collapsing `alpha` while standing
  // in `alpha/inner` does re-open `alpha` on the way back — otherwise the active row is off
  // screen — while `alpha/inner` itself stays shut. Returning `prev` unchanged when everything
  // is already open is what stops this re-running itself. A childless path is harmless in the
  // set — both the toggle and the render bail on `hasChildren`.
  const seenSubfolder = useRef<string | undefined>(
    linkedSubfolder !== undefined ? undefined : (saved?.activeSubfolder ?? undefined),
  );
  useEffect(() => {
    const previous = seenSubfolder.current;
    seenSubfolder.current = activeSubfolder;
    if (!activeSubfolder) return;
    const needed = ancestorPaths(activeSubfolder);
    if (activeSubfolder !== previous) needed.push(activeSubfolder);
    setExpandedPaths((prev) => {
      if (needed.every((p) => prev.has(p))) return prev;
      const next = new Set(prev);
      for (const p of needed) next.add(p);
      return next;
    });
  }, [activeSubfolder]);

  useEffect(() => {
    if (!datasetId) return;
    const t = setTimeout(() => {
      writeSavedState(datasetId, liveState, scrollRef.current?.scrollTop ?? lastScrollTopRef.current);
    }, PERSIST_DEBOUNCE_MS);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [datasetId, page, sortIdx, captionedFilter, qualityFilter, licenseFilter, labelFilter, labelMatch, labelMissing, search, detectionLabel, scoreFilters, activeSubfolder, frameVideoId, contentGroupId, contentTypical, contentSort, attrClauses, attrStale, expandedPaths, linkFilter, activeLinkSpec, previousFilters, pins]);

  useEffect(() => {
    return () => {
      if (!datasetId) return;
      // React 19 detaches refs before `useEffect` cleanups run, so `scrollRef.current`
      // is already null here — use the last scroll offset tracked from `onScroll`.
      writeSavedState(datasetId, liveStateRef.current, lastScrollTopRef.current);
    };
  }, [datasetId]);

  // ── Queries, bounds checks & scroll restore ───────────────────────────────
  const {
    filterParams, activeGalleryFilterSpec, activeImageSetId, activeImageSetPart,
    licenseFilterOptions, hasExtraNonSetKeys, resolvedImageSetLabel,
    dataset, allDatasets, subfolders, subfolderTree, videos, videosLoaded,
    contentSummaryLoaded, contentGroups, datasetAxesData, datasetAxes, datasetAxesLoaded,
    labelCounts, imagesQueryKey, images, isLoading, isPlaceholderData, refetch,
    totalCount, countIsStale, imageSetInfo, saveImageSetAsLabelMutation,
  } = useGalleryQueries({
    ...liveState, datasetId, allLabelsCount: allLabels.length, pageSize, effectiveSort, effectiveOrder,
  });

  if (frameVideoId && videosLoaded && !videos?.some((v) => v.id === frameVideoId)) setFrameVideoId(undefined);
  if (contentGroupId && contentSummaryLoaded && !contentGroups.some((g) => g.id === contentGroupId)) {
    setContentGroupId(""); setContentTypical(""); setContentSort("most");
    toast("Content group was replaced by a regroup.", { id: "content-group-replaced" });
    resetPage();
  }
  if (
    datasetAxesLoaded && datasetAxesData?.dataset_id === datasetId &&
    (attrClauses.length > 0 || (attrStale !== null && datasetAxes.length === 0))
  ) {
    const { clausesChanged, keptClauses, staleChanged } = pruneInvalidAttrClauses(attrClauses, attrStale, datasetAxes);
    if (clausesChanged || staleChanged) {
      if (clausesChanged) setAttrClauses(keptClauses);
      if (staleChanged) setAttrStale(null);
      resetPage();
    }
  }
  if (linkFilter && resolvedImageSetLabel && linkFilter.label !== resolvedImageSetLabel) {
    setLinkFilter({ ...linkFilter, label: resolvedImageSetLabel });
  }
  imagesRef.current = images;

  // Keyed on the `images` array *identity*, not its length: with `keepPreviousData`
  // `isLoading` stays false across a filter change, so a new result set that happens
  // to be the same length would not re-run this and a pending scroll-to-top would sit
  // armed until some unrelated later load consumed it.
  useEffect(() => {
    const el = scrollRef.current;
    if (isLoading || !el) return;
    if (pendingScrollTop.current) {
      pendingScrollTop.current = false;
      el.scrollTop = 0;
      lastScrollTopRef.current = 0;
      return;
    }
    if (images.length > 0 && !hasRestoredScroll.current && saved?.scrollTop) {
      hasRestoredScroll.current = true;
      el.scrollTop = saved.scrollTop;
      lastScrollTopRef.current = el.scrollTop;
    }
  }, [images, isLoading, saved]);

  // ── Feature hooks ─────────────────────────────────────────────────────────
  const ingest = useGalleryIngest({ datasetId, activeSubfolder, refetchImages: refetch });
  const sf = useGallerySubfolders({
    datasetId, subfolders, activeSubfolder, setActiveSubfolder, setExpandedPaths,
    setPreviousFilters, setActiveLinkSpec, setUploadSubfolder: ingest.setUploadSubfolder, resetPage,
  });
  const dnd = useGalleryDnd({
    datasetId, images, imagesRef, imagesQueryKey, page, pageSize, sortIdx, prevSortIdxRef,
    isCustomOrder, activeSubfolder, onRepathSubfolder: sf.repathSubfolderMutation.mutate,
  });
  const gridNav = useGalleryGridNav({
    datasetId, images, imagesRef, isPlaceholderData, page, setPage, pageSize, activeSubfolder,
    totalCount, countIsStale, filterParams, effectiveSort, effectiveOrder,
  });

  // ── Reset / Restore / Filter handlers ─────────────────────────────────────
  // Shared by Reset and "Back to my filters" (Decision 25 Step 9):
  // - Writes the blob at once (never `removeItem`) so a reload inside the 350 ms
  //   debounce window keeps `expandedPaths` and `pins`, and seeds both halves of each
  //   debounced text filter synchronously via `applyControls` so PM-012 cannot regress.
  // - Syncs `prevSortIdxRef` before `setSortIdx` so resetting/restoring a Custom-order
  //   view never fires the custom-order initializer against outgoing images still in
  //   `imagesRef.current`.
  // - Resets `scrollTop = 0` immediately for direct-gesture feedback.
  const applyViewState = (s: GalleryViewState) => {
    if (datasetId) writeSavedState(datasetId, s, 0);
    prevSortIdxRef.current = s.sortIdx;
    setPage(s.page); setSortIdx(s.sortIdx);
    applyControls(s);
    setActiveLinkSpec(s.activeLinkSpec); setPreviousFilters(s.previousFilters);
    dropScrollRestore();
    if (scrollRef.current) scrollRef.current.scrollTop = 0;
  };
  const handleResetFilters = () => { applyViewState(buildResetGalleryState(expandedPaths, pins)); toast.success("Gallery filters reset"); };
  const handleRestorePreviousFilters = () => { if (previousFilters) applyViewState(buildRestoredGalleryState(previousFilters, expandedPaths, pins)); };
  const handleDismissPreviousFilters = () => {
    if (!previousFilters) return;
    setPreviousFilters(null);
    if (datasetId) writeSavedState(datasetId, { ...liveStateRef.current, previousFilters: null }, scrollRef.current?.scrollTop ?? lastScrollTopRef.current);
  };
  const handleSwitchSetPart = (nextPart: SetPart) => {
    if (!linkFilter) return;
    const nextSpec = { ...linkFilter.spec, image_set_part: nextPart };
    setLinkFilter({ ...linkFilter, spec: nextSpec });
    setActiveLinkSpec((prev) => (prev ? { ...prev, image_set_part: nextPart } : nextSpec));
    resetPage();
  };

  const previousFiltersTooltip = useMemo(
    () => formatPreviousFiltersTooltip(previousFilters, { labelsById, videos, contentGroups, datasetAxes }),
    [previousFilters, labelsById, videos, contentGroups, datasetAxes],
  );
  const activeContentGroup = contentGroups.find((g) => g.id === contentGroupId);
  const handleContentGrouped = (next: ContentSummary) => {
    if (!contentGroupId) return;
    const matched = activeContentGroup?.name ? next.groups.find((g) => g.name === activeContentGroup.name) : undefined;
    setContentGroupId(matched?.id ?? "");
    if (!matched) { setContentTypical(""); setContentSort("most"); }
    resetPage();
  };
  const handleContentTypicalChange = (t: "" | ContentTypical) => {
    setContentTypical(t);
    if (t === "least" && contentSort === "most") setContentSort("least");
    else if (t === "most" && contentSort === "least") setContentSort("most");
    resetPage();
  };

  const filterDefs = buildGalleryFilterDefs({
    ...liveState, videos, allLabelsCount: allLabels.length, labelsById, activeContentGroup,
  });
  const clearChip = (k: FilterKey, index: number) => {
    switch (k) {
      case "quality": setQualityFilter(""); break;
      case "license": setLicenseFilter(""); break;
      case "frames": setFrameVideoId(undefined); break;
      case "objects": setDetectionLabelInput(""); setDetectionLabel(""); break;
      case "labels": setLabelFilter([]); setLabelMatch("any"); setLabelMissing(false); break;
      case "scores": setScoreFilters((prev) => prev.filter((_, j) => j !== index)); break;
      case "content": setContentGroupId(""); setContentTypical(""); setContentSort("most"); break;
    }
    resetPage();
  };
  const activeFilterCount = FILTER_KEYS.filter((k) => filterDefs[k].active).length;
  const canClearFilters = activeFilterCount > 0 || linkFilter !== null || attrClauses.length > 0 || attrStale !== null;
  const clearAllFilters = () => {
    setQualityFilter(""); setLicenseFilter(""); setFrameVideoId(undefined);
    setDetectionLabelInput(""); setDetectionLabel(""); setLabelFilter([]);
    setLabelMatch("any"); setLabelMissing(false); setScoreFilters([]);
    setContentGroupId(""); setContentTypical(""); setContentSort("most");
    setAttrClauses([]); setAttrStale(null); setLinkFilter(null);
    resetPage();
  };
  const togglePin = (k: FilterKey) =>
    setPins((prev) => (prev.includes(k) ? prev.filter((x) => x !== k) : FILTER_KEYS.filter((x) => x === k || prev.includes(x))));
  const onToggleLabel = (id: string) => {
    setLabelMissing(false);
    setLabelFilter((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
    resetPage();
  };
  const onToggleLabelMissing = () => {
    if (!labelMissing) setLabelFilter([]);
    setLabelMissing(!labelMissing);
    resetPage();
  };
  const flaggedCount = dataset ? (dataset.image_count - dataset.captioned_count) : 0;

  return (
    <div style={{ display: "flex", flexDirection: "column", height: "100%" }}>
      <div style={{ padding: "18px 28px 0", flexShrink: 0 }}>
        <div style={{ display: "flex", alignItems: "flex-start", justifyContent: "space-between", gap: 16, marginBottom: 0 }}>
          <div>
            <h1 style={{ margin: "0 0 4px", fontSize: 22, fontWeight: 600, letterSpacing: "-.02em" }}>{dataset?.name ?? "Gallery"}</h1>
            <p style={{ margin: 0, color: "var(--fg-mute)", fontSize: 13 }}>
              {dataset?.description && <>{dataset.description} · </>}
              {dataset?.image_count ?? 0} images
            </p>
          </div>
          <div style={{ display: "flex", gap: 8, alignItems: "center", flexShrink: 0, paddingTop: 4 }}>
            <span className="badge dot good">{dataset?.image_count ?? 0} images</span>
            {(dataset?.video_count ?? 0) > 0 && (
              <span className="badge dot">{dataset?.video_count} {dataset?.video_count === 1 ? "video" : "videos"}</span>
            )}
            <span className="badge dot info">{dataset?.captioned_count ?? 0} captioned</span>
            {flaggedCount > 0 && <span className="badge dot warn">{flaggedCount} uncaptioned</span>}
            <PageGuide page="gallery" />
          </div>
        </div>
      </div>

      <div style={{
        padding: "14px 28px", borderBottom: "1px solid var(--line)",
        display: "flex", alignItems: "flex-start", justifyContent: "center", gap: 10, flexWrap: "wrap",
        background: "var(--surface-1)", flexShrink: 0,
      }}>
        <div style={{
          flex: "0 1 auto", minWidth: 0, position: "relative",
          display: "flex", alignItems: "center", justifyContent: "center", gap: 10, flexWrap: "wrap",
        }}>
          <GalleryFilterBar
            viewState={liveState} searchInput={searchInput} onSearchInputChange={setSearchInput}
            onClearSearch={() => { setSearchInput(""); setSearch(""); resetPage(); }}
            detectionLabelInput={detectionLabelInput} onDetectionLabelInputChange={setDetectionLabelInput}
            contentGroups={contentGroups} activeContentGroup={activeContentGroup}
            onSelectSortIdx={(next) => { setSortIdx(next); if (contentGroupId && contentSort !== "gallery") setContentSort("gallery"); resetPage(); }}
            onSelectContentSort={withReset(setContentSort)} onCaptionedFilterChange={withReset(setCaptionedFilter)}
            filterDefs={filterDefs} activeFilterCount={activeFilterCount} canClearFilters={canClearFilters}
            onTogglePin={togglePin} onClearAllFilters={clearAllFilters} onResetFilters={handleResetFilters}
            onQualityChange={withReset(setQualityFilter)} licenseFilterOptions={licenseFilterOptions}
            onLicenseChange={withReset(setLicenseFilter)} videos={videos ?? []}
            onFrameVideoChange={withReset(setFrameVideoId)} onClearChip={clearChip}
            allLabels={allLabels} labelsById={labelsById} labelCounts={labelCounts}
            onToggleLabel={onToggleLabel} onSetLabelMatch={withReset(setLabelMatch)}
            onToggleLabelMissing={onToggleLabelMissing}
            onAddScoreFilter={(f) => { setScoreFilters((prev) => [...prev, f]); resetPage(); }}
            onContentGroupChange={(id) => {
              if (!contentGroupId && id) setContentSort("most");
              setContentGroupId(id);
              if (!id) { setContentTypical(""); setContentSort("most"); }
              resetPage();
            }}
            onContentTypicalChange={handleContentTypicalChange} onOpenContentModal={() => setShowContentModal(true)}
            datasetAxes={datasetAxes} onAttrChange={(c, s) => { setAttrClauses(c); setAttrStale(s); resetPage(); }}
          />
          <GalleryActiveChips
            datasetId={datasetId} viewState={liveState} filterDefs={filterDefs}
            activeGalleryFilterSpec={activeGalleryFilterSpec} onClearChip={clearChip}
            datasetAxes={datasetAxes} staleImageCount={datasetAxesData?.stale_image_count ?? 0}
            onRemoveAttrClause={(i) => { setAttrClauses((prev) => prev.filter((_, idx) => idx !== i)); resetPage(); }}
            onToggleAttrStale={() => { setAttrStale((prev) => (prev === true ? null : true)); resetPage(); }}
            activeContentGroup={activeContentGroup} onContentTypicalChange={handleContentTypicalChange}
            activeImageSetId={activeImageSetId} activeImageSetPart={activeImageSetPart}
            imageSetInfo={imageSetInfo} hasExtraNonSetKeys={hasExtraNonSetKeys}
            resolvedImageSetLabel={resolvedImageSetLabel} previousFiltersTooltip={previousFiltersTooltip}
            saveLabelPending={saveImageSetAsLabelMutation.isPending} onSwitchSetPart={handleSwitchSetPart}
            onSaveSetAsLabel={async (name) => {
              if (!activeImageSetId) return;
              await saveImageSetAsLabelMutation.mutateAsync({ setId: activeImageSetId, part: activeImageSetPart, name });
            }}
            onRestorePreviousFilters={handleRestorePreviousFilters} onDismissPreviousFilters={handleDismissPreviousFilters}
            onClearLinkFilter={() => { setLinkFilter(null); resetPage(); }}
            canClearFilters={canClearFilters} onClearAllFilters={clearAllFilters}
          />
        </div>
        <GalleryActionButtons
          subfolders={subfolders} showCreateSubfolder={sf.showCreateSubfolder}
          onStartCreateSubfolder={() => { sf.setShowCreateSubfolder(true); sf.setNewSubfolderName(""); }}
          onOpenLookFor={() => setShowLookFor(true)} isCustomOrder={isCustomOrder}
          onOpenRenumber={() => dnd.setShowRenumberConfirm(true)}
          selectMenuRef={gridNav.selectMenuRef} selectMenuTriggerRef={gridNav.selectMenuTriggerRef}
          uploadInputRef={ingest.uploadInputRef} gridNav={gridNav} ingest={ingest}
          pageImageCount={images.length} totalCount={totalCount}
          onClearDatasetSelection={() => clearDataset(datasetId ?? "")}
          onSelectPage={() => selectMany(images.map((i) => i.id), datasetId ?? "")}
          onDeselectPage={() => deselectMany(images.map((i) => i.id))}
          onOpenImport={() => setShowImport(true)}
        />
      </div>

      {ingest.uploadProgress && (
        <div style={{ padding: "6px 28px", borderBottom: "1px solid var(--line)", background: "var(--surface-1)", flexShrink: 0 }}>
          <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
            <div style={{ flex: 1, height: 4, background: "var(--surface-3)", borderRadius: 2, overflow: "hidden" }}>
              <div style={{
                height: "100%", width: `${Math.round((ingest.uploadProgress.done / ingest.uploadProgress.total) * 100)}%`,
                background: ingest.uploadProgress.errors > 0 ? "var(--warn)" : "var(--accent)",
                borderRadius: 2, transition: "width 0.15s ease",
              }} />
            </div>
            <span style={{ fontSize: 12, color: "var(--fg-mute)", whiteSpace: "nowrap", minWidth: 90, textAlign: "right" }}>
              {ingest.uploadProgress.done} / {ingest.uploadProgress.total} files
              {ingest.uploadProgress.errors > 0 && ` · ${ingest.uploadProgress.errors} failed`}
              {ingest.uploadProgress.skipped > 0 && (
                <span style={{ color: "var(--fg-mute)" }}> · {ingest.uploadProgress.skipped} skipped</span>
              )}
            </span>
          </div>
        </div>
      )}

      <VideoStrip datasetId={datasetId} />

      <DndContext
        sensors={dnd.sensors} collisionDetection={dnd.collisionDetection} autoScroll={dnd.autoScroll}
        onDragStart={dnd.handleDragStart} onDragOver={dnd.handleDragOver}
        onDragMove={dnd.handleDragMove} onDragEnd={dnd.handleDragEnd} onDragCancel={dnd.handleDragCancel}
      >
        <div style={{ flex: 1, display: "flex", minHeight: 0 }}>
          <SubfolderSidebar
            subfolders={subfolders} subfolderTree={subfolderTree} datasetImageCount={dataset?.image_count}
            activeSubfolder={activeSubfolder} expandedPaths={expandedPaths} sf={sf}
            onSelectAll={() => { setActiveSubfolder(undefined); resetPage(); }}
            onSelectRoot={() => { setActiveSubfolder(""); resetPage(); }}
            onSelectSubfolder={(path) => {
              setActiveSubfolder(path);
              setExpandedPaths((prev) => (prev.has(path) ? prev : new Set(prev).add(path)));
              resetPage();
            }}
            onToggleExpand={(path) => setExpandedPaths((prev) => {
              const next = new Set(prev);
              if (next.has(path)) next.delete(path); else next.add(path);
              return next;
            })}
          />
          <GalleryGrid
            scrollRef={scrollRef} gridRef={gridNav.gridRef} ingest={ingest} gridNav={gridNav}
            totalCount={totalCount} onClearDatasetSelection={() => clearDataset(datasetId ?? "")}
            isLoading={isLoading} images={images} onTriggerUpload={() => ingest.uploadInputRef.current?.click()}
            isCustomOrder={isCustomOrder} onShowGenMeta={setGenMetaImage}
            page={page} pageSize={pageSize}
            onPrevPage={() => setPage((p) => p - 1)} onNextPage={() => setPage((p) => p + 1)}
            onScroll={(top) => { lastScrollTopRef.current = top; }}
          />
        </div>
        <SelectionToolbar datasetId={datasetId!} subfolders={subfolders} onContentGrouped={handleContentGrouped} />
        <GalleryDragOverlay datasetId={datasetId} dnd={dnd} />
      </DndContext>

      <GalleryModals
        datasetId={datasetId} dataset={dataset} allDatasets={allDatasets}
        subfolders={subfolders} activeSubfolder={activeSubfolder}
        genMetaImage={genMetaImage} onCloseGenMeta={() => setGenMetaImage(null)}
        showContentModal={showContentModal} onCloseContentModal={() => setShowContentModal(false)}
        onContentGrouped={handleContentGrouped} showLookFor={showLookFor}
        selectedIdsInDataset={showLookFor ? [...selectedIds].filter((id) => datasetByImageId.get(id) === datasetId) : []}
        filterParams={filterParams} onCloseLookFor={() => setShowLookFor(false)}
        showImport={showImport} onCloseImport={() => setShowImport(false)}
        sf={sf} dnd={dnd}
      />
    </div>
  );
}
