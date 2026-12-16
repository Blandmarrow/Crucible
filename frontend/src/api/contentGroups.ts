import client from "./client";

/** Content groups (M12 batch H): a dataset's images grouped by what they show, from their
 *  stored CLIP vectors. Mirrors `backend/schemas/content_groups.py`; the record is
 *  docs/dev/analyst/content-groups.md. */

export interface ContentTerm {
  term: string;
  /** Its share of the group's captioned images, and of the rest of the dataset's. */
  group: number;
  rest: number;
}

export interface ContentGroup {
  id: string;
  /** 0-based, largest first when grouped; "Group N" is `index + 1`. */
  index: number;
  /** null: the captions gave no name, so the page shows "Group N". */
  name: string | null;
  category: string;
  terms: ContentTerm[];
  /** The size when grouped, which the Typical quarters are cut from. */
  size: number;
  /** Its images still in the dataset now. */
  live_size: number;
  share: number;
  /** Up to 12 images nearest the centre, nearest first, and 12 farthest, farthest first. */
  most_typical: string[];
  least_typical: string[];
}

export interface ContentGrouping {
  id: string;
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
  /** A grouping needs at least this many vectors. */
  min_vectors: number;
  /** null until the dataset is grouped. */
  grouping: ContentGrouping | null;
  changed: { added: number; removed: number; cleared: number } | null;
  groups: ContentGroup[];
}

export interface ContentGroupRef {
  id: string;
  dataset_id: string;
  index: number;
  name: string | null;
}

export type ContentTypical = "most" | "least";

/** A group's name as the page and the gallery chip show it. */
export const contentGroupName = (g: { index: number; name: string | null }) => g.name ?? `Group ${g.index + 1}`;

export const contentGroupsApi = {
  summary: (datasetId: string) =>
    client.get<ContentSummary>("/content-groups/", { params: { dataset_id: datasetId } }).then((r) => r.data),
  /** Groups in the request: a few seconds, longer on a large dataset. */
  regroup: (datasetId: string) =>
    client.post<ContentSummary>("/content-groups/", { dataset_id: datasetId }).then((r) => r.data),
  /** A 404 says a regroup replaced it. */
  group: (groupId: string) =>
    client.get<ContentGroupRef>(`/content-groups/groups/${groupId}`).then((r) => r.data),
};

/** Under `content-groups`, not `images`, so an image job's end does not refetch them. */
export const contentGroupKeys = {
  summary: (datasetId: string) => ["content-groups", datasetId] as const,
  groups: () => ["content-groups", "group"] as const,
  group: (groupId: string) => ["content-groups", "group", groupId] as const,
};
