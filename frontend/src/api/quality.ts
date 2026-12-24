import client from "./client";
import type { DeleteResult } from "./images";

export interface DuplicateImage {
  id: string;
  filename: string;
  aesthetic_score: number | null;
  /** Which model produced `aesthetic_score`: "laion" | "v2_5" (or a future
   *  `head:{uuid}`). Non-null exactly when the score is. Two markers inside one
   *  group mean two non-comparable scales, and *Keep best* — which deletes —
   *  must refuse rather than rank across them. */
  aesthetic_model: string | null;
  updated_at: string;
  created_at: string;
  /** True for the one image in the group the scan kept — the group's first
   *  member, and the only one no default action deletes. */
  kept: boolean;
  /** Frame lineage, annotated by `get_duplicates` rather than by the scan.
   *  Frames from one video (held cels, recycled footage, a locked-off shot) land
   *  inside the pHash threshold legitimately, so a group where every member
   *  shares one non-null `source_video_id` deserves saying out loud before
   *  anything is deleted. Null on any image that did not come from a video, and
   *  `source_video_id` also goes null when the source video is deleted. */
  source_video_id: string | null;
  source_timestamp_ms: number | null;
  source_shot_index: number | null;
  /** Resolved filename of `source_video_id`; null when the id is null or the
   *  video row is gone. */
  source_video_name: string | null;
}

export type DuplicateGroup = DuplicateImage[];

/** What produced the style scores currently stored in a dataset.
 *
 *  One per dataset, overwritten by every successful run — so it describes the
 *  values in `style_similarity_score` right now, not a history. Null on a dataset
 *  scored before run tracking existed, and on a clone (`duplicate_dataset` does
 *  not carry it, because the reference ids would point at the source dataset's
 *  images). */
export interface StyleRunDescriptor {
  /** "clip" | "dino" | "combined" | "dino_all_layers" | "combined_all_layers" —
   *  read through `styleModeLabel`, which renders an unknown value verbatim. */
  embedding_type: string;
  dino_layer: number | null;
  /** The blend a `combined` / `combined_all_layers` run used. Null on a mode that
   *  does not blend — and also on a `combined` run predating the columns, which
   *  `embedding_type` is what distinguishes. Recorded per run because the shipped
   *  weights have moved (0.38/0.62 → 0.30/0.70) and two scores are only comparable
   *  when they were blended the same way. */
  clip_weight: number | null;
  dino_weight: number | null;
  /** The references the run actually used — those with vectors at run time; a
   *  requested reference with none was dropped from the mean and is not listed.
   *  Capped at 64 server-side; `reference_count` is the true number. Deliberately
   *  not kept in sync with `images`, so an id here may no longer resolve. */
  reference_image_ids: string[];
  reference_count: number;
  external_reference_count: number;
  scored_count: number;
  skipped_count: number;
  /** Non-null when the run covered a selection rather than the whole dataset, in
   *  which case the rest of the dataset still carries scores from an earlier run
   *  this descriptor does not describe. */
  scoped_image_count: number | null;
  updated_at: string | null;
}

/** What `POST /quality/style-similarity` answers. `skipped` counts candidates
 *  with no vectors for the mode; `cleared` is how many of those lost a style
 *  score from an earlier run, so no stale score sits among this run's.
 *  `references_skipped` counts requested references with no vectors, left out
 *  of the mean. */
export interface StyleRunResult {
  updated: number;
  skipped: number;
  cleared?: number;
  references_skipped?: number;
}

/** The dataset's style-score distribution — what makes one raw cosine readable.
 *
 *  `quantiles` holds 21 breakpoints, every 5th percentile, ascending, with q0 and
 *  q100 exactly min and max. It is empty when nothing is scored, and may repeat
 *  values when fewer images are scored than there are breakpoints; `percentileOf`
 *  handles both. Dataset-wide and never subfolder-scoped, so one image reads the
 *  same in every pane. */
export interface StyleDistribution {
  scored: number;
  total: number;
  quantiles: number[];
  quantile_step: number;
  run: StyleRunDescriptor | null;
}

/** One entry of `GET /quality/models` — a model `POST /quality/score` can load.
 *
 *  The shape `model_manager.list_models()` returns, filtered to the four scoring
 *  ids server-side. `vram_mb` is the loader's own figure, so the button can name
 *  what it will free before freeing it. */
export interface ScoringModel {
  id: string;
  name: string;
  vram_mb: number;
  kind: string;
  description: string;
  loaded: boolean;
}

/** Per-column embedding counts within a scope. Each is the number of images whose
 *  column is non-NULL, so `clip < total` means a partial run: a scoped style run
 *  over the covered images is still legitimate, and the response reports `skipped`. */
export interface EmbeddingCoverage {
  total: number;
  clip: number;
  dino: number;
  dino_layers: number;
}

export type ReflagCheckKey = "blur" | "noise" | "uniformity" | "watermark" | "nsfw";

export interface ReflagCheckPreview {
  check: ReflagCheckKey;
  finding_id: string;
  label: string;
  flag_key: string;
  setting_key: string;
  current_threshold: number;
  recorded_min: number | null;
  recorded_max: number | null;
  has_legacy: boolean;
  eligible_count: number;
  outdated_count: number;
  before_count: number;
  after_count: number;
  changed_count: number;
  before_outside_rejects: number;
  after_outside_rejects: number;
  skipped_stale_count: number;
}

export interface ReflagPreview {
  dataset_id: string;
  versioning_mode: "off" | "manual" | "auto";
  can_snapshot: boolean;
  default_take_snapshot: boolean;
  checks: ReflagCheckPreview[];
  total_images_to_update: number;
  total_images_changing_flags: number;
  skipped_stale_count: number;
  refusals: string[];
}

