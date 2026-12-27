import type { QueryClient } from "@tanstack/react-query";
import type { ImageFilterParams } from "../api/images";

/**
 * "How many images match these filters" — one cache entry, shared by the gallery's
 * pagination total and the detail view's live total.
 *
 * Two properties make the sharing work, and both are load-bearing:
 *
 * - It stays **nested under the `["images", datasetId]` prefix** every image writer
 *   already invalidates (TanStack matches by prefix), including TopBar's per-row
 *   live invalidation while a `comfy_generate` run fills the dataset. That is what
 *   makes the detail view's total climb without watching a single job. A sibling
 *   key like `["images-count", …]` would go stale behind the user's back.
 * - The filters go in as **one plain object**, not a hand-spread list of values.
 *   `hashKey` sorts a plain object's keys and drops `undefined` props, so the
 *   gallery's live `ImageFilterParams` memo and the JSON-round-tripped copy in
 *   `utils/galleryNav.ts` (where the `undefined` keys are simply gone) hash
 *   identically — the same property the boundary prefetches already rely on.
 *
 * No collision with the list key: that one's third element is the page *number*,
 * and the only `setQueryData` on it addresses the full list key.
 */
export function imagesCountKey(datasetId: string | undefined, filters: ImageFilterParams) {
  return ["images", datasetId, "count", filters];
}

/**
 * Every query whose data depends on effective source/license provenance.
 *
 * Provenance resolves at read time (image value over dataset default), so a
 * single write can change what several unrelated views show — and split view
 * means those views are often mounted at the same time. Editing a dataset's
 * default license changes the effective license of every non-overriding image,
 * which changes the gallery badges, the Stats license breakdown *and* the Export
 * page's preview counts.
 *
 * Any new provenance writer calls this instead of listing keys inline; a writer
 * that lists its own keys is how the Export preview came to sit on stale license
 * counts after a dataset rename.
 */
const PROVENANCE_SCOPE = [
  ["datasets"],
  ["dataset"],
  ["images"],
  ["image"],
  ["dataset-stats"],
  ["export-preview"],
  ["bucket-images"],
  // The free-text licenses the pickers offer (hooks/useCustomLicenses) are the
  // set of values in use, so a provenance write can add one — and the point of
  // typing a custom license is to filter/apply it immediately afterwards.
  ["licenses-in-use"],
  // The health report's "no licence recorded" finding counts effective licenses.
  ["dataset-health"],
] as const;

export function invalidateProvenanceScope(qc: QueryClient) {
  for (const key of PROVENANCE_SCOPE) {
    qc.invalidateQueries({ queryKey: key });
  }
}

/**
 * Every dataset-scoped query whose data is derived from the image rows.
 *
 * Adding *or* removing rows moves all of them together: the dataset card and
 * header counts, the subfolder list, and the four Stats queries are all counts
 * or aggregates over the same rows the gallery lists. Split view means several
 * are mounted at once, and the global `staleTime` is 30 s — so a writer that
 * invalidates only `["images"]` leaves visibly wrong numbers on screen until
 * something unrelated triggers a refetch.
 *
 * The copies of this list had already drifted apart before it was extracted
 * (`ImageDetailPage`'s delete was missing `["dataset", id]`). Following the
 * `invalidateDetectionQueries` precedent, the helper carries only the shared
 * set: a caller with extras (`videos`, `licenses-in-use`, `image`) invalidates
 * them alongside the call rather than passing an options bag.
 *
 * `datasetId` is allowed to be undefined because every call site interpolates a
 * possibly-undefined pane id — `["images", undefined]` matches nothing, which
 * is the existing behaviour.
 *
 * `style-distribution` belongs here for the same reason as the Stats aggregates:
 * a percentile is an aggregate over exactly these rows, so deleting or importing
 * images moves every card's meter. It costs nothing when nobody is looking, since
 * the query is `enabled`-gated on the gallery meter preference and an invalidation
 * of a key with no observer never refetches.
 */
