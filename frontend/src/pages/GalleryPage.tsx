import { useState, useCallback, useEffect, useRef, useMemo, type CSSProperties, type ReactNode } from "react";
import { ArrowRightFromLine, Copy, Edit2, Folder, FolderInput, MessageSquarePlus, Plus, Trash2, Undo2 } from "lucide-react";
import { usePaneDatasetId, usePaneGalleryFilter, usePaneGallerySourceVideo, usePaneGallerySubfolder } from "../hooks/usePaneDatasetId";
import { usePaneContext } from "../contexts/PaneContext";
import { usePaneStore } from "../store/paneStore";
import { usePaneNavigate } from "../hooks/usePaneNavigate";
import { hasOpenModal, isInOverlay, isTextEntryTarget } from "../utils/keyboard";
import { useOpenChatBeside } from "../hooks/useOpenChatBeside";
import { decodeFilterLink, parseAttrFilter, parseLabelIds, parseLicenseIds, parseScoreFilters, sanitizeFilterLink, sanitizeFilterSpec, type FilterLink } from "../utils/filterLink";
import { filterSpecParams, type FilterSpec } from "../api/health";
import { chatsApi, imageSetKey } from "../api/chats";
import { useQuery, useMutation, useQueryClient, keepPreviousData } from "@tanstack/react-query";
import toast from "react-hot-toast";
import { apiErrorDetail, isNotFound } from "../utils/apiError";
import { createPortal } from "react-dom";
import {
  DndContext, DragOverlay, closestCenter, pointerWithin, PointerSensor, useSensor, useSensors,
  type DragEndEvent, type DragStartEvent, type DragOverEvent, type CollisionDetection,
} from "@dnd-kit/core";
import { SortableContext, rectSortingStrategy, arrayMove } from "@dnd-kit/sortable";
import { imagesApi, type ImageFilterParams, type UploadResult } from "../api/images";
import type { ImageListItem, SubfolderInfo } from "../types";
import GenerationMetadata from "../components/image/GenerationMetadata";
import ConfirmDialog from "../components/common/ConfirmDialog";
import ModalShell from "../components/common/ModalShell";
import MoveToDatasetModal from "../components/common/MoveToDatasetModal";
import ImportFolderModal from "../components/common/ImportFolderModal";
import { datasetsApi } from "../api/datasets";
import { jobsApi } from "../api/jobs";
import { labelsApi } from "../api/labels";
import { adoptJob } from "../utils/jobReconcile";
import { TERMINAL_JOB_STATUSES } from "../constants/jobs";
import { writeNavContext } from "../utils/galleryNav";
import { ancestorPaths, buildSubfolderTree, type SubfolderNode } from "../utils/subfolderTree";
import { showUploadSummaryToast, tallyUpload } from "../utils/uploadToast";
import ImageCard, { SortableImageCard } from "../components/gallery/ImageCard";
import DropZone from "../components/gallery/DropZone";
import LookForDialog from "../components/gallery/LookForDialog";
import ContentGroupsModal from "../components/content/ContentGroupsModal";
import { contentGroupKeys, contentGroupName, contentGroupsApi, type ContentSort, type ContentSummary, type ContentTypical } from "../api/contentGroups";
import SubfolderRowDnd from "../components/gallery/SubfolderRowDnd";
import MoveSubfolderModal from "../components/gallery/MoveSubfolderModal";
import ContextMenu, { type ContextMenuAction } from "../components/common/ContextMenu";
import SelectionToolbar from "../components/gallery/SelectionToolbar";
import AttributesFilterPopover from "../components/gallery/AttributesFilterPopover";
import SetScopePill, { type SetPart } from "../components/gallery/SetScopePill";
import { attributeKeys, attributesApi, type AttrFilterClause } from "../api/attributes";
import VideoStrip from "../components/gallery/VideoStrip";
import PageGuide from "../components/common/PageGuide";
import { videosApi } from "../api/videos";
import { useSelectionStore } from "../store/selectionStore";
import { MAX_ATTACHED, useChatStore } from "../store/chatStore";
import { chatDropZones, chatZoneAt, type ChatZone } from "../components/chat/chatDrop";
import { useUploadStore } from "../store/uploadStore";
import { useJobStore } from "../store/jobStore";
import { settingsApi } from "../api/settings";
import { getGalleryPageSize, getGalleryDefaultSort, getGalleryDefaultCaptionFilter, getGalleryDefaultQualityFilter, SUBFOLDER_RENAME_KEY, PERSIST_DEBOUNCE_MS } from "../constants/storage";
import { LICENSE_OPTIONS, OTHER_PREFIX, isKnownLicenseValue } from "../constants/licenses";
import { useCustomLicenses } from "../hooks/useCustomLicenses";
import { useLabels } from "../hooks/useLabels";
import { usePopover } from "../hooks/usePopover";
import {
  MISSING_LICENSE, SORT_OPTIONS, canDropFolderOn, isSubfolderDragId, isSubfolderDropId, subfolderDragId, subfolderDropId, subfolderFromDragId, subfolderFromDropId, SIDEBAR_DROP_ID,
  FILTER_KEYS, FILTER_TITLES, DEFAULT_PINS, QUALITY_OPTIONS, SCORE_FIELDS, scoreChipLabel, hydratePins,
  type FilterKey, type QualityFilter, type ScoreFilter,
} from "../constants/galleryOptions";
import { MEDIA_ACCEPT, isMediaDragItem, isMediaFile } from "../constants/mediaTypes";
import { imagesCountKey, invalidateAttributeScope, invalidateDatasetContentScope, invalidateLabelScope } from "../constants/queryKeys";
import {
  ContentGroupControl, FilterChip, FramesControl, LabelsControl, LicenseControl, ObjectsControl, QualityControl, ScoreAddForm, ScoreChips,
} from "../components/gallery/FilterControls";
import FiltersPanel, { type FilterSection } from "../components/gallery/FiltersPanel";
import AddImagesMenu from "../components/gallery/AddImagesMenu";

/** Is `path` `root` itself or filed anywhere beneath it? The subtree predicate every
 *  path-keyed piece of sidebar state is re-pointed or pruned by. `isInSubtree("", root)`
 *  is false for any named `root`, so the dataset root is never caught by one. */
function isInSubtree(path: string, root: string): boolean {
  return path === root || path.startsWith(root + "/");
}

/** Returns the *same* set when nothing matched, so it never forces a render — or a
 *  needless write to `gallery-state-${datasetId}`. */
function withoutSubtree(set: Set<string>, root: string): Set<string> {
  const kept = [...set].filter(p => !isInSubtree(p, root));
  if (kept.length === set.size) return set;
  return new Set(kept);
}

/** The expand/collapse cell's box, which doubles as the row's indent. Shared by the
 *  branch row's <button> and the leaf row's inert spacer so the two cannot drift out of
 *  alignment — `box-sizing: border-box` is global, so they measure identically. */
function toggleCellStyle(depth: number): CSSProperties {
  return {
    flexShrink: 0,
    width: 8 + depth * 12 + 12,
    minHeight: 28, border: "none",
    background: "transparent",
    color: "var(--fg-mute)", fontSize: 7,
    paddingLeft: 8 + depth * 12,
    display: "flex", alignItems: "center", justifyContent: "flex-end", paddingRight: 2,
  };
}

/** Validate the score chips restored from `gallery-state-${datasetId}`, which can have
 *  been written by a build whose `SCORE_FIELDS` has since changed.
 *
 *  The failure this guards is a *lying chip*, not the empty grid `licenseFilter`
 *  describes: `score_filters` is decoded server-side by a loop that `continue`s past an
 *  unrecognised field and whose `except (JSONDecodeError, ValueError, AttributeError)`
 *  abandons the rest of the list, so a bad entry leaves a chip on screen filtering
 *  nothing *and* can silently drop the entries after it while their chips stay lit.
 *
 *  Bounds stay **strings** — the shape `ScoreFilter` declares, and the one
 *  `scoreChipLabel` tests by truthiness, where `""` ("no bound") is not `0`. That is
 *  also why the raw state array is what gets persisted and never `scoreFiltersParam`:
 *  the param form has already collapsed that distinction into numbers.
 *
 *  Called from the `useState` initializer, deliberately not reconciled during render the
 *  way `labelFilter` is: that vocabulary is *fetched* and can change mid-session, while
 *  `SCORE_FIELDS` is compiled in, so "valid at mount" is "valid forever". A render-phase
 *  version would also have to loop-guard on an exact is-anything-invalid predicate (this
 *  returns a fresh array every call), and its `setPage(1)` + `dropScrollRestore()`
 *  companions would re-create the very restore loss persisting these chips removes. */
function sanitizeScoreFilters(value: unknown): ScoreFilter[] {
  if (!Array.isArray(value)) return [];
  // `null` = unusable, `""` = no bound. Numbers are accepted and stringified so a blob
  // written by hand still restores. Tested with `Number`, not `parseFloat`, which stops
  // at the first non-digit and so accepted `"5abc"` — the chip then read `≥ 5abc` while
  // the request `scoreFiltersParam` built sent `5`. `Number("")` is `0`, hence the
  // whitespace-only reject before it; the trimmed string is what gets kept, so the chip
  // and the request agree on the value.
  const bound = (v: unknown): string | null => {
    if (v === "" || v === undefined || v === null) return "";
    if (typeof v !== "string" && typeof v !== "number") return null;
    const s = String(v).trim();
    if (!s) return null;
    return Number.isFinite(Number(s)) ? s : null;
  };
  const out: ScoreFilter[] = [];
  for (const entry of value) {
    if (!entry || typeof entry !== "object") continue;
    const { field, min, max } = entry as { field?: unknown; min?: unknown; max?: unknown };
    if (typeof field !== "string" || !SCORE_FIELDS.some(s => s.value === field)) continue;
    const lo = bound(min);
    const hi = bound(max);
    if (lo === null || hi === null) continue;
    // `applyScoreFilter` structurally cannot create a bound-less entry (it returns early
    // on `!draftMin && !draftMax`); one in the blob would render as a bare field name
    // filtering nothing at all.
    if (!lo && !hi) continue;
    out.push({ field, min: lo, max: hi });
  }
  return out;
}

/** Validate persisted attribute filter clauses through `parseAttrFilter`, mirroring
 *  `sanitizeScoreFilters` above so malformed blobs from storage never poison requests. */
function sanitizeAttrClauses(raw: unknown): AttrFilterClause[] {
  if (!Array.isArray(raw) || raw.length === 0) return [];
  try {
    return parseAttrFilter(JSON.stringify(raw)) ?? [];
  } catch {
    return [];
  }
}

function sanitizeAttrStale(raw: unknown): boolean | null {
  return raw === true ? true : raw === false ? false : null;
}

/** The user's pre-link filter state, kept when a `?filter=` deep link replaces it so
 *  "Back to my filters" can restore it (Decision 25 Step 9). Excludes layout state
 *  (`expandedPaths`, `pins`), which stays live across the restore, and `previousFilters`
 *  itself. */
interface PreviousGalleryFilters {
  page: number; sortIdx: number; captionedFilter: boolean | undefined; qualityFilter: QualityFilter;
  licenseFilter: string; labelFilter: string[]; labelMatch: "any" | "all"; labelMissing: boolean;
  search: string; detectionLabel: string; scoreFilters: ScoreFilter[]; activeSubfolder: string | undefined;
  frameVideoId: string | undefined; contentGroupId: string; contentTypical: "" | ContentTypical;
  contentSort: ContentSort; attrClauses: AttrFilterClause[]; attrStale: boolean | null;
  linkFilter: FilterLink | null;
}

function hasAnyFilter(s: PreviousGalleryFilters): boolean {
  return (
    s.captionedFilter !== undefined ||
    s.qualityFilter !== "" ||
    s.licenseFilter !== "" ||
    s.labelFilter.length > 0 ||
    s.labelMissing ||
    s.search !== "" ||
    s.detectionLabel !== "" ||
    s.scoreFilters.length > 0 ||
    s.activeSubfolder !== undefined ||
    s.frameVideoId !== undefined ||
    s.contentGroupId !== "" ||
    s.attrClauses.length > 0 ||
    s.attrStale !== null ||
    s.linkFilter !== null
  );
}

/** Serialized form of `PreviousGalleryFilters` inside `gallery-state-${datasetId}`.
 *  `captionedFilter` is always written as `boolean | "all"` (never `null`), so restoring
 *  "All images" never falls back to a non-"any" Settings default. */
function serializePreviousFilters(p: PreviousGalleryFilters) {
  return {
    page: p.page,
    sortIdx: p.sortIdx,
    captionedFilter: p.captionedFilter ?? "all",
    qualityFilter: p.qualityFilter,
    licenseFilter: p.licenseFilter,
    labelFilter: p.labelFilter,
    labelMatch: p.labelMatch,
    labelMissing: p.labelMissing,
    search: p.search,
    detectionLabel: p.detectionLabel,
    scoreFilters: p.scoreFilters,
    activeSubfolder: p.activeSubfolder ?? null,
    frameVideoId: p.frameVideoId ?? "",
    contentGroupId: p.contentGroupId,
    contentTypical: p.contentTypical,
    contentSort: p.contentSort,
    attrClauses: p.attrClauses,
    attrStale: p.attrStale,
    linkFilter: p.linkFilter,
  };
}

/** Re-validate a persisted `previousFilters` snapshot on mount, using the same bounds
 *  and sanitizers as `GalleryPage`'s own `useState` initializers. Returns `null` when
 *  missing, malformed, or carrying no active filter. */
function sanitizePreviousFilters(raw: unknown): PreviousGalleryFilters | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const r = raw as Record<string, unknown>;
  const page = typeof r.page === "number" && Number.isInteger(r.page) && r.page >= 1 ? r.page : 1;
  const sortIdx = typeof r.sortIdx === "number" && Number.isInteger(r.sortIdx) && r.sortIdx >= 0 && r.sortIdx < SORT_OPTIONS.length
    ? r.sortIdx
    : getGalleryDefaultSort();
  const captionedFilter: boolean | undefined =
    r.captionedFilter === true ? true : r.captionedFilter === false ? false : undefined;
  const qualityFilter: QualityFilter =
    typeof r.qualityFilter === "string" && QUALITY_OPTIONS.some((o) => o.value === r.qualityFilter)
      ? (r.qualityFilter as QualityFilter)
      : "";
  const rawLicense = typeof r.licenseFilter === "string" ? r.licenseFilter : "";
  const licenseFilter = rawLicense === MISSING_LICENSE || isKnownLicenseValue(rawLicense) ? rawLicense : "";
  const labelMissing = r.labelMissing === true;
  const labelFilter = labelMissing
    ? []
    : Array.isArray(r.labelFilter) ? r.labelFilter.filter((x): x is string => typeof x === "string") : [];
  const labelMatch: "any" | "all" = r.labelMatch === "all" ? "all" : "any";
  const search = typeof r.search === "string" ? r.search : "";
  const detectionLabel = typeof r.detectionLabel === "string" ? r.detectionLabel : "";
  const scoreFilters = sanitizeScoreFilters(r.scoreFilters);
  const activeSubfolder = typeof r.activeSubfolder === "string" ? r.activeSubfolder : undefined;
  const frameVideoId = typeof r.frameVideoId === "string" && r.frameVideoId ? r.frameVideoId : undefined;
  const contentGroupId = typeof r.contentGroupId === "string" ? r.contentGroupId : "";
  const contentTypical: "" | ContentTypical =
    contentGroupId && (r.contentTypical === "most" || r.contentTypical === "least") ? r.contentTypical : "";
  const contentSort: ContentSort = !contentGroupId
    ? "most"
    : r.contentSort === "most" || r.contentSort === "least" || r.contentSort === "gallery"
      ? r.contentSort
      : contentTypical === "least" ? "least" : "most";
  const attrClauses = sanitizeAttrClauses(r.attrClauses);
  const attrStale = sanitizeAttrStale(r.attrStale);
  const linkFilter = sanitizeFilterLink(r.linkFilter, { asChip: true });
  const parsed: PreviousGalleryFilters = {
    page, sortIdx, captionedFilter, qualityFilter, licenseFilter, labelFilter, labelMatch,
    labelMissing, search, detectionLabel, scoreFilters, activeSubfolder, frameVideoId,
    contentGroupId, contentTypical, contentSort, attrClauses, attrStale, linkFilter,
  };
  return hasAnyFilter(parsed) ? parsed : null;
}

const LINK_CONTROL_KEYS = new Set<keyof FilterSpec>([
  "captioned", "search", "quality_flag", "license_missing", "license_filter",
  "subfolder", "label_filter", "label_match", "label_missing", "detection_label",
  "score_filters", "source_video_id", "content_group", "content_typical",
  "attr_filter", "attr_stale",
]);

interface CurrentLinkCheckState {
  captionedFilter: boolean | undefined;
  qualityFilter: QualityFilter;
  licenseFilter: string;
  labelFilter: string[];
  labelMissing: boolean;
  search: string;
  detectionLabel: string;
  scoreFilters: ScoreFilter[];
  activeSubfolder: string | undefined;
  frameVideoId: string | undefined;
  contentGroupId: string;
  attrClauses: AttrFilterClause[];
  attrStale: boolean | null;
  linkFilter: FilterLink | null;
}

/** True while at least one filter constraint set by the last `?filter=` link is still
 *  in force in the gallery's current state. Adding extra filters on top of a link keeps
 *  this true; clearing or changing every key the link set turns it false so the view
 *  counts as the user's own filters again. */
function isLinkSpecStillActive(spec: FilterSpec, s: CurrentLinkCheckState): boolean {
  if (spec.captioned !== undefined && s.captionedFilter === spec.captioned) return true;
  if (spec.search !== undefined && spec.search !== "" && s.search === spec.search) return true;
  if (spec.quality_flag !== undefined && s.qualityFilter === spec.quality_flag) return true;
  if (spec.license_missing === true && s.licenseFilter === MISSING_LICENSE) return true;
  if (spec.license_missing === false && s.licenseFilter === "" && s.linkFilter?.spec.license_missing === false) return true;
  if (spec.license_filter !== undefined) {
    const licIds = parseLicenseIds(spec.license_filter);
    if (licIds?.length === 1 && s.licenseFilter === licIds[0]) return true;
    if (licIds && licIds.length > 1 && s.licenseFilter === "" && s.linkFilter?.spec.license_filter === spec.license_filter) return true;
  }
  if (spec.subfolder !== undefined && s.activeSubfolder === spec.subfolder) return true;
  if (spec.label_filter !== undefined) {
    const ids = parseLabelIds(spec.label_filter);
    if (ids?.some((id) => s.labelFilter.includes(id))) return true;
  }
  if (spec.label_missing === true && s.labelMissing) return true;
  if (spec.label_missing === false && !s.labelMissing && s.linkFilter?.spec.label_missing === false) return true;
  if (spec.detection_label !== undefined && spec.detection_label !== "" && s.detectionLabel === spec.detection_label) return true;
  if (spec.score_filters !== undefined) {
    const parsed = parseScoreFilters(spec.score_filters);
    if (parsed?.some((f) => {
      const min = f.min !== undefined ? String(f.min) : "";
      const max = f.max !== undefined ? String(f.max) : "";
      return s.scoreFilters.some((sf) => sf.field === f.field && sf.min === min && sf.max === max);
    })) return true;
  }
  if (spec.source_video_id !== undefined && s.frameVideoId === spec.source_video_id) return true;
  if (spec.content_group !== undefined && s.contentGroupId === spec.content_group) return true;
  if (spec.attr_filter !== undefined) {
    const parsed = parseAttrFilter(spec.attr_filter);
    if (parsed?.some((c) => s.attrClauses.some((ac) => {
      if (ac.axis !== c.axis || ac.op !== c.op) return false;
      const cv = c.values ?? [];
      const av = ac.values ?? [];
      return cv.length === av.length && cv.every((v) => av.includes(v));
    }))) return true;
  }
  if (spec.attr_stale !== undefined && s.attrStale === spec.attr_stale) return true;
  if (s.linkFilter) {
    for (const [k, v] of Object.entries(spec)) {
      if (v === undefined || LINK_CONTROL_KEYS.has(k as keyof FilterSpec)) continue;
      if (s.linkFilter.spec[k as keyof FilterSpec] === v) return true;
    }
  }
  return false;
}

