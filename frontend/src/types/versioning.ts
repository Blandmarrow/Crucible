export interface Branch {
  id: string;
  dataset_id: string;
  name: string;
  head_version_id: string | null;
  head_version_name: string | null;
  created_at: string;
}

export interface Version {
  id: string;
  dataset_id: string;
  branch_id: string | null;
  parent_id: string | null;
  name: string | null;
  description: string;
  image_count: number;
  created_at: string;
  source: "manual" | "pre_restore" | "branch_init" | "analyst_action" | "analyst_plan" | "reflag";
  is_pinned: boolean;
}

export interface DiffImageEntry {
  image_id: string | null;
  filename: string;
  subfolder: string;
  caption: string;
}

/** Heavy JSON fields (generation_metadata, dino_layer_scores) arrive as a
 *  compact `{ changed: true }` marker instead of full from/to values. */
export type FieldChange = { from: unknown; to: unknown } | { changed: true };

export interface ModifiedImageDiff {
  image_id: string | null;
  filename: string;
  subfolder: string;
  changes: Record<string, FieldChange>;
}

export interface VersionDiff {
  added: DiffImageEntry[];
  removed: DiffImageEntry[];
  modified: ModifiedImageDiff[];
  unchanged_count: number;
  summary: { added: number; removed: number; modified: number; unchanged: number };
}
