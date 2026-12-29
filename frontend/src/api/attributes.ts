import client from "./client";

export interface AttributeValueDef {
  key: string;
  label: string;
  desc: string;
}

export interface AttributeAxis {
  id: string;
  dataset_id: string;
  key: string;
  display_name: string;
  kind: "single" | "multi";
  allowed_values: AttributeValueDef[];
  rubric: string;
  rubric_hash: string;
  sort_order: number;
  created_at: string;
  updated_at: string;
  value_counts: Record<string, number>;
  tagged_count: number;
  untagged_count: number;
  stale_count: number;
}

export interface AttributeAxesListOut {
  dataset_id: string;
  total_images: number;
  stale_image_count?: number;
  axes: AttributeAxis[];
}

export interface AttributeAxisUpdateOut extends AttributeAxis {
  pruned_assignments: number;
}

export interface AttributeCrosstab {
  axis_a: string;
  axis_b: string;
  row_keys: string[];
  col_keys: string[];
  matrix: Record<string, Record<string, number>>;
  total_images: number;
}

export interface AttributeSummaryOut {
  dataset_id: string;
  total_images: number;
  stale_image_count?: number;
  axes: AttributeAxis[];
  crosstab: AttributeCrosstab | null;
}

export interface AttributeVerifyOut {
  verified_images: number;
  verified_rows: number;
}

export interface AttrFilterClause {
  axis: string;
  op: "in" | "all" | "not_in" | "missing" | "present";
  values?: string[];
}

export type BatchMode = "auto" | "1x1" | "multi_part" | "sheet_2x2" | "sheet_3x3";
export type TagRunMode = "calibration" | "full";

export interface TagOptionModel {
  model: string;
  ok: boolean;
  checked_at: string;
  detail: string;
  image_tokens?: number | null;
  image_tokens_512?: number | null;
  max_image_px?: number | null;
  vision_regime?: string | null;
  recommended_batch_mode?: string | null;
}

export interface TagOptionProvider {
  id: string;
  name: string;
  host: string;
  default_model: string;
  is_remote: boolean;
  is_billed: boolean;
  max_image_px: number;
  max_concurrent: number;
  warning?: string | null;
  models: TagOptionModel[];
}

export interface TagOptionsOut {
  providers: TagOptionProvider[];
  images_off: number;
}

export interface AttributeTagEstimateRequest {
  provider_id: string;
  model: string;
  axis_ids?: string[] | null;
  mode?: TagRunMode;
  batch_mode?: BatchMode;
  calibration_size?: number;
  overwrite_manual?: boolean;
  overwrite_fresh?: boolean;
  include_uncertain?: boolean;
  image_px?: number | null;
  max_tokens_budget?: number | null;
  image_ids?: string[] | null;
  scope_spec?: Record<string, unknown> | null;
}

export interface AttributeTagEstimateOut {
  dataset_id: string;
  provider_id: string;
  model: string;
  mode: TagRunMode;
  requested_batch_mode: string;
  resolved_batch_mode: string;
  image_px?: number | null;
  effective_image_px?: number;
  single_px?: number;
  cell_px?: number;
  sheet_px?: number;
  vision_regime?: string | null;
  recommended_batch_mode?: string | null;
  total_in_scope: number;
  images_to_tag: number;
  images_already_fresh: number;
  per_axis_needed: Record<string, number>;
  estimated_batches: number;
  estimated_tokens_in: number;
  estimated_tokens_out: number;
  estimated_total_tokens: number;
  billed: boolean;
  daily_used: number;
  daily_budget: number;
  daily_remaining?: number | null;
  exceeds_daily_budget: boolean;
  max_tokens_budget?: number | null;
  exceeds_run_budget: boolean;
}

export interface AttributeTagResumeEstimateOut extends AttributeTagEstimateOut {
  run_id: string;
  tokens_used: number;
  current_max_tokens_budget?: number | null;
  effective_max_tokens_budget?: number | null;
  cap_already_reached: boolean;
  provider_name: string;
  provider_warning?: string | null;
  is_remote: boolean;
  promoting_to_full: boolean;
}

export interface AttributeTagRun {
  id: string;
  dataset_id: string;
  status: string;
  mode: TagRunMode;
  provider_id?: string | null;
  model: string;
  batch_mode: string;
  axes_snapshot: {
    id: string;
    key: string;
    display_name: string;
    kind: "single" | "multi";
    allowed_values: AttributeValueDef[];
    rubric?: string;
    rubric_hash: string;
  }[];
  overwrite_manual: boolean;
  overwrite_fresh: boolean;
  include_uncertain: boolean;
  image_px?: number | null;
  calibration_size: number;
  max_tokens_budget?: number | null;
  last_job_id?: string | null;
  running: boolean;
  total_images: number;
  tagged_images: number;
  failed_images: number;
  skipped_images: number;
  fallback_cells: number;
  reviewed_count: number;
  tokens_in: number;
  tokens_out: number;
  tokens_cached: number;
  error?: string | null;
  created_at: string;
  updated_at: string;
}

