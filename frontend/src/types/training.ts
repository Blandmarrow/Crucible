/**
 * TypeScript mirrors of `backend/schemas/training.py` plus typed shapes for
 * frozen dataset summaries (`backend/services/training/summary.py`) and
 * downsampled loss series (`backend/services/training/loss_stats.py`).
 */

export type TrainerId = "aitoolkit" | "generic";

export type TrainingRunStatus =
  | "running"
  | "completed"
  | "stopped"
  | "failed"
  | "notes_only";

export type CheckpointVerdict =
  | "sweet_spot"
  | "underfit"
  | "overcooked"
  | "artifacted";

export interface TrainingDatasetSummaryResolution {
  min_short_side: number | null;
  median_short_side: number | null;
  max_short_side: number | null;
  min_long_side: number | null;
  median_long_side: number | null;
  max_long_side: number | null;
  aspect_buckets?: {
    portrait: number;
    square: number;
    landscape: number;
  };
}

export interface TrainingDatasetSummaryNumbers {
  source?: "export" | "version" | "live" | string;
  image_count?: number;
  captioned_count?: number;
  captioned_ratio?: number;
  resolution?: TrainingDatasetSummaryResolution;
  score_means?: Record<string, number>;
  score_coverage?: Record<string, number>;
  aesthetic_model?: "laion" | "v2_5" | "mixed" | string | null;
  aesthetic_model_counts?: Record<string, number>;
  target_resolution?: number | null;
  caption_token_limit?: number | null;
  version_dirty?: boolean | null;
  export_kind?: string | null;
  export_image_count?: number;
  missing_live_count?: number;
}

export interface TrainingDatasetSummaryTags {
  attributes?: Record<string, Record<string, number>>;
  axis_count?: number;
}

export interface TrainingDatasetSummaryIdentity {
  dataset_id?: string;
  dataset_name?: string;
  goal?: string;
  version_id?: string | null;
  version_name?: string | null;
  export_id?: string | null;
  export_created_at?: string | null;
  version_created_at?: string | null;
}

export interface TrainingDatasetSummary {
  numbers?: TrainingDatasetSummaryNumbers;
  tags?: TrainingDatasetSummaryTags;
  identity?: TrainingDatasetSummaryIdentity;
}

export interface TrainingLossPoint {
  step: number;
  loss: number;
  lr?: number;
  epoch?: number;
  loss_std?: number;
  elapsed_sec?: number;
  /** Extra numeric loss series keys (e.g. `val_loss`, `loss_normal`). */
  [metricKey: string]: number | undefined;
}

export interface TrainingLossSummary {
  source: "aitoolkit_db" | "csv" | string;
  total_steps: number;
  first_step?: number | null;
  last_step?: number | null;
  min_loss: number | null;
  min_loss_step: number | null;
  final_loss: number | null;
  elapsed_sec?: number | null;
  sec_per_step_median?: number | null;
  sec_per_step_recent?: number | null;
  started_at_unix?: number | null;
  last_step_at_unix?: number | null;
  metric_keys: string[];
}

export interface TrainingImportPreviewRequest {
  trainer: TrainerId;
  source_dir: string;
  step_regex?: string | null;
  sample_subdir?: string | null;
  config_path?: string | null;
  loss_csv_path?: string | null;
  loss_csv_text?: string | null;
  manual_hyperparams?: Record<string, unknown> | null;
}

export interface SidecarLink {
  export_id: string | null;
  dataset_id: string | null;
  dataset_name: string | null;
  version_id: string | null;
  version_name: string | null;
  version_dirty: boolean | null;
  image_set_id: string | null;
  image_set_part: string | null;
  export_kind: string | null;
  image_count: number | null;
  stale: boolean;
  matched_export: boolean;
  matched_dataset: boolean;
  sidecar_path: string | null;
}

export interface PreviewSample {
  step: number;
  prompt_index: number;
  prompt_text: string;
  seed: number | null;
  source_filename: string;
  timestamp_ms: number | null;
}

export interface PreviewCheckpoint {
  step: number;
  epoch: number | null;
  filename: string | null;
  loss_mean: number | null;
  lr: number | null;
  metrics_json: Record<string, number> | null;
  sample_count: number;
  samples: PreviewSample[];
}

