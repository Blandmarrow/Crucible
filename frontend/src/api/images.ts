import client from "./client";
import type { CompareImage, ImageDetail, ImageListItem, SimilarCaptionsBy, SimilarCaptionsOut } from "../types";

export type SheetField = "header" | "filename" | "size" | "score" | "caption";

/** `POST /images/contact-sheet` (`ContactSheetRequest` in `backend/schemas/image.py`). */
export interface ContactSheetRequest {
  image_ids: string[];
  /** 1–12, or null for the server's auto layout. */
  columns: number | null;
  cell_px: number;
  fields: SheetField[];
  background: "dark" | "light";
  format: "png" | "jpeg";
  /** x0, y0, x1, y1 as fractions of each image, for Export current view. */
  region?: [number, number, number, number] | null;
  /** Enlarge with nearest-neighbour, as the page draws with Pixelated on. */
  pixelated?: boolean;
}

export interface UploadResult {
  added: number;
  files: string[];
  /** Videos land in the `videos` table, not `images`. */
  videos_added: number;
  videos: string[];
  /** Files the server declined, with a human-readable reason. Returned with a
   *  201 rather than an error status, because one bad file in a multi-file
   *  upload must not fail the rest. */
  skipped: { file: string; reason: string }[];
}

export interface BatchMoveSubfolderResult {
  moved: number;
  /** Images whose rename failed; each is left at its old name and subfolder. */
  failed: number;
  subfolder: string;
}

/** What a batch image delete did. A row whose file is open in another program
 *  (`in_use`) or could not be removed (`failed`) is kept, file and all — the
 *  server deletes files first and only then the rows whose file went. */
export interface DeleteResult {
  deleted: number;
  in_use: number;
  failed: number;
}

/** The toast line for the images a delete kept, or null when it kept none. */
export function keptImagesMessage(r: DeleteResult): string | null {
  const kept = r.in_use + r.failed;
  if (kept === 0) return null;
  const noun = `image${kept !== 1 ? "s" : ""}`;
  return r.failed === 0
    ? `${kept} ${noun} not deleted: open in another program. Close it and try again.`
    : `${kept} ${noun} could not be deleted (open in another program, or not removable)`;
}

export interface BatchMoveDatasetResult {
  moved: number;
  target_dataset_id: string;
  attribute_conflicts?: string[];
}

export interface BatchCopyDatasetResult {
  copied: number;
  target_dataset_id: string;
  attribute_conflicts?: string[];
}

export interface BulkFilterParams {
  imageIds?: string[];
  qualityFlags?: string[];
  subfolder?: string;
}

export interface BulkRenameParams extends BulkFilterParams {
  newStem: string;
  sortBySortOrder?: boolean;
}

export interface ReorderUpdate {
  id: string;
  sort_order: number;
}

export type BulkDeleteParams = BulkFilterParams;
export interface BulkCountParams extends BulkFilterParams {
  includeFlagged?: boolean;
}
export interface BulkThumbnailParams extends BulkFilterParams {
  includeFlagged?: boolean;
  label?: string;
}

