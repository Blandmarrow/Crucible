import type { FilterSpec } from "../api/health";
import type { ContentSort, ContentTypical } from "../api/contentGroups";
import type { AttrFilterClause } from "../api/attributes";
import { parseAttrFilter, parseLabelIds, parseLicenseIds, parseScoreFilters, sanitizeFilterLink, type FilterLink } from "./filterLink";
import { getGalleryDefaultCaptionFilter, getGalleryDefaultQualityFilter, getGalleryDefaultSort } from "../constants/storage";
import { isKnownLicenseValue } from "../constants/licenses";
import { DEFAULT_PINS, MISSING_LICENSE, QUALITY_OPTIONS, SCORE_FIELDS, SORT_OPTIONS, type FilterKey, type QualityFilter, type ScoreFilter } from "../constants/galleryOptions";

/** Is `path` `root` itself or filed anywhere beneath it? The subtree predicate every
 *  path-keyed piece of sidebar state is re-pointed or pruned by. `isInSubtree("", root)`
 *  is false for any named `root`, so the dataset root is never caught by one. */
export function isInSubtree(path: string, root: string): boolean {
  return path === root || path.startsWith(root + "/");
}

/** Returns the *same* set when nothing matched, so it never forces a render — or a
 *  needless write to `gallery-state-${datasetId}`. */
export function withoutSubtree(set: Set<string>, root: string): Set<string> {
  const kept = [...set].filter((p) => !isInSubtree(p, root));
  if (kept.length === set.size) return set;
  return new Set(kept);
}

/** Validate the score chips restored from `gallery-state-${datasetId}`, which can have
 *  been written by a build whose `SCORE_FIELDS` has since changed. Bounds stay strings
 *  so `scoreChipLabel` and request serialization agree on values. */
export function sanitizeScoreFilters(value: unknown): ScoreFilter[] {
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
    if (typeof field !== "string" || !SCORE_FIELDS.some((s) => s.value === field)) continue;
    const lo = bound(min);
    const hi = bound(max);
    if (lo === null || hi === null) continue;
    if (!lo && !hi) continue;
    out.push({ field, min: lo, max: hi });
  }
  return out;
}

/** Validate persisted attribute filter clauses through `parseAttrFilter`, mirroring
 *  `sanitizeScoreFilters` above so malformed blobs from storage never poison requests. */
export function sanitizeAttrClauses(raw: unknown): AttrFilterClause[] {
  if (!Array.isArray(raw) || raw.length === 0) return [];
  try {
    return parseAttrFilter(JSON.stringify(raw)) ?? [];
  } catch {
    return [];
  }
}

export function sanitizeAttrStale(raw: unknown): boolean | null {
  return raw === true ? true : raw === false ? false : null;
}

/** The user's pre-link filter state, kept when a `?filter=` deep link replaces it so
 *  "Back to my filters" can restore it (Decision 25 Step 9). Excludes layout state
 *  (`expandedPaths`, `pins`), which stays live across the restore, and `previousFilters`
 *  itself. */
export interface PreviousGalleryFilters {
  page: number; sortIdx: number; captionedFilter: boolean | undefined; qualityFilter: QualityFilter;
  licenseFilter: string; labelFilter: string[]; labelMatch: "any" | "all"; labelMissing: boolean;
  search: string; detectionLabel: string; scoreFilters: ScoreFilter[]; activeSubfolder: string | undefined;
  frameVideoId: string | undefined; contentGroupId: string; contentTypical: "" | ContentTypical;
  contentSort: ContentSort; attrClauses: AttrFilterClause[]; attrStale: boolean | null;
  linkFilter: FilterLink | null;
}

export function hasAnyFilter(s: PreviousGalleryFilters): boolean {
  return (
    s.captionedFilter !== undefined || s.qualityFilter !== "" || s.licenseFilter !== "" ||
    s.labelFilter.length > 0 || s.labelMissing || s.search !== "" || s.detectionLabel !== "" ||
    s.scoreFilters.length > 0 || s.activeSubfolder !== undefined || s.frameVideoId !== undefined ||
    s.contentGroupId !== "" || s.attrClauses.length > 0 || s.attrStale !== null || s.linkFilter !== null
  );
}