export interface ReflagRequest {
  dataset_id: string;
  checks?: ReflagCheckKey[];
  expected_thresholds?: Record<string, number>;
  take_snapshot?: boolean;
}

export interface ReflagResult {
  dataset_id: string;
  job_id: string | null;
  snapshot_taken: boolean;
  version_id: string | null;
  version_name: string | null;
  updated_images: number;
  changed_images: number;
  skipped_stale_count: number;
  per_check: Record<string, { before: number; after: number; changed: number }>;
}

export const qualityApi = {
  score: (params: {
    dataset_id: string;
    subfolder?: string;
    image_ids?: string[];
    run_aesthetic: boolean;
    /** Which model writes `aesthetic_score`. Omitted = "laion", matching the
     *  server default; an unknown value is a 422. */
    aesthetic_model?: "laion" | "v2_5";
    /** Re-score only rows a *different* model already scored. Never-scored rows
     *  are excluded — plain scoring covers those. */
    only_mismatched?: boolean;
    /** Each check visits only rows missing its own output or marked stale — the
     *  resume path after a stopped run. Cannot be combined with `only_mismatched`
     *  (a 422). */
    only_unscored?: boolean;
    run_technical: boolean;
    run_watermark?: boolean;
    run_embeddings?: boolean;
    run_dino?: boolean;
    run_dino_layers?: boolean;
    run_nsfw?: boolean;
    label?: string;
  }) =>
    // `job_id` is null with a `message` when the scope matched no images — the
    // ordinary answer for a re-score offer whose mismatch count raced to zero,
    // not an error.
    client
      .post<{ job_id: string | null; total?: number; message?: string }>("/quality/score", params)
      .then((r) => r.data),

  /** Per-model aesthetic coverage within one subfolder scope. `by_model` sums to
   *  `scored`: every stored score carries a marker. */
  aestheticCoverage: (dataset_id: string, subfolder?: string) =>
    client
      .get<{ scored: number; unscored: number; by_model: Record<string, number> }>(
        `/quality/aesthetic-coverage/${dataset_id}`,
        { params: subfolder ? { subfolder } : undefined },
      )
      .then((r) => r.data),

  /** Groups are led by the image the scan kept (`kept: true`); the rest are the
   *  removable copies, in `created_at` order. See `get_duplicates`. */
  duplicates: (dataset_id: string) =>
    client
      .get<{ groups: DuplicateGroup[] }>(`/quality/duplicates/${dataset_id}`)
      .then((r) => r.data),

  resolveDuplicates: (keep_ids: string[], delete_ids: string[]) =>
    client
      .post<DeleteResult>("/quality/duplicates/resolve", { keep_ids, delete_ids })
      .then((r) => r.data),

  embedReferences: (files: File[]) => {
    const form = new FormData();
    files.forEach((f) => form.append("files", f));
    return client
      .post<{ embeddings: string[] }>("/quality/embed-references", form, {
        headers: { "Content-Type": "multipart/form-data" },
      })
      .then((r) => r.data);
  },

  styleSimilarity: (params: {
    dataset_id: string;
    image_ids?: string[];
    reference_image_ids: string[];
    reference_embeddings?: string[];
    embedding_type?: "clip" | "dino" | "combined" | "dino_all_layers" | "combined_all_layers";
    dino_layer?: number;
  }) =>
    client.post<StyleRunResult>("/quality/style-similarity", params).then((r) => r.data),

  /** The four models scoring can load, each with a `loaded` flag. Global, not
   *  dataset-scoped — VRAM residency is a property of the process. */
  listModels: () => client.get<ScoringModel[]>("/quality/models").then((r) => r.data),

  /** Free every resident scoring model, and nothing else — a captioning or
   *  detection model loaded for other work survives. `freed_mb` sums the
   *  `vram_mb` of what was resident when the call arrived and actually left;
   *  a model something still holds a lease on stays and is named in `in_use`. */
  unloadModels: () =>
    client
      .post<{ unloaded: string[]; freed_mb: number; in_use: string[] }>("/quality/models/unload")
      .then((r) => r.data),

  /** The dataset's style-score distribution plus its run descriptor. An unknown
   *  dataset returns an empty payload rather than 404 — the caller is a gallery
   *  card, not a navigation. */
  styleDistribution: (dataset_id: string) =>
    client.get<StyleDistribution>(`/quality/style-similarity/${dataset_id}`).then((r) => r.data),

  /** How many images carry each embedding a style run needs, in the Score page's
   *  subfolder scope. Style similarity is the one workflow whose prerequisite is
   *  another run, and every mode 400s when its column is empty — this is what lets
   *  the page say so before the button is pressed. Deliberately not folded into
   *  `styleDistribution`, which is on the gallery render path. */
  embeddingCoverage: (dataset_id: string, subfolder?: string) =>
    client
      .get<EmbeddingCoverage>(`/quality/embedding-coverage/${dataset_id}`, {
        params: subfolder !== undefined ? { subfolder } : undefined,
      })
      .then((r) => r.data),

  /** Preview before/after counts for re-flagging one dataset from stored scores. */
  previewReflag: (dataset_id: string, checks?: ReflagCheckKey[]) => {
    const sp = new URLSearchParams();
    sp.set("dataset_id", dataset_id);
    if (checks) {
      for (const c of checks) sp.append("checks", c);
    }
    return client.get<ReflagPreview>(`/quality/reflag/preview?${sp.toString()}`).then((r) => r.data);
  },

  /** Re-flag one dataset from stored scores without running any models. */
  reflag: (body: ReflagRequest) =>
    client.post<ReflagResult>("/quality/reflag", body).then((r) => r.data),
};
