import client from "./client";
import type { Dataset, DatasetStats, SubfolderInfo, SubfolderRepathResult, TagCooccurrence } from "../types";

export interface ScoreValues {
  aesthetic_score: number[];
  blur_score: number[];
  noise_score: number[];
  uniformity_score: number[];
  watermark_score: number[];
  color_score: number[];
  saturation_score: number[];
  luminance_score: number[];
  style_similarity_score: number[];
  megapixels: number[];
  file_size_mb: number[];
  caption_words: number[];
  caption_tokens: number[];
}

/** One distinct effective license in a dataset; `license: ""` = none recorded. */
export interface LicenseUsage {
  license: string;
  count: number;
}

/** The four dataset-level provenance defaults; "" means unset. */
export interface DatasetProvenance {
  source_name: string;
  source_url: string;
  license: string;
  attribution: string;
}

/** The analyst's goal fields (M12). `target_resolution: null` or
 *  `caption_token_limit: null` clears it on update; leaving the key out leaves it unchanged. */
export interface DatasetGoal {
  goal: string;
  target_resolution: number | null;
  caption_token_limit?: number | null;
}

export const datasetsApi = {
  list: () => client.get<Dataset[]>("/datasets/").then((r) => r.data),
  get: (id: string) => client.get<Dataset>(`/datasets/${id}`).then((r) => r.data),
  create: (
    name: string, description = "", category = "", provenance?: DatasetProvenance, goal?: DatasetGoal,
  ) =>
    client.post<Dataset>("/datasets/", { name, description, category, ...provenance, ...goal }).then((r) => r.data),
  update: (
    id: string,
    // Provenance fields: omit to leave unchanged, "" to clear the default.
    data: { name?: string; description?: string; category?: string }
      & Partial<DatasetProvenance> & Partial<DatasetGoal>,
  ) => client.patch<Dataset>(`/datasets/${id}`, data).then((r) => r.data),
  delete: (id: string) => client.delete(`/datasets/${id}`),
  // includeVideos is opt-in for the same reason as importFolder's: the footage
  // dwarfs the images beside it. The backend 400s it alongside a
  // sourceVersionId — snapshots never capture videos.
  duplicate: (id: string, newName: string, sourceVersionId?: string, includeVideos = false) =>
    client
      .post<{ job_id: string }>(`/datasets/${id}/duplicate`, {
        new_name: newName,
        source_version_id: sourceVersionId ?? null,
        include_videos: includeVideos,
      })
      .then((r) => r.data),
  // include_videos is opt-in: a video is orders of magnitude larger than the
  // images beside it, so a mixed folder must not silently pull gigabytes in.
  // Videos land flat in videos/, ignoring subfolder and preserve_structure.
  importFolder: (
    id: string, folder_path: string, subfolder = "", preserve_structure = false,
    import_captions = true, provenance?: DatasetProvenance, include_videos = false,
  ) =>
    client.post<{ job_id: string }>(`/datasets/${id}/import`, {
      folder_path, subfolder, preserve_structure, import_captions, include_videos, ...provenance,
    }).then((r) => r.data),
  rescan: (id: string, import_captions = true) =>
    client.post<{ job_id: string }>(`/datasets/${id}/rescan`, { import_captions }).then((r) => r.data),
  importCaptions: (id: string, folder_path: string) =>
    client.post<{ job_id: string }>(`/datasets/${id}/import-captions`, { folder_path }).then((r) => r.data),
  subfolders: (id: string) =>
    client.get<SubfolderInfo[]>(`/datasets/${id}/subfolders`).then((r) => r.data),
  createSubfolder: (id: string, path: string) =>
    client.post<SubfolderInfo>(`/datasets/${id}/subfolders`, { path }).then((r) => r.data),
  /** Rename (`a/b` -> `a/c`) or re-nest (`a` -> `b/a`) a subfolder with its subtree.
   *  `newPath` is a whole path; the top level is `"<basename>"`, never `""`. */
  repathSubfolder: (id: string, path: string, newPath: string) =>
    client.patch<SubfolderRepathResult>(`/datasets/${id}/subfolders`, { path, new_path: newPath }).then((r) => r.data),
  deleteSubfolder: (id: string, path: string) =>
    client.delete(`/datasets/${id}/subfolders`, { params: { path } }).then((r) => r.data),
  refreshStats: (id: string) => client.post(`/datasets/${id}/refresh-stats`),
  stats: (id: string, subfolder?: string) =>
    client.get<DatasetStats>(`/datasets/${id}/stats`, { params: { subfolder } }).then((r) => r.data),
  /** Distinct effective licenses in the dataset — the source of the pickers'
   *  free-text options (see hooks/useCustomLicenses). */
  licensesInUse: (id: string) =>
    client.get<LicenseUsage[]>(`/datasets/${id}/licenses-in-use`).then((r) => r.data),
  tagCooccurrence: (id: string, limit = 15, subfolder?: string) =>
    client.get<TagCooccurrence>(`/datasets/${id}/tag-cooccurrence`, { params: { limit, subfolder } }).then((r) => r.data),
  scoreValues: (id: string, subfolder?: string) =>
    client.get<ScoreValues>(`/datasets/${id}/score-values`, { params: { subfolder } }).then((r) => r.data),
};
