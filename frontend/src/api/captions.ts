import client from "./client";
import type { CaptionData, TagStat } from "../types";

export interface BulkEditRequest {
  operation: "prepend" | "append" | "remove" | "find_replace" | "clear";
  /** Ignored by "clear". */
  text: string;
  replacement?: string;
  use_regex?: boolean;
  /** Literal whole words, case-sensitive, for "remove" and "find_replace"; ignored with
   *  `use_regex`. A deletion is tidied (empty comma segments go). */
  whole_word?: boolean;
  image_ids?: string[];
  quality_flags?: string[];
  subfolder?: string;
}

export interface BulkEditResponse {
  affected: number;
  skipped: number;
}

export const captionsApi = {
  get: (imageId: string) => client.get<CaptionData>(`/captions/image/${imageId}`).then((r) => r.data),
  update: (imageId: string, data: { caption_text: string; caption_style?: string }) =>
    client.put<CaptionData>(`/captions/image/${imageId}`, data).then((r) => r.data),
  tagStats: (dataset_id: string, subfolder?: string) =>
    client.get<TagStat[]>(`/captions/dataset/${dataset_id}/tag-stats`, { params: { subfolder } }).then((r) => r.data),
  findReplace: (
    dataset_id: string,
    find: string,
    replace: string,
    use_regex = false,
    image_ids?: string[],
  ) =>
    client
      .post<{ updated: number }>(`/captions/dataset/${dataset_id}/find-replace`, {
        find,
        replace,
        use_regex,
        image_ids,
      })
      .then((r) => r.data),
  bulkEdit: (dataset_id: string, req: BulkEditRequest) =>
    client
      .post<BulkEditResponse>(`/captions/dataset/${dataset_id}/bulk-edit`, req)
      .then((r) => r.data),
};