function loadSavedState(datasetId: string) {
  try {
    const raw = localStorage.getItem(`gallery-state-${datasetId}`);
    // `scoreFilters` is `unknown` on purpose: declaring it `ScoreFilter[]` would make
    // every guard in `sanitizeScoreFilters` read as dead code. The two flat strings
    // follow the `labelFilter` precedent — declared concrete, `typeof`-guarded at the
    // read site.
    if (raw) return JSON.parse(raw) as { page: number; sortIdx: number; captionedFilter: boolean | "all" | null; qualityFilter?: string; licenseFilter?: string; labelFilter?: string[]; labelMatch?: string; labelMissing?: boolean; search?: string; detectionLabel?: string; scoreFilters?: unknown; scrollTop: number; activeSubfolder?: string | null; frameVideoId?: string; contentGroupId?: string; contentTypical?: string; contentSort?: string; attrClauses?: unknown; attrStale?: unknown; expandedPaths?: string[]; linkFilter?: unknown; activeLinkSpec?: unknown; previousFilters?: unknown; pins?: unknown; defaultPinsSeen?: unknown };
  } catch {}
  return null;
}

/** What `gallery-state-${datasetId}` is written from, in the component's own shapes. */
interface GalleryViewState {
  page: number; sortIdx: number; captionedFilter: boolean | undefined; qualityFilter: QualityFilter;
  licenseFilter: string; labelFilter: string[]; labelMatch: "any" | "all"; labelMissing: boolean;
  search: string; detectionLabel: string; scoreFilters: ScoreFilter[]; activeSubfolder: string | undefined;
  frameVideoId: string | undefined; contentGroupId: string; contentTypical: "" | ContentTypical;
  contentSort: ContentSort; attrClauses: AttrFilterClause[]; attrStale: boolean | null;
  expandedPaths: Set<string>; linkFilter: FilterLink | null;
  activeLinkSpec: FilterSpec | null; previousFilters: PreviousGalleryFilters | null; pins: FilterKey[];
}

/** The blob's one writer, shared by the debounced save, the unmount flush, Reset,
 *  and "Back to my filters" restore. It writes the **whole** key and never merges with
 *  what is stored, so a field missing here is deleted on every write — which is why there
 *  is one of it rather than a literal per call site that had to be kept identical by hand. */
function writeSavedState(datasetId: string, s: GalleryViewState, scrollTop: number) {
  try {
    localStorage.setItem(
      `gallery-state-${datasetId}`,
      JSON.stringify({ page: s.page, sortIdx: s.sortIdx, captionedFilter: s.captionedFilter ?? (getGalleryDefaultCaptionFilter() === undefined ? null : "all"), qualityFilter: s.qualityFilter, licenseFilter: s.licenseFilter, labelFilter: s.labelFilter, labelMatch: s.labelMatch, labelMissing: s.labelMissing, search: s.search, detectionLabel: s.detectionLabel, scoreFilters: s.scoreFilters, scrollTop, activeSubfolder: s.activeSubfolder ?? null, frameVideoId: s.frameVideoId ?? "", contentGroupId: s.contentGroupId, contentTypical: s.contentTypical, contentSort: s.contentSort, attrClauses: s.attrClauses, attrStale: s.attrStale, expandedPaths: [...s.expandedPaths], linkFilter: s.linkFilter, activeLinkSpec: s.activeLinkSpec, previousFilters: s.previousFilters ? serializePreviousFilters(s.previousFilters) : null, pins: s.pins, defaultPinsSeen: [...DEFAULT_PINS] }),
    );
  } catch {}
}

