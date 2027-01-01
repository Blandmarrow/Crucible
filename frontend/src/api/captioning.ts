import client from "./client";
import type { ModelInfo, OllamaModel, Wd14ModelInfo } from "../types";
import type { ProviderOut, VisionProbe } from "./providers";

/** `GET /captioning/models`. `local_models` is filtered to captioners backend-side —
 * the registry's scorers, detectors and embedders never appear here. */
export interface CaptioningModels {
  local_models: ModelInfo[];
  ollama_models: OllamaModel[];
  wd14_models: Wd14ModelInfo[];
  openai_compat_models: ProviderOut[];
}

export type DelimiterMode = "overwrite" | "append" | "prepend";

export const DELIMITER_PRESETS: { label: string; value: string }[] = [
  { label: "Comma", value: "," },
  { label: "Period", value: "." },
  { label: "Space", value: " " },
  { label: "Newline", value: "\n" },
];

export interface CaptionRunParams {
  dataset_id: string;
  image_ids?: string[];
  subfolder?: string;
  caption_match?: "no";
  model: string;
  style: string;
  overwrite: boolean;
  custom_prompt?: string;
  target_width?: number;
  target_height?: number;
  append_tags?: boolean;
  strip_refusals?: boolean;
  strip_thinking?: boolean;
  strip_underscores?: boolean;
  strip_hedges?: boolean;
  dedupe_tags?: boolean;
  save_backup?: boolean;
  rename_on_caption?: boolean;
  min_aesthetic_score?: number;
  exclude_flags?: string[];
  wd14_threshold?: number;
  label?: string;
  delimiter_mode?: DelimiterMode;
  delimiter?: string;
  temperature?: number | null;
  disable_thinking?: boolean;
}

export interface PipelineStep {
  model: string;
  style: string;
  custom_prompt: string;
  // No `overwrite`: a pipeline's scope is the request's `overwrite` below (PM-038).
  append_tags: boolean;
  strip_refusals: boolean;
  strip_thinking?: boolean;
  strip_underscores?: boolean;
  strip_hedges?: boolean;
  dedupe_tags?: boolean;
  wd14_threshold: number;
  target_width?: number | null;
  target_height?: number | null;
  delimiter_mode?: DelimiterMode;
  delimiter?: string;
  temperature?: number | null;
  disable_thinking?: boolean;
}

export interface CaptionPipelineParams {
  dataset_id: string;
  image_ids?: string[];
  subfolder?: string;
  caption_match?: "no";
  steps: PipelineStep[];
  /** False takes only uncaptioned images when step 1 overwrites (`CaptionPipelineRequest`).
   *  Required, unlike the backend's default, so no caller can leave the scope to chance:
   *  the page sends `scope !== "uncaptioned"`, the same as its single-step `/run`. */
  overwrite: boolean;
  // No save_backup / rename_on_caption: a pipeline does not support them yet,
  // and the backend answers 422 to `true` (`CaptionPipelineRequest`).
  min_aesthetic_score?: number;
  exclude_flags?: string[];
  label?: string;
}

/** A caption job's scope, counted (`POST /captioning/preview`) with the same query a
 *  start runs, so the run rail's count is what Run queues. `overwrite` and
 *  `delimiter_mode` decide whether captioned images count, as they do for `/run`. */
export interface CaptionPreviewParams {
  dataset_id: string;
  image_ids?: string[];
  subfolder?: string;
  caption_match?: "no";
  min_aesthetic_score?: number;
  exclude_flags?: string[];
  overwrite: boolean;
  delimiter_mode: DelimiterMode;
}

export interface CaptionPreview {
  /** Every image in the scope, captioned or not. */
  images: number;
  /** The scope's images with an empty caption. */
  uncaptioned: number;
  /** The scope's images whose current caption check answered "no". */
  answered_no: number;
  /** What a start with the same fields would queue. */
  queued: number;
}

/** One model's logprobs-check verdict, as the caption check's panel lists it. */
export interface CheckModel {
  model: string;
  ok: boolean;
  vision_ok: boolean | null;
  thinking: "off" | "on" | null;
  checked_at: string;
  detail: string;
  /** The configuration the check was measured with (docs/dev/analyst/caption-check-panel.md). */
  measured: boolean;
}

/** A provider the caption check may send images to (`GET /captioning/check/options`). */
export interface CheckProvider {
  id: string;
  name: string;
  host: string;
  default_model: string;
  is_remote: boolean;
  is_billed: boolean;
  /** The image's long side as sent. */
  side: number;
  max_image_px: number;
  warning: string | null;
  vision_probe: Record<string, VisionProbe>;
  models: CheckModel[];
}

export interface CheckOptions {
  providers: CheckProvider[];
  /** Providers with Send images off, so an empty list can say why. */
  images_off: number;
}

/** What a check covers beyond the whole dataset. An empty `image_ids` means nothing. */
export interface CaptionCheckScope {
  dataset_id: string;
  image_ids?: string[];
  subfolder?: string | null;
  exclude_flags?: string[];
  min_aesthetic_score?: number | null;
}

export interface CaptionCheckParams extends CaptionCheckScope {
  provider_id: string;
  model: string;
  recheck_all?: boolean;
  /** Only the images whose current answer is "no". Not with `recheck_all`. */
  answered_no?: boolean;
  /** The job's name in the queue; the server makes one when this is empty. */
  label?: string;
}

/** Counts of captioned images in a scope (`POST /captioning/check/preview`). */
export interface CaptionCheckPreview {
  captioned: number;
  /** Unchecked, or checked before the caption or pixels changed. */
  needs_check: number;
  /** Whose current answer is "no". */
  answered_no: number;
}

export type CaptionCheckStart =
  | { job_id: string; total: number }
  | { job_id: null; message: string };

export const captioningApi = {
  models: () =>
    client.get<CaptioningModels>("/captioning/models").then((r) => r.data),
  run: (params: CaptionRunParams) =>
    client.post<{ job_id: string; total: number }>("/captioning/run", params).then((r) => r.data),
  pipeline: (params: CaptionPipelineParams) =>
    client.post<{ job_id: string; total: number }>("/captioning/pipeline", params).then((r) => r.data),
  preview: (params: CaptionPreviewParams) =>
    client.post<CaptionPreview>("/captioning/preview", params).then((r) => r.data),
  unloadModel: (model_id: string) => client.delete(`/captioning/model/${model_id}/unload`),
  checkOptions: () =>
    client.get<CheckOptions>("/captioning/check/options").then((r) => r.data),
  startCheck: (params: CaptionCheckParams) =>
    client.post<CaptionCheckStart>("/captioning/check", params).then((r) => r.data),
  checkPreview: (scope: CaptionCheckScope) =>
    client.post<CaptionCheckPreview>("/captioning/check/preview", scope).then((r) => r.data),
};
