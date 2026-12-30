export interface ImageListItem {
  id: string;
  dataset_id: string;
  filename: string;
  subfolder: string;
  width: number | null;
  height: number | null;
  file_size_bytes: number | null;
  format: string | null;
  aesthetic_score: number | null;
  blur_score: number | null;
  uniformity_score: number | null;
  watermark_score: number | null;
  color_score: number | null;
  saturation_score: number | null;
  luminance_score: number | null;
  style_similarity_score: number | null;
  /** The pixels were rewritten in place (resize, crop, LUT, upscale, crop-to-
   *  detection, frame re-extraction) after the scores above were measured, so
   *  they and the `quality_flags` derived from them describe an image that no
   *  longer exists. Cleared by a quality run that refreshes every score the
   *  image carries. `ImageDetail` inherits this. */
  scores_stale: boolean;
  dino_layer_scores: Record<string, number> | null;
  quality_flags: Record<string, unknown>;
  /** List endpoint only: whether `GET /images/{id}` has generation metadata to
   *  show. The list never carries the JSON itself — about 55 KB a row on ComfyUI
   *  output (M9 stage 11). `ImageDetail` omits this and has the JSON. */
  has_generation_metadata: boolean;
  caption_text: string;
  captioned_by: string;
  is_auto_named: boolean;
  sort_order: number | null;
  updated_at: string;
  /**
   * List endpoint: the *effective* license (own value coalesced over the
   * dataset default). Detail endpoint: the *raw* stored value, where null
   * means inherited — read `provenance` there for the resolved view.
   */
  license: string | null;
  /** Frame lineage marker — set only on images produced by video extraction, and
   *  cleared when the source video is deleted. The list payload carries the id
   *  alone; timestamps and shot index live on `ImageDetail`. */
  source_video_id: string | null;
  /** Label ids attached to this image — resolved to names and colours through
   *  `useLabels`, since the vocabulary is global and fetched once. Drives the
   *  coloured dots on `ImageCard`. `ImageDetail` inherits this. */
  label_ids: string[];
  /** Compact dataset attribute summary `{axis_key: [value_keys]}` (M13 Phase 3). */
  attr_summary?: Record<string, string[]>;
  /** True when at least one attribute row on this image is stale (pixel or rubric changed). */
  attr_stale?: boolean;
}

export interface ImageAttributeEntry {
  value_key: string;
  source: "manual" | "model";
  confidence: number | null;
  model: string | null;
  stale: boolean;
  stale_reason?: "pixel_edited" | "rubric_changed" | "both" | null;
  updated_at: string;
}

/** A row of `POST /images/by-ids`, the Compare page's read: a list row plus the
 *  two things a comparison across datasets needs that the gallery never shows. */
export interface CompareImage extends ImageListItem {
  /** Which model produced `aesthetic_score`; scores from two models are not on
   *  one scale, so the page names it beside the number. */
  aesthetic_model: string | null;
  dataset_name: string;
}

export interface GenerationMetadata {
  source?: string;
  prompt?: string;
  negative_prompt?: string;
  seed?: number;
  steps?: number;
  cfg_scale?: number;
  sampler?: string;
  model?: string;
  model_hash?: string;
  size?: string;
  vae?: string;
  raw?: string;
  comfyui_workflow?: Record<string, unknown>;
  /** ComfyUI parser version (absent on A1111 and on rows read before v2). */
  parser_version?: number;
  scheduler?: string;
  loras?: { name: string; strength?: number }[];
  /** Parts of the prompt made at run time (an LLM node): not in the file. */
  prompt_runtime?: PromptRuntimePart[];
  negative_prompt_runtime?: PromptRuntimePart[];
  /** Node ids (as strings, matching the UI workflow's top-level node ids) on
   *  the sampler's positive and negative paths. Drives the graph highlight. */
  trace?: { sampler?: string | number; positive?: (string | number)[]; negative?: (string | number)[] };
}

export interface PromptRuntimePart {
  node_id: string | number;
  class_type: string;
  instruction?: string;
}

export interface Detection {
  id: number;
  label: string;
  bbox: [number, number, number, number]; // [x1, y1, x2, y2] normalized 0-1
  score: number | null;
  model: string;
  task: string;
  mask?: string | null;
  detected_at: string;
}

export interface ImageDetail extends Omit<ImageListItem, "has_generation_metadata"> {
  original_filename: string;
  phash: string | null;
  noise_score: number | null;
  nsfw_score: number | null;
  caption_style: string;
  captioned_at: string | null;
  created_at: string;
  generation_metadata?: GenerationMetadata | null;
  has_dino_layer_embeddings: boolean;
  detections: Detection[];
  /** Raw provenance as stored — null/"" means the field is inherited. */
  source_name: string | null;
  source_url: string | null;
  attribution: string | null;
  /** Resolved view; `inherited` lists which fields came from the dataset.
   *  `source_meta` lives here only — it is a scraper's raw payload and was
   *  duplicated at the top level, on a response refetched per arrow-key nav. */
  provenance: ResolvedProvenance | null;
  /** Where in the source video this frame came from. Both survive the video's
   *  deletion — a frame keeps knowing its position even once `source_video_id`
   *  has gone null. */
  source_timestamp_ms: number | null;
  source_shot_index: number | null;
  /** Per-axis detailed attribute assignments (M13 Phase 3). */
  attributes?: Record<string, ImageAttributeEntry[]>;
  /** The caption check's verdict (M12 5b), null until one runs. Stale: the caption was
   *  edited, or the pixels rewritten, since it was made. */
  caption_match_verdict: "yes" | "no" | null;
  caption_match_logodds: number | null;
  caption_match_model: string | null;
  caption_match_at: string | null;
  caption_match_stale: boolean;
}

export interface ResolvedProvenance {
  source_name: string;
  source_url: string;
  license: string;
  attribution: string;
  source_meta: Record<string, unknown> | null;
  inherited: string[];
}

export interface CaptionData {
  image_id: string;
  caption_text: string;
  caption_style: string;
  captioned_by: string;
}

export interface TagStat {
  tag: string;
  count: number;
}