export interface CalibrationItem {
  image_id: string;
  filename: string;
  status: string;
  predicted?: Record<string, unknown> | null;
  human_corrected?: Record<string, unknown> | null;
  uncertain: boolean;
  used_fallback: boolean;
  error?: string | null;
  updated_at: string;
}

export interface AxisDisagreement {
  kind: "single" | "multi";
  reviewed: number;
  agreed: number;
  agreement_rate?: number | null;
  allowed_keys: string[];
  confusion: Record<string, Record<string, number>>;
  per_value: Record<string, Record<string, number>>;
}

export interface DisagreementMatrix {
  total_results: number;
  reviewed_count: number;
  overall_agreement_rate?: number | null;
  per_axis: Record<string, AxisDisagreement>;
}

export interface CalibrationReviewOut {
  run_id: string;
  dataset_id: string;
  status: string;
  axes_snapshot: AttributeTagRun["axes_snapshot"];
  items: CalibrationItem[];
  disagreement: DisagreementMatrix;
}

export interface QuotaConstraintIn {
  axis: string;
  value: string;
  min_count?: number | null;
  max_count?: number | null;
  min_percent?: number | null;
  max_percent?: number | null;
}

export interface QuotaSolveRequest {
  target_total: number;
  constraints: QuotaConstraintIn[];
  balance_axes?: string[];
  scope_spec?: Record<string, unknown> | null;
  exclude_rejects?: boolean;
  dedupe_similarity?: number | null;
  dedupe_across_videos?: boolean;
  rank_by?: { field: string; direction?: "desc" | "asc" }[] | null;
  diversity_weight?: number;
  save_set?: boolean;
}

export interface QuotaConstraintReport {
  axis: string;
  value: string;
  min_count: number;
  max_count?: number | null;
  supply_groups: number;
  selected_count: number;
  met: boolean;
  shortfall: number;
}

export interface QuotaSolveOut {
  dataset_id: string;
  set_id?: string | null;
  parent_set_id?: string | null;
  target_total: number;
  selected_count: number;
  runner_up_count: number;
  candidate_count: number;
  unique_group_count: number;
  dedupe_groups_collapsed: number;
  missing_vector_count: number;
  missing_score_count: number;
  stale_candidate_count: number;
  stale_selected_count: number;
  mixed_aesthetic_models: string[];
  constraints: QuotaConstraintReport[];
  balance_summary: Record<string, Record<string, number>>;
  dropped_count: number;
  elapsed_ms: number;
}

export interface SaveSetAsLabelOut {
  label_id: string;
  label_name: string;
  created: boolean;
  assigned_count: number;
  total_in_set: number;
}

export const attributeKeys = {
  all: (datasetId: string | undefined) => ["attributes", datasetId] as const,
  axes: (datasetId: string | undefined) => ["attributes", datasetId, "axes"] as const,
  summary: (datasetId: string | undefined, axisA?: string, axisB?: string) =>
    ["attributes", datasetId, "summary", axisA ?? "", axisB ?? ""] as const,
  tagOptions: (datasetId: string | undefined) => ["attributes", datasetId, "tag-options"] as const,
  tagRuns: (datasetId: string | undefined) => ["attributes", datasetId, "tag-runs"] as const,
  calibration: (datasetId: string | undefined, runId: string | undefined) =>
    ["attributes", datasetId, "calibration", runId] as const,
};