/** Serialized form of `PreviousGalleryFilters` inside `gallery-state-${datasetId}`.
 *  `captionedFilter` is always written as `boolean | "all"` (never `null`), so restoring
 *  "All images" never falls back to a non-"any" Settings default. */
export function serializePreviousFilters(p: PreviousGalleryFilters) {
  return {
    ...p,
    captionedFilter: p.captionedFilter ?? "all",
    activeSubfolder: p.activeSubfolder ?? null,
    frameVideoId: p.frameVideoId ?? "",
  };
}

/** Re-validate a persisted `previousFilters` snapshot on mount, using the same bounds
 *  and sanitizers as `GalleryPage`'s own `useState` initializers. Returns `null` when
 *  missing, malformed, or carrying no active filter. */
export function sanitizePreviousFilters(raw: unknown): PreviousGalleryFilters | null {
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

export const LINK_CONTROL_KEYS = new Set<keyof FilterSpec>([
  "captioned", "search", "quality_flag", "license_missing", "license_filter",
  "subfolder", "label_filter", "label_match", "label_missing", "detection_label",
  "score_filters", "source_video_id", "content_group", "content_typical",
  "attr_filter", "attr_stale",
]);

export type CurrentLinkCheckState = Pick<
  PreviousGalleryFilters,
  | "captionedFilter" | "qualityFilter" | "licenseFilter" | "labelFilter" | "labelMissing"
  | "search" | "detectionLabel" | "scoreFilters" | "activeSubfolder" | "frameVideoId"
  | "contentGroupId" | "attrClauses" | "attrStale" | "linkFilter"
>;

/** True while at least one filter constraint set by the last `?filter=` link is still
 *  in force in the gallery's current state. Adding extra filters on top of a link keeps
 *  this true; clearing or changing every key the link set turns it false so the view
 *  counts as the user's own filters again. */
export function isLinkSpecStillActive(spec: FilterSpec, s: CurrentLinkCheckState): boolean {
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

export interface SavedGalleryState {
  page: number; sortIdx: number; captionedFilter: boolean | "all" | null;
  qualityFilter?: string; licenseFilter?: string; labelFilter?: string[]; labelMatch?: string;
  labelMissing?: boolean; search?: string; detectionLabel?: string; scoreFilters?: unknown;
  scrollTop: number; activeSubfolder?: string | null; frameVideoId?: string;
  contentGroupId?: string; contentTypical?: string; contentSort?: string;
  attrClauses?: unknown; attrStale?: unknown; expandedPaths?: string[];
  linkFilter?: unknown; activeLinkSpec?: unknown; previousFilters?: unknown;
  pins?: unknown; defaultPinsSeen?: unknown;
}

export function loadSavedState(datasetId: string): SavedGalleryState | null {
  try {
    const raw = localStorage.getItem(`gallery-state-${datasetId}`);
    if (raw) return JSON.parse(raw) as SavedGalleryState;
  } catch { /* ignore storage errors */ }
  return null;
}

/** What `gallery-state-${datasetId}` is written from, in the component's own shapes. */
export interface GalleryViewState extends PreviousGalleryFilters {
  expandedPaths: Set<string>;
  activeLinkSpec: FilterSpec | null;
  previousFilters: PreviousGalleryFilters | null;
  pins: FilterKey[];
}

/** The blob's one writer, shared by the debounced save, the unmount flush, Reset,
 *  and "Back to my filters" restore. Writes the whole key so no call site can drift. */
export function writeSavedState(datasetId: string, s: GalleryViewState, scrollTop: number): void {
  try {
    localStorage.setItem(
      `gallery-state-${datasetId}`,
      JSON.stringify({ page: s.page, sortIdx: s.sortIdx, captionedFilter: s.captionedFilter ?? (getGalleryDefaultCaptionFilter() === undefined ? null : "all"), qualityFilter: s.qualityFilter, licenseFilter: s.licenseFilter, labelFilter: s.labelFilter, labelMatch: s.labelMatch, labelMissing: s.labelMissing, search: s.search, detectionLabel: s.detectionLabel, scoreFilters: s.scoreFilters, scrollTop, activeSubfolder: s.activeSubfolder ?? null, frameVideoId: s.frameVideoId ?? "", contentGroupId: s.contentGroupId, contentTypical: s.contentTypical, contentSort: s.contentSort, attrClauses: s.attrClauses, attrStale: s.attrStale, expandedPaths: [...s.expandedPaths], linkFilter: s.linkFilter, activeLinkSpec: s.activeLinkSpec, previousFilters: s.previousFilters ? serializePreviousFilters(s.previousFilters) : null, pins: s.pins, defaultPinsSeen: [...DEFAULT_PINS] }),
    );
  } catch { /* ignore storage errors */ }
}

export function buildResetGalleryState(expandedPaths: Set<string>, pins: FilterKey[]): GalleryViewState {
  return {
    page: 1, sortIdx: getGalleryDefaultSort(), captionedFilter: getGalleryDefaultCaptionFilter(),
    qualityFilter: getGalleryDefaultQualityFilter() as QualityFilter, licenseFilter: "",
    labelFilter: [], labelMatch: "any", labelMissing: false, search: "", detectionLabel: "",
    scoreFilters: [], activeSubfolder: undefined, frameVideoId: undefined,
    contentGroupId: "", contentTypical: "", contentSort: "most",
    attrClauses: [], attrStale: null, linkFilter: null, activeLinkSpec: null,
    previousFilters: null, expandedPaths, pins,
  };
}

export function buildRestoredGalleryState(
  previousFilters: PreviousGalleryFilters,
  expandedPaths: Set<string>,
  pins: FilterKey[],
): GalleryViewState {
  return {
    ...previousFilters,
    activeLinkSpec: null,
    previousFilters: null,
    expandedPaths,
    pins,
  };
}

export type DecodedFilterLinkControls = Omit<PreviousGalleryFilters, "page" | "sortIdx">;

export function decodeFilterLinkToControls(link: FilterLink): DecodedFilterLinkControls {
  const {
    captioned, search: q, quality_flag, license_missing, license_filter, subfolder,
    label_filter, label_match, label_missing, detection_label, score_filters,
    source_video_id, content_group, content_typical, attr_filter, attr_stale, ...rest
  } = link.spec;
  const extra: FilterSpec = { ...rest };
  const parsedAttrs = parseAttrFilter(attr_filter);
  // The licence select can say "missing" or a single license, not "has one" or multiple.
  if (license_missing === false) extra.license_missing = false;
  const licIds = parseLicenseIds(license_filter);
  if (licIds && licIds.length > 1) extra.license_filter = license_filter;
  // The labels control can say "unlabeled", not "has at least one label".
  if (label_missing === false) extra.label_missing = false;
  const parsedScores = parseScoreFilters(score_filters);
  return {
    captionedFilter: captioned ?? undefined,
    search: q ?? "",
    qualityFilter: (quality_flag ?? "") as QualityFilter,
    licenseFilter: license_missing === true ? MISSING_LICENSE : licIds && licIds.length === 1 ? licIds[0] : "",
    labelFilter: parseLabelIds(label_filter) ?? [],
    labelMatch: label_match ?? "any",
    labelMissing: label_missing === true,
    detectionLabel: detection_label ?? "",
    scoreFilters: parsedScores
      ? parsedScores.map((f) => ({ field: f.field, min: f.min !== undefined ? String(f.min) : "", max: f.max !== undefined ? String(f.max) : "" }))
      : [],
    activeSubfolder: subfolder,
    frameVideoId: source_video_id ?? undefined,
    contentGroupId: content_group ?? "",
    contentTypical: content_group && content_typical ? content_typical : "",
    contentSort: content_group && content_typical === "least" ? "least" : "most",
    attrClauses: parsedAttrs ?? [],
    attrStale: attr_stale ?? null,
    linkFilter: Object.keys(extra).length ? { label: link.label, spec: extra } : null,
  };
}
