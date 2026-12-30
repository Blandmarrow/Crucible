import type { ImageFilterParams } from "../api/images";
import { filterSpecParams, type FilterSpec } from "../api/health";
import { contentGroupName, type ContentGroup } from "../api/contentGroups";
import type { AttrFilterClause, AttributeAxis } from "../api/attributes";
import type { Label } from "../api/labels";
import type { Video } from "../types";
import { LICENSE_OPTIONS, OTHER_PREFIX } from "../constants/licenses";
import { FILTER_KEYS, MISSING_LICENSE, QUALITY_OPTIONS, scoreChipLabel, type FilterKey, type ScoreFilter } from "../constants/galleryOptions";
import type { PreviousGalleryFilters } from "./galleryState";

export interface GalleryFilterDef {
  available: boolean;
  active: boolean;
  chips: { label: string; title?: string }[];
}

export function buildScoreFiltersParam(scoreFilters: ScoreFilter[]): string | undefined {
  return scoreFilters.length > 0
    ? JSON.stringify(
        scoreFilters.map((f) => ({
          field: f.field,
          min: f.min !== "" ? parseFloat(f.min) : undefined,
          max: f.max !== "" ? parseFloat(f.max) : undefined,
        })),
      )
    : undefined;
}

export type GalleryFilterParamsArgs = Omit<
  PreviousGalleryFilters,
  "page" | "sortIdx" | "contentSort" | "scoreFilters"
> & {
  datasetId: string;
  scoreFiltersParam: string | undefined;
};

export function buildGalleryFilterParams(a: GalleryFilterParamsArgs): ImageFilterParams {
  return {
    dataset_id: a.datasetId,
    captioned: a.captionedFilter,
    search: a.search || undefined,
    quality_flag: a.qualityFilter || undefined,
    score_filters: a.scoreFiltersParam,
    subfolder: a.activeSubfolder,
    source_video_id: a.frameVideoId || undefined,
    detection_label: a.detectionLabel || undefined,
    license_missing: a.licenseFilter === MISSING_LICENSE ? true : undefined,
    license_filter:
      a.licenseFilter && a.licenseFilter !== MISSING_LICENSE
        ? JSON.stringify([a.licenseFilter])
        : undefined,
    label_missing: a.labelMissing ? true : undefined,
    label_filter: a.labelFilter.length ? JSON.stringify(a.labelFilter) : undefined,
    label_match: a.labelFilter.length > 1 ? a.labelMatch : undefined,
    content_group: a.contentGroupId || undefined,
    content_typical: a.contentGroupId && a.contentTypical ? a.contentTypical : undefined,
    attr_filter: a.attrClauses.length ? JSON.stringify(a.attrClauses) : undefined,
    attr_stale: a.attrStale ?? undefined,
    // Last, though its keys never overlap the controls' above (the apply block puts
    // those into their controls): a control's `undefined` must not erase a link key.
    ...(a.linkFilter ? filterSpecParams(a.linkFilter.spec) : {}),
    // Controls that cannot express `false` or multi-value lists must still override a chip
    // when the user explicitly picks a value in the toolbar.
    ...(a.licenseFilter === MISSING_LICENSE
      ? { license_missing: true, license_filter: undefined }
      : a.licenseFilter
        ? { license_filter: JSON.stringify([a.licenseFilter]), license_missing: undefined }
        : {}),
    ...(a.labelMissing ? { label_missing: true } : {}),
  };
}

export function buildActiveGalleryFilterSpec(filterParams: ImageFilterParams): FilterSpec {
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
}

export function formatLicenseChip(licenseFilter: string): string {
  if (licenseFilter === MISSING_LICENSE) return "Missing license";
  if (licenseFilter.toLowerCase().startsWith(OTHER_PREFIX)) return `License: ${licenseFilter.slice(OTHER_PREFIX.length)}`;
  return `License: ${LICENSE_OPTIONS.find((l) => l.id === licenseFilter)?.label ?? licenseFilter}`;
}

export function formatLabelsChip(
  labelFilter: string[],
  labelMatch: "any" | "all",
  labelMissing: boolean,
  labelsById: Map<string, Label>,
): string {
  if (labelMissing) return "Unlabeled";
  const names = labelFilter.map((id) => labelsById.get(id)?.name ?? "?");
  return `Label: ${names.join(", ")}${labelFilter.length > 1 && labelMatch === "all" ? " (all)" : ""}`;
}

export function formatAttrClauseChip(clause: AttrFilterClause, axes: AttributeAxis[]): string {
  const axis = axes.find((a) => a.key === clause.axis);
  const axisName = axis?.display_name ?? clause.axis;
  if (clause.op === "missing") return `${axisName}: untagged`;
  if (clause.op === "present") return `${axisName}: tagged`;
  const valLabels = (clause.values ?? []).map(
    (vk) => axis?.allowed_values.find((v) => v.key === vk)?.label || vk,
  );
  const prefix = clause.op === "not_in" ? "not " : clause.op === "all" && valLabels.length > 1 ? "all " : "";
  return `${axisName}: ${prefix}${valLabels.join(", ")}`;
}

