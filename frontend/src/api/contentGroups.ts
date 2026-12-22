import client from "./client";

/** Content groups (M12 batch H, Decision 22): automatic k-means and user-chosen custom groups
 *  over stored CLIP vectors. Mirrors `backend/schemas/content_groups.py`; the record is
 *  docs/dev/analyst/content-groups.md. */

export type ContentStrictness = "off" | "loose" | "balanced" | "strict";
export type ContentGroupKind = "auto" | "custom" | "other";
export type ContentGroupingMode = "auto" | "custom";
export type ExampleState = "ok" | "no_vector" | "missing";
export type ContentSort = "most" | "least" | "gallery";

export interface ContentTerm {
  term: string;
  /** Its share of the group's captioned images, and of the rest of the dataset's. */
  group: number;
  rest: number;
}

export interface CustomGroupSpec {
  name: string;
  phrases: string[];
  exclude_phrases?: string[];
  example_image_ids: string[];
  enabled?: boolean;
}

export interface ContentCustomConfig {
  dataset_id: string;
  groups: CustomGroupSpec[];
  strictness: ContentStrictness;
  independent: boolean;
  example_states: Record<string, ExampleState>;
  updated_at: string | null;
}

export interface ContentCandidate {
  id: string;
  filename: string;
  subfolder: string;
  has_vector: boolean;
}

export interface ContentCandidatesPage {
  items: ContentCandidate[];
  total: number;
}

export interface ContentGroup {
  id: string;
  /** 0-based: largest first for auto; user order with Other pinned last for custom. */
  index: number;
  kind: ContentGroupKind;
  /** null: auto captions gave no name, so the page shows "Group N". */
  name: string | null;
  category: string;
  terms: ContentTerm[];
  /** Custom mode: match phrases, exclude phrases, and valid example image IDs used when grouped. */
  phrases: string[];
  exclude_phrases: string[];
  example_image_ids: string[];
  /** The size when grouped, which the Typical quarters are cut from. */
  size: number;
  /** Its images still in the dataset now. */
  live_size: number;
  share: number;
  /** Up to 12 images nearest the centre (or clearest Other), and 12 farthest. */
  most_typical: string[];
  least_typical: string[];
}

export interface ContentGrouping {
  id: string;
  mode: ContentGroupingMode;
  strictness: ContentStrictness | null;
  independent: boolean;
  k: number;
  image_total: number;
  vector_count: number;
  seconds: number;
  created_at: string;
}

export interface ContentSummary {
  dataset_id: string;
  image_total: number;
  with_vector: number;
  /** Minimum vectors for Auto (30) and Custom (1). */
  min_vectors: number;
  min_custom_vectors: number;
  has_custom_config: boolean;
  clip_text_available: boolean;
  /** null until the dataset is grouped. */
  grouping: ContentGrouping | null;
  changed: { added: number; removed: number; cleared: number } | null;
  groups: ContentGroup[];
  /** Unique live images in the active grouping (de-duplicated in independent mode). */
  live_grouped: number;
}


export type ContentTypical = "most" | "least";

/** A group's name as the page and the gallery chip show it. */
export const contentGroupName = (g: { index: number; name: string | null }) => g.name ?? `Group ${g.index + 1}`;

export const STRICTNESS_LABELS: Record<ContentStrictness, string> = {
  off: "Off",
  loose: "Loose",
  balanced: "Balanced",
  strict: "Strict",
};

export const contentGroupsApi = {
  summary: (datasetId: string, opts?: { includeExamples?: boolean }) =>
    client.get<ContentSummary>("/content-groups/", {
      params: {
        dataset_id: datasetId,
        ...(opts?.includeExamples === false ? { include_examples: false } : {}),
      },
    }).then((r) => r.data),
  /** Auto-group in the request: a few seconds, longer on a large dataset. */
  regroup: (datasetId: string) =>
    client.post<ContentSummary>("/content-groups/", { dataset_id: datasetId }).then((r) => r.data),
  clear: (datasetId: string, opts?: { clearSaved?: boolean }) =>
    client.delete<ContentSummary>("/content-groups/", {
      params: {
        dataset_id: datasetId,
        ...(opts?.clearSaved ? { clear_saved: true } : {}),
      },
    }).then((r) => r.data),
  getCustomConfig: (datasetId: string) =>
    client.get<ContentCustomConfig>("/content-groups/custom", { params: { dataset_id: datasetId } }).then((r) => r.data),
  saveCustomConfig: (body: { dataset_id: string; groups: CustomGroupSpec[]; strictness?: ContentStrictness; independent?: boolean }) =>
    client.put<ContentCustomConfig>("/content-groups/custom", body).then((r) => r.data),
  regroupCustom: (body: { dataset_id: string; groups?: CustomGroupSpec[]; strictness?: ContentStrictness; independent?: boolean }) =>
    client.post<ContentSummary>("/content-groups/custom", body).then((r) => r.data),
  candidates: (params: {
    dataset_id: string;
    search?: string;
    subfolder?: string;
    vectors_only?: boolean;
    offset?: number;
    limit?: number;
  }) =>
    client.get<ContentCandidatesPage>("/content-groups/candidates", { params }).then((r) => r.data),
};

/** Under `content-groups`, not `images`, so an image job's end does not refetch them.
 *  Both keys start with `["content-groups", datasetId]`, so `DATASET_CONTENT_SCOPE`
 *  invalidates `summary` and `customConfig` together. */
export const contentGroupKeys = {
  summary: (datasetId: string) => ["content-groups", datasetId] as const,
  summaryLite: (datasetId: string) => ["content-groups", datasetId, "lite"] as const,
  customConfig: (datasetId: string) => ["content-groups", datasetId, "custom"] as const,
};