const DATASET_CONTENT_SCOPE = [
  "images",
  "dataset",
  "subfolders",
  "dataset-stats",
  "tag-stats",
  "score-values",
  "tag-cooccurrence",
  "style-distribution",
  // The Score page's missing-embeddings warning. Without this line the warning
  // survives the very run that fixes it — the counts it reads are per-column
  // aggregates over exactly these rows.
  "embedding-coverage",
  // The Health page's report (M12): every finding is a count over these rows.
  "dataset-health",
  // Its Content section's summary (M12 batch H): live sizes, both ends of each group and
  // what changed since are reads over these rows too. Matches `["content-groups", id]` and
  // the saved custom config under it (`contentGroupKeys` in `api/contentGroups.ts`).
  "content-groups",
  // Dataset attributes (M13 Phase 3): axis counts, stale counts, cross-tabs, tag runs.
  "attributes",
] as const;

/**
 * The Compare page's rows, `[COMPARE_IMAGES_KEY, ...ids]`. Not under
 * `["images", datasetId]`, because one comparison can hold images from several
 * datasets. No writer invalidates it: `ComparePage` listens to the query cache
 * and refetches when any `["images", …]` or `["image", …]` key is invalidated,
 * so a new image writer needs to do nothing for Compare.
 */
export const COMPARE_IMAGES_KEY = "compare-images";

export function invalidateDatasetContentScope(qc: QueryClient, datasetId: string | undefined) {
  qc.invalidateQueries({ queryKey: ["datasets"] });
  for (const k of DATASET_CONTENT_SCOPE) {
    qc.invalidateQueries({ queryKey: [k, datasetId] });
  }
  // Reset, not invalidate: an invalidated entry is still *served* while it refetches,
  // and this one is a navigation target — the detail view's → would step onto the id
  // it holds before the refetch lands. `resetQueries` blanks `data` through a dispatch
  // the observers see, then refetches the active one. `["gallery-nav", undefined]`
  // matches nothing, the same no-op as the loop above.
  qc.resetQueries({ queryKey: ["gallery-nav", datasetId] });
}

/**
 * Every query whose data depends on which labels are attached to which images.
 *
 * There are five writers — the Settings vocabulary panel, the detail-page panel,
 * the detail-view hotkey, the gallery's bulk toolbar and the analyst's label
 * actions (their Confirm and Undo, `ActionList`) — which is exactly the
 * drift this file exists to prevent. A label write moves the vocabulary itself
 * (`["labels"]`, including every `usage_count`), the grid rows that carry the
 * dots (`["images", datasetId]`), the open detail pane (`["image"]`), the chip
 * badges (`["label-counts", datasetId]`) and the Export preview, whose count
 * narrows with the label filter.
 *
 * Every key is invalidated at its **bare prefix**, with no dataset segment —
 * matching `invalidateProvenanceScope` above and for the same reason. The
 * vocabulary is app-wide, `useSelectionStore` spans datasets, and the bulk assign
 * this helper mostly serves explicitly labels a selection that can straddle
 * several: scoping to one pane's `datasetId` left the other datasets' grids and
 * chip badges showing counts for assignments that had already happened.
 */
export function invalidateLabelScope(qc: QueryClient) {
  qc.invalidateQueries({ queryKey: ["labels"] });
  qc.invalidateQueries({ queryKey: ["image"] });
  qc.invalidateQueries({ queryKey: ["export-preview"] });
  qc.invalidateQueries({ queryKey: ["images"] });
  qc.invalidateQueries({ queryKey: ["label-counts"] });
}

/** Every query whose data depends on dataset attribute axes, assignments, or tag runs. */
export function invalidateAttributeScope(qc: QueryClient, datasetId: string | undefined) {
  qc.invalidateQueries({ queryKey: ["attributes", datasetId] });
  qc.invalidateQueries({ queryKey: ["images", datasetId] });
  qc.invalidateQueries({ queryKey: ["image"] });
  qc.invalidateQueries({ queryKey: ["export-preview", datasetId] });
  qc.invalidateQueries({ queryKey: ["dataset-health", datasetId] });
}