export interface ImageListParams {
  dataset_id: string;
  page?: number;
  limit?: number;
  sort?: string;
  order?: string;
  captioned?: boolean;
  search?: string;
  min_score?: number;
  /** Inclusive upper bound on `score_field` — the one a person types. */
  max_score?: number;
  /** Exclusive upper bound (`score < max_score_lt`): what a stats histogram bar
   *  sends, because the server's buckets are half-open and an inclusive edge
   *  would also list the values the next bar up counts. */
  max_score_lt?: number;
  score_field?: string;
  score_is_null?: boolean;
  quality_flag?: string;
  file_size_min?: number;
  file_size_max?: number;
  mp_min?: number;
  mp_max?: number;
  ar_min?: number;
  ar_max?: number;
  /** Exclusive: `min(width, height) < short_side_max`. */
  short_side_max?: number;
  /** true = only images whose scores predate an in-place pixel rewrite. */
  scores_stale?: boolean;
  /** true = only images filed under a `rejects` folder at any depth; false = leave them out. */
  in_rejects?: boolean;
  format_filter?: string;
  score_filters?: string;
  subfolder?: string;
  /** Frame lineage: only images extracted from this video, in whatever subfolder
   *  curation has since moved them to. */
  source_video_id?: string;
  detection_label?: string;
  detection_label_exact?: string;
  detection_score_min?: number;
  detection_score_max?: number;
  detection_score_null?: boolean;
  mask_coverage_min?: number;
  mask_coverage_max?: number;
  detection_count_min?: number;
  detection_count_max?: number;
  caption_words_min?: number;
  caption_words_max?: number;
  caption_tokens_min?: number;
  caption_tokens_max?: number;
  /** JSON array of effective license ids, e.g. `JSON.stringify(["CC-BY-4.0"])`.
   *  Not comma-separated: an `other:<free text>` id may contain commas. */
  license_filter?: string;
  /** true = only images with no license at either level. */
  license_missing?: boolean;
  /** JSON array of label ids, e.g. `JSON.stringify([id1, id2])` — the same wire
   *  encoding as `license_filter`. */
  label_filter?: string;
  /** "any" (default) or "all". A value outside those two is a 400 from the
   *  shared filter validator, identically on all three endpoints. */
  label_match?: "any" | "all";
  /** true = only images carrying no label at all. Cannot be combined with a
   *  non-empty `label_filter` — the backend 400s on the unsatisfiable pair. */
  label_missing?: boolean;
  /** The caption check (M12 5b): "no" = a current "no" verdict, "unchecked", "stale"
   *  (caption or pixels changed since the check), "needs_check" = unchecked or stale.
   *  Captioned images only. Another value is a 400. */
  caption_match?: CaptionMatch;
  /** A look-for run's answers (M12 batch G): the images run `look_for_run` answered
   *  `look_for_answer` ("yes" by default). `look_for_answer` alone is a 400. */
  look_for_run?: string;
  look_for_answer?: "yes" | "no";
  /** A content group (M12 batch H), or with `content_typical` its quarter nearest the
   *  centre ("most") or farthest ("least"). `content_typical` alone is a 400. */
  content_group?: string;
  content_typical?: "most" | "least";
  /** A fixed image set built by an analyst tool (Decision 25 Step 6): `image_set` is the
   *  set id; optional `image_set_part` narrows to `"keep"`, `"extra"`, or `"runner_up"`
   *  (omitted = all). `image_set_part` alone is a 400. */
  image_set?: string;
  image_set_part?: "keep" | "extra" | "runner_up";
  /** JSON array of `{axis, op, values?}` dataset attribute filter clauses (M13 Phase 3). */
  attr_filter?: string;
  /** true = only images carrying at least one stale attribute; false = fresh only. */
  attr_stale?: boolean;
}

export type CaptionMatch = "no" | "unchecked" | "stale" | "needs_check";

/** What "the current view" means, minus which slice of it is on screen and minus
 *  how it is ordered — the mirror of the backend's `ImageFilterParams`, which
 *  excludes `sort`/`order` on purpose because `/count` must not care how the
 *  matches are ordered. `count` takes this so it cannot describe a different set
 *  of images than the grid does. */
export type ImageFilterParams = Omit<ImageListParams, "page" | "limit" | "sort" | "order">;

/** The filters plus the grid's ordering — the mirror of the backend's
 *  `ImageIdsParams`, which subclasses `ImageFilterParams` for the same reason:
 *  a truncated select-all has to be the first N *in the order on screen*. */
export type ImageIdsParams = ImageFilterParams & Pick<ImageListParams, "sort" | "order">;

/** `GET /images/ids`. `count` is the true total even when the response was
 *  trimmed, so a truncated selection can say "the first 20,000 of 84,113". */
export interface ImageIdsResult {
  ids: string[];
  count: number;
  truncated: boolean;
}

/**
 * One provenance field in an edit request. undefined/null = leave unchanged,
 * "" = clear so the dataset default applies, anything else = set that value.
 */
export interface ProvenanceEdit {
  source_name?: string | null;
  source_url?: string | null;
  license?: string | null;
  attribution?: string | null;
}

export interface BulkProvenanceParams extends BulkFilterParams, ProvenanceEdit {}