export function formatPreviousFiltersTooltip(
  previousFilters: PreviousGalleryFilters | null,
  vocab: { labelsById: Map<string, Label>; videos?: Video[]; contentGroups: ContentGroup[]; datasetAxes: AttributeAxis[] },
): string {
  if (!previousFilters) return "";
  const { labelsById, videos, contentGroups, datasetAxes } = vocab;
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
  if (previousFilters.licenseFilter) parts.push(formatLicenseChip(previousFilters.licenseFilter));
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
    for (const c of previousFilters.attrClauses) parts.push(formatAttrClauseChip(c, datasetAxes));
  }
  if (previousFilters.attrStale === true) parts.push("Stale attributes");
  else if (previousFilters.attrStale === false) parts.push("Fresh attributes");
  if (previousFilters.linkFilter) parts.push(previousFilters.linkFilter.label);
  if (previousFilters.page > 1) parts.push(`Page ${previousFilters.page}`);
  return parts.length
    ? `Restore previous filters: ${parts.join(" · ")}`
    : "Restore the filters you had before opening this link";
}

export type GalleryFilterDefsArgs = Pick<
  PreviousGalleryFilters,
  | "qualityFilter" | "licenseFilter" | "frameVideoId" | "detectionLabel"
  | "labelFilter" | "labelMatch" | "labelMissing" | "scoreFilters" | "contentGroupId"
> & {
  videos: Video[] | undefined;
  allLabelsCount: number;
  labelsById: Map<string, Label>;
  activeContentGroup: ContentGroup | undefined;
};

export function buildGalleryFilterDefs(a: GalleryFilterDefsArgs): Record<FilterKey, GalleryFilterDef> {
  const frameVideo = a.videos?.find((v) => v.id === a.frameVideoId);
  return {
    quality: {
      available: true,
      active: a.qualityFilter !== "",
      chips: [{ label: QUALITY_OPTIONS.find((o) => o.value === a.qualityFilter)?.label ?? a.qualityFilter }],
    },
    license: {
      available: true,
      active: a.licenseFilter !== "",
      chips: [{ label: formatLicenseChip(a.licenseFilter) }],
    },
    frames: {
      available: !!a.videos && a.videos.length > 0,
      active: !!a.frameVideoId,
      chips: [{ label: `Frames from ${frameVideo?.filename ?? "a video"}` }],
    },
    objects: {
      available: true,
      active: a.detectionLabel !== "",
      chips: [{ label: `Objects: ${a.detectionLabel}` }],
    },
    labels: {
      available: a.allLabelsCount > 0,
      active: a.labelFilter.length > 0 || a.labelMissing,
      chips: [{ label: formatLabelsChip(a.labelFilter, a.labelMatch, a.labelMissing, a.labelsById) }],
    },
    scores: {
      available: true,
      active: a.scoreFilters.length > 0,
      chips: a.scoreFilters.map((f) => ({ label: scoreChipLabel(f), title: "Remove filter" })),
    },
    content: {
      available: true,
      active: a.contentGroupId !== "",
      chips: [{ label: `Content: ${a.activeContentGroup ? contentGroupName(a.activeContentGroup) : "…"}` }],
    },
  };
}

export type AnalystFilterLabelArgs = Pick<
  PreviousGalleryFilters,
  "captionedFilter" | "search" | "activeSubfolder" | "contentGroupId" | "contentTypical" | "linkFilter"
> & {
  filterDefs: Record<FilterKey, GalleryFilterDef>;
  activeContentGroup: ContentGroup | undefined;
  resolvedImageSetLabel: string | undefined;
};

export function buildAnalystFilterLabel(a: AnalystFilterLabelArgs): string {
  const bits: string[] = [];
  if (a.captionedFilter === true) bits.push("Captioned");
  else if (a.captionedFilter === false) bits.push("Uncaptioned");
  if (a.search) bits.push(`Search: "${a.search}"`);
  if (a.activeSubfolder !== undefined) bits.push(a.activeSubfolder ? `Folder: ${a.activeSubfolder}` : "Top-level folder");
  for (const k of FILTER_KEYS) {
    if (a.filterDefs[k].active) {
      for (const c of a.filterDefs[k].chips) bits.push(c.label);
    }
  }
  if (a.contentGroupId && a.contentTypical) {
    bits.push(
      a.contentTypical === "most"
        ? (a.activeContentGroup?.kind === "other" ? "Clearest 25%" : "Most typical 25%")
        : (a.activeContentGroup?.kind === "other" ? "Borderline 25%" : "Least typical 25%"),
    );
  }
  if (a.linkFilter) bits.push(a.resolvedImageSetLabel ?? a.linkFilter.label);
  return bits.join(" · ") || "Gallery filter";
}

export function pruneInvalidAttrClauses(
  attrClauses: AttrFilterClause[],
  attrStale: boolean | null,
  datasetAxes: AttributeAxis[],
): { clausesChanged: boolean; keptClauses: AttrFilterClause[]; staleChanged: boolean } {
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
    if (keptVals.length !== vals.length) clausesChanged = true;
    if (keptVals.length > 0) {
      keptClauses.push(keptVals.length === vals.length ? c : { ...c, values: keptVals });
    } else {
      clausesChanged = true;
    }
  }
  const staleChanged = attrStale !== null && datasetAxes.length === 0;
  return { clausesChanged, keptClauses, staleChanged };
}
