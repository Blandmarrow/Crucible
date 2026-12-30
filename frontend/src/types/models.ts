/** An entry of the backend model registry (`model_manager.list_models()`).
 *
 * `description` is authored beside the loader and rendered verbatim by the
 * pickers — never restate a model's blurb in frontend copy, which is how
 * JoyCaption came to be described as Google's and gated. `kind` is the model's
 * primary role; `GET /captioning/models` already filters to `"caption"`, so a
 * consumer of that endpoint sees nothing else. */
export interface ModelInfo {
  id: string;
  name: string;
  vram_mb: number;
  loaded: boolean;
  kind: "caption" | "score" | "detect" | "embed";
  description: string;
}

/** A WD14 tagger variant (`wd14_tagger.list_wd14_models()`). Arrives in its own
 * array, so — unlike ModelInfo — it carries no `kind`: every entry is a
 * captioner by construction. */
export interface Wd14ModelInfo {
  id: string;
  name: string;
  ram_mb: number;
  description: string;
}

export interface OllamaModel {
  id: string;
  name: string;
  size_mb: number;
}

/** The four ways the detail page's "Other captions" section ranks a dataset's other captions. */
export type SimilarCaptionsBy = "tags" | "objects" | "clip" | "recent";

export interface SimilarCaptionItem {
  id: string;
  filename: string;
  subfolder: string;
  updated_at: string;
  /** When the caption was last written; null if never recorded. */
  captioned_at: string | null;
  caption_text: string;
  score: number;
  /** Terms shared with the query image, as spelled here. Empty for clip and recent. */
  shared: string[];
}

export interface SimilarCaptionsOut {
  by: SimilarCaptionsBy;
  available: boolean;
  reason: string | null;
  items: SimilarCaptionItem[];
}
