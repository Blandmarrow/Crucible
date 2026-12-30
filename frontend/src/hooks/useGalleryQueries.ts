import { useEffect, useMemo } from "react";
import { useMutation, useQuery, useQueryClient, keepPreviousData } from "@tanstack/react-query";
import toast from "react-hot-toast";
import { datasetsApi } from "../api/datasets";
import { imagesApi } from "../api/images";
import { labelsApi } from "../api/labels";
import { videosApi } from "../api/videos";
import { contentGroupKeys, contentGroupsApi, type ContentTypical } from "../api/contentGroups";
import { attributeKeys, attributesApi, type AttrFilterClause } from "../api/attributes";
import { chatsApi, imageSetKey } from "../api/chats";
import type { SubfolderInfo } from "../types";
import type { QualityFilter, ScoreFilter } from "../constants/galleryOptions";
import { OTHER_PREFIX } from "../constants/licenses";
import { imagesCountKey, invalidateLabelScope } from "../constants/queryKeys";
import type { FilterLink } from "../utils/filterLink";
import { buildActiveGalleryFilterSpec, buildGalleryFilterParams, buildScoreFiltersParam } from "../utils/galleryFilterSummary";
import { buildSubfolderTree } from "../utils/subfolderTree";
import { writeNavContext } from "../utils/galleryNav";
import { apiErrorDetail } from "../utils/apiError";
import { useCustomLicenses } from "./useCustomLicenses";

export interface UseGalleryQueriesParams {
  datasetId: string | undefined;
  allLabelsCount: number;
  page: number;
  pageSize: number;
  effectiveSort: string;
  effectiveOrder: string;
  captionedFilter: boolean | undefined;
  qualityFilter: QualityFilter;
  search: string;
  scoreFilters: ScoreFilter[];
  activeSubfolder: string | undefined;
  detectionLabel: string;
  licenseFilter: string;
  labelFilter: string[];
  labelMatch: "any" | "all";
  labelMissing: boolean;
  frameVideoId: string | undefined;
  contentGroupId: string;
  contentTypical: "" | ContentTypical;
  attrClauses: AttrFilterClause[];
  attrStale: boolean | null;
  linkFilter: FilterLink | null;
}

export function useGalleryQueries(params: UseGalleryQueriesParams) {
  const {
    datasetId, allLabelsCount, page, pageSize, effectiveSort, effectiveOrder,
    captionedFilter, qualityFilter, search, scoreFilters, activeSubfolder,
    detectionLabel, licenseFilter, labelFilter, labelMatch, labelMissing,
    frameVideoId, contentGroupId, contentTypical, attrClauses, attrStale, linkFilter,
  } = params;
  const qc = useQueryClient();

  const scoreFiltersParam = buildScoreFiltersParam(scoreFilters);
  const filterParams = useMemo(() => buildGalleryFilterParams({
    datasetId: datasetId!, captionedFilter, search, qualityFilter, scoreFiltersParam, activeSubfolder,
    frameVideoId, detectionLabel, licenseFilter, labelFilter, labelMatch, labelMissing,
    contentGroupId, contentTypical, attrClauses, attrStale, linkFilter,
  }), [datasetId, captionedFilter, search, qualityFilter, scoreFiltersParam, activeSubfolder, detectionLabel, licenseFilter, labelFilter, labelMatch, labelMissing, frameVideoId, contentGroupId, contentTypical, attrClauses, attrStale, linkFilter]);
  const activeGalleryFilterSpec = useMemo(() => buildActiveGalleryFilterSpec(filterParams), [filterParams]);
  const linkFilterSpec = linkFilter?.spec ?? null;
  const activeImageSetId = linkFilter?.spec.image_set;
  const activeImageSetPart = linkFilter?.spec.image_set_part;

  const customLicenses = useCustomLicenses(datasetId);
  const licenseFilterOptions = useMemo(() => {
    const isCustom = licenseFilter.toLowerCase().startsWith(OTHER_PREFIX);
    return isCustom && !customLicenses.includes(licenseFilter) ? [...customLicenses, licenseFilter] : customLicenses;
  }, [customLicenses, licenseFilter]);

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

  // Lightweight content groups summary for the first-class Content group filter (skips
  // per-group example/thumbnail queries on mount; shares invalidation prefix with Health).
  const { data: contentSummary, isSuccess: contentSummaryLoaded } = useQuery({
    queryKey: contentGroupKeys.summaryLite(datasetId ?? ""),
    queryFn: () => contentGroupsApi.summary(datasetId!, { includeExamples: false }),
    enabled: !!datasetId,
    staleTime: 30_000,
  });
  const contentGroups = useMemo(() => contentSummary?.groups ?? [], [contentSummary]);

  const { data: datasetAxesData, isSuccess: datasetAxesLoaded } = useQuery({
    queryKey: attributeKeys.axes(datasetId),
    queryFn: () => attributesApi.listAxes(datasetId!),
    enabled: !!datasetId,
  });
  const datasetAxes = useMemo(() => datasetAxesData?.axes ?? [], [datasetAxesData]);

  const { data: labelCounts } = useQuery({
    queryKey: ["label-counts", datasetId],
    queryFn: () => labelsApi.counts(datasetId!),
    enabled: !!datasetId && allLabelsCount > 0,
    staleTime: 30_000,
  });

  const imagesQueryKey = useMemo(
    () => [
      "images", datasetId, page, pageSize, effectiveSort, effectiveOrder,
      captionedFilter, qualityFilter, search, scoreFiltersParam, activeSubfolder,
      detectionLabel, licenseFilter, labelFilter, labelMatch, labelMissing,
      frameVideoId, contentGroupId, contentTypical, attrClauses, attrStale, linkFilterSpec,
    ],
    [
      datasetId, page, pageSize, effectiveSort, effectiveOrder,
      captionedFilter, qualityFilter, search, scoreFiltersParam, activeSubfolder,
      detectionLabel, licenseFilter, labelFilter, labelMatch, labelMissing,
      frameVideoId, contentGroupId, contentTypical, attrClauses, attrStale, linkFilterSpec,
    ],
  );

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

  // How many images the filters match in total. `imagesCountKey` owns the shape.
  const { data: totalCount, isPlaceholderData: countIsStale } = useQuery({
    queryKey: imagesCountKey(datasetId, filterParams),
    queryFn: () => imagesApi.count(filterParams).then((r) => r.count),
    enabled: !!datasetId,
    placeholderData: keepPreviousData,
  });

  // Fixed image-set lookup (Decision 25 Step 6): gives the gallery chip Crucible's live
  // recipe and tells the user immediately if the set was deleted (e.g. with its chat).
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
    !!activeImageSetId && !hasExtraNonSetKeys && imageSetInfo?.exists &&
    imageSetInfo.id === activeImageSetId && (imageSetInfo.part ?? undefined) === activeImageSetPart && imageSetInfo.label
      ? imageSetInfo.label
      : undefined;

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

  return {
    filterParams, activeGalleryFilterSpec, activeImageSetId, activeImageSetPart,
    licenseFilterOptions, hasExtraNonSetKeys, resolvedImageSetLabel,
    dataset, allDatasets, subfolders, subfolderTree, videos, videosLoaded,
    contentSummary, contentSummaryLoaded, contentGroups, datasetAxesData,
    datasetAxes, datasetAxesLoaded, labelCounts, imagesQueryKey, images,
    isLoading, isPlaceholderData, refetch, totalCount, countIsStale,
    imageSetInfo, saveImageSetAsLabelMutation,
  };
}