export const imagesApi = {
  list: (params: ImageListParams) =>
    client.get<ImageListItem[]>("/images/", { params }).then((r) => r.data),
  /** How many images match these filters — the pagination row's total and the
   *  number in the select-all offer. */
  count: (params: ImageFilterParams) =>
    client.get<{ count: number }>("/images/count", { params }).then((r) => r.data),
  /** Every matching id, in the order the grid is showing them, capped server-side
   *  (`truncated`). Feeds "select all N matching filters". */
  listIds: (params: ImageIdsParams) =>
    client.get<ImageIdsResult>("/images/ids", { params }).then((r) => r.data),
  get: (id: string) => client.get<ImageDetail>(`/images/${id}`).then((r) => r.data),
  /** Up to 100 images from any datasets, in the order asked; ids with no row
   *  drop out. The Compare page's only read. */
  byIds: (image_ids: string[]) =>
    client.post<CompareImage[]>("/images/by-ids", { image_ids }).then((r) => r.data),
  /** Draw a contact sheet on the server and return it with the filename the
   *  server chose. Nothing is saved anywhere (decision 20). With a blob response
   *  type an error's body is a Blob too, so its JSON `detail` is read back into
   *  the error, where `apiErrorDetail` expects it. */
  contactSheet: async (body: ContactSheetRequest): Promise<{ blob: Blob; filename: string }> => {
    try {
      const r = await client.post<Blob>("/images/contact-sheet", body, { responseType: "blob" });
      const disposition = String(r.headers["content-disposition"] ?? "");
      const filename = /filename="([^"]+)"/.exec(disposition)?.[1] ?? "contact-sheet.png";
      return { blob: r.data, filename };
    } catch (err) {
      const res = (err as { response?: { data?: unknown } }).response;
      if (res?.data instanceof Blob) {
        try { res.data = JSON.parse(await res.data.text()); } catch { /* not JSON: leave it */ }
      }
      throw err;
    }
  },
  /** Other captioned images in the same dataset, ranked by `by`. Read-only. */
  similarCaptions: (id: string, by: SimilarCaptionsBy, limit = 8, signal?: AbortSignal) =>
    client
      .get<SimilarCaptionsOut>(`/images/${id}/similar-captions`, { params: { by, limit }, signal })
      .then((r) => r.data),
  delete: (id: string) => client.delete(`/images/${id}`),
  batchDelete: (image_ids: string[]) =>
    client.delete<DeleteResult>("/images/batch/delete", { data: image_ids }).then((r) => r.data),
  fileUrl: (id: string) => `/api/v1/images/${id}/file`,
  fileUrlVersioned: (id: string, updatedAt: string) =>
    `/api/v1/images/${id}/file?v=${Date.parse(updatedAt)}`,
  thumbnailUrl: (id: string) => `/api/v1/images/${id}/thumbnail`,
  thumbnailUrlVersioned: (id: string, updatedAt: string) =>
    `/api/v1/images/${id}/thumbnail?v=${Date.parse(updatedAt)}`,
  /** Upload several files in one request. Same contract as `uploadSingle`: videos
   *  are routed to Video rows, and anything declined comes back in `skipped` with
   *  a reason rather than as an HTTP error — report it with
   *  `utils/uploadToast.ts`, or a rejected upload reads as a successful one. */
  upload: (dataset_id: string, files: File[], subfolder = ""): Promise<UploadResult> => {
    const form = new FormData();
    files.forEach((f) => form.append("files", f));
    const qs = subfolder ? `&subfolder=${encodeURIComponent(subfolder)}` : "";
    return client.post(`/images/upload?dataset_id=${dataset_id}${qs}`, form, {
      headers: { "Content-Type": "multipart/form-data" },
    }).then((r) => r.data);
  },
  /** Upload one file. A video is routed to a Video row rather than an Image;
   *  a file the server will not or cannot ingest comes back in `skipped` with a
   *  reason, NOT as an HTTP error — check it, or a rejected upload reads as a
   *  successful one. */
  uploadSingle: (dataset_id: string, file: File, subfolder = ""): Promise<UploadResult> => {
    const form = new FormData();
    form.append("files", file);
    const qs = subfolder ? `&subfolder=${encodeURIComponent(subfolder)}` : "";
    return client.post(`/images/upload?dataset_id=${dataset_id}${qs}`, form, {
      headers: { "Content-Type": "multipart/form-data" },
    }).then((r) => r.data);
  },
  resize: (id: string, opts: { width?: number; height?: number; scale?: number; maintain_ar?: boolean }) =>
    client.post(`/images/${id}/resize`, opts).then((r) => r.data),
  crop: (
    id: string,
    box: {
      x: number; y: number; width: number; height: number;
      output_width?: number; output_height?: number;
      replace?: boolean;
      upscale_model?: string;
      upscale_target_width?: number;
      upscale_target_height?: number;
    },
  ) =>
    client
      .post<{ id: string; filename: string; width: number; height: number } | { job_id: string }>(`/images/${id}/crop`, box)
      .then((r) => r.data),
  batchResize: (image_ids: string[], opts: object) =>
    client.post<{ job_id: string }>("/images/batch/resize", { image_ids, ...opts }).then((r) => r.data),
  batchCrop: (image_ids: string[], target_ar: number, strategy = "center") =>
    client.post<{ job_id: string }>("/images/batch/crop", { image_ids, target_ar, strategy }).then((r) => r.data),
  batchMoveSubfolder: (image_ids: string[], subfolder: string, rename_on_move = true) =>
    client.post<BatchMoveSubfolderResult>("/images/batch/move-subfolder", { image_ids, subfolder, rename_on_move }).then((r) => r.data),
  batchMoveDataset: (
    params: { image_ids?: string[]; source_dataset_id?: string; source_subfolder?: string },
    target_dataset_id: string,
    subfolder: string,
  ) =>
    client.post<BatchMoveDatasetResult>("/images/batch/move-dataset", { ...params, target_dataset_id, subfolder }).then((r) => r.data),
  batchCopyDataset: (
    params: { image_ids?: string[]; source_dataset_id?: string; source_subfolder?: string },
    target_dataset_id: string,
    subfolder: string,
  ) =>
    client.post<BatchCopyDatasetResult>("/images/batch/copy-dataset", { ...params, target_dataset_id, subfolder }).then((r) => r.data),
  renameImage: (id: string, newStem: string) =>
    client.patch<{ filename: string }>(`/images/${id}/rename`, { new_stem: newStem }).then((r) => r.data),
  bulkRename: (datasetId: string, params: BulkRenameParams) =>
    client.post<{ affected: number }>("/images/bulk-rename", {
      dataset_id: datasetId,
      new_stem: params.newStem,
      image_ids: params.imageIds ?? null,
      quality_flags: params.qualityFlags ?? null,
      subfolder: params.subfolder ?? null,
      sort_by_sort_order: params.sortBySortOrder ?? false,
    }).then((r) => r.data),
  reorderImages: (datasetId: string, updates: ReorderUpdate[]) =>
    client.patch<{ updated: number }>("/images/batch/reorder", {
      dataset_id: datasetId,
      updates,
    }).then((r) => r.data),
  bulkDelete: (datasetId: string, params: BulkDeleteParams) =>
    client.post<DeleteResult>("/images/bulk-delete", {
      dataset_id: datasetId,
      image_ids: params.imageIds ?? null,
      quality_flags: params.qualityFlags ?? null,
      subfolder: params.subfolder ?? null,
    }).then((r) => r.data),
  setProvenance: (id: string, edit: ProvenanceEdit) =>
    client.patch<ImageDetail>(`/images/${id}/provenance`, edit).then((r) => r.data),
  bulkProvenance: (datasetId: string, params: BulkProvenanceParams) =>
    client.post<{ updated: number }>("/images/bulk-provenance", {
      dataset_id: datasetId,
      image_ids: params.imageIds ?? null,
      quality_flags: params.qualityFlags ?? null,
      subfolder: params.subfolder ?? null,
      source_name: params.source_name ?? null,
      source_url: params.source_url ?? null,
      license: params.license ?? null,
      attribution: params.attribution ?? null,
    }).then((r) => r.data),
  /** Re-cut the thumbnails for a scope — the repair for a run that reported
   *  `thumbnails_stale`. Returns a `regenerate_thumbnails` job; 507 when the
   *  volume is too full to write them. */
  bulkThumbnails: (datasetId: string, params: BulkThumbnailParams) =>
    client.post<{ job_id: string; total: number }>("/images/bulk-thumbnails", {
      dataset_id: datasetId,
      image_ids: params.imageIds ?? null,
      quality_flags: params.qualityFlags ?? null,
      subfolder: params.subfolder ?? null,
      include_flagged: params.includeFlagged ?? false,
      label: params.label ?? null,
    }).then((r) => r.data),
  bulkCount: (datasetId: string, params: BulkCountParams) =>
    client.post<{ count: number }>("/images/bulk-count", {
      dataset_id: datasetId,
      image_ids: params.imageIds ?? null,
      quality_flags: params.qualityFlags ?? null,
      subfolder: params.subfolder ?? null,
      include_flagged: params.includeFlagged ?? false,
    }).then((r) => r.data),
};
