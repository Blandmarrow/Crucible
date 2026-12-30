export interface Dataset {
  id: string;
  name: string;
  description: string;
  category: string;
  folder_path: string;
  created_at: string;
  updated_at: string;
  image_count: number;
  captioned_count: number;
  total_size_bytes: number;
  /** Videos are counted apart from image_count/total_size_bytes — a video is
   *  orders of magnitude larger than the frames it yields. */
  video_count: number;
  video_size_bytes: number;
  preview_image_ids: string[];
  current_branch_id: string | null;
  /** Provenance defaults inherited by images whose own field is unset. */
  source_name: string;
  source_url: string;
  license: string;
  attribution: string;
  /** What the dataset is for (M12); "" means no goal set. */
  goal: string;
  /** The short side the dataset trains at; null means the health report's default. */
  target_resolution: number | null;
  /** The most caption tokens the model reads; null means CLIP's 77. */
  caption_token_limit: number | null;
  /** The last health report's severity counts, for the card badge; null until one
   *  has been built. Can lag until the Health page is next opened. */
  health_summary: HealthSummaryStored | null;
}

export interface HealthSummaryStored {
  error: number;
  warn: number;
  info: number;
  computed_at: string;
}

export interface DatasetStats {
  id: string;
  name: string;
  image_count: number;
  captioned_count: number;
  caption_coverage_pct: number;
  total_size_bytes: number;
  total_size_mb: number;
  avg_width: number | null;
  avg_height: number | null;
  aspect_ratio_distribution: Record<string, number>;
  format_distribution: Record<string, number>;
  score_distribution: Record<string, number>;
  blur_distribution: Record<string, number>;
  noise_distribution: Record<string, number>;
  uniformity_distribution: Record<string, number>;
  watermark_distribution: Record<string, number>;
  color_distribution: Record<string, number>;
  saturation_distribution: Record<string, number>;
  luminance_distribution: Record<string, number>;
  megapixel_distribution: Record<string, number>;
  file_size_distribution: Record<string, number>;
  file_size_summary: Record<string, number>;
  aspect_ratio_fine: Record<string, number>;
  caption_length_distribution: Record<string, number>;
  caption_token_distribution: Record<string, number>;
  /** The token histogram's lower edges; the last is the dataset's caption token limit. */
  caption_token_edges: number[];
  style_similarity_distribution: Record<string, number>;
  quality_flag_counts: Record<string, number>;
  score_coverage: Record<string, number>;
  /** Score column -> mean of its scored images; a column nothing scored is absent. */
  score_means?: Record<string, number>;
  /** Effective license id -> count; "" = no license recorded at either level. */
  license_breakdown: Record<string, number>;
}

export interface TagCooccurrence {
  tags: string[];
  matrix: number[][];
}

export interface SubfolderInfo {
  path: string;
  image_count: number;
}

/** Result of `PATCH /datasets/{id}/subfolders` — a rename or a re-nest, both being
 *  a subtree prefix rewrite. `previous_path` is what the caller re-points its
 *  path-keyed state (active subfolder, expanded set) from. */
export interface SubfolderRepathResult {
  path: string;
  previous_path: string;
  images_updated: number;
}