export const attributesApi = {
  listAxes: (datasetId: string) =>
    client.get<AttributeAxesListOut>(`/datasets/${datasetId}/attributes/axes`).then((r) => r.data),

  createAxis: (
    datasetId: string,
    body: {
      key: string;
      display_name: string;
      kind: "single" | "multi";
      allowed_values: AttributeValueDef[];
      rubric?: string;
      sort_order?: number;
    },
  ) =>
    client.post<AttributeAxis>(`/datasets/${datasetId}/attributes/axes`, body).then((r) => r.data),

  updateAxis: (
    datasetId: string,
    axisId: string,
    body: {
      display_name?: string;
      allowed_values?: AttributeValueDef[];
      rubric?: string;
      sort_order?: number;
      prune_removed?: boolean;
    },
  ) =>
    client
      .patch<AttributeAxisUpdateOut>(`/datasets/${datasetId}/attributes/axes/${axisId}`, body)
      .then((r) => r.data),

  deleteAxis: (datasetId: string, axisId: string) =>
    client.delete(`/datasets/${datasetId}/attributes/axes/${axisId}`),

  summary: (datasetId: string, axisA?: string, axisB?: string) =>
    client
      .get<AttributeSummaryOut>(`/datasets/${datasetId}/attributes/summary`, {
        params: axisA && axisB ? { axis_a: axisA, axis_b: axisB } : {},
      })
      .then((r) => r.data),

  assign: (
    datasetId: string,
    body: {
      image_ids: string[];
      axis_id: string;
      set_values?: string[];
      add?: string[];
      remove?: string[];
      clear?: boolean;
    },
  ) =>
    client.post<{ updated: number }>(`/datasets/${datasetId}/attributes/assign`, body).then((r) => r.data),

  verify: (
    datasetId: string,
    body: { image_ids: string[]; axis_id?: string | null },
  ) =>
    client.post<AttributeVerifyOut>(`/datasets/${datasetId}/attributes/verify`, body).then((r) => r.data),

  tagOptions: (datasetId: string) =>
    client.get<TagOptionsOut>(`/datasets/${datasetId}/attributes/tag-options`).then((r) => r.data),

  estimateTagRun: (datasetId: string, body: AttributeTagEstimateRequest) =>
    client
      .post<AttributeTagEstimateOut>(`/datasets/${datasetId}/attributes/tag-runs/estimate`, body)
      .then((r) => r.data),

  listTagRuns: (datasetId: string, limit = 20) =>
    client
      .get<AttributeTagRun[]>(`/datasets/${datasetId}/attributes/tag-runs`, { params: { limit } })
      .then((r) => r.data),

  startTagRun: (datasetId: string, body: AttributeTagEstimateRequest & { label?: string }) =>
    client
      .post<{ run_id?: string | null; job_id?: string | null; total: number; message?: string | null }>(
        `/datasets/${datasetId}/attributes/tag-runs`,
        body,
      )
      .then((r) => r.data),

  estimateResumeTagRun: (
    datasetId: string,
    runId: string,
    body?: {
      max_tokens_budget?: number | null;
      clear_tokens_budget?: boolean;
      batch_mode?: BatchMode | null;
      image_px?: number | null;
    },
  ) =>
    client
      .post<AttributeTagResumeEstimateOut>(
        `/datasets/${datasetId}/attributes/tag-runs/${runId}/resume-estimate`,
        body ?? {},
      )
      .then((r) => r.data),

  resumeTagRun: (
    datasetId: string,
    runId: string,
    body?: {
      max_tokens_budget?: number | null;
      clear_tokens_budget?: boolean;
      batch_mode?: BatchMode | null;
      include_uncertain?: boolean | null;
      image_px?: number | null;
      label?: string | null;
    },
  ) =>
    client
      .post<{ run_id?: string | null; job_id?: string | null; total: number; message?: string | null }>(
        `/datasets/${datasetId}/attributes/tag-runs/${runId}/resume`,
        body ?? {},
      )
      .then((r) => r.data),

  deleteTagRun: (datasetId: string, runId: string) =>
    client.delete(`/datasets/${datasetId}/attributes/tag-runs/${runId}`),

  getCalibration: (datasetId: string, runId: string) =>
    client
      .get<CalibrationReviewOut>(`/datasets/${datasetId}/attributes/tag-runs/${runId}/calibration`)
      .then((r) => r.data),

  correctCalibration: (
    datasetId: string,
    runId: string,
    body: { image_id: string; corrections: Record<string, unknown>; apply_to_image?: boolean },
  ) =>
    client
      .post<CalibrationReviewOut>(
        `/datasets/${datasetId}/attributes/tag-runs/${runId}/calibration/correct`,
        body,
      )
      .then((r) => r.data),

  solveQuota: (datasetId: string, body: QuotaSolveRequest) =>
    client
      .post<QuotaSolveOut>(`/datasets/${datasetId}/attributes/quota-solve`, body)
      .then((r) => r.data),

  backfillQuota: (datasetId: string, body: { parent_set_id: string; drop_image_ids: string[] }) =>
    client
      .post<QuotaSolveOut>(`/datasets/${datasetId}/attributes/quota-backfill`, body)
      .then((r) => r.data),

  saveImageSetAsLabel: (
    datasetId: string,
    setId: string,
    body: { name: string; part?: "keep" | "extra" | "runner_up" | null; color?: string },
  ) =>
    client
      .post<SaveSetAsLabelOut>(`/datasets/${datasetId}/image-sets/${setId}/save-as-label`, body)
      .then((r) => r.data),
};
