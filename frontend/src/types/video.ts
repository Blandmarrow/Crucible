/** A source video. Videos are not Images: separate table, separate folder
 *  (`{dataset}/videos/`), separate stats. Frames extracted from a video become
 *  ordinary Image rows. */
export interface Video {
  id: string;
  dataset_id: string;
  filename: string;
  original_filename: string;
  width: number | null;
  height: number | null;
  file_size_bytes: number | null;
  /** null when the container header carried no trustworthy frame count —
   *  render "unknown", never 0. */
  duration_ms: number | null;
  fps: number | null;
  /** Raw FOURCC as stored; `codec_label` is the display form. */
  codec: string | null;
  codec_label: string;
  has_poster: boolean;
  created_at: string;
  updated_at: string;
  /** Decode fixups replayed by frame extraction. All-null crop means no crop. */
  crop_x: number | null;
  crop_y: number | null;
  crop_w: number | null;
  crop_h: number | null;
  deinterlace: string;
  trim_start_ms: number;
  trim_end_ms: number;
  /** Raw provenance: null/"" means inherited from the dataset. */
  source_name: string | null;
  source_url: string | null;
  license: string | null;
  attribution: string | null;
  provenance: Record<string, unknown> | null;
}

/** `Video.crop_*` column order, in *frame* coordinates. The backend snaps to even
 *  numbers and treats a full-frame rect as no crop at all, so the value stored is
 *  not necessarily the value sent — re-read the Video row after an extract. */
export interface CropRect {
  x: number;
  y: number;
  w: number;
  h: number;
}

/** What the extraction backend can actually do, from the probe response.
 *  `shot_detection: false` means frames get sampled at fixed intervals;
 *  `deinterlace: false` means the filter is unavailable, not merely off. */
export interface ExtractCapabilities {
  shot_detection?: boolean;
  deinterlace?: boolean;
  scenedetect_version?: string;
  ffmpeg_version?: string;
}

export interface VideoProbeRequest {
  samples?: number;
  trim_start_ms?: number;
  trim_end_ms?: number;
  max_edge?: number;
}

export interface VideoProbeSample {
  timestamp_ms: number;
  /** A `data:image/jpeg;base64,…` URL — never a path; there is no endpoint that
   *  would serve a temp preview file. */
  data_url: string;
}

export interface VideoProbeResult {
  samples: VideoProbeSample[];
  /** null means no matte was found, which is different from "not looked for". */
  crop: CropRect | null;
  crop_confidence: number;
  interlace: boolean;
  /** Detected, not corrected — only bwdif ships. */
  telecine: boolean;
  /** "unknown" means the container will not seek, so the samples are head-only
   *  and the tail trim is unavailable. */
  duration_source: "header" | "measured" | "unknown";
  duration_ms: number | null;
  width: number | null;
  height: number | null;
  fps: number | null;
  samples_failed: number;
  truncated: boolean;
  warnings: string[];
  capabilities: ExtractCapabilities;
}

export interface VideoExtractRequest {
  video_ids: string[];
  crop?: CropRect | null;
  /** Not redundant with `crop: null` — that means "leave the stored rect alone",
   *  this means "the user cleared it". */
  clear_crop?: boolean;
  deinterlace?: "" | "bwdif" | null;
  trim_start_ms?: number | null;
  /** Milliseconds cut off the *tail*, not an end position. */
  trim_end_ms?: number | null;
  sensitivity?: number;
  min_shot_ms?: number;
  detector_frame_skip?: number;
  max_shots?: number;
  frames_per_shot?: number;
  pick?: "sharpest" | "middle";
  candidates?: number;
  long_edge?: number;
  mode?: "add" | "new_subfolder" | "replace";
  subfolder?: string | null;
  label?: string | null;
}

export interface VideoExtractJob {
  video_id: string;
  filename: string;
  job_id: string;
  subfolder: string;
}

export interface VideoExtractResult {
  jobs: VideoExtractJob[];
  /** Videos already covered by a pending or running extraction. Named rather
   *  than silently folded in; the rest of the batch still enqueues. */
  skipped: { video_id: string; filename: string; reason: string }[];
}

/** Pass 2: re-cut already-extracted frames from their source video at full
 *  resolution. Exactly one scope — `image_ids` for a gallery selection, or
 *  `video_id` (optionally narrowed by `subfolder`) for a whole triage batch. */
export interface VideoReextractRequest {
  image_ids?: string[];
  video_id?: string;
  subfolder?: string;
  /** PNG is a lossless capture and changes the file extension; the stem, the
   *  thumbnail and the .txt sidecar all stay where they are. */
  format?: "jpeg" | "png";
  /** Omitted = native resolution, which is the point of pass 2. */
  max_long_edge?: number | null;
  label?: string | null;
}

export interface VideoReextractGroup {
  video_id: string;
  filename: string;
  frames: number;
  /** null on the preview endpoint, which resolves without writing anything. */
  job_id: string | null;
}

export interface VideoReextractResult {
  groups: VideoReextractGroup[];
  /** Every frame the run will not touch, with a reason a user can act on. */
  skipped: { image_id: string; filename: string; reason: string }[];
  eligible: number;
  total: number;
}

export interface VideoFramesGroup {
  /** "" is the dataset root — a real group, never "no subfolder". */
  subfolder: string;
  count: number;
  last_extracted_at: string | null;
}

export interface VideoFramesSummary {
  total: number;
  groups: VideoFramesGroup[];
}