/**
 * Every query whose data depends on a dataset's caption text, for a writer that rewrites
 * captions across many images it does not track one by one: the Bulk Edit form and the
 * analyst's caption edits (their Confirm and Undo, `ActionList`). The grid and the stats
 * and health aggregates are per dataset; the open detail pane's caption and image
 * (`["caption"]`, `["image"]`) and the Other captions panel (`similarCaptionsScope`) are
 * per image, so they go at their prefix.
 */
export function invalidateCaptionScope(qc: QueryClient, datasetId: string | undefined) {
  for (const k of ["images", "dataset-stats", "tag-stats", "dataset-health", "score-values", "tag-cooccurrence"]) {
    qc.invalidateQueries({ queryKey: [k, datasetId] });
  }
  qc.invalidateQueries({ queryKey: ["caption"] });
  qc.invalidateQueries({ queryKey: ["image"] });
  qc.invalidateQueries({ queryKey: similarCaptionsScope(datasetId) });
}

/**
 * Chat queries that read a dataset's custom content-group config or active grouping.
 *
 * Every content-group writer (`ContentGroupsModal`, `AddToContentGroupModal`,
 * `ContentSection`, and `ActionList`) calls this instead of listing chat keys inline:
 *
 * - `["chat-action-preview"]` refreshes pending `update_content_groups` cards across open
 *   chat panes.
 * - `["chat-preview"]` refreshes each open chat's context `summary_line` and drops any
 *   attached content-group filter whose group was replaced.
 * - `["chat"]` (when `groupingChanged` is true) reloads `detail.refs.filters` so replaced
 *   content-group `FilterRefChip`s flip to "replaced by regroup" instead of "0 images".
 */
export function invalidateContentGroupChatQueries(
  qc: QueryClient,
  opts?: { groupingChanged?: boolean },
) {
  qc.invalidateQueries({ queryKey: ["chat-action-preview"] });
  qc.invalidateQueries({ queryKey: ["chat-preview"] });
  if (opts?.groupingChanged) {
    qc.invalidateQueries({ queryKey: ["chat"] });
  }
}

/** The declared (possibly empty) dataset categories held on the server. */
export const DECLARED_CATEGORIES_QUERY_KEY = ["app-data", "categories"];

/** The gallery selection bar's chosen actions, one choice shared by every pane. */
export const SELECTION_BAR_QUERY_KEY = ["app-data", "selection-bar"];

/**
 * The detail page's *Other captions* list (`OtherCaptionsPanel`), and the prefix that
 * refreshes it after a caption write.
 *
 * Deliberately **not** nested under `["images", datasetId]`, the reverse of
 * `imagesCountKey`'s choice. A Shared tags or Looks alike request scans the whole
 * dataset (about 0.9 s at 100k images), and `TopBar` invalidates that prefix every
 * couple of seconds while a caption job runs, which would rescan on every tick. So
 * the detail page's own caption writers (Save, Fix, merge-tags, the `.txt` drop, the
 * AI job) invalidate `similarCaptionsScope` themselves, and a job's live progress
 * does not refresh the list; reopening the image does.
 */
export const similarCaptionsScope = (datasetId: string | undefined) => ["similar-captions", datasetId] as const;
export const similarCaptionsKey = (datasetId: string, imageId: string, by: string) =>
  ["similar-captions", datasetId, imageId, by] as const;

/**
 * The offline synonym dictionary (#52). The status is server-wide and changes when an
 * install finishes or the dictionary is removed; a lookup's answer depends only on the
 * installed edition, so `dictionaryScope` (every key below) is what an install or a
 * removal invalidates.
 */
export const dictionaryScope = ["dictionary"] as const;
export const DICTIONARY_STATUS_KEY = ["dictionary", "status"] as const;
export const synonymsKey = (word: string) => ["dictionary", "synonyms", word] as const;