export interface TrainingImportPreview {
  trainer: TrainerId;
  name: string;
  status: TrainingRunStatus;
  base_model: string | null;
  base_model_arch: string | null;
  parsed_hyperparams: Record<string, unknown>;
  has_raw_config: boolean;
  checkpoints: PreviewCheckpoint[];
  total_checkpoints: number;
  total_samples: number;
  loss_curve: TrainingLossPoint[] | null;
  loss_summary: TrainingLossSummary | null;
  sidecar_link: SidecarLink | null;
  warnings: string[];
  unmatched_sample_filenames?: string[];
}

export interface TrainingImportRequest {
  trainer?: TrainerId;
  source_dir?: string | null;
  step_regex?: string | null;
  sample_subdir?: string | null;
  config_path?: string | null;
  loss_csv_path?: string | null;
  loss_csv_text?: string | null;
  manual_hyperparams?: Record<string, unknown> | null;
  name?: string | null;
  status?: TrainingRunStatus | null;
  base_model?: string | null;
  base_model_arch?: string | null;
  parent_run_id?: string | null;
  version_id?: string | null;
  version_dirty?: boolean | null;
  export_id?: string | null;
  notes?: string;
  selected_steps?: number[] | null;
  excluded_steps?: number[] | null;
}

export interface TrainingSyncRequest {
  selected_steps?: number[] | null;
  loss_csv_path?: string | null;
  loss_csv_text?: string | null;
}

export interface TrainingRunUpdate {
  name?: string | null;
  status?: TrainingRunStatus | null;
  notes?: string | null;
  parent_run_id?: string | null;
  version_id?: string | null;
  version_dirty?: boolean | null;
  export_id?: string | null;
  base_model?: string | null;
  base_model_arch?: string | null;
}

export interface TrainingCheckpointUpdate {
  notes?: string;
  verdict?: CheckpointVerdict | null;
}

export interface MemorizationCheckRequest {
  threshold?: number;
  force_reembed?: boolean;
  score_aesthetic_v2_5?: boolean;
  label?: string | null;
}

export interface MemorizationCheckStart {
  job_id: string;
}

export interface TrainingSample {
  id: string;
  run_id: string;
  checkpoint_id: string;
  step: number;
  prompt_index: number;
  prompt_text: string;
  seed: number | null;
  rel_path: string;
  source_filename: string;
  source_mtime_ns: number | null;
  width: number | null;
  height: number | null;
  nn_image_id: string | null;
  nn_cosine: number | null;
  nn_flagged: boolean;
  created_at: string;
}

export interface TrainingCheckpoint {
  id: string;
  run_id: string;
  step: number;
  epoch: number | null;
  filename: string | null;
  loss_mean: number | null;
  lr: number | null;
  metrics_json: Record<string, unknown> | null;
  notes: string;
  verdict: CheckpointVerdict | null;
  created_at: string;
  samples: TrainingSample[];
}

export interface TrainingRunSummary {
  id: string;
  dataset_id: string;
  parent_run_id: string | null;
  parent_run_name: string | null;
  version_id: string | null;
  version_name: string | null;
  version_dirty: boolean | null;
  export_id: string | null;
  name: string;
  trainer: TrainerId;
  status: TrainingRunStatus;
  base_model: string | null;
  base_model_arch: string | null;
  source_dir: string | null;
  parsed_hyperparams_json: Record<string, unknown>;
  dataset_summary_json: TrainingDatasetSummary;
  loss_curve_json: TrainingLossPoint[] | null;
  loss_summary_json: TrainingLossSummary | null;
  notes: string;
  memorization_checked_at: string | null;
  memorization_corpus_source: string | null;
  memorization_corpus_count: number | null;
  memorization_corpus_embedded: number | null;
  memorization_threshold: number | null;
  memorization_flagged_count: number;
  last_synced_at: string | null;
  created_at: string;
  updated_at: string;
  checkpoint_count: number;
  sample_count: number;
  unchecked_sample_count: number;
  current_step: number | null;
  best_checkpoint_step: number | null;
  sweet_spot_steps: number[];
}

export interface TrainingRunDetail extends TrainingRunSummary {
  raw_config_text: string | null;
  checkpoints: TrainingCheckpoint[];
  warnings: string[];
}

export interface TrainingSyncDiff {
  checkpoints_added: number;
  checkpoints_updated: number;
  samples_added: number;
  samples_updated: number;
  loss_steps_total: number | null;
  loss_updated?: boolean;
  new_samples_need_clip_check: boolean;
  warnings: string[];
}

export interface TrainingSyncResponse {
  run: TrainingRunDetail;
  diff: TrainingSyncDiff;
}
