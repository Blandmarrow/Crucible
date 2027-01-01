/** Droppable ids for the gallery subfolder sidebar (drag images onto a row to move
 *  them there). Image ids are UUIDs, so the prefix can never collide with a card id
 *  in the same DndContext. */
export const SUBFOLDER_DROP_PREFIX = "subfolder:";

export const subfolderDropId = (path: string) => SUBFOLDER_DROP_PREFIX + path; // root → "subfolder:"

export const isSubfolderDropId = (id: unknown): id is string =>
  typeof id === "string" && id.startsWith(SUBFOLDER_DROP_PREFIX);

export const subfolderFromDropId = (id: string) => id.slice(SUBFOLDER_DROP_PREFIX.length);

/** Sentinel droppable spanning the whole subfolder sidebar. Never a move target — it
 *  exists so a drop on sidebar chrome ("All", the header, the create form, the padding
 *  below the last row) can be swallowed instead of falling through to the closestCenter
 *  card fallback, which scores by the dragged card's rect and would silently reorder. */
export const SIDEBAR_DROP_ID = "subfolder-sidebar";

/** Draggable ids for the subfolder rows themselves (drag a folder onto another to
 *  re-nest it). A row carries two ids at once — `subfolder:{path}` as a droppable and
 *  `folder-drag:{path}` as a draggable — so this prefix has to clear **both**
 *  `SUBFOLDER_DROP_PREFIX` and `SIDEBAR_DROP_ID`, which are already only one character
 *  apart. Hence a different word rather than a longer `subfolder…` prefix. */
export const SUBFOLDER_DRAG_PREFIX = "folder-drag:";

export const subfolderDragId = (path: string) => SUBFOLDER_DRAG_PREFIX + path;

export const isSubfolderDragId = (id: unknown): id is string =>
  typeof id === "string" && id.startsWith(SUBFOLDER_DRAG_PREFIX);

export const subfolderFromDragId = (id: string) => id.slice(SUBFOLDER_DRAG_PREFIX.length);

/** May `src` be dropped on `dest`? False for itself and for any of its own
 *  descendants — re-pathing `a` to `a/b/a` would orphan the whole subtree. Shared by
 *  collision detection, the drag-end re-check and `MoveSubfolderModal`'s list. */
export const canDropFolderOn = (src: string, dest: string) =>
  dest !== src && !dest.startsWith(src + "/");

export const SORT_OPTIONS = [
  { label: "Newest first",       sort: "created_at",             order: "desc" },
  { label: "Oldest first",       sort: "created_at",             order: "asc"  },
  { label: "Aesthetic ↓",         sort: "aesthetic_score",        order: "desc" },
  { label: "Aesthetic ↑",         sort: "aesthetic_score",        order: "asc"  },
  { label: "Name A-Z",           sort: "filename",               order: "asc"  },
  { label: "Style similarity ↓",  sort: "style_similarity_score", order: "desc" },
  { label: "Colorfulness ↓",      sort: "color_score",            order: "desc" },
  { label: "Custom order",       sort: "sort_order",             order: "asc"  },
  // Append only, never insert: `sortIdx` is persisted as an *index* into this
  // array in `gallery-state-${datasetId}`, so a mid-array insert silently
  // changes the sort of every saved gallery.
  { label: "Brightness ↓",        sort: "luminance_score",        order: "desc" },
  { label: "Brightness ↑",        sort: "luminance_score",        order: "asc"  },
  // Frame lineage — the natural order for reviewing a triage extraction pass.
  // Ascending only: "the last frame of the video first" is not a thing anyone
  // reviews by, and each extra entry costs a persisted index forever. Images
  // that did not come from a video sort last (nulls-last, applied server-side).
  { label: "Video timeline",     sort: "source_timestamp_ms",    order: "asc"  },
  { label: "Shot order",         sort: "source_shot_index",      order: "asc"  },
  // The caption check's log-odds, likeliest mismatch first; unchecked images sort last
  // (nulls-last, server-side). Ascending only, for the same reason as the two above.
  { label: "Caption match ↑",    sort: "caption_match_logodds",  order: "asc"  },
] as const;

/** Sentinel value for the gallery's "missing license only" filter option. */
export const MISSING_LICENSE = "__missing__";

/** The quality-flag filter's options, shared by its `<select>` and the chip that names an
 *  engaged flag on the filter row, so the two can never word the same filter differently. */