export default function GalleryPage() {
  const datasetId = usePaneDatasetId();
  const paneCtx = usePaneContext();
  const activePaneId = usePaneStore((s) => s.activePaneId);
  const { go: paneGo } = usePaneNavigate();
  const qc = useQueryClient();
  const { selectMany, deselectMany, clearDataset, clear, toggle, replaceRange, selectedIds, datasetByImageId } = useSelectionStore();

  const pageSize = useMemo(getGalleryPageSize, []);

  const saved = useMemo(() => (datasetId ? loadSavedState(datasetId) : null), [datasetId]);
  // Declared up here, above the deep-link render-adjust blocks that call
  // `dropScrollRestore`. Refs have no ordering dependencies.
  const scrollRef = useRef<HTMLDivElement>(null);
  const hasRestoredScroll = useRef(false);
  // A filter change or a deep link lands at the top of the *new* list. The saved
  // offset in `gallery-state-*` belongs to the list the user left, so applying it
  // here drops them into the middle of a different result set — or nowhere, if the
  // new list is shorter. `pendingScrollTop` is consumed by the scroll effect once
  // the new page has actually rendered; setting scrollTop here would be a DOM write
  // during render, and would fire before the rows exist.
  const pendingScrollTop = useRef(false);
  const dropScrollRestore = () => {
    hasRestoredScroll.current = true;
    pendingScrollTop.current = true;
  };
  const [page, setPage] = useState(saved?.page ?? 1);
  const [sortIdx, setSortIdx] = useState(saved?.sortIdx ?? getGalleryDefaultSort());
  // `"all"` in the blob is a remembered "any caption" and wins over the Settings default,
  // as every other remembered filter does; `null` means the default applies. Writing
  // `null` for "all" let the default replace a deliberate choice on the next mount, which
  // emptied a deep link's grid on the way back from the detail view when the default was
  // "Uncaptioned only". So `writeSavedState` writes `"all"` whenever the default is not
  // "any", and `null` only when it is, where the two read the same: `main`'s reader passes
  // `"all"` through as the filter, and can meet a blob written here (a rollback, or two
  // installs on one browser origin). The cost: "any" remembered under an "any" default is
  // replaced if the default is changed later.
  const [captionedFilter, setCaptionedFilter] = useState<boolean | undefined>(
    saved?.captionedFilter == null
      ? getGalleryDefaultCaptionFilter()
      : saved.captionedFilter === "all" ? undefined : saved.captionedFilter
  );
  // "" = no license filter; "__missing__" = only images with no license at
  // either level; anything else = that effective license id.
  // Bounds-checked against the vocabulary the way getGalleryDefaultSort bounds-checks
  // its index: this comes back from localStorage, possibly written by a build whose
  // vocabulary has since changed, and an unknown id silently filters to zero images
  // with no dropdown option showing why.
  const [licenseFilter, setLicenseFilter] = useState(() => {
    const restored = String(saved?.licenseFilter ?? "");
    if (restored === MISSING_LICENSE || isKnownLicenseValue(restored)) return restored;
    return "";
  });
  // Free-text licenses recorded in this dataset — the vocabulary is compiled in,
  // but an `other:` license exists only in the data, so it can only be offered by
  // asking. A restored filter that is no longer in use is kept in the list too,
  // or the `<select>` would show no option for the filter it is applying.
  const customLicenses = useCustomLicenses(datasetId);
  const licenseFilterOptions = useMemo(() => {
    const isCustom = licenseFilter.toLowerCase().startsWith(OTHER_PREFIX);
    return isCustom && !customLicenses.includes(licenseFilter)
      ? [...customLicenses, licenseFilter]
      : customLicenses;
  }, [customLicenses, licenseFilter]);
  // Labels — the second organisational facet. Ids, not names, because the blob
  // outlives a rename; the bounds check below drops ids whose label was deleted.
  const [labelFilter, setLabelFilter] = useState<string[]>(() =>
    Array.isArray(saved?.labelFilter) ? saved!.labelFilter.filter((x) => typeof x === "string") : [],
  );
  const [labelMatch, setLabelMatch] = useState<"any" | "all">(
    saved?.labelMatch === "all" ? "all" : "any",
  );
  const [labelMissing, setLabelMissing] = useState<boolean>(saved?.labelMissing === true);

  // The global label vocabulary. Fetched once app-wide, so this is a cache hit
  // for every pane after the first.
  const { labels: allLabels, byId: labelsById, isLoaded: labelsLoaded } = useLabels();
  const { data: labelCounts } = useQuery({
    queryKey: ["label-counts", datasetId],
    queryFn: () => labelsApi.counts(datasetId!),
    enabled: !!datasetId && allLabels.length > 0,
    staleTime: 30_000,
  });

  // Bounds check, the `licenseFilter` precedent above: an id whose label has been
  // deleted must be dropped, or the grid silently shows zero images with nothing
  // in the toolbar explaining why.
  //
  // Derived during render and gated on `labelsLoaded`, exactly like the
  // `frameVideoId` guard below — *not* latched behind a mount-once ref, which had
  // two escapes: a vocabulary that is legitimately empty never reconciled at all
  // (and the picker that would explain the filter is hidden in that state), and
  // a label deleted later in the session was never reconciled either. A pane
  // switching datasets is not one of them — `PageRenderer` keys this page on the
  // pane's dataset, so a new dataset arrives as a fresh mount with fresh refs.
  if (labelsLoaded && labelFilter.some((id) => !labelsById.has(id))) {
    const kept = labelFilter.filter((id) => labelsById.has(id));
    setLabelFilter(kept);
    // Emptied, the filter would show every image (a link from the analyst whose labels
    // were deleted since, say): say so rather than pass that off as the labelled set.
    // An id keeps the toast to one under StrictMode's second render.
    if (!kept.length) toast.error("The labels this filter named have been deleted, so it no longer filters by label.", { id: "labels-deleted" });
    // `resetPage` itself is declared several hundred lines below, and a ref
    // bridging the two would still hold the *previous* render's closure here —
    // no-op on the first render, which is exactly when a restored blob is
    // reconciled. These are its two statements, both already in scope.
    setPage(1);
    dropScrollRestore();
  }

  // What the collapsed picker reads. The whole point of the dropdown is that an
  // engaged label filter is no longer visible as a lit chip, so the trigger has
  // to say what it is narrowing to.
  const labelFilterSummary = useMemo(() => {
    if (labelMissing) return <span>Unlabeled</span>;
    if (labelFilter.length === 0) return <span style={{ color: "var(--fg-mute)" }}>Label</span>;
    const first = labelsById.get(labelFilter[0]);
    return (
      <span style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
        {first && <span aria-hidden style={{ width: 7, height: 7, borderRadius: "50%", background: first.color }} />}
        {first?.name ?? "Label"}
        {labelFilter.length > 1 && (
          <span style={{ color: "var(--fg-mute)", fontSize: 11 }}>
            +{labelFilter.length - 1}{labelMatch === "all" ? " ·All" : ""}
          </span>
        )}
      </span>
    );
  }, [labelFilter, labelMatch, labelMissing, labelsById]);

  const [qualityFilter, setQualityFilter] = useState<QualityFilter>(
    (saved?.qualityFilter ?? getGalleryDefaultQualityFilter()) as QualityFilter
  );
  // The two debounced text filters. **Both halves of each pair take the restored
  // value**: the debounce effects below bail only on `input === committed`, so seeding
  // the committed half alone leaves them unequal and the mount timer commits `""`
  // 350 ms after arriving back from the detail view — resetting the page and dropping
  // the scroll restore, which is PM-012 exactly.
  //
  // Only the *committed* values are ever persisted, never the drafts: a persisted draft
  // would force the restore to choose between applying a filter the user never committed
  // and seeding the pair unequally. Accepted consequence — keystrokes typed inside the
  // 350 ms before clicking a tile are still lost.
  const restoredSearch = typeof saved?.search === "string" ? saved.search : "";
  const [searchInput, setSearchInput] = useState(restoredSearch);
  const [search, setSearch] = useState(restoredSearch);
  const restoredDetectionLabel = typeof saved?.detectionLabel === "string" ? saved.detectionLabel : "";
  const [detectionLabelInput, setDetectionLabelInput] = useState(restoredDetectionLabel);
  const [detectionLabel, setDetectionLabel] = useState(restoredDetectionLabel);
  const [scoreFilters, setScoreFilters] = useState<ScoreFilter[]>(() => sanitizeScoreFilters(saved?.scoreFilters));
  const [showAddScore, setShowAddScore] = useState(false);
  const [draftField, setDraftField] = useState(SCORE_FIELDS[0].value);
  const [draftMin, setDraftMin] = useState("");
  const [draftMax, setDraftMax] = useState("");
  const { progress: globalUploadProgress, setProgress: setUploadProgress } = useUploadStore();
  // Only treat as "uploading" when the active upload is for this dataset
  const uploadProgress = globalUploadProgress?.datasetId === datasetId ? globalUploadProgress : null;
  const uploading = uploadProgress !== null;
  // The toolbar's file input, which "Add images → Upload files…" clicks.
  const uploadInputRef = useRef<HTMLInputElement>(null);
  const [isDragOver, setIsDragOver] = useState(false);
  const dragDepth = useRef(0);
  const [genMetaImage, setGenMetaImage] = useState<ImageListItem | null>(null);
  // The list says only *whether* an image has generation metadata; the JSON is
  // about 55 KB a row on ComfyUI output, so it is fetched when the modal opens
  // (M9 stage 11). Same key and fetcher as `ImageDetailPage`, so the two share
  // one cache entry and its invalidations.
  const genMetaQuery = useQuery({
    queryKey: ["image", genMetaImage?.id],
    queryFn: () => imagesApi.get(genMetaImage!.id),
    enabled: !!genMetaImage,
    // The detail page's rule: a 404 (deleted while the modal was open) is
    // terminal, anything else keeps the app-wide single retry.
    retry: (failureCount, err) => (isNotFound(err) ? false : failureCount < 1),
  });
  const [activeSubfolder, setActiveSubfolder] = useState<string | undefined>(
    saved?.activeSubfolder == null ? undefined : saved.activeSubfolder
  );
  // A link that asked for a particular subfolder (video extraction history, and
  // the Phase 3 lineage filter after it). Applied by the effect below rather than
  // read directly: `activeSubfolder` is otherwise restored from localStorage and
  // then owned by the sidebar, and a deep link must not take that ownership away.
  const linkedSubfolder = usePaneGallerySubfolder();
  const [appliedSubfolder, setAppliedSubfolder] = useState<string | undefined>(undefined);
  const [uploadSubfolder, setUploadSubfolder] = useState("");
  // The lineage filter: every frame a video produced, wherever curation has since
  // filed it. Declared above both render-adjust blocks because each clears the
  // other's filter — see the comments in them.
  const [frameVideoId, setFrameVideoId] = useState<string | undefined>(saved?.frameVideoId || undefined);
  // Apply the deep link on arrival, and again whenever the incoming value
  // *changes* — but never twice for the same value, or it would fight a user who
  // arrived here and then clicked a different folder in the sidebar. `undefined`
  // means "no link asked for anything", which is why this records the last
  // applied value rather than a boolean: "" is a real target (the dataset root).
  // Adjusted during render, not in an effect, so the previous subfolder's images
  // are never fetched and painted first.
  if (linkedSubfolder !== undefined && appliedSubfolder !== linkedSubfolder) {
    setAppliedSubfolder(linkedSubfolder);
    setActiveSubfolder(linkedSubfolder);
    // The mirror of the lineage branch below: a `frameVideoId` restored from
    // `gallery-state-${datasetId}` would intersect the linked subfolder and show an
    // empty grid, right after the history panel named a frame count for it.
    setFrameVideoId(undefined);
    setPage(1);
    dropScrollRestore();
  }
  // Same deep-link discipline as `appliedSubfolder` above — applied once per
  // incoming *change*, so the "Frames from" select stays the user's afterwards.
  const linkedVideo = usePaneGallerySourceVideo();
  const [appliedVideo, setAppliedVideo] = useState<string | undefined>(undefined);
  if (linkedVideo !== undefined && appliedVideo !== linkedVideo) {
    setAppliedVideo(linkedVideo);
    setFrameVideoId(linkedVideo);
    // Load-bearing: arriving via `?source_video_id=` leaves `linkedSubfolder`
    // undefined, so a subfolder restored from localStorage would silently
    // intersect the lineage filter and show an empty grid. Lineage spans
    // subfolders — that is the whole point of it.
    setActiveSubfolder(undefined);
    setPage(1);
    dropScrollRestore();
  }
  // First-class Content group filter (Decision 22), persisted per dataset and
  // bounds-checked against `contentGroupsApi.summary` below.
  const [contentGroupId, setContentGroupId] = useState<string>(() =>
    typeof saved?.contentGroupId === "string" ? saved.contentGroupId : ""
  );
  const [contentTypical, setContentTypical] = useState<"" | ContentTypical>(() =>
    saved?.contentGroupId && (saved.contentTypical === "most" || saved.contentTypical === "least")
      ? saved.contentTypical
      : ""
  );
  // Default to ranked order ("most" = most typical / clearest first) whenever a group is
  // picked so the top of the grid shows the group's strongest matches rather than arbitrary
  // gallery sort order. Users can switch to "least" or back to "gallery" at any time.
  const [contentSort, setContentSort] = useState<ContentSort>(() => {
    if (!saved?.contentGroupId) return "most";
    if (saved.contentSort === "most" || saved.contentSort === "least" || saved.contentSort === "gallery") {
      return saved.contentSort;
    }
    return saved.contentTypical === "least" ? "least" : "most";
  });
  const [showContentModal, setShowContentModal] = useState(false);

  // Dataset attributes faceted filter (M13 Phase 3): hidden when dataset has 0 axes.
  const [attrClauses, setAttrClauses] = useState<AttrFilterClause[]>(() => sanitizeAttrClauses(saved?.attrClauses));
  const [attrStale, setAttrStale] = useState<boolean | null>(() => sanitizeAttrStale(saved?.attrStale));

  // The `?filter=` deep link (M12; `utils/filterLink.ts`): "the images this filter
  // selects", from a Health finding today and the analyst's buttons later. Keys the
  // toolbar has a control for go into that control; the rest stay here as one
  // removable chip, spread into `filterParams`, so the grid, the count, select-all
  // and the detail view's arrows all describe the same set. Restored from the blob
  // like any filter, through the same validator the URL goes through.
  const [linkFilter, setLinkFilter] = useState<FilterLink | null>(() => sanitizeFilterLink(saved?.linkFilter, { asChip: true }));
  // The full spec of the last applied `?filter=` link, persisted so we know whether the
  // current gallery view still belongs to a link (including control-only links with no
  // chip) across unmounts and reloads. Cleared to `null` as soon as nothing the link set
  // remains in force, on restore, or on reset.
  const [activeLinkSpec, setActiveLinkSpec] = useState<FilterSpec | null>(() =>
    saved?.activeLinkSpec !== undefined
      ? sanitizeFilterSpec(saved.activeLinkSpec)
      : sanitizeFilterLink(saved?.linkFilter, { asChip: true })?.spec ?? null
  );
  // The filters this gallery had before a `?filter=` deep link replaced them (Decision 25
  // Step 9). Kept in the same persisted blob so "Back to my filters" survives reloads and
  // trips to the detail view, and preserved across consecutive links until restored or dismissed.
  const [previousFilters, setPreviousFilters] = useState<PreviousGalleryFilters | null>(() =>
    sanitizePreviousFilters(saved?.previousFilters)
  );
  const stillOnLink = activeLinkSpec !== null && isLinkSpecStillActive(activeLinkSpec, {
    captionedFilter, qualityFilter, licenseFilter, labelFilter, labelMissing,
    search, detectionLabel, scoreFilters, activeSubfolder, frameVideoId,
    contentGroupId, attrClauses, attrStale, linkFilter,
  });
  if (activeLinkSpec !== null && !stillOnLink) {
    setActiveLinkSpec(null);
  }
  const { encoded: linkedFilter, consume: consumeLinkedFilter } = usePaneGalleryFilter();
  const [appliedFilter, setAppliedFilter] = useState<string | undefined>(undefined);
  // Same apply-once-per-value discipline as the two links above, and during render
  // for the same reason. Unlike them it *replaces* the view: every other filter is
  // cleared, since a finding promised exactly its images, not its images within
  // whatever this gallery was last filtered to. A link that fails validation is
  // ignored whole rather than half-applied.
  // A link whose labels have all been deleted since would open every image, so with the
  // labels known it is refused whole, like any link that cannot mean what it says.
  // Unknown yet, the bounds check above catches it when they load.
  const usableLink = (encoded: string): FilterLink | null => {
    const link = decodeFilterLink(encoded);
    if (!link || link.spec.label_filter === undefined || !labelsLoaded) return link;
    return (parseLabelIds(link.spec.label_filter) ?? []).some((id) => labelsById.has(id)) ? link : null;
  };
  if (linkedFilter !== undefined && appliedFilter !== linkedFilter) {
    setAppliedFilter(linkedFilter);
    const link = usableLink(linkedFilter);
    if (link) {
      // Save the user's pre-link filters only when the current view is the user's own
      // (not still showing a prior link, even if narrowed). If the user cleared the old
      // link and built new filters, replace any older save; if nothing is active, keep
      // any older save intact so nothing is lost.
      if (!stillOnLink) {
        const snapshot: PreviousGalleryFilters = {
          page, sortIdx, captionedFilter, qualityFilter, licenseFilter, labelFilter,
          labelMatch, labelMissing, search, detectionLabel, scoreFilters, activeSubfolder,
          frameVideoId, contentGroupId, contentTypical, contentSort, attrClauses, attrStale, linkFilter,
        };
        if (hasAnyFilter(snapshot)) setPreviousFilters(snapshot);
      }
      const {
        captioned, search: q, quality_flag, license_missing, license_filter, subfolder,
        label_filter, label_match, label_missing, detection_label, score_filters,
        source_video_id, content_group, content_typical, attr_filter, attr_stale, ...rest
      } = link.spec;
      const extra: FilterSpec = { ...rest };
      const parsedAttrs = parseAttrFilter(attr_filter);
      setAttrClauses(parsedAttrs ?? []);
      setAttrStale(attr_stale ?? null);
      // The licence select can say "missing" or a single license, not "has one" or multiple.
      if (license_missing === false) extra.license_missing = false;
      const licIds = parseLicenseIds(license_filter);
      if (licIds && licIds.length > 1) extra.license_filter = license_filter;
      // The labels control can say "unlabeled", not "has at least one label".
      if (label_missing === false) extra.label_missing = false;
      const parsedScores = parseScoreFilters(score_filters);
      setCaptionedFilter(captioned ?? undefined);
      setSearchInput(q ?? "");
      setSearch(q ?? "");
      // `sanitizeFilterLink` admits only the select's own flags, so this always fits.
      setQualityFilter((quality_flag ?? "") as QualityFilter);
      setLicenseFilter(
        license_missing === true ? MISSING_LICENSE
        : licIds && licIds.length === 1 ? licIds[0]
        : "",
      );
      setLabelFilter(parseLabelIds(label_filter) ?? []);
      setLabelMatch(label_match ?? "any");
      setLabelMissing(label_missing === true);
      setDetectionLabelInput(detection_label ?? "");
      setDetectionLabel(detection_label ?? "");
      setScoreFilters(
        parsedScores
          ? parsedScores.map((f) => ({
              field: f.field,
              min: f.min !== undefined ? String(f.min) : "",
              max: f.max !== undefined ? String(f.max) : "",
            }))
          : [],
      );
      // Owned by the sidebar afterwards, like a `linkedSubfolder`; `appliedSubfolder` is left
      // alone so this never re-triggers that link.
      setActiveSubfolder(subfolder);
      setFrameVideoId(source_video_id ?? undefined);
      setContentGroupId(content_group ?? "");
      setContentTypical(content_group && content_typical ? content_typical : "");
      setContentSort(content_group && content_typical === "least" ? "least" : "most");
      setLinkFilter(Object.keys(extra).length ? { label: link.label, spec: extra } : null);
      setActiveLinkSpec(link.spec);
      setPage(1);
      dropScrollRestore();
    }
  }
  // A consumed link reads `undefined` again, so the same link sent later (the same
  // finding opened twice) is a change and applies.
  if (linkedFilter === undefined && appliedFilter !== undefined) setAppliedFilter(undefined);
  // Then consume it (an effect: it navigates, which a render may not). Left in the URL
  // or the pane's view, it would be applied again on the next mount — back from the
  // detail view — over whatever the user has chosen since.
  useEffect(() => {
    if (linkedFilter === undefined || appliedFilter !== linkedFilter) return;
    // A refused link changed nothing; say so, or an unfiltered grid passes for the
    // finding's images (a link from a newer build with a key this one lacks, say).
    if (!usableLink(linkedFilter)) {
      toast.error("That link's filter could not be applied; showing the gallery as it was.");
    } else if (datasetId) {
      // Flush the applied link and any saved `previousFilters` before stripping `?filter=`
      // from the URL so an immediate reload cannot lose either one inside the debounce gap.
      writeSavedState(datasetId, liveStateRef.current, 0);
    }
    consumeLinkedFilter();
    // `usableLink` reads the label vocabulary, which only matters on the render that
    // applied the link; it is not a reason to run this again.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [linkedFilter, appliedFilter, consumeLinkedFilter, datasetId]);
  const [showCreateSubfolder, setShowCreateSubfolder] = useState(false);
  const [newSubfolderName, setNewSubfolderName] = useState("");
  const [pendingDeleteSubfolder, setPendingDeleteSubfolder] = useState<SubfolderInfo | null>(null);
  const [pendingMoveSubfolder, setPendingMoveSubfolder] = useState<SubfolderInfo | null>(null);
  const [pendingCopySubfolder, setPendingCopySubfolder] = useState<SubfolderInfo | null>(null);
  // Persisted as a string[] in the gallery-state blob (Sets are not JSON), because
  // GalleryPage unmounts on every trip to the image detail view — without this the tree
  // came back fully collapsed around a still-selected deep folder. Array-guarded: the
  // blob can have been written by a build that did not carry this field.
  const [expandedPaths, setExpandedPaths] = useState<Set<string>>(
    () => new Set(Array.isArray(saved?.expandedPaths) ? saved.expandedPaths : [])
  );
  // Which filters the user has pinned to the filter row, per dataset (the M12 review pass,
  // ruling 7). Layout, like `expandedPaths`, not a filter: it feeds no debounce, no
  // `filterParams` and no query key, and neither the `?filter=` link nor Reset touches it.
  const [pins, setPins] = useState<FilterKey[]>(() => hydratePins(saved?.pins, saved?.defaultPinsSeen));
  const [createChildOf, setCreateChildOf] = useState<string | null>(null);
  const [newChildName, setNewChildName] = useState("");
  // Right-click menu on a named subfolder row. Rendered with the other overlays, not
  // inside renderSubfolderNode — the node it describes may collapse out from under it.
  const [folderMenu, setFolderMenu] = useState<{ x: number; y: number; node: SubfolderNode } | null>(null);
  const [pendingRepathSubfolder, setPendingRepathSubfolder] = useState<SubfolderNode | null>(null);
  // Inline rename. Single-segment by construction (see the input's onChange).
  const [renamingPath, setRenamingPath] = useState<string | null>(null);
  const [renameDraft, setRenameDraft] = useState("");

  const sortOpt = SORT_OPTIONS[sortIdx];
  const useContentSort = contentGroupId !== "" && contentSort !== "gallery";
  const effectiveSort = useContentSort ? "content_group_rank" : sortOpt.sort;
  const effectiveOrder = useContentSort ? (contentSort === "least" ? "desc" : "asc") : sortOpt.order;
  const isCustomOrder = effectiveSort === "sort_order";
  const liveStateRef = useRef<GalleryViewState>({ page, sortIdx, captionedFilter, qualityFilter, licenseFilter, labelFilter, labelMatch, labelMissing, search, detectionLabel, scoreFilters, activeSubfolder, frameVideoId, contentGroupId, contentTypical, contentSort, attrClauses, attrStale, expandedPaths, linkFilter, activeLinkSpec, previousFilters, pins });
  liveStateRef.current = { page, sortIdx, captionedFilter, qualityFilter, licenseFilter, labelFilter, labelMatch, labelMissing, search, detectionLabel, scoreFilters, activeSubfolder, frameVideoId, contentGroupId, contentTypical, contentSort, attrClauses, attrStale, expandedPaths, linkFilter, activeLinkSpec, previousFilters, pins };
  const [showRenumberConfirm, setShowRenumberConfirm] = useState(false);
  // "Look for…" (M12 batch G): on the selection here, else on the current filters.
  const [showLookFor, setShowLookFor] = useState(false);
  const prevSortIdxRef = useRef(sortIdx);
  const imagesRef = useRef<ImageListItem[]>([]);
  const lastSelectedId = useRef<string | null>(null);
  const lastRangeEndId = useRef<string | null>(null);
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

  // Both debounce effects bail when the input already equals the committed value.
  // That guard is what makes the page/scroll restore stick: without it the effect
  // fires once on *mount* — 350ms after arriving back from the detail view — and
  // resets `page` to 1, throwing away the page just restored from localStorage
  // (which the persist effect then overwrites with 1, so the loss is permanent).
  // It also covers typing a query and deleting it again before the timer: nothing
  // changed, so the page must not jump.
  useEffect(() => {
    if (searchInput === search) return;
    const t = setTimeout(() => {
      setSearch(searchInput);
      setPage(1);
      dropScrollRestore();
    }, 350);
    return () => clearTimeout(t);
  }, [searchInput, search]);

  useEffect(() => {
    if (detectionLabelInput === detectionLabel) return;
    const t = setTimeout(() => {
      setDetectionLabel(detectionLabelInput);
      setPage(1);
      dropScrollRestore();
    }, 350);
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
    linkedSubfolder !== undefined ? undefined : (saved?.activeSubfolder ?? undefined)
  );
  useEffect(() => {
    const previous = seenSubfolder.current;
    seenSubfolder.current = activeSubfolder;
    if (!activeSubfolder) return;
    const needed = ancestorPaths(activeSubfolder);
    if (activeSubfolder !== previous) needed.push(activeSubfolder);
    setExpandedPaths(prev => {
      if (needed.every(p => prev.has(p))) return prev;
      const next = new Set(prev);
      for (const p of needed) next.add(p);
      return next;
    });
  }, [activeSubfolder]);

  // Persist gallery state (page/sort/filters) — debounced, survives browser restart.
  // Hand-rolled rather than useDebouncedPersist because `scrollTop` must be sampled
  // at flush time; the window is the same shared constant either way.
  //
  // This and the unmount flush below both go through `writeSavedState`, which writes the
  // whole key and never merges, so a field `GalleryViewState` lacks is deleted on every
  // write; the type is what makes a forgotten field a compile error rather than a silent
  // loss. The dep array is not optional either: `applyScoreFilter` calls `resetPage()`,
  // a no-op on `page` when it is already 1, so adding the first chip moves no *other*
  // dep — without `scoreFilters` here the write would only ever be scheduled by some
  // unrelated later change or by the unmount flush, and a reload (this page has no
  // `pagehide` listener) would drop it.
  useEffect(() => {
    if (!datasetId) return;
    const t = setTimeout(() => {
      writeSavedState(datasetId, { page, sortIdx, captionedFilter, qualityFilter, licenseFilter, labelFilter, labelMatch, labelMissing, search, detectionLabel, scoreFilters, activeSubfolder, frameVideoId, contentGroupId, contentTypical, contentSort, attrClauses, attrStale, expandedPaths, linkFilter, activeLinkSpec, previousFilters, pins }, scrollRef.current?.scrollTop ?? 0);
    }, PERSIST_DEBOUNCE_MS);
    return () => clearTimeout(t);
  }, [datasetId, page, sortIdx, captionedFilter, qualityFilter, licenseFilter, labelFilter, labelMatch, labelMissing, search, detectionLabel, scoreFilters, activeSubfolder, frameVideoId, contentGroupId, contentTypical, contentSort, attrClauses, attrStale, expandedPaths, linkFilter, activeLinkSpec, previousFilters, pins]);

  // Save precise scroll position + current state on unmount via ref — avoids stale localStorage reads
  // and the debounce gap where a <350ms navigation would otherwise lose state changes.
  useEffect(() => {
    return () => {
      if (!datasetId) return;
      writeSavedState(datasetId, liveStateRef.current, scrollRef.current?.scrollTop ?? 0);
    };
  }, [datasetId]); // eslint-disable-line react-hooks/exhaustive-deps

  const { data: dataset } = useQuery({
    queryKey: ["dataset", datasetId],
    queryFn: () => datasetsApi.get(datasetId!),
    enabled: !!datasetId,
  });

  // Full dataset list so the import modal lets the user retarget without leaving the gallery.
  const { data: allDatasets = [] } = useQuery({
    queryKey: ["datasets"],
    queryFn: datasetsApi.list,
    staleTime: 30_000,
  });

  const { data: subfolders = [] } = useQuery<SubfolderInfo[]>({
    queryKey: ["subfolders", datasetId],
    queryFn: () => datasetsApi.subfolders(datasetId!),
    enabled: !!datasetId,
  });

  const subfolderTree = useMemo(() => buildSubfolderTree(subfolders), [subfolders]);

  // The dataset's videos, for the "Frames from" select. Same query key as
  // `VideoStrip`, so this shares its cache entry rather than fetching again.
  const { data: videos, isSuccess: videosLoaded } = useQuery({
    queryKey: ["videos", datasetId],
    queryFn: () => videosApi.list(datasetId!),
    enabled: !!datasetId,
  });
  // Stale-id guard, derived during render like `appliedSubfolder` above. A video
  // deleted (or a filter restored into a different dataset) would otherwise leave
  // a permanently empty grid behind a `<select>` rendering blank — the same class
  // of problem `licenseFilter`'s vocabulary bounds-check solves.
  if (frameVideoId && videosLoaded && !videos?.some(v => v.id === frameVideoId)) {
    setFrameVideoId(undefined);
  }

  // Lightweight content groups summary for the first-class Content group filter (skips
  // per-group example/thumbnail queries on mount; shares invalidation prefix with Health).
  // Bounds-checks any persisted or deep-linked group id.
  const { data: contentSummary, isSuccess: contentSummaryLoaded } = useQuery({
    queryKey: contentGroupKeys.summaryLite(datasetId ?? ""),
    queryFn: () => contentGroupsApi.summary(datasetId!, { includeExamples: false }),
    enabled: !!datasetId,
    staleTime: 30_000,
  });
  const contentGroups = useMemo(() => contentSummary?.groups ?? [], [contentSummary]);
  if (contentGroupId && contentSummaryLoaded && !contentGroups.some((g) => g.id === contentGroupId)) {
    setContentGroupId("");
    setContentTypical("");
    setContentSort("most");
    toast("Content group was replaced by a regroup.", { id: "content-group-replaced" });
    setPage(1);
    dropScrollRestore();
  }

  useEffect(() => {
    setUploadSubfolder(activeSubfolder ?? "");
  }, [activeSubfolder]);

  // ── Rescan from disk (manual button + auto-on-open gated by Settings) ──────
  const { data: thresholds } = useQuery({
    queryKey: ["settings", "thresholds"],
    queryFn: settingsApi.getThresholds,
    staleTime: 60_000,
  });
  // The dataset is captured with the job, not read from the render: the pane can
  // move to another dataset while the rescan runs, and the refresh belongs to the
  // one that was rescanned. `manual` = the user clicked, so the outcome toasts.
  const [rescan, setRescan] = useState<{ jobId: string; datasetId: string; manual: boolean } | null>(null);
  const rescanProgress = useJobStore((s) => s.activeJobs.get(rescan?.jobId ?? ""));
  const autoRescannedRef = useRef<Set<string>>(new Set());
  // True while a manual rescan's loading toast is up, so unmounting mid-run can
  // take it down rather than leave a spinner nothing will ever resolve.
  const rescanToastUpRef = useRef(false);

  const runRescan = useCallback((manual: boolean) => {
    if (!datasetId || rescan) return;
    const dsId = datasetId;
    if (manual) {
      rescanToastUpRef.current = true;
      toast.loading("Rescanning folder…", { id: "gallery-rescan" });
    }
    datasetsApi.rescan(dsId, true)
      .then((data) => {
        setRescan({ jobId: data.job_id, datasetId: dsId, manual });
        // Watched whatever the SSE stream sees — a fast failure in a stream gap
        // would otherwise leave the button disabled for good.
        void adoptJob(data.job_id);
      })
      .catch((err) => {
        if (!manual) return;
        rescanToastUpRef.current = false;
        toast.error(`Rescan failed: ${apiErrorDetail(err, "could not start the rescan")}`, { id: "gallery-rescan" });
      });
  }, [datasetId, rescan]);

  useEffect(() => () => {
    if (rescanToastUpRef.current) toast.dismiss("gallery-rescan");
  }, []);

  useEffect(() => {
    if (!datasetId || !thresholds?.auto_rescan_on_open) return;
    if (autoRescannedRef.current.has(datasetId)) return;
    autoRescannedRef.current.add(datasetId);
    runRescan(false);
  }, [datasetId, thresholds?.auto_rescan_on_open, runRescan]);

  // Any terminal status the server reported (never a cancel button's optimistic
  // write): a failed or cancelled rescan used to leave the button disabled until
  // a reload, since only `completed` cleared the state. A cancelled rescan still
  // commits what it registered, so every outcome refreshes the rescanned dataset.
  useEffect(() => {
    if (!rescan || !rescanProgress) return;
    if (!TERMINAL_JOB_STATUSES.has(rescanProgress.status) || rescanProgress.optimistic) return;
    invalidateDatasetContentScope(qc, rescan.datasetId);
    // A rescan adopts clips out of videos/ too, and its toast reports the count.
    // Without this the header badge updates (it reads `dataset.video_count`) but
    // `VideoStrip` keeps its pre-rescan list for the 30 s staleTime — the page
    // says "12 videos" above a strip that renders nothing, and Extract frames is
    // unreachable until the tab loses and regains focus.
    qc.invalidateQueries({ queryKey: ["videos", rescan.datasetId] });
    rescanToastUpRef.current = false;
    if (rescan.manual && rescanProgress.status === "failed") {
      toast.error(
        rescanProgress.message ? `Rescan failed: ${rescanProgress.message}` : "Rescan failed — see Logs",
        { id: "gallery-rescan" },
      );
    } else if (rescan.manual && rescanProgress.status === "cancelled") {
      toast("Rescan cancelled", { id: "gallery-rescan" });
    } else if (rescan.manual) {
      const jid = rescan.jobId;
      jobsApi.get(jid).then((job) => {
        const r = job.result_data as {
          added?: number; renamed?: number; captions_updated?: number; missing?: unknown[];
          videos_added?: number; videos_missing?: unknown[];
        };
        const missing = (r.missing ?? []).length + (r.videos_missing ?? []).length;
        toast.success(
          `Rescan complete — ${r.added ?? 0} added, ${r.captions_updated ?? 0} caption(s) updated` +
          (r.videos_added ? `, ${r.videos_added} video(s) added` : "") +
          // Called out because rescan otherwise never touches a file: a name
          // changing under the user has to be visible, not inferred later.
          (r.renamed ? `, ${r.renamed} renamed to avoid a name clash` : "") +
          (missing ? `, ${missing} missing on disk` : ""),
          { id: "gallery-rescan" }
        );
      }).catch(() => toast.success("Rescan complete", { id: "gallery-rescan" }));
    }
    setRescan(null);
  }, [rescanProgress, rescan, qc]);

  // ── Import folder (from the gallery toolbar) ──────────────────────────────
  // Only the modal's visibility lives here. The import's outcome — refresh and
  // toast, for every terminal status — is `TopBar`'s, which outlives this page.
  const [showImport, setShowImport] = useState(false);

  const scoreFiltersParam = scoreFilters.length > 0
    ? JSON.stringify(scoreFilters.map(f => ({
        field: f.field,
        min: f.min !== "" ? parseFloat(f.min) : undefined,
        max: f.max !== "" ? parseFloat(f.max) : undefined,
      })))
    : undefined;

  // One description of "the current view", shared by the grid, the count and
  // select-all. Built here rather than inline in the list `queryFn` so the offer
  // ("select all 1,240 matching filters") can never name a different set of
  // images than the button then grabs.
  const filterParams = useMemo<ImageFilterParams>(() => ({
    dataset_id: datasetId!,
    captioned: captionedFilter,
    search: search || undefined,
    quality_flag: qualityFilter || undefined,
    score_filters: scoreFiltersParam,
    subfolder: activeSubfolder,
    source_video_id: frameVideoId || undefined,
    detection_label: detectionLabel || undefined,
    license_missing: licenseFilter === MISSING_LICENSE ? true : undefined,
    license_filter:
      licenseFilter && licenseFilter !== MISSING_LICENSE
        ? JSON.stringify([licenseFilter])
        : undefined,
    label_missing: labelMissing ? true : undefined,
    label_filter: labelFilter.length ? JSON.stringify(labelFilter) : undefined,
    label_match: labelFilter.length > 1 ? labelMatch : undefined,
    content_group: contentGroupId || undefined,
    content_typical: contentGroupId && contentTypical ? contentTypical : undefined,
    attr_filter: attrClauses.length ? JSON.stringify(attrClauses) : undefined,
    attr_stale: attrStale ?? undefined,
    // Last, though its keys never overlap the controls' above (the apply block puts
    // those into their controls): a control's `undefined` must not erase a link key.
    ...(linkFilter ? filterSpecParams(linkFilter.spec) : {}),
    // Controls that cannot express `false` or multi-value lists must still override a chip
    // when the user explicitly picks a value in the toolbar.
    ...(licenseFilter === MISSING_LICENSE
      ? { license_missing: true, license_filter: undefined }
      : licenseFilter
        ? { license_filter: JSON.stringify([licenseFilter]), license_missing: undefined }
        : {}),
    ...(labelMissing ? { label_missing: true } : {}),
  }), [datasetId, captionedFilter, search, qualityFilter, scoreFiltersParam, activeSubfolder, detectionLabel, licenseFilter, labelFilter, labelMatch, labelMissing, frameVideoId, contentGroupId, contentTypical, attrClauses, attrStale, linkFilter]);

  const openChatBeside = useOpenChatBeside();
  const attachFilterToChat = useChatStore((s) => s.attachFilter);
  const activeGalleryFilterSpec = useMemo<FilterSpec>(() => {
    const rest: Record<string, unknown> = { ...filterParams };
    delete rest.dataset_id;
    // Strip whitespace-only search/detection terms and incomplete or out-of-range score
    // filter rows so "Ask the analyst" only attaches filters the backend accepts cleanly.
    if (typeof rest.search === "string") {
      const trimmed = rest.search.trim();
      if (trimmed) rest.search = trimmed;
      else delete rest.search;
    }
    if (typeof rest.detection_label === "string") {
      const trimmed = rest.detection_label.trim();
      if (trimmed) rest.detection_label = trimmed;
      else delete rest.detection_label;
    }
    if (typeof rest.score_filters === "string") {
      try {
        const parsed = JSON.parse(rest.score_filters);
        const valid = Array.isArray(parsed)
          ? parsed.filter((item): item is { field: string; min?: number; max?: number } => {
              if (!item || typeof item !== "object" || typeof item.field !== "string") return false;
              const minOk = typeof item.min === "number" && Number.isFinite(item.min) && Math.abs(item.min) <= 100_000;
              const maxOk = typeof item.max === "number" && Number.isFinite(item.max) && Math.abs(item.max) <= 100_000;
              if (item.min !== undefined && !minOk) return false;
              if (item.max !== undefined && !maxOk) return false;
              return minOk || maxOk;
            })
          : [];
        if (valid.length > 0) rest.score_filters = JSON.stringify(valid);
        else delete rest.score_filters;
      } catch {
        delete rest.score_filters;
      }
    }
    return filterSpecParams(rest as FilterSpec);
  }, [filterParams]);
  const hasActiveFilterForAnalyst = Object.keys(activeGalleryFilterSpec).length > 0;

  const linkFilterSpec = linkFilter?.spec ?? null;
  const imagesQueryKey = useMemo(
    () => ["images", datasetId, page, pageSize, effectiveSort, effectiveOrder, captionedFilter, qualityFilter, search, scoreFiltersParam, activeSubfolder, detectionLabel, licenseFilter, labelFilter, labelMatch, labelMissing, frameVideoId, contentGroupId, contentTypical, attrClauses, attrStale, linkFilterSpec],
    [datasetId, page, pageSize, effectiveSort, effectiveOrder, captionedFilter, qualityFilter, search, scoreFiltersParam, activeSubfolder, detectionLabel, licenseFilter, labelFilter, labelMatch, labelMissing, frameVideoId, contentGroupId, contentTypical, attrClauses, attrStale, linkFilterSpec]
  );

  const { data: datasetAxesData, isSuccess: datasetAxesLoaded } = useQuery({
    queryKey: attributeKeys.axes(datasetId),
    queryFn: () => attributesApi.listAxes(datasetId!),
    enabled: !!datasetId,
  });
  const datasetAxes = useMemo(() => datasetAxesData?.axes ?? [], [datasetAxesData]);

  // Bounds check mirroring `labelFilter` / `contentGroupId` above: an axis deleted or
  // value pruned since the filter was saved would otherwise silently narrow the grid to
  // 0 images (and with 0 axes `AttributesFilterPopover` renders nothing to explain why).
  if (
    datasetAxesLoaded &&
    datasetAxesData.dataset_id === datasetId &&
    (attrClauses.length > 0 || (attrStale !== null && datasetAxes.length === 0))
  ) {
    const axisByKey = new Map(datasetAxes.map((a) => [a.key, a]));
    let clausesChanged = false;
    const keptClauses: AttrFilterClause[] = [];
    for (const c of attrClauses) {
      const axis = axisByKey.get(c.axis);
      if (!axis) {
        clausesChanged = true;
        continue;
      }
      if (c.op === "missing" || c.op === "present") {
        keptClauses.push(c);
        continue;
      }
      const validValues = new Set(axis.allowed_values.map((v) => v.key));
      const vals = c.values ?? [];
      const keptVals = vals.filter((v) => validValues.has(v));
      if (keptVals.length !== vals.length) {
        clausesChanged = true;
      }
      if (keptVals.length > 0) {
        keptClauses.push(keptVals.length === vals.length ? c : { ...c, values: keptVals });
      } else {
        clausesChanged = true;
      }
    }
    const staleChanged = attrStale !== null && datasetAxes.length === 0;
    if (clausesChanged || staleChanged) {
      if (clausesChanged) setAttrClauses(keptClauses);
      if (staleChanged) setAttrStale(null);
      setPage(1);
      dropScrollRestore();
    }
  }

  const saveImageSetAsLabelMutation = useMutation({
    mutationFn: (vars: { setId: string; part?: "keep" | "extra" | "runner_up"; name: string }) =>
      attributesApi.saveImageSetAsLabel(datasetId!, vars.setId, {
        name: vars.name,
        part: vars.part ?? null,
      }),
    onSuccess: (res) => {
      invalidateLabelScope(qc);
      toast.success(`Saved ${res.total_in_set} image${res.total_in_set !== 1 ? "s" : ""} to label "${res.label_name}"`);
    },
    onError: (err) => toast.error(apiErrorDetail(err, "Could not save set as label")),
  });

  const { data: images = [], isLoading, isPlaceholderData, refetch } = useQuery({
    queryKey: imagesQueryKey,
    queryFn: () =>
      imagesApi.list({
        ...filterParams,
        page,
        limit: pageSize,
        sort: effectiveSort,
        order: effectiveOrder,
      }),
    enabled: !!datasetId,
    placeholderData: keepPreviousData,
  });

  // How many images the filters match in total. `imagesCountKey` owns the shape —
  // see the comment there for why it nests under the `["images", datasetId]`
  // prefix and why the filters go in as one object. The detail view's live total
  // reads the same entry, so the two numbers cannot disagree. Paging and sort are
  // absent on purpose — neither changes how many images match.
  const { data: totalCount, isPlaceholderData: countIsStale } = useQuery({
    queryKey: imagesCountKey(datasetId, filterParams),
    queryFn: () => imagesApi.count(filterParams).then((r) => r.count),
    enabled: !!datasetId,
    placeholderData: keepPreviousData,
  });

  // Fixed image-set lookup (Decision 25 Step 6): gives the gallery chip Crucible's live
  // recipe and tells the user immediately if the set was deleted (e.g. with its chat).
  const activeImageSetId = linkFilter?.spec.image_set;
  const activeImageSetPart = linkFilter?.spec.image_set_part;
  const { data: imageSetInfo } = useQuery({
    queryKey: imageSetKey(datasetId ?? "", activeImageSetId ?? "", activeImageSetPart),
    queryFn: () => chatsApi.getImageSet(datasetId!, activeImageSetId!, activeImageSetPart),
    enabled: !!datasetId && !!activeImageSetId,
    placeholderData: (prev) => (prev?.id === activeImageSetId ? prev : undefined),
  });

  const hasExtraNonSetKeys = !!activeImageSetId && !!linkFilter && Object.keys(linkFilter.spec).some(
    (k) => k !== "image_set" && k !== "image_set_part",
  );
  const resolvedImageSetLabel =
    !!activeImageSetId &&
    !hasExtraNonSetKeys &&
    imageSetInfo?.exists &&
    imageSetInfo.id === activeImageSetId &&
    (imageSetInfo.part ?? undefined) === activeImageSetPart &&
    imageSetInfo.label
      ? imageSetInfo.label
      : undefined;

  // Keep a pure image-set link's stored label in sync with the active part's live label
  // (e.g. after switching Keep -> Runner-ups) so persisting and "Ask the analyst" use it.
  if (linkFilter && resolvedImageSetLabel && linkFilter.label !== resolvedImageSetLabel) {
    setLinkFilter({ ...linkFilter, label: resolvedImageSetLabel });
  }

  imagesRef.current = images;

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
  }, [paneCtx, activePaneId]);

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
  }, [countIsStale, totalPages, page]);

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
  }, [datasetId, toggle, replaceRange]);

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
      return;
    }
    if (images.length > 0 && !hasRestoredScroll.current && saved?.scrollTop) {
      hasRestoredScroll.current = true;
      el.scrollTop = saved.scrollTop;
    }
  }, [images, isLoading, saved]);

  // What the detail view's ← / → step through. The whole `filterParams` memo goes
  // in — the same object the grid queries with — so the boundary prefetch cannot
  // ask for a page of a *different* result set (paging past the last image of a
  // subfolder used to land in the middle of the whole dataset).
  //
  // `ids` and `filters` must be written as one pair. With `keepPreviousData` the
  // old tiles stay on screen across a filter change while `images` keeps its
  // previous identity, so without the bail this fires immediately with ids from
  // filter set A and `filters` = B. Holding the old, self-consistent context until
  // the new page lands is the correct behaviour: it still describes what is on
  // screen.
  useEffect(() => {
    if (isPlaceholderData) return;
    if (images.length > 0 && datasetId) {
      writeNavContext(datasetId, {
        ids: images.map((i) => i.id),
        page,
        limit: pageSize,
        sort: effectiveSort,
        order: effectiveOrder,
        filters: filterParams,
      });
    }
  }, [images, isPlaceholderData, datasetId, page, pageSize, effectiveSort, effectiveOrder, filterParams]);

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

  // One mutation for rename, the Move-to… picker and the drag — all three are the same
  // subtree prefix rewrite server-side, and all three need the same client-side
  // re-pointing afterwards. Deliberately *not* folded into moveToSubfolderMutation:
  // that one's clear() touches the module-global selection store, which must never
  // fire for a folder operation. See docs/dev/gallery/subfolder-rename.md § Renaming and moving a subfolder.
  const repathSubfolderMutation = useMutation({
    mutationFn: (p: { path: string; newPath: string; kind: "rename" | "move" }) =>
      datasetsApi.repathSubfolder(datasetId!, p.path, p.newPath),
    onSuccess: (data, vars) => {
      const from = data.previous_path;
      const to = data.path;
      const inSubtree = (p: string) => isInSubtree(p, from);
      const rewrite = (p: string) => to + p.slice(from.length);

      qc.invalidateQueries({ queryKey: ["subfolders", datasetId] });
      // The count key nests under this prefix, so pagination refreshes for free.
      qc.invalidateQueries({ queryKey: ["images", datasetId] });

      // Re-point, never clear: unlike a delete, the folder still exists. And no
      // resetPage() — the image set is identical, only its label changed.
      if (activeSubfolder !== undefined && inSubtree(activeSubfolder)) setActiveSubfolder(rewrite(activeSubfolder));
      setPreviousFilters((prev) =>
        prev && prev.activeSubfolder !== undefined && inSubtree(prev.activeSubfolder)
          ? { ...prev, activeSubfolder: rewrite(prev.activeSubfolder) }
          : prev,
      );
      setActiveLinkSpec((prev) =>
        prev?.subfolder !== undefined && inSubtree(prev.subfolder)
          ? { ...prev, subfolder: rewrite(prev.subfolder) }
          : prev,
      );
      // expandedPaths is a Set keyed by path, so a re-path orphans every key and
      // silently collapses the branch the user was working in. Rebuild it through the
      // same map, and add the destination's ancestors so a folder dropped into a
      // collapsed parent is revealed where it landed.
      setExpandedPaths(prev => {
        const next = new Set<string>();
        for (const p of prev) next.add(inSubtree(p) ? rewrite(p) : p);
        for (const p of ancestorPaths(to)) next.add(p);
        return next;
      });
      // The activeSubfolder effect covers the common case, but the user can override
      // the upload target independently — re-point it or the <select> renders blank.
      setUploadSubfolder(prev => (inSubtree(prev) ? rewrite(prev) : prev));
      setCreateChildOf(prev => (prev !== null && inSubtree(prev) ? null : prev));

      setRenamingPath(null);
      setPendingRepathSubfolder(null);
      const parent = to.includes("/") ? to.slice(0, to.lastIndexOf("/")) : "";
      toast.success(
        vars.kind === "rename"
          ? `Renamed to "${to}"`
          : `Moved "${to.split("/").pop()}" into "${parent || "(root)"}"`
      );
    },
    onError: (err) => toast.error(apiErrorDetail(err, "Could not move the subfolder")),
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
      repathSubfolderMutation.mutate({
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
  }, [qc, imagesQueryKey, datasetId, page, pageSize, reorderMutation, isCustomOrder, moveImagesTo, repathSubfolderMutation, endChatDrag, dragIdsFor, selectedIds]);

  const handleUpload = useCallback(async (files: FileList | File[], sf?: string) => {
    if (!datasetId) return;
    const fileArray = Array.from(files);
    const subfolder = sf ?? uploadSubfolder;
    setUploadProgress({ datasetId, done: 0, total: fileArray.length, errors: 0, skipped: 0 });
    let errors = 0;
    // A file the server declined comes back 201 with a `skipped` entry, not an
    // exception, so the responses are collected and tallied rather than assuming
    // every file that did not throw was stored.
    const results: UploadResult[] = [];
    let skippedSoFar = 0;
    for (let i = 0; i < fileArray.length; i++) {
      try {
        const res = await imagesApi.uploadSingle(datasetId, fileArray[i], subfolder);
        results.push(res);
        skippedSoFar += res.skipped.length;
        // Invalidate after each success so images appear in the gallery live.
        // cancelRefetch: false lets in-flight fetches finish instead of being
        // restarted on every file, coalescing rapid invalidations into fewer GETs.
        qc.invalidateQueries({ queryKey: ["images", datasetId] }, { cancelRefetch: false });
      } catch {
        errors++;
      }
      // Reported separately, never summed: a declined file is not a failure.
      setUploadProgress({ datasetId, done: i + 1, total: fileArray.length, errors, skipped: skippedSoFar });
    }
    // Final refresh to ensure the gallery is fully up-to-date
    await refetch();
    qc.invalidateQueries({ queryKey: ["datasets"] });
    qc.invalidateQueries({ queryKey: ["dataset", datasetId] });
    qc.invalidateQueries({ queryKey: ["subfolders", datasetId] });
    qc.invalidateQueries({ queryKey: ["videos", datasetId] });
    showUploadSummaryToast(tallyUpload(results, errors));
    setUploadProgress(null);
  }, [datasetId, refetch, qc, uploadSubfolder]); // setUploadProgress omitted — Zustand setters are stable references

  const createSubfolderMutation = useMutation({
    mutationFn: (path: string) => datasetsApi.createSubfolder(datasetId!, path),
    onSuccess: (data) => {
      qc.invalidateQueries({ queryKey: ["subfolders", datasetId] });
      setShowCreateSubfolder(false);
      setNewSubfolderName("");
      setCreateChildOf(null);
      setNewChildName("");
      // Selecting it is also what reveals it: the activeSubfolder effect opens every
      // ancestor, so a child created inside a collapsed parent is visible where it landed.
      setActiveSubfolder(data.path);
      toast.success(`Created subfolder "${data.path}"`);
    },
    onError: () => toast.error("Failed to create subfolder"),
  });

  const deleteSubfolderMutation = useMutation({
    mutationFn: (path: string) => datasetsApi.deleteSubfolder(datasetId!, path),
    onSuccess: (_data, path) => {
      qc.invalidateQueries({ queryKey: ["subfolders", datasetId] });
      qc.invalidateQueries({ queryKey: ["images", datasetId] });
      setPendingDeleteSubfolder(null);
      // The same re-pointing repathSubfolderMutation does, except the folder is gone, so
      // every path-keyed piece of state under it is cleared rather than rewritten.
      // `delete_subfolder` removes `path` *and* `path/%` plus every declared entry below,
      // so the whole subtree goes. Pruning expandedPaths matters now that the set is
      // persisted: dead keys would be stored forever, and a folder later re-created at the
      // same path would come back pre-expanded.
      if (activeSubfolder !== undefined && isInSubtree(activeSubfolder, path)) {
        setActiveSubfolder(undefined);
        resetPage();
      }
      setPreviousFilters((prev) => {
        if (!prev || prev.activeSubfolder === undefined || !isInSubtree(prev.activeSubfolder, path)) return prev;
        const next: PreviousGalleryFilters = { ...prev, activeSubfolder: undefined };
        return hasAnyFilter(next) ? next : null;
      });
      setExpandedPaths(prev => withoutSubtree(prev, path));
      // `isInSubtree("", path)` is false, so the root upload target is never disturbed.
      setUploadSubfolder(prev => (isInSubtree(prev, path) ? "" : prev));
      setCreateChildOf(prev => (prev !== null && isInSubtree(prev, path) ? null : prev));
      toast.success(`Deleted subfolder "${path}"`);
    },
    onError: () => toast.error("Failed to delete subfolder"),
  });

  const moveSubfolderToDatasetMutation = useMutation({
    mutationFn: (params: { targetId: string; subfolder: string }) =>
      imagesApi.batchMoveDataset(
        { source_dataset_id: datasetId!, source_subfolder: pendingMoveSubfolder!.path },
        params.targetId,
        params.subfolder,
      ),
    onSuccess: (data) => {
      const moved = pendingMoveSubfolder?.path;
      qc.invalidateQueries({ queryKey: ["images", datasetId] });
      qc.invalidateQueries({ queryKey: ["subfolders", datasetId] });
      qc.invalidateQueries({ queryKey: ["images", data.target_dataset_id] });
      qc.invalidateQueries({ queryKey: ["subfolders", data.target_dataset_id] });
      qc.invalidateQueries({ queryKey: ["datasets"] });
      qc.invalidateQueries({ queryKey: ["dataset", datasetId] });
      qc.invalidateQueries({ queryKey: ["dataset", data.target_dataset_id] });
      invalidateAttributeScope(qc, datasetId);
      invalidateAttributeScope(qc, data.target_dataset_id);
      // Deliberately prunes nothing from expandedPaths, unlike the delete above: the
      // backend matches `Image.subfolder == source_subfolder` exactly, one level, and
      // never touches declared_subfolders — move `alpha` and everything under
      // `alpha/inner` stays exactly where it was. Snapping the branch shut here would
      // close a folder that is still full, and persist that as the user's choice.
      if (moved !== undefined) {
        if (activeSubfolder !== undefined && isInSubtree(activeSubfolder, moved)) {
          setActiveSubfolder(undefined);
          resetPage();
        }
        // Match exact level (`===`), matching `batchMoveDataset`'s one-level contract
        // above so a saved child folder (`alpha/inner`) whose images stayed put is kept.
        setPreviousFilters((prev) => {
          if (!prev || prev.activeSubfolder === undefined || prev.activeSubfolder !== moved) return prev;
          const next: PreviousGalleryFilters = { ...prev, activeSubfolder: undefined };
          return hasAnyFilter(next) ? next : null;
        });
      }
      toast.success(`Moved ${data.moved} image${data.moved !== 1 ? "s" : ""} to dataset`);
      if (data.attribute_conflicts?.length) {
        toast(`Attribute merge warnings: ${data.attribute_conflicts.join("; ")}`, {
          icon: "⚠️",
          duration: 6000,
        });
      }
      setPendingMoveSubfolder(null);
    },
    onError: () => toast.error("Move to dataset failed"),
  });

  const copySubfolderToDatasetMutation = useMutation({
    mutationFn: (params: { targetId: string; subfolder: string }) =>
      imagesApi.batchCopyDataset(
        { source_dataset_id: datasetId!, source_subfolder: pendingCopySubfolder!.path },
        params.targetId,
        params.subfolder,
      ),
    onSuccess: (data) => {
      qc.invalidateQueries({ queryKey: ["images", data.target_dataset_id] });
      qc.invalidateQueries({ queryKey: ["subfolders", data.target_dataset_id] });
      qc.invalidateQueries({ queryKey: ["datasets"] });
      qc.invalidateQueries({ queryKey: ["dataset", data.target_dataset_id] });
      invalidateAttributeScope(qc, data.target_dataset_id);
      toast.success(`Copied ${data.copied} image${data.copied !== 1 ? "s" : ""} to dataset`);
      if (data.attribute_conflicts?.length) {
        toast(`Attribute merge warnings: ${data.attribute_conflicts.join("; ")}`, {
          icon: "⚠️",
          duration: 6000,
        });
      }
      setPendingCopySubfolder(null);
    },
    onError: () => toast.error("Copy to dataset failed"),
  });

  // Only the upload overlay cares about *media* drags. A .txt caption drag is
  // consumed per-card (which stopPropagations, so the grid's drop never fires) — gating
  // the overlay on media presence means a caption drag never turns it on, so it can't
  // get stuck. The depth counter keeps nested child enter/leave events balanced.
  const dragHasMedia = (dt: DataTransfer | null) =>
    !!dt && Array.from(dt.items || []).some(isMediaDragItem);

  const handleDragEnter = (e: React.DragEvent) => {
    if (!e.dataTransfer.types.includes("Files")) return;
    dragDepth.current += 1;
    if (dragHasMedia(e.dataTransfer)) {
      e.preventDefault();
      setIsDragOver(true);
    }
  };

  const handleDragLeave = (e: React.DragEvent) => {
    if (!e.dataTransfer.types.includes("Files")) return;
    dragDepth.current = Math.max(0, dragDepth.current - 1);
    if (dragDepth.current === 0) setIsDragOver(false);
  };

  const handleDrop = (e: React.DragEvent) => {
    e.preventDefault(); // always, so the browser never opens/navigates to a dropped file
    dragDepth.current = 0;
    setIsDragOver(false);
    // Only upload images and videos; a stray .txt dropped on the grid gap is ignored here
    // (per-card caption drops are handled by ImageCard and never reach this handler).
    // isMediaFile falls back to the extension because browsers report an empty `type` for
    // .mkv and often .avi — a MIME-only filter would drop them silently.
    const mediaFiles = Array.from(e.dataTransfer.files).filter(isMediaFile);
    if (!uploading && mediaFiles.length) handleUpload(mediaFiles);
  };

  // Safety net: if a drag ends anywhere (drop outside the grid, Esc-cancel, or a child
  // that consumed the drop), force the overlay off so it can never persist. Registered in
  // the CAPTURE phase: a per-card caption drop calls stopPropagation() (to keep the .txt
  // from reaching the image uploader), which would otherwise block a bubble-phase window
  // listener and leave dragDepth stuck non-zero — desyncing every later drag's overlay.
  // Capture runs window→target before any descendant stopPropagation, so it always fires.
  useEffect(() => {
    const reset = () => { dragDepth.current = 0; setIsDragOver(false); };
    window.addEventListener("drop", reset, true);
    window.addEventListener("dragend", reset, true);
    return () => {
      window.removeEventListener("drop", reset, true);
      window.removeEventListener("dragend", reset, true);
    };
  }, []);

  const flaggedCount = dataset ? (dataset.image_count - dataset.captioned_count) : 0; // placeholder

  const resetPage = () => { setPage(1); dropScrollRestore(); };

  const handleSwitchSetPart = (nextPart: SetPart) => {
    if (!linkFilter) return;
    const nextSpec = { ...linkFilter.spec, image_set_part: nextPart };
    setLinkFilter({ ...linkFilter, spec: nextSpec });
    setActiveLinkSpec((prev) => (prev ? { ...prev, image_set_part: nextPart } : nextSpec));
    resetPage();
  };

  // The blob is written at once with the cleared state, never removed. It used to be
  // `removeItem`d, leaving the debounced save to write it back 350 ms later: a reload in
  // that window (this page has no `pagehide` listener) found no blob at all and lost the
  // pins and the tree's open branches with the filters.
  const handleResetFilters = () => {
    const cleared: GalleryViewState = {
      page: 1,
      sortIdx: getGalleryDefaultSort(),
      captionedFilter: getGalleryDefaultCaptionFilter(),
      qualityFilter: getGalleryDefaultQualityFilter() as QualityFilter,
      licenseFilter: "",
      labelFilter: [],
      labelMatch: "any",
      labelMissing: false,
      search: "",
      detectionLabel: "",
      scoreFilters: [],
      activeSubfolder: undefined,
      frameVideoId: undefined,
      contentGroupId: "",
      contentTypical: "",
      contentSort: "most",
      attrClauses: [],
      attrStale: null,
      linkFilter: null,
      activeLinkSpec: null,
      previousFilters: null,
      // `expandedPaths` and `pins` are deliberately kept. They ride in the same blob, but
      // they are the tree's shape and the row's layout, not filters — collapsing the tree
      // or unpinning is not what "reset sort and filters" promises. The score form's draft
      // state (`showAddScore`, `draftField`, `draftMin`, `draftMax`) is left alone for the
      // mirror-image reason: it is form state, not a filter, and is not persisted either.
      expandedPaths,
      pins,
    };
    if (datasetId) writeSavedState(datasetId, cleared, 0);
    // Sync before `setSortIdx` so resetting to a Custom-order default never initializes
    // `sort_order` against the outgoing filtered images still in `imagesRef.current`.
    prevSortIdxRef.current = cleared.sortIdx;
    setPage(cleared.page);
    setSortIdx(cleared.sortIdx);
    setCaptionedFilter(cleared.captionedFilter);
    setQualityFilter(cleared.qualityFilter);
    setLicenseFilter(cleared.licenseFilter);
    setLabelFilter(cleared.labelFilter);
    setLabelMatch(cleared.labelMatch);
    setLabelMissing(cleared.labelMissing);
    // Both halves of each debounced pair, together. Clearing only the committed value
    // leaves the input non-empty, so 350 ms later the debounce re-commits the old query
    // and fires `setPage(1)` — Reset undoing itself, in PM-012's silhouette. And these
    // three are persisted, so leaving any of them set would have the debounced write put
    // the filter straight back into the blob.
    setSearchInput("");
    setSearch("");
    setDetectionLabelInput("");
    setDetectionLabel("");
    setScoreFilters(cleared.scoreFilters);
    setActiveSubfolder(cleared.activeSubfolder);
    setFrameVideoId(cleared.frameVideoId);
    setContentGroupId(cleared.contentGroupId);
    setContentTypical(cleared.contentTypical);
    setContentSort(cleared.contentSort);
    setLinkFilter(cleared.linkFilter);
    setAttrClauses(cleared.attrClauses);
    setAttrStale(cleared.attrStale);
    setActiveLinkSpec(null);
    setPreviousFilters(null);
    dropScrollRestore();
    // Immediate, unlike the deep-link paths: this is a direct gesture and wants
    // feedback now, not once the new page renders.
    if (scrollRef.current) scrollRef.current.scrollTop = 0;
    toast.success("Gallery filters reset");
  };

  /** Restore the filters that were active before a `?filter=` deep link replaced them
   *  (Decision 25 Step 9). Writes through `writeSavedState` immediately and seeds both
   *  halves of each debounced text filter synchronously so PM-012 cannot regress. */
  const handleRestorePreviousFilters = () => {
    if (!previousFilters) return;
    const restored: GalleryViewState = {
      page: previousFilters.page,
      sortIdx: previousFilters.sortIdx,
      captionedFilter: previousFilters.captionedFilter,
      qualityFilter: previousFilters.qualityFilter,
      licenseFilter: previousFilters.licenseFilter,
      labelFilter: previousFilters.labelFilter,
      labelMatch: previousFilters.labelMatch,
      labelMissing: previousFilters.labelMissing,
      search: previousFilters.search,
      detectionLabel: previousFilters.detectionLabel,
      scoreFilters: previousFilters.scoreFilters,
      activeSubfolder: previousFilters.activeSubfolder,
      frameVideoId: previousFilters.frameVideoId,
      contentGroupId: previousFilters.contentGroupId,
      contentTypical: previousFilters.contentTypical,
      contentSort: previousFilters.contentSort,
      attrClauses: previousFilters.attrClauses,
      attrStale: previousFilters.attrStale,
      linkFilter: previousFilters.linkFilter,
      activeLinkSpec: null,
      previousFilters: null,
      expandedPaths,
      pins,
    };
    if (datasetId) writeSavedState(datasetId, restored, 0);
    // Sync before `setSortIdx` so restoring a saved Custom-order view never fires the
    // custom-order initializer against the outgoing link's images still in `imagesRef`.
    prevSortIdxRef.current = restored.sortIdx;
    setPage(restored.page);
    setSortIdx(restored.sortIdx);
    setCaptionedFilter(restored.captionedFilter);
    setQualityFilter(restored.qualityFilter);
    setLicenseFilter(restored.licenseFilter);
    setLabelFilter(restored.labelFilter);
    setLabelMatch(restored.labelMatch);
    setLabelMissing(restored.labelMissing);
    // Both halves of each debounced pair synchronously — seeding only `search` or
    // `detectionLabel` leaves the pair unequal so the debounce timer fires 350 ms later
    // and resets `page` to 1 (PM-012).
    setSearchInput(restored.search);
    setSearch(restored.search);
    setDetectionLabelInput(restored.detectionLabel);
    setDetectionLabel(restored.detectionLabel);
    setScoreFilters(restored.scoreFilters);
    setActiveSubfolder(restored.activeSubfolder);
    setFrameVideoId(restored.frameVideoId);
    setContentGroupId(restored.contentGroupId);
    setContentTypical(restored.contentTypical);
    setContentSort(restored.contentSort);
    setAttrClauses(restored.attrClauses);
    setAttrStale(restored.attrStale);
    setLinkFilter(restored.linkFilter);
    setActiveLinkSpec(null);
    setPreviousFilters(null);
    dropScrollRestore();
    if (scrollRef.current) scrollRef.current.scrollTop = 0;
  };

  const handleDismissPreviousFilters = () => {
    if (!previousFilters) return;
    setPreviousFilters(null);
    if (datasetId) {
      writeSavedState(
        datasetId,
        { ...liveStateRef.current, previousFilters: null },
        scrollRef.current?.scrollTop ?? 0,
      );
    }
  };

  const previousFiltersTooltip = useMemo(() => {
    if (!previousFilters) return "";
    const parts: string[] = [];
    if (previousFilters.captionedFilter === true) parts.push("Captioned");
    else if (previousFilters.captionedFilter === false) parts.push("Uncaptioned");
    if (previousFilters.search) parts.push(`Search: "${previousFilters.search}"`);
    if (previousFilters.activeSubfolder !== undefined) {
      parts.push(previousFilters.activeSubfolder ? `Folder: ${previousFilters.activeSubfolder}` : "Top-level folder");
    }
    if (previousFilters.qualityFilter) {
      parts.push(QUALITY_OPTIONS.find((o) => o.value === previousFilters.qualityFilter)?.label ?? previousFilters.qualityFilter);
    }
    if (previousFilters.licenseFilter) {
      parts.push(
        previousFilters.licenseFilter === MISSING_LICENSE
          ? "Missing license"
          : previousFilters.licenseFilter.toLowerCase().startsWith(OTHER_PREFIX)
            ? `License: ${previousFilters.licenseFilter.slice(OTHER_PREFIX.length)}`
            : `License: ${LICENSE_OPTIONS.find((l) => l.id === previousFilters.licenseFilter)?.label ?? previousFilters.licenseFilter}`,
      );
    }
    if (previousFilters.labelMissing) parts.push("Unlabeled");
    else if (previousFilters.labelFilter.length > 0) {
      const names = previousFilters.labelFilter.map((id) => labelsById.get(id)?.name ?? "?");
      parts.push(`Label: ${names.join(", ")}`);
    }
    if (previousFilters.detectionLabel) parts.push(`Objects: ${previousFilters.detectionLabel}`);
    if (previousFilters.scoreFilters.length > 0) {
      parts.push(...previousFilters.scoreFilters.map(scoreChipLabel));
    }
    if (previousFilters.frameVideoId) {
      const vid = videos?.find((v) => v.id === previousFilters.frameVideoId);
      parts.push(`Frames from ${vid?.filename ?? "a video"}`);
    }
    if (previousFilters.contentGroupId) {
      const grp = contentGroups.find((g) => g.id === previousFilters.contentGroupId);
      parts.push(`Content: ${grp ? contentGroupName(grp) : "group"}`);
    }
    if (previousFilters.attrClauses.length > 0) {
      for (const c of previousFilters.attrClauses) {
        const axis = datasetAxes.find((a) => a.key === c.axis);
        const axisName = axis?.display_name ?? c.axis;
        if (c.op === "missing") parts.push(`${axisName}: untagged`);
        else if (c.op === "present") parts.push(`${axisName}: tagged`);
        else {
          const valNames = (c.values ?? []).map((vk) => axis?.allowed_values.find((v) => v.key === vk)?.label || vk);
          const prefix = c.op === "not_in" ? "not " : c.op === "all" && valNames.length > 1 ? "all " : "";
          parts.push(`${axisName}: ${prefix}${valNames.join(", ")}`);
        }
      }
    }
    if (previousFilters.attrStale === true) parts.push("Stale attributes");
    else if (previousFilters.attrStale === false) parts.push("Fresh attributes");
    if (previousFilters.linkFilter) parts.push(previousFilters.linkFilter.label);
    if (previousFilters.page > 1) parts.push(`Page ${previousFilters.page}`);
    return parts.length
      ? `Restore previous filters: ${parts.join(" · ")}`
      : "Restore the filters you had before opening this link";
  }, [previousFilters, labelsById, videos, contentGroups, datasetAxes]);

  const applyScoreFilter = () => {
    if (!draftMin && !draftMax) return;
    setScoreFilters(prev => [...prev, { field: draftField, min: draftMin, max: draftMax }]);
    setDraftMin("");
    setDraftMax("");
    setShowAddScore(false);
    resetPage();
  };
  const cancelScoreDraft = () => { setShowAddScore(false); setDraftMin(""); setDraftMax(""); };

  // ── The filter row (M12 review pass, ruling 7) ─────────────────────────────
  // Search, sort and captions always sit on the row. Every other filter is described
  // once here — whether it can show, whether it is filtering, what its chips say and how
  // each clears — and the row, the "Filters · N" count, the panel and "Clear all" are
  // all read off this one table, so they cannot disagree about what is engaged.
  //
  // "Active" means a committed value is narrowing the grid, *not* "differs from the
  // Settings default": a default quality flag still hides images, so it still gets a chip
  // and still counts. Objects reads the committed half of its debounced pair, so its chip
  // and the count follow typing by the debounce window.
  const licenseChip = (): string => {
    if (licenseFilter === MISSING_LICENSE) return "Missing license";
    if (licenseFilter.toLowerCase().startsWith(OTHER_PREFIX)) return `License: ${licenseFilter.slice(OTHER_PREFIX.length)}`;
    return `License: ${LICENSE_OPTIONS.find((l) => l.id === licenseFilter)?.label ?? licenseFilter}`;
  };
  const labelsChip = (): string => {
    if (labelMissing) return "Unlabeled";
    const names = labelFilter.map((id) => labelsById.get(id)?.name ?? "?");
    return `Label: ${names.join(", ")}${labelFilter.length > 1 && labelMatch === "all" ? " (all)" : ""}`;
  };
  const frameVideo = videos?.find((v) => v.id === frameVideoId);
  const activeContentGroup = contentGroups.find((g) => g.id === contentGroupId);
  const handleContentGrouped = (next: ContentSummary) => {
    if (!contentGroupId) return;
    const prevName = activeContentGroup?.name;
    const matched = prevName ? next.groups.find((g) => g.name === prevName) : undefined;
    setContentGroupId(matched?.id ?? "");
    if (!matched) {
      setContentTypical("");
      setContentSort("most");
    }
    resetPage();
  };
  const handleContentTypicalChange = (t: "" | ContentTypical) => {
    setContentTypical(t);
    if (t === "least" && contentSort === "most") setContentSort("least");
    else if (t === "most" && contentSort === "least") setContentSort("most");
    resetPage();
  };
  // Data only. How a chip clears lives in `clearChip` below, called from a click: a table
  // holding those closures reads to the React compiler's lint as touching refs during render
  // (they reach `dropScrollRestore`).
  const filterDefs: Record<FilterKey, { available: boolean; active: boolean; chips: { label: string; title?: string }[] }> = {
    quality: {
      available: true,
      active: qualityFilter !== "",
      chips: [{ label: QUALITY_OPTIONS.find((o) => o.value === qualityFilter)?.label ?? qualityFilter }],
    },
    license: {
      available: true,
      active: licenseFilter !== "",
      chips: [{ label: licenseChip() }],
    },
    frames: {
      // The "look untouched for image-only datasets" rule `VideoStrip` follows.
      available: !!videos && videos.length > 0,
      active: !!frameVideoId,
      chips: [{ label: `Frames from ${frameVideo?.filename ?? "a video"}` }],
    },
    objects: {
      available: true,
      active: detectionLabel !== "",
      chips: [{ label: `Objects: ${detectionLabel}` }],
    },
    labels: {
      // Hidden until someone has defined a label in Settings. A restored "Unlabelled" in
      // a vocabulary since emptied still filters, so it still gets its chip below.
      available: allLabels.length > 0,
      active: labelFilter.length > 0 || labelMissing,
      chips: [{ label: labelsChip() }],
    },
    scores: {
      available: true,
      active: scoreFilters.length > 0,
      // One chip per score filter, each removable on its own. The `title` is what the e2e
      // suite has always counted them by.
      chips: scoreFilters.map((f) => ({ label: scoreChipLabel(f), title: "Remove filter" })),
    },
    content: {
      available: true,
      active: contentGroupId !== "",
      chips: [{ label: `Content: ${activeContentGroup ? contentGroupName(activeContentGroup) : "…"}` }],
    },
  };
  /** Clear what chip `index` of filter `k` names — every chip but a score's clears its
   *  whole filter. Objects clears both halves of its debounced pair (PM-012). */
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
  const isOnRow = (k: FilterKey) => pins.includes(k) && filterDefs[k].available;
  const activeFilterCount = FILTER_KEYS.filter((k) => filterDefs[k].active).length;
  const canClearFilters = activeFilterCount > 0 || linkFilter !== null || attrClauses.length > 0 || attrStale !== null;
  // "Clear all" empties the filters behind the panel and the link's chip, and leaves
  // search, sort and captions alone: those are on the row in plain sight. "Reset sort and
  // filters" is the everything button.
  const clearAllFilters = () => {
    setQualityFilter("");
    setLicenseFilter("");
    setFrameVideoId(undefined);
    setDetectionLabelInput("");
    setDetectionLabel("");
    setLabelFilter([]);
    setLabelMatch("any");
    setLabelMissing(false);
    setScoreFilters([]);
    setContentGroupId("");
    setContentTypical("");
    setContentSort("most");
    setAttrClauses([]);
    setAttrStale(null);
    setLinkFilter(null);
    resetPage();
  };
  const togglePin = (k: FilterKey) =>
    setPins((prev) => (prev.includes(k) ? prev.filter((x) => x !== k) : FILTER_KEYS.filter((x) => x === k || prev.includes(x))));

  const onToggleLabel = (id: string) => {
    // Selecting a label and "unlabelled" at once is unsatisfiable — the backend 400s on
    // it — so one clears the other.
    setLabelMissing(false);
    setLabelFilter((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
    resetPage();
  };
  const onToggleLabelMissing = () => {
    if (!labelMissing) setLabelFilter([]);
    setLabelMissing(!labelMissing);
    resetPage();
  };

  /** The real control for `k`, drawn on the row when pinned and in the panel when not. */
  const renderFilterControl = (k: FilterKey, where: "row" | "panel"): ReactNode => {
    const fill = where === "panel";
    switch (k) {
      case "quality":
        return <QualityControl fill={fill} value={qualityFilter} onChange={(v) => { setQualityFilter(v); resetPage(); }} />;
      case "license":
        return <LicenseControl fill={fill} value={licenseFilter} customOptions={licenseFilterOptions}
          onChange={(v) => { setLicenseFilter(v); resetPage(); }} />;
      case "frames":
        return <FramesControl fill={fill} videos={videos ?? []} value={frameVideoId}
          onChange={(v) => { setFrameVideoId(v); resetPage(); }} />;
      case "objects":
        return <ObjectsControl fill={fill} value={detectionLabelInput} onChange={setDetectionLabelInput}
          onClear={() => clearChip("objects", 0)} />;
      case "labels":
        return (
          <LabelsControl
            variant={where}
            labels={allLabels}
            counts={labelCounts}
            selected={labelFilter}
            match={labelMatch}
            missing={labelMissing}
            summary={labelFilterSummary}
            onToggle={onToggleLabel}
            onSetMatch={(m) => { setLabelMatch(m); resetPage(); }}
            onToggleMissing={onToggleLabelMissing}
          />
        );
      case "scores": {
        const form = (
          <ScoreAddForm
            open={showAddScore} field={draftField} min={draftMin} max={draftMax}
            onOpen={() => setShowAddScore(true)} onCancel={cancelScoreDraft}
            onField={setDraftField} onMin={setDraftMin} onMax={setDraftMax} onApply={applyScoreFilter}
          />
        );
        // Pinned, the score chips and the form sit together as they always have. In the
        // panel only the form does: the chips stay on the row either way.
        if (where === "panel") return form;
        return (
          <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
            <ScoreChips filters={scoreFilters} onRemove={(i) => clearChip("scores", i)} />
            {form}
          </div>
        );
      }
      case "content":
        return (
          <ContentGroupControl
            variant={where}
            groups={contentGroups}
            groupId={contentGroupId}
            typical={contentTypical}
            onChangeGroup={(id) => {
              if (!contentGroupId && id) setContentSort("most");
              setContentGroupId(id);
              if (!id) {
                setContentTypical("");
                setContentSort("most");
              }
              resetPage();
            }}
            onChangeTypical={handleContentTypicalChange}
            onOpenEditor={() => setShowContentModal(true)}
          />
        );
    }
  };
  const filterSections: FilterSection[] = FILTER_KEYS
    .filter((k) => filterDefs[k].available)
    .map((k) => ({
      key: k,
      title: FILTER_TITLES[k],
      badge: k === "content" ? "CLIP est." : undefined,
      pinned: pins.includes(k),
      control: renderFilterControl(k, "panel"),
    }));

  // Always offer a (root) drop target. list_subfolders only returns a "" row while at
  // least one image still lives there, so dragging the last one out would otherwise
  // remove the only way to drag images back to root.
  const rootEntry = subfolders.find(sf => sf.path === "") ?? { path: "", image_count: 0 };
  const isRootActive = activeSubfolder === "";

  const deleteDialogMessage = pendingDeleteSubfolder
    ? (() => {
        const childFolders = pendingDeleteSubfolder.path
          ? subfolders.filter(sf => sf.path.startsWith(pendingDeleteSubfolder.path + "/"))
          : [];
        const childCount = childFolders.length;
        const totalImages = pendingDeleteSubfolder.image_count + childFolders.reduce((s, sf) => s + sf.image_count, 0);
        const parts: string[] = [];
        if (childCount > 0) parts.push(`${childCount} child subfolder${childCount !== 1 ? "s" : ""}`);
        if (totalImages > 0) parts.push(`${totalImages} image${totalImages !== 1 ? "s" : ""}`);
        return parts.length > 0
          ? `This will remove ${parts.join(" and ")}. All images will be moved to root (ungrouped) — not deleted.`
          : "This empty subfolder will be removed.";
      })()
    : "";

  // Enter commits a rename. `name` is already separator-free (stripped on input) and
  // trimmed; the no-op cases are dropped here rather than sent, which is what makes the
  // endpoint's empty/same-path/'..' 400 branches unreachable from the UI.
  const commitRename = (node: SubfolderNode) => {
    const name = renameDraft.trim();
    if (!name || name === node.label || name === "." || name === "..") { setRenamingPath(null); return; }
    const parent = node.path.includes("/") ? node.path.slice(0, node.path.lastIndexOf("/")) : "";
    repathSubfolderMutation.mutate({
      path: node.path,
      newPath: parent ? `${parent}/${name}` : name,
      kind: "rename",
    });
  };

  // Most-used first, destructive last. Four of the six call the *same* setters the hover
  // buttons already call — the menu is additive, nothing was relocated into it. Rename
  // and Move have no button counterpart because a 180 px row already holds four; that is
  // deliberate, not an unfinished set.
  const folderMenuActions = (node: SubfolderNode): ContextMenuAction[] => [
    {
      label: "New subfolder inside…",
      icon: <Plus size={13} />,
      onClick: () => { setCreateChildOf(node.path); setNewChildName(""); },
    },
    {
      label: "Rename…",
      icon: <Edit2 size={13} />,
      onClick: () => { setRenamingPath(node.path); setRenameDraft(node.label); },
    },
    {
      label: "Move to…",
      icon: <FolderInput size={13} />,
      onClick: () => setPendingRepathSubfolder(node),
    },
    {
      label: "Move to another dataset…",
      icon: <ArrowRightFromLine size={13} />,
      onClick: () => setPendingMoveSubfolder(node),
    },
    {
      label: "Copy to another dataset…",
      icon: <Copy size={13} />,
      onClick: () => setPendingCopySubfolder(node),
    },
    {
      label: "Delete",
      icon: <Trash2 size={13} />,
      onClick: () => setPendingDeleteSubfolder(node),
      danger: true,
    },
  ];

  const renderSubfolderNode = (node: SubfolderNode) => {
    const isExpanded = expandedPaths.has(node.path);
    const isActive = activeSubfolder === node.path;
    const hasChildren = node.children.length > 0;
    const isRenaming = renamingPath === node.path;

    return (
      <div key={node.path}>
        <SubfolderRowDnd dropId={subfolderDropId(node.path)} dragId={subfolderDragId(node.path)}>
        {({ setNodeRef, setActivatorNodeRef, listeners, attributes, isOver, isDragging }) => (
        <div
          ref={setNodeRef}
          className="subfolder-row"
          // A right-press never starts a drag: PointerSensor.activators bails on
          // event.button !== 0, so the menu and the draggable coexist untouched.
          onContextMenu={(e) => {
            e.preventDefault();
            e.stopPropagation();
            setFolderMenu({ x: e.clientX, y: e.clientY, node });
          }}
          style={{
            display: "flex", alignItems: "center",
            borderRadius: "var(--r)",
            // A drop target must not look like the selected row: both used to be the
            // same neutral `--surface-3`, so the only cue that this row was the target
            // was a 1px ring, on a row the drag preview was covering.
            background: isOver ? "var(--accent-glow)" : isActive ? "var(--surface-3)" : "transparent",
            boxShadow: isOver ? "inset 0 0 0 2px var(--accent)" : "none",
            opacity: isDragging ? 0.4 : 1,
          }}
        >
          {/* expand/collapse toggle (doubles as the row's indent). Its glyph is the whole of
              its content, so without a label it is a nameless button to a screen reader — and
              to a test looking for a stable handle on it. A leaf has nothing to expand, so it
              renders the same box as an inert spacer rather than an empty, focusable, no-op
              button; the box is shared through toggleCellStyle so the two cannot drift. */}
          {hasChildren ? (
            <button
              type="button"
              aria-label={`${isExpanded ? "Collapse" : "Expand"} ${node.path}`}
              aria-expanded={isExpanded}
              onClick={(e) => {
                e.stopPropagation();
                setExpandedPaths(prev => {
                  const next = new Set(prev);
                  if (next.has(node.path)) next.delete(node.path); else next.add(node.path);
                  return next;
                });
              }}
              style={{ ...toggleCellStyle(node.depth), cursor: "pointer" }}
            >{isExpanded ? "▼" : "▶"}</button>
          ) : (
            <span aria-hidden="true" style={toggleCellStyle(node.depth)} />
          )}

          {isRenaming ? (
            /* Inline, not a modal: the in-row input keeps the tree indentation visible,
               so it is obvious which folder is being renamed. Single-segment by
               construction — separators are stripped on input rather than rejected on
               submit, so typing "a/b" yields "ab" and this control can never *move* a
               folder by accident. The four hover buttons are hidden while it is open
               (× sits one pixel from Enter). */
            <input
              className="input"
              style={{ flex: 1, minWidth: 0, fontSize: 12, padding: "3px 6px", marginRight: 4 }}
              value={renameDraft}
              autoFocus
              onFocus={(e) => e.currentTarget.select()}
              onChange={(e) => setRenameDraft(e.target.value.replace(/[\\/]/g, ""))}
              onBlur={() => setRenamingPath(null)}
              onClick={(e) => e.stopPropagation()}
              onKeyDown={(e) => {
                if (e.key === "Enter") commitRename(node);
                if (e.key === "Escape") {
                  // Defensive: GalleryPage has no Escape handler of its own today.
                  e.stopPropagation();
                  setRenamingPath(null);
                }
              }}
            />
          ) : (
          <>
          {/* label + count — also the drag activator. Listeners go *here*, not on the
              row: the hover buttons below are siblings of the activator, so a pointerdown
              on × never reaches them, and PointerSensor.activators has no
              interactive-element filter. onClick still fires thanks to the 8 px
              activationConstraint, the same contract the image cards rely on. */}
          <button
            ref={setActivatorNodeRef}
            data-subfolder-nav="true"
            {...listeners}
            {...attributes}
            // Opening the folder is done here as well as in the activeSubfolder effect:
            // re-clicking the row you are already standing in sets the same value, which
            // React bails out of, so the effect never fires and a collapsed active folder
            // would stay shut with no way to open it but the ▶ toggle.
            onClick={() => {
              setActiveSubfolder(node.path);
              setExpandedPaths(prev => (prev.has(node.path) ? prev : new Set(prev).add(node.path)));
              resetPage();
            }}
            title={node.path}
            style={{
              display: "flex", alignItems: "center", justifyContent: "space-between",
              flex: 1, minWidth: 0, padding: "5px 4px",
              border: "none", cursor: "pointer", textAlign: "left",
              background: "transparent",
              color: isActive ? "var(--accent-text)" : "var(--fg)",
              fontSize: 12.5, fontWeight: isActive ? 600 : 400,
            }}
          >
            <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", flex: 1 }}>{node.label}</span>
            <span style={{ fontSize: 11, color: "var(--fg-mute)", marginLeft: 4, flexShrink: 0 }}>{node.totalCount || ""}</span>
          </button>

          {/* hover actions */}
          <button
            className="subfolder-add-child-btn"
            title={`Add subfolder inside "${node.path}"`}
            onClick={(e) => {
              e.stopPropagation();
              setCreateChildOf(createChildOf === node.path ? null : node.path);
              setNewChildName("");
            }}
          >+</button>
          <button
            className="subfolder-action-btn subfolder-move-btn"
            title={`Move "${node.path}" to another dataset`}
            onClick={(e) => { e.stopPropagation(); setPendingMoveSubfolder(node); }}
          ><ArrowRightFromLine size={11} /></button>
          <button
            className="subfolder-action-btn subfolder-copy-btn"
            title={`Copy "${node.path}" to another dataset`}
            onClick={(e) => { e.stopPropagation(); setPendingCopySubfolder(node); }}
          ><Copy size={11} /></button>
          <button
            className="subfolder-delete-btn"
            title={`Delete "${node.path}"`}
            onClick={(e) => { e.stopPropagation(); setPendingDeleteSubfolder(node); }}
            style={{
              flexShrink: 0, width: 18, height: 18, padding: 0,
              border: "none", cursor: "pointer", borderRadius: "var(--r)",
              background: "transparent", color: "var(--fg-mute)",
              fontSize: 13, lineHeight: 1, display: "flex", alignItems: "center", justifyContent: "center",
              marginRight: 4,
            }}
          >×</button>
          </>
          )}
        </div>
        )}
        </SubfolderRowDnd>

        {/* inline child-create form */}
        {createChildOf === node.path && (
          <div style={{ padding: `2px 6px 6px ${8 + (node.depth + 1) * 12 + 12}px` }}>
            <div style={{ fontSize: 10, color: "var(--fg-mute)", marginBottom: 2 }}>{node.path}/</div>
            <input
              className="input"
              style={{ width: "100%", fontSize: 12, padding: "3px 6px" }}
              placeholder="child-name"
              value={newChildName}
              onChange={(e) => setNewChildName(e.target.value)}
              autoFocus
              onKeyDown={(e) => {
                if (e.key === "Enter" && newChildName.trim())
                  createSubfolderMutation.mutate(node.path + "/" + newChildName.trim());
                if (e.key === "Escape") { setCreateChildOf(null); setNewChildName(""); }
              }}
            />
            <div style={{ display: "flex", gap: 4, marginTop: 4 }}>
              <button
                className="btn sm"
                style={{ flex: 1, fontSize: 11 }}
                disabled={!newChildName.trim() || createSubfolderMutation.isPending}
                onClick={() => createSubfolderMutation.mutate(node.path + "/" + newChildName.trim())}
              >Create</button>
              <button
                className="btn ghost sm"
                style={{ fontSize: 11 }}
                onClick={() => { setCreateChildOf(null); setNewChildName(""); }}
              >✕</button>
            </div>
          </div>
        )}

        {/* children */}
        {hasChildren && isExpanded && node.children.map(renderSubfolderNode)}
      </div>
    );
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", height: "100%" }}>
      {/* Page header */}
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
              <span className="badge dot">
                {dataset?.video_count} {dataset?.video_count === 1 ? "video" : "videos"}
              </span>
            )}
            <span className="badge dot info">{dataset?.captioned_count ?? 0} captioned</span>
            {flaggedCount > 0 && <span className="badge dot warn">{flaggedCount} uncaptioned</span>}
            <PageGuide page="gallery" />
          </div>
        </div>
      </div>

      {/* Toolbar. Two independent groups rather than one long wrapping row: the
          filter side grows every time a facet is added, and in a single row that
          growth pushed the Upload/Import/Rescan cluster onto a second line while
          the space to its right sat empty. Both groups sit at their natural width,
          centred as one cluster; when they no longer fit side by side the actions
          drop to their own centred row and the filters wrap within theirs. */}
      <div style={{
        padding: "14px 28px", borderBottom: "1px solid var(--line)",
        display: "flex", alignItems: "flex-start", justifyContent: "center", gap: 10, flexWrap: "wrap",
        background: "var(--surface-1)", flexShrink: 0,
      }}>
        {/* Filters. `minWidth: 0` is load-bearing — without it the group refuses to
            shrink below its content and shoves the action group off the row. The
            `auto` basis is what decides the *line break*: flex breaks lines on the
            basis, so the groups share row 1 only when both fit at full width (a small
            fixed basis once squeezed the filters into a narrow column four rows deep).
            `position: relative` makes this group the Filters panel's positioning box,
            so the panel opens under the filters and no wider than them. */}
        <div style={{
          flex: "0 1 auto", minWidth: 0, position: "relative",
          display: "flex", alignItems: "center", justifyContent: "center", gap: 10, flexWrap: "wrap",
        }}>
          {/* The wrapper carries the sizing, not the input: `.search-wrap` is
              `inline-flex`, so a percentage width on the input would resolve
              against its own content. Shrinkable down to 160 so the group can
              actually give ground before it wraps. */}
          <div className="search-wrap" style={{ flex: "1 1 200px", minWidth: 160, maxWidth: 280 }}>
            <svg className="search-ico" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4">
              <circle cx="7" cy="7" r="4.5"/><path d="M10.5 10.5l3 3"/>
            </svg>
            <input
              className="input"
              placeholder="Search filename or caption…"
              // `.search-wrap .input` pads only the left, for the magnifier; the × sits at
              // `right: 6` and a long query runs under it without this.
              style={{ width: "100%", paddingRight: 24 }}
              value={searchInput}
              onChange={(e) => setSearchInput(e.target.value)}
            />
            {/* The one-click way out of a filter that now survives a restart. Clears both
                halves of the pair synchronously — bypassing the debounce, and keeping them
                equal — exactly like the detection-label input's × below. */}
            {searchInput && (
              <button
                onClick={() => { setSearchInput(""); setSearch(""); resetPage(); }}
                style={{ position: "absolute", right: 6, background: "none", border: "none", cursor: "pointer", color: "var(--fg-mute)", fontSize: 14, lineHeight: 1, padding: 0 }}
                title="Clear"
              >×</button>
            )}
          </div>

          <select
            className="select"
            style={{ width: "auto" }}
            value={
              contentGroupId && contentSort === "most"
                ? "__content_most__"
                : contentGroupId && contentSort === "least"
                  ? "__content_least__"
                  : String(sortIdx)
            }
            aria-label="Sort"
            onChange={(e) => {
              const v = e.target.value;
              if (v === "__content_most__") {
                setContentSort("most");
              } else if (v === "__content_least__") {
                setContentSort("least");
              } else {
                const next = Number(v);
                if (Number.isNaN(next)) return;
                setSortIdx(next);
                if (contentGroupId && contentSort !== "gallery") setContentSort("gallery");
              }
              resetPage();
            }}
          >
            {contentGroupId && (
              <>
                <option value="__content_most__">
                  {activeContentGroup?.kind === "other" ? "Clearest first" : "Most typical first"}
                </option>
                <option value="__content_least__">
                  {activeContentGroup?.kind === "other" ? "Borderline first" : "Least typical first"}
                </option>
              </>
            )}
            {SORT_OPTIONS.map((o, i) => <option key={i} value={String(i)}>{o.label}</option>)}
          </select>

          <select className="select" style={{ width: "auto" }} aria-label="Captions"
            value={captionedFilter === undefined ? "" : String(captionedFilter)}
            onChange={(e) => { const v = e.target.value; setCaptionedFilter(v === "" ? undefined : v === "true"); resetPage(); }}>
            <option value="">All images</option>
            <option value="true">Captioned only</option>
            <option value="false">Uncaptioned</option>
          </select>

          <FiltersPanel
            sections={filterSections}
            activeCount={activeFilterCount}
            canClear={canClearFilters}
            onTogglePin={togglePin}
            onClearAll={clearAllFilters}
            onReset={handleResetFilters}
          />

          <AttributesFilterPopover
            axes={datasetAxes}
            clauses={attrClauses}
            attrStale={attrStale}
            onChange={(nextClauses, nextStale) => {
              setAttrClauses(nextClauses);
              setAttrStale(nextStale);
              resetPage();
            }}
          />

          {/* Pinned filters show their real control on the row, in the panel's order. */}
          {FILTER_KEYS.filter(isOnRow).map((k) => (
            <div key={k} style={{ display: "flex", alignItems: "center" }}>{renderFilterControl(k, "row")}</div>
          ))}

          {/* Every engaged filter that is not on the row, one removable chip each. */}
          {FILTER_KEYS.filter((k) => filterDefs[k].active && !isOnRow(k)).flatMap((k) =>
            filterDefs[k].chips.map((c, i) => (
              <FilterChip
                key={`${k}-${i}`}
                label={c.label}
                prefix={k === "content" ? "CLIP est." : undefined}
                dashed={k === "content"}
                title={c.title}
                onRemove={() => clearChip(k, i)}
              />
            )),
          )}

          {/* Removable active attribute filter chips (hidden on 0-axis datasets). */}
          {datasetAxes.length > 0 && attrClauses.map((clause, i) => {
            const axis = datasetAxes.find((a) => a.key === clause.axis);
            const axisName = axis?.display_name ?? clause.axis;
            let clauseLabel: string;
            if (clause.op === "missing") {
              clauseLabel = `${axisName}: untagged`;
            } else if (clause.op === "present") {
              clauseLabel = `${axisName}: tagged`;
            } else {
              const valLabels = (clause.values ?? []).map(
                (vk) => axis?.allowed_values.find((v) => v.key === vk)?.label || vk,
              );
              const prefix = clause.op === "not_in" ? "not " : clause.op === "all" && valLabels.length > 1 ? "all " : "";
              clauseLabel = `${axisName}: ${prefix}${valLabels.join(", ")}`;
            }
            return (
              <FilterChip
                key={`attr-${clause.axis}-${i}`}
                testId={`attr-filter-chip-${clause.axis}`}
                label={clauseLabel}
                onRemove={() => {
                  setAttrClauses((prev) => prev.filter((_, idx) => idx !== i));
                  resetPage();
                }}
              />
            );
          })}

          {/* Conditional amber Stale (N) toggle chip (hidden when 0 axes, or when 0 stale images and the stale filter is off). */}
          {datasetAxes.length > 0 && ((datasetAxesData?.stale_image_count ?? 0) > 0 || attrStale === true) && (
            <button
              type="button"
              className="chip"
              data-testid="gallery-attr-stale-chip"
              aria-pressed={attrStale === true}
              title={
                attrStale === true
                  ? "Showing only images with stale attributes — click to show all"
                  : "Show only images whose attributes are stale (pixels or rubric changed)"
              }
              onClick={() => {
                setAttrStale((prev) => (prev === true ? null : true));
                resetPage();
              }}
              style={
                attrStale === true
                  ? {
                      borderColor: "var(--warn)",
                      background: "var(--warn-bg)",
                      color: "var(--warn)",
                      padding: "2px 10px",
                    }
                  : { padding: "2px 10px" }
              }
            >
              <span
                aria-hidden="true"
                style={{ width: 6, height: 6, borderRadius: "50%", background: "var(--warn)", flexShrink: 0 }}
              />
              Stale ({(datasetAxesData?.stale_image_count ?? 0).toLocaleString()})
            </button>
          )}

          {/* Inline Typical selector when Content group is active as an unpinned chip, so
              one-click quarter narrowing works without pinning the full control to the row. */}
          {contentGroupId && !isOnRow("content") && (
            <select
              className="select clip-est-dashed"
              data-testid="content-typical"
              aria-label="Typical"
              value={contentTypical || "all"}
              onChange={(e) => {
                const v = e.target.value;
                handleContentTypicalChange(v === "all" ? "" : (v as ContentTypical));
              }}
              style={{ width: "auto" }}
            >
              <option value="all">All of the group</option>
              <option value="most">{activeContentGroup?.kind === "other" ? "Clearest 25%" : "Most typical 25%"}</option>
              <option value="least">{activeContentGroup?.kind === "other" ? "Borderline 25%" : "Least typical 25%"}</option>
            </select>
          )}

          {/* A deep link's filter that no toolbar control can show (utils/filterLink.ts). */}
          {linkFilter && (() => {
            const isImageSet = !!linkFilter.spec.image_set;
            const setGone = isImageSet && imageSetInfo?.exists === false;
            const chipLabel = setGone
              ? "Fixed set · gone (matches nothing)"
              : resolvedImageSetLabel ?? linkFilter.label;
            const chipTitle = setGone
              ? "This fixed image set was deleted (for example, when its chat was deleted) and matches nothing. Remove it to see the rest."
              : isImageSet
                ? hasExtraNonSetKeys
                  ? "Live filter over a fixed image set (the set stays fixed; extra conditions update live). Normal gallery filters narrow it further; remove it to see the rest."
                  : "Fixed image set (does not update when images change). Normal gallery filters narrow it further; remove it to see the rest."
                : "Opened from a link; remove it to see the rest";
            if (isImageSet && activeImageSetId) {
              return (
                <SetScopePill
                  label={chipLabel}
                  title={chipTitle}
                  gone={setGone}
                  imageSetInfo={imageSetInfo}
                  activePart={activeImageSetPart}
                  hasPreviousFilters={previousFilters !== null}
                  previousFiltersTooltip={previousFiltersTooltip}
                  saveLabelPending={saveImageSetAsLabelMutation.isPending}
                  onSwitchPart={handleSwitchSetPart}
                  onExportSet={() => {
                    const qs = new URLSearchParams({
                      image_set: activeImageSetId,
                      ...(activeImageSetPart ? { image_set_part: activeImageSetPart } : {}),
                    }).toString();
                    paneGo(`/datasets/${datasetId}/export?${qs}`, {
                      page: "export",
                      datasetId: datasetId!,
                      exportSetId: activeImageSetId,
                      ...(activeImageSetPart ? { exportSetPart: activeImageSetPart } : {}),
                    });
                  }}
                  onSaveAsLabel={async (name) => {
                    await saveImageSetAsLabelMutation.mutateAsync({
                      setId: activeImageSetId,
                      part: activeImageSetPart,
                      name,
                    });
                  }}
                  onRestorePreviousFilters={handleRestorePreviousFilters}
                  onExitSet={() => {
                    setLinkFilter(null);
                    resetPage();
                  }}
                />
              );
            }
            return (
              <span
                className="badge info"
                data-testid="link-filter"
                title={chipTitle}
              >
                {chipLabel}
                <button
                  type="button"
                  className="icon-btn"
                  aria-label={`Remove filter: ${chipLabel}`}
                  onClick={() => { setLinkFilter(null); resetPage(); }}
                  style={{ marginLeft: 4, width: 16, height: 16, fontSize: 13 }}
                >×</button>
              </span>
            );
          })()}

          {previousFilters && (!activeImageSetId || imageSetInfo?.exists === false) && (
            <span style={{ display: "inline-flex", alignItems: "center", gap: 2 }}>
              <button
                type="button"
                className="btn sm"
                data-testid="restore-previous-filters"
                title={previousFiltersTooltip}
                onClick={handleRestorePreviousFilters}
                style={{ whiteSpace: "nowrap" }}
              >
                <Undo2 size={12} /> Back to my filters
              </button>
              <button
                type="button"
                className="icon-btn"
                data-testid="dismiss-previous-filters"
                aria-label="Dismiss saved filters"
                title="Discard saved pre-link filters"
                onClick={handleDismissPreviousFilters}
                style={{ width: 20, height: 20, fontSize: 13 }}
              >×</button>
            </span>
          )}

          {canClearFilters && (
            <button
              className="btn ghost sm"
              aria-label="Clear all filters"
              title="Clear every filter except search, sort and captions"
              onClick={clearAllFilters}
              style={{ whiteSpace: "nowrap" }}
            >
              Clear all
            </button>
          )}

          {hasActiveFilterForAnalyst && datasetId && (
            <button
              className="btn ghost sm"
              data-testid="ask-analyst-filter"
              title="Attach the current gallery filter to the analyst chat"
              onClick={() => {
                const bits: string[] = [];
                if (captionedFilter === true) bits.push("Captioned");
                else if (captionedFilter === false) bits.push("Uncaptioned");
                if (search) bits.push(`Search: "${search}"`);
                if (activeSubfolder !== undefined) bits.push(activeSubfolder ? `Folder: ${activeSubfolder}` : "Top-level folder");
                for (const k of FILTER_KEYS) {
                  if (filterDefs[k].active) {
                    for (const c of filterDefs[k].chips) bits.push(c.label);
                  }
                }
                if (contentGroupId && contentTypical) {
                  bits.push(
                    contentTypical === "most"
                      ? (activeContentGroup?.kind === "other" ? "Clearest 25%" : "Most typical 25%")
                      : (activeContentGroup?.kind === "other" ? "Borderline 25%" : "Least typical 25%"),
                  );
                }
                if (linkFilter) bits.push(resolvedImageSetLabel ?? linkFilter.label);
                const label = bits.join(" · ") || "Gallery filter";
                attachFilterToChat(datasetId, activeGalleryFilterSpec, label);
                openChatBeside(datasetId);
              }}
              style={{ whiteSpace: "nowrap" }}
            >
              <MessageSquarePlus size={13} /> Ask the analyst
            </button>
          )}
        </div>

        {/* Actions. `flex: 0 0 auto` keeps the group at its natural width, so the
            filter group is the one that gives ground. */}
        <div style={{
          flex: "0 0 auto",
          display: "flex", alignItems: "center", gap: 10,
          flexWrap: "wrap", justifyContent: "center",
        }}>
          {subfolders.length === 0 && !showCreateSubfolder && (
            <button
              className="btn ghost sm"
              onClick={() => { setShowCreateSubfolder(true); setNewSubfolderName(""); }}
              style={{ whiteSpace: "nowrap" }}
            >
              <svg width="11" height="11" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="2">
                <path d="M8 2v12M2 8h12"/>
              </svg>
              Subfolder
            </button>
          )}

          <button
            className="btn ghost sm"
            onClick={() => setShowLookFor(true)}
            title="Ask a vision model which images show something you describe"
            style={{ whiteSpace: "nowrap" }}
            data-testid="look-for-btn"
          >
            Look for…
          </button>

          {isCustomOrder && (
            <button
              className="btn ghost sm"
              onClick={() => setShowRenumberConfirm(true)}
              title="Rename files sequentially in current custom order"
              style={{ whiteSpace: "nowrap" }}
            >
              <svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6">
                <path d="M3 4h2M3 8h4M3 12h6M9 2v4l2-2M13 10a1.5 1.5 0 1 1-3 0 1.5 1.5 0 0 1 3 0zM13 10v4"/>
              </svg>
              Renumber
            </button>
          )}

          {/* "Select all" means every image the filters match — the dataset, or the
              subfolder if one is active — not the page that happens to be on screen.
              Page-only lives in the caret menu, because wanting exactly the visible
              50 is the rarer intent and the one that has an alternative (drag or
              shift-click). Both are additive: see `selectMany` in the store. */}
          <div ref={selectMenuRef} style={{ position: "relative", display: "flex" }}>
            <button
              className="btn ghost sm"
              data-testid="select-all-btn"
              disabled={selectingAll || images.length === 0}
              title={pageAllSelected
                ? "Deselect every image selected in this dataset"
                : hasMoreThanPage
                  ? `Select all ${totalCount!.toLocaleString()} images matching the current filters`
                  : "Select every image matching the current filters"}
              onClick={() => pageAllSelected ? clearDataset(datasetId ?? "") : selectAllMatching()}
              style={hasMoreThanPage ? { borderTopRightRadius: 0, borderBottomRightRadius: 0 } : undefined}
            >
              <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4">
                <rect x="2.5" y="2.5" width="11" height="11" rx="1.5"/>
              </svg>
              {selectingAll ? "Selecting…" : pageAllSelected ? "Deselect all" : "Select all"}
            </button>
            {hasMoreThanPage && (
              <button
                className="btn ghost sm"
                data-testid="select-all-menu-btn"
                ref={selectMenuTriggerRef}
                aria-label="Select all options"
                aria-expanded={selectMenuOpen}
                onClick={() => setSelectMenuOpen((o) => !o)}
                style={{ padding: "0 5px", marginLeft: -1, borderTopLeftRadius: 0, borderBottomLeftRadius: 0 }}
              >
                <svg width="10" height="10" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="2">
                  <path d="M3 6l5 5 5-5"/>
                </svg>
              </button>
            )}
            {selectMenuOpen && (
              <div
                data-testid="select-all-menu"
                style={{
                  position: "absolute", top: "calc(100% + 4px)", right: 0, zIndex: 1000,
                  background: "var(--surface-2)", border: "1px solid var(--line-2)",
                  borderRadius: "var(--r)", boxShadow: "var(--shadow-lg)",
                  minWidth: 210, padding: "4px 0", whiteSpace: "nowrap",
                }}
              >
                {[
                  {
                    label: `All ${totalCount?.toLocaleString()} matching filters`,
                    onClick: selectAllMatching,
                  },
                  pageAllSelected
                    ? { label: `Deselect this page (${images.length})`, onClick: () => deselectMany(images.map(i => i.id)) }
                    : { label: `This page only (${images.length})`, onClick: () => selectMany(images.map(i => i.id), datasetId ?? "") },
                ].map((a) => (
                  <button
                    key={a.label}
                    onClick={() => { a.onClick(); setSelectMenuOpen(false); }}
                    style={{
                      display: "block", width: "100%", padding: "7px 14px", fontSize: 13,
                      background: "none", border: "none", color: "var(--fg)",
                      cursor: "pointer", textAlign: "left",
                    }}
                    onMouseEnter={(e) => (e.currentTarget.style.background = "var(--surface-3)")}
                    onMouseLeave={(e) => (e.currentTarget.style.background = "none")}
                  >
                    {a.label}
                  </button>
                ))}
              </div>
            )}
          </div>

          {/* The file input lives here, not in the panel: the panel unmounts when it
              closes, and a chooser must report back to a mounted input. Being here also
              keeps it ahead of the empty state's own input in the DOM. */}
          <input ref={uploadInputRef} type="file" multiple accept={MEDIA_ACCEPT} style={{ display: "none" }}
            onChange={(e) => e.target.files && handleUpload(e.target.files)} />
          <AddImagesMenu
            subfolders={subfolders.filter(sf => sf.path !== "").map(sf => sf.path)}
            uploadSubfolder={uploadSubfolder}
            onUploadSubfolder={setUploadSubfolder}
            uploading={uploading}
            rescanning={rescan !== null}
            onUpload={() => uploadInputRef.current?.click()}
            onImport={() => setShowImport(true)}
            onRescan={() => runRescan(true)}
          />
        </div>
      </div>

      {/* Upload progress bar */}
      {uploadProgress && (
        <div style={{
          padding: "6px 28px", borderBottom: "1px solid var(--line)",
          background: "var(--surface-1)", flexShrink: 0,
        }}>
          <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
            <div style={{
              flex: 1, height: 4, background: "var(--surface-3)",
              borderRadius: 2, overflow: "hidden",
            }}>
              <div style={{
                height: "100%",
                width: `${Math.round((uploadProgress.done / uploadProgress.total) * 100)}%`,
                background: uploadProgress.errors > 0 ? "var(--warn)" : "var(--accent)",
                borderRadius: 2,
                transition: "width 0.15s ease",
              }} />
            </div>
            <span style={{
              fontSize: 12, color: "var(--fg-mute)",
              whiteSpace: "nowrap", minWidth: 90, textAlign: "right",
            }}>
              {/* "files", not "images": videos upload through this bar too, and the
                  split between them is not known until the responses land — which is
                  what the summary toast reports. Same vocabulary as that toast. */}
              {uploadProgress.done} / {uploadProgress.total} files
              {uploadProgress.errors > 0 && ` · ${uploadProgress.errors} failed`}
              {uploadProgress.skipped > 0 && (
                <span style={{ color: "var(--fg-mute)" }}> · {uploadProgress.skipped} skipped</span>
              )}
            </span>
          </div>
        </div>
      )}

      {/* Source videos. Outside the DndContext below on purpose: inside it the
          cards would join the grid's collision detection and its subfolder drop
          targets, and inside the grid's scroll container they would also sit
          under the drag-to-upload handler. Renders nothing without videos. */}
      <VideoStrip datasetId={datasetId} />

      {/* Grid area with subfolder sidebar. One DndContext spans both so image cards
          can be dragged from the grid onto a subfolder row. */}
      <DndContext
        sensors={sensors}
        collisionDetection={collisionDetection}
        autoScroll={autoScroll}
        onDragStart={handleDragStart}
        onDragOver={handleDragOver}
        onDragMove={handleDragMove}
        onDragEnd={handleDragEnd}
        onDragCancel={handleDragCancel}
      >
      <div style={{ flex: 1, display: "flex", minHeight: 0 }}>
        {/* Subfolder sidebar. Itself a sentinel droppable — not a move target, but it
            lets collisionDetection tell "missed a row" from "over the grid" and swallow
            the drop instead of falling through to a reorder. */}
        {(subfolders.length > 0 || showCreateSubfolder) && (
          <DropZone id={SIDEBAR_DROP_ID}>
          {({ setNodeRef }) => (
          <div
            ref={setNodeRef}
            onKeyDown={(e) => {
              if (e.ctrlKey || e.metaKey || e.altKey || isTextEntryTarget(e)) return;
              if (e.key !== "ArrowDown" && e.key !== "ArrowUp" && e.key !== "Home" && e.key !== "End") return;
              const items = Array.from(e.currentTarget.querySelectorAll<HTMLElement>('[data-subfolder-nav="true"]'));
              const active = document.activeElement as HTMLElement | null;
              const idx = active ? items.indexOf(active) : -1;
              if (idx === -1) return;
              e.preventDefault();
              const nextIdx =
                e.key === "ArrowDown" ? Math.min(items.length - 1, idx + 1)
                : e.key === "ArrowUp" ? Math.max(0, idx - 1)
                : e.key === "Home" ? 0
                : items.length - 1;
              items[nextIdx]?.focus();
              items[nextIdx]?.scrollIntoView({ block: "nearest" });
            }}
            style={{
              width: 180, flexShrink: 0, borderRight: "1px solid var(--line)",
              overflowY: "auto", padding: "10px 6px",
              background: "var(--surface-1)",
            }}
          >
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", padding: "2px 8px 6px" }}>
              <span style={{ fontSize: 10, fontWeight: 600, letterSpacing: ".08em", color: "var(--fg-mute)", textTransform: "uppercase" }}>
                Subfolders
              </span>
              <button
                className="icon-btn"
                style={{ width: 20, height: 20, fontSize: 16, lineHeight: 1 }}
                title="Create subfolder"
                onClick={() => { setShowCreateSubfolder(true); setNewSubfolderName(""); }}
              >+</button>
            </div>
            {showCreateSubfolder && (
              <div style={{ padding: "0 6px 6px" }}>
                <input
                  className="input"
                  style={{ width: "100%", fontSize: 12, padding: "3px 6px" }}
                  placeholder="characters/poses"
                  value={newSubfolderName}
                  onChange={(e) => setNewSubfolderName(e.target.value)}
                  autoFocus
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && newSubfolderName.trim()) createSubfolderMutation.mutate(newSubfolderName.trim());
                    if (e.key === "Escape") { setShowCreateSubfolder(false); setNewSubfolderName(""); }
                  }}
                />
                <div style={{ display: "flex", gap: 4, marginTop: 4 }}>
                  <button
                    className="btn sm"
                    style={{ flex: 1, fontSize: 11 }}
                    disabled={!newSubfolderName.trim() || createSubfolderMutation.isPending}
                    onClick={() => createSubfolderMutation.mutate(newSubfolderName.trim())}
                  >Create</button>
                  <button
                    className="btn ghost sm"
                    style={{ fontSize: 11 }}
                    onClick={() => { setShowCreateSubfolder(false); setNewSubfolderName(""); }}
                  >✕</button>
                </div>
              </div>
            )}
            {/* "All" entry */}
            <button
              data-subfolder-nav="true"
              onClick={() => { setActiveSubfolder(undefined); resetPage(); }}
              style={{
                display: "flex", alignItems: "center", justifyContent: "space-between",
                width: "100%", padding: "5px 8px", borderRadius: "var(--r)",
                border: "none", cursor: "pointer", textAlign: "left",
                background: activeSubfolder === undefined ? "var(--surface-3)" : "transparent",
                color: activeSubfolder === undefined ? "var(--accent-text)" : "var(--fg)",
                fontSize: 12.5, fontWeight: activeSubfolder === undefined ? 600 : 400,
              }}
            >
              <span>All</span>
              <span style={{ fontSize: 11, color: "var(--fg-mute)" }}>{dataset?.image_count ?? ""}</span>
            </button>
            {/* (root) entry — images with no subfolder. Rendered even when empty so it
                stays available as a drop target for dragging images back out. */}
            <DropZone id={subfolderDropId("")}>
              {({ setNodeRef, isOver }) => (
              <div
                ref={setNodeRef}
                className="subfolder-row"
                style={{
                  display: "flex", alignItems: "center",
                  borderRadius: "var(--r)",
                  background: isOver ? "var(--accent-glow)" : isRootActive ? "var(--surface-3)" : "transparent",
                  boxShadow: isOver ? "inset 0 0 0 2px var(--accent)" : "none",
                }}
              >
                <button
                  onClick={() => { setActiveSubfolder(""); resetPage(); }}
                  title="(root)"
                  style={{
                    display: "flex", alignItems: "center", justifyContent: "space-between",
                    flex: 1, minWidth: 0, padding: "5px 4px 5px 8px",
                    border: "none", cursor: "pointer", textAlign: "left",
                    background: "transparent",
                    color: isRootActive ? "var(--accent-text)" : "var(--fg)",
                    fontSize: 12.5, fontWeight: isRootActive ? 600 : 400, fontStyle: "italic",
                  }}
                >
                  <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", flex: 1 }}>(root)</span>
                  <span style={{ fontSize: 11, color: "var(--fg-mute)", marginLeft: 4, flexShrink: 0 }}>{rootEntry.image_count}</span>
                </button>
                {rootEntry.image_count > 0 && (
                  <>
                    <button
                      className="subfolder-action-btn subfolder-move-btn"
                      title={`Move "(root)" to another dataset`}
                      onClick={(e) => { e.stopPropagation(); setPendingMoveSubfolder(rootEntry); }}
                    ><ArrowRightFromLine size={11} /></button>
                    <button
                      className="subfolder-action-btn subfolder-copy-btn"
                      title={`Copy "(root)" to another dataset`}
                      onClick={(e) => { e.stopPropagation(); setPendingCopySubfolder(rootEntry); }}
                    ><Copy size={11} /></button>
                  </>
                )}
              </div>
              )}
            </DropZone>
            {/* nested subfolder tree */}
            {subfolderTree.map(renderSubfolderNode)}
          </div>
          )}
          </DropZone>
        )}

        {/* Main grid column */}
        <div style={{ flex: 1, minHeight: 0, minWidth: 0, position: "relative" }}>
        {isDragOver && (
          <div style={{
            position: "absolute", inset: 0, zIndex: 10, pointerEvents: "none",
            background: "rgba(0,0,0,0.55)", border: "2px dashed var(--accent)",
            borderRadius: "var(--r-lg)",
            display: "flex", alignItems: "center", justifyContent: "center",
          }}>
            <div style={{ textAlign: "center" }}>
              <svg width="40" height="40" viewBox="0 0 16 16" fill="none" stroke="var(--accent)" strokeWidth="1.2">
                <path d="M8 10V2M5 5l3-3 3 3M2.5 13.5h11"/>
              </svg>
              <p style={{ margin: "12px 0 0", color: "var(--accent)", fontSize: 15, fontWeight: 600 }}>
                Drop images to upload
              </p>
            </div>
          </div>
        )}
        <div
          ref={scrollRef}
          style={{ height: "100%", overflowY: "auto", padding: "18px 28px" }}
          onDragEnter={handleDragEnter}
          onDragOver={(e) => e.preventDefault()}
          onDragLeave={handleDragLeave}
          onDrop={handleDrop}
        >
        {/* Select-all-matching offer. Appears once the whole page is selected and
            there is more behind the filters than fits on it — Gmail's pattern.
            The toolbar button reaches the whole set directly now, so this row is
            the follow-up for the paths that select a page: "This page only" from
            the caret menu, a drag, a shift-click range, or checking every tile. */}
        {pageAllSelected && totalCount !== undefined && totalCount > images.length && (
          <div
            data-testid="select-all-matching"
            style={{
              display: "flex", alignItems: "center", justifyContent: "center", gap: 6,
              flexWrap: "wrap", marginBottom: 12, padding: "7px 12px",
              borderRadius: "var(--r-md)", border: "1px solid var(--line)",
              background: "var(--surface-1)", fontSize: 12, color: "var(--fg-mute)",
            }}
          >
            {allMatchingSelected ? (
              <>
                <span>All {totalCount.toLocaleString()} matching images selected —</span>
                {/* This dataset's ids only: the store is module-global, so a bare
                    `clear()` here would empty the other pane's selection too. */}
                <button className="link-btn" onClick={() => clearDataset(datasetId ?? "")}>Clear selection</button>
              </>
            ) : (
              <>
                <span>All {images.length.toLocaleString()} on this page selected —</span>
                <button className="link-btn" disabled={selectingAll} onClick={selectAllMatching}>
                  {selectingAll
                    ? "Selecting…"
                    : `Select all ${totalCount.toLocaleString()} matching filters`}
                </button>
              </>
            )}
          </div>
        )}

        {isLoading ? (
          <div style={{ textAlign: "center", marginTop: 80, color: "var(--fg-mute)" }}>Loading…</div>
        ) : images.length === 0 ? (
          <div className="empty-state">
            <p>No images found. Upload or adjust filters.</p>
            <button type="button" className="btn primary" onClick={() => uploadInputRef.current?.click()}>
              Upload images
            </button>
          </div>
        ) : (
          (() => {
            const hasNextPage = totalPages !== undefined ? page < totalPages : images.length === pageSize;
            const focusTile = (nextIdx: number) => {
              const clamped = Math.max(0, Math.min(images.length - 1, nextIdx));
              setFocusedIndex(clamped);
              const el = tileRefs.current.get(images[clamped].id);
              el?.focus();
              el?.scrollIntoView({ block: "nearest" });
            };
            const handleGridKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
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
              focusTile(nextIdx);
            };

            // Cards are draggable in every sort mode (so they can be dropped on a
            // subfolder row); only sort-reordering is gated on custom order.
            const grid = (
              <div
                ref={gridRef}
                data-testid="gallery-grid"
                onKeyDown={handleGridKeyDown}
                style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(180px, 1fr))", gap: 12 }}
              >
                {images.map((img, idx) => (
                  <SortableImageCard
                    key={img.id}
                    image={img}
                    sortable={isCustomOrder}
                    onShowGenMeta={img.has_generation_metadata ? setGenMetaImage : undefined}
                    onSelect={handleSelect}
                    index={idx}
                    isFocusedTile={idx === safeFocusedIndex}
                    onTileFocus={handleTileFocus}
                    registerTileRef={registerTileRef}
                  />
                ))}
              </div>
            );
            return isCustomOrder ? (
              <SortableContext items={images.map(i => i.id)} strategy={rectSortingStrategy}>
                {grid}
              </SortableContext>
            ) : grid;
          })()
        )}

        {/* Pagination. `totalPages` comes from the count query; the old
            "a full page means there is probably another" heuristic stays as the
            fallback for the first paint, so the row does not flicker in. */}
        {(() => {
          const hasNext = totalPages !== undefined ? page < totalPages : images.length === pageSize;
          if (page <= 1 && !hasNext) return null;
          return (
            <div style={{ display: "flex", justifyContent: "center", gap: 12, marginTop: 24 }}>
              {page > 1 && <button className="btn" onClick={() => setPage(p => p - 1)}>← Previous</button>}
              <span style={{ alignSelf: "center", fontSize: 12, color: "var(--fg-mute)" }}>
                {totalPages !== undefined && totalCount !== undefined
                  ? `Page ${page} of ${totalPages} · ${totalCount.toLocaleString()} image${totalCount !== 1 ? "s" : ""}`
                  : `Page ${page}`}
              </span>
              {hasNext && <button className="btn" onClick={() => setPage(p => p + 1)}>Next →</button>}
            </div>
          );
        })()}

        </div>
        </div>
      </div>

      {/* The selection bar, docked below the grid and the subfolder sidebar alike (review
          pass ruling 6). Outside the scroller, so it takes its own strip and never
          covers an image; across the pane's full width rather than the grid column's,
          because a split pane's grid column alone (the pane less the 180 px sidebar)
          could not hold the count, More, Delete and × at all. */}
      <SelectionToolbar datasetId={datasetId!} subfolders={subfolders} onContentGrouped={handleContentGrouped} />

      {/* Drag preview. Portaled out so it isn't clipped by the grid's overflow-y
          container when dragged over the sidebar. */}
      {createPortal(
        <DragOverlay dropAnimation={null} zIndex={60}>
          {activeDragImage && (
            <div style={{ position: "relative", pointerEvents: "none" }}>
              {/* The card is card-sized and the sidebar is 180px wide, so over a folder
                  row the preview sits squarely on top of the row it is about to drop
                  into — the highlight underneath was unreadable, which is the whole
                  complaint. Fade the picture out of the way and let the row show
                  through; the chip below then says where it lands. */}
              <div style={{
                opacity: dropTargetPath !== null || chatTarget !== null ? 0.25 : 0.92,
                transition: "opacity .12s",
                boxShadow: "0 12px 32px -8px rgba(0,0,0,.6)", borderRadius: "var(--r-lg)",
              }}>
                <ImageCard image={activeDragImage} />
              </div>
              {/* Outside the faded wrapper: the count is the other thing you need to read
                  at the moment of dropping. */}
              {activeDragCount > 1 && (
                <span style={{
                  position: "absolute", top: -8, right: -8, zIndex: 2,
                  padding: "2px 8px", borderRadius: 999,
                  background: "var(--accent)", color: "var(--on-accent)",
                  fontSize: 11, fontWeight: 600, fontFamily: '"Geist Mono", monospace',
                }}>
                  {activeDragCount} images
                </span>
              )}
              {dropTargetPath !== null && (
                <span style={{
                  position: "absolute", left: "50%", top: "50%", zIndex: 2,
                  transform: "translate(-50%, -50%)", maxWidth: "94%",
                  display: "flex", alignItems: "center", gap: 6,
                  padding: "6px 11px", borderRadius: 999,
                  background: "var(--accent)", color: "var(--on-accent)",
                  fontSize: 12, fontWeight: 600,
                  boxShadow: "0 6px 18px -6px rgba(0,0,0,.7)",
                }}>
                  <FolderInput size={12} style={{ flexShrink: 0 }} />
                  <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                    {dropTargetPath === "" ? "(root)" : dropTargetPath}
                  </span>
                </span>
              )}
              {/* Over a chat pane: what a drop would do, in the folder chip's place. */}
              {chatTarget !== null && (
                <span data-testid="drag-chat-chip" style={{
                  position: "absolute", left: "50%", top: "50%", zIndex: 2,
                  transform: "translate(-50%, -50%)", maxWidth: "94%",
                  display: "flex", alignItems: "center", gap: 6,
                  padding: "6px 11px", borderRadius: 999,
                  background: chatTarget.datasetId === datasetId ? "var(--accent)" : "var(--surface-3)",
                  color: chatTarget.datasetId === datasetId ? "var(--on-accent)" : "var(--fg)",
                  fontSize: 12, fontWeight: 600, whiteSpace: "nowrap",
                  boxShadow: "0 6px 18px -6px rgba(0,0,0,.7)",
                }}>
                  <MessageSquarePlus size={12} style={{ flexShrink: 0 }} />
                  {chatTarget.datasetId === datasetId ? "Ask the analyst" : "Another dataset's chat"}
                </span>
              )}
            </div>
          )}
          {activeDragFolder && (
            <div style={{
              display: "flex", alignItems: "center", gap: 6,
              padding: "5px 10px", borderRadius: "var(--r)",
              background: "var(--surface-3)", border: "1px solid var(--accent)",
              boxShadow: "0 8px 24px -8px rgba(0,0,0,.6)",
              color: "var(--fg)", fontSize: 12.5, fontWeight: 600,
              pointerEvents: "none", opacity: 0.95, maxWidth: 220,
            }}>
              <Folder size={13} style={{ flexShrink: 0, opacity: 0.8 }} />
              <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                {activeDragFolder.split("/").pop()}
              </span>
            </div>
          )}
        </DragOverlay>,
        document.body
      )}
      </DndContext>

      {/* Generation metadata modal */}
      {genMetaImage && (
        <ModalShell
          label={`Generation info — ${genMetaImage.filename}`}
          onClose={() => setGenMetaImage(null)}
          closeOnBackdrop
          overlayClassName="fixed inset-0 z-50 bg-black/60 backdrop-blur-sm flex items-center justify-center"
          className=""
          style={{
            background: "var(--surface-1)", border: "1px solid var(--line)",
            borderRadius: "var(--r-lg)", padding: "16px 20px",
            width: 480, maxWidth: "90vw", maxHeight: "80vh", overflowY: "auto",
          }}
        >
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 8 }}>
            <span style={{ fontSize: 13, fontWeight: 600, color: "var(--fg)" }}>
              {genMetaImage.filename}
            </span>
            <button
              className="icon-btn"
              aria-label="Close"
              style={{ width: 24, height: 24 }}
              onClick={() => setGenMetaImage(null)}
            >
              ×
            </button>
          </div>
          {genMetaQuery.isPending ? (
            <div style={{ fontSize: 12, color: "var(--fg-mute)" }}>Loading…</div>
          ) : genMetaQuery.isError ? (
            <div style={{ fontSize: 12, color: "var(--bad)" }}>
              {apiErrorDetail(genMetaQuery.error, "Could not load the generation info")}
            </div>
          ) : genMetaQuery.data?.generation_metadata ? (
            <GenerationMetadata metadata={genMetaQuery.data.generation_metadata} filename={genMetaImage.filename} />
          ) : (
            <div style={{ fontSize: 12, color: "var(--fg-mute)" }}>No generation info recorded.</div>
          )}
        </ModalShell>
      )}

      {showContentModal && datasetId && (
        <ContentGroupsModal
          datasetId={datasetId}
          onClose={() => setShowContentModal(false)}
          onGrouped={handleContentGrouped}
        />
      )}
      {showLookFor && datasetId && (
        <LookForDialog
          datasetId={datasetId}
          selectedIds={[...selectedIds].filter((id) => datasetByImageId.get(id) === datasetId)}
          filterParams={filterParams}
          onClose={() => setShowLookFor(false)}
        />
      )}
      {showRenumberConfirm && (
        <ConfirmDialog
          title="Renumber Files"
          message={`Rename images to sequential names (${activeSubfolder ? (activeSubfolder.split("/").pop() || "image") : "image"}_001, _002, …) in current custom order?`}
          confirmLabel={renumberMutation.isPending ? "Renaming…" : "Renumber"}
          onConfirm={() => renumberMutation.mutate()}
          onCancel={() => setShowRenumberConfirm(false)}
        />
      )}

      {pendingDeleteSubfolder && (
        <ConfirmDialog
          title={`Delete "${pendingDeleteSubfolder.path || "(root)"}"`}
          message={deleteDialogMessage}
          confirmLabel="Delete Subfolder"
          danger
          onConfirm={() => deleteSubfolderMutation.mutate(pendingDeleteSubfolder.path)}
          onCancel={() => setPendingDeleteSubfolder(null)}
        />
      )}

      {pendingMoveSubfolder && (
        <MoveToDatasetModal
          count={pendingMoveSubfolder.image_count}
          currentDatasetId={datasetId!}
          isPending={moveSubfolderToDatasetMutation.isPending}
          onConfirm={(targetId, subfolder) => moveSubfolderToDatasetMutation.mutate({ targetId, subfolder })}
          onClose={() => setPendingMoveSubfolder(null)}
        />
      )}

      {/* Subfolder row context menu. "All" is the no-filter state rather than a folder,
          and `(root)` has no path to rename and its actions are a pixel away already —
          so neither row gets one. */}
      {folderMenu && (
        <ContextMenu
          x={folderMenu.x}
          y={folderMenu.y}
          actions={folderMenuActions(folderMenu.node)}
          onClose={() => setFolderMenu(null)}
        />
      )}

      {pendingRepathSubfolder && (
        <MoveSubfolderModal
          node={pendingRepathSubfolder}
          subfolders={subfolders}
          isPending={repathSubfolderMutation.isPending}
          onConfirm={(newPath) => repathSubfolderMutation.mutate({ path: pendingRepathSubfolder.path, newPath, kind: "move" })}
          onClose={() => setPendingRepathSubfolder(null)}
        />
      )}

      {pendingCopySubfolder && (
        <MoveToDatasetModal
          mode="copy"
          count={pendingCopySubfolder.image_count}
          currentDatasetId={datasetId!}
          isPending={copySubfolderToDatasetMutation.isPending}
          onConfirm={(targetId, subfolder) => copySubfolderToDatasetMutation.mutate({ targetId, subfolder })}
          onClose={() => setPendingCopySubfolder(null)}
        />
      )}

      {showImport && (
        <ImportFolderModal
          datasets={allDatasets.length ? allDatasets : dataset ? [dataset] : []}
          initialDatasetId={datasetId ?? undefined}
          onClose={() => setShowImport(false)}
        />
      )}
    </div>
  );
}