export const QUALITY_OPTIONS = [
  { value: "",                 label: "All quality" },
  { value: "is_blurry",        label: "Flagged: blurry" },
  { value: "is_noisy",         label: "Flagged: noisy" },
  { value: "is_uniform",       label: "Flagged: near-uniform" },
  { value: "has_watermark",    label: "Flagged: watermark" },
  { value: "is_duplicate",     label: "Flagged: duplicate" },
  { value: "is_nsfw",          label: "Flagged: NSFW" },
  { value: "has_ai_artifacts", label: "Flagged: AI artifacts" },
  { value: "has_negations",    label: "Flagged: negative phrasing" },
  { value: "gate_rejected",    label: "Flagged: gate-rejected" },
] as const;

export type QualityFilter = (typeof QUALITY_OPTIONS)[number]["value"];

export interface ScoreFilter { field: string; min: string; max: string; }

export const SCORE_FIELDS = [
  { value: "aesthetic_score",        label: "Aesthetic (1–10)",  short: "Aesthetic"  },
  { value: "watermark_score",        label: "Watermark (0–1)",   short: "Watermark"  },
  { value: "style_similarity_score", label: "Style sim. (0–1)",  short: "Style sim." },
  { value: "blur_score",             label: "Blur",              short: "Blur"       },
  { value: "noise_score",            label: "Noise",             short: "Noise"      },
  { value: "uniformity_score",       label: "Uniformity",        short: "Uniformity" },
  { value: "color_score",            label: "Color",             short: "Color"      },
  { value: "saturation_score",       label: "Saturation",        short: "Saturation" },
  { value: "luminance_score",        label: "Brightness (0–1)",  short: "Bright"     },
];

export function scoreChipLabel(f: ScoreFilter): string {
  const short = SCORE_FIELDS.find(s => s.value === f.field)?.short ?? f.field;
  if (f.min && f.max) return `${short}: ${f.min}–${f.max}`;
  if (f.min) return `${short} ≥ ${f.min}`;
  if (f.max) return `${short} ≤ ${f.max}`;
  return short;
}

/** The filters that live behind the gallery's "Filters" button, in the order the panel
 *  and the row draw them. Search, sort and the caption filter are not here: they always
 *  stay on the row. A key is what a pin stores, in `gallery-state-${datasetId}`, so
 *  **never rename one** — a renamed key silently unpins it in every saved gallery. */
export const FILTER_KEYS = ["quality", "license", "frames", "objects", "labels", "scores", "content"] as const;

export type FilterKey = (typeof FILTER_KEYS)[number];

export const FILTER_TITLES: Record<FilterKey, string> = {
  quality: "Quality",
  license: "License",
  frames: "Source video",
  objects: "Objects",
  labels: "Labels",
  scores: "Scores",
  content: "Content group",
};

/** Filters pinned to the gallery filter row by default until the user unpins them.
 *  Tracked via `defaultPinsSeen` in `gallery-state-${datasetId}` so an existing dataset
 *  whose blob predates a new default gets it pinned once, while an explicit unpin stays
 *  unpinned across reloads and resets. */
export const DEFAULT_PINS: readonly FilterKey[] = ["content"];

/** Read the pins restored from the blob, which can have been written by another build:
 *  unknown keys and duplicates go, and a blob without the field reads as no pins. A pin
 *  whose filter is unavailable right now (a pinned "Source video" in a dataset whose
 *  videos are gone) is *kept* — it draws nothing, and comes back with the videos. */
export function sanitizePins(value: unknown): FilterKey[] {
  if (!Array.isArray(value)) return [];
  // Walking the known keys rather than the stored list drops strays and duplicates at once.
  return FILTER_KEYS.filter((k) => value.includes(k));
}

/** Restore pins from `gallery-state-${datasetId}`, turning on any `DEFAULT_PINS` entry
 *  that has not yet been seen for this dataset (new datasets and pre-existing blobs alike)
 *  while preserving explicit unpins once seen. */
export function hydratePins(savedPins: unknown, savedDefaultPinsSeen: unknown): FilterKey[] {
  const existing = sanitizePins(savedPins);
  const seen = Array.isArray(savedDefaultPinsSeen)
    ? new Set(savedDefaultPinsSeen.filter((x): x is string => typeof x === "string"))
    : new Set<string>();
  const missingDefaults = DEFAULT_PINS.filter((k) => !seen.has(k));
  if (!missingDefaults.length) return existing;
  return FILTER_KEYS.filter((k) => existing.includes(k) || missingDefaults.includes(k));
}
