import type { PageType } from "../contexts/PaneContext";

export interface ShortcutEntry {
  /** Keycap tokens rendered in order (e.g. ["g", "g"] or ["Shift", "Arrow"]). */
  keys: string[];
  /** Joiner between keys: "then" for chords ("g then g"), "+" for modifiers, "/" for alternatives. */
  join?: "then" | "+" | "/";
  description: string;
}

export interface ShortcutGroup {
  title: string;
  note?: string;
  items: ShortcutEntry[];
}

export interface GoChordTarget {
  key: string;
  label: string;
  /** Routed-only pages ("settings", "logs") have no PageType and always use URL navigation. */
  routedOnlyPath?: string;
  page?: PageType;
  /** Path segment under /datasets/:datasetId/<segment> when dataset-scoped. */
  datasetSegment?: string;
  /** Global path when not dataset-scoped. */
  globalPath?: string;
}

/** Two-key `g` navigation chords (`g` followed within 800 ms by a target key). */
export const GO_CHORD_TARGETS: GoChordTarget[] = [
  // Global pages
  { key: "d", label: "Datasets", page: "datasets", globalPath: "/datasets" },
  { key: "b", label: "Booru Browser", page: "booru", globalPath: "/booru" },
  { key: "f", label: "File Browser", page: "file-browser", globalPath: "/file-browser" },
  { key: ",", label: "Settings", routedOnlyPath: "/settings" },
  { key: "l", label: "Logs", routedOnlyPath: "/logs" },
  // Active-dataset pages
  { key: "g", label: "Gallery", page: "gallery", datasetSegment: "gallery" },
  { key: "c", label: "Captioning", page: "captioning", datasetSegment: "captioning" },
  { key: "q", label: "Score images (Quality)", page: "quality", datasetSegment: "quality" },
  { key: "s", label: "Stats", page: "stats", datasetSegment: "stats" },
  { key: "h", label: "Health", page: "health", datasetSegment: "health" },
  { key: "a", label: "Analyst (Chat)", page: "chat", datasetSegment: "chat" },
  { key: "v", label: "Versions", page: "versions", datasetSegment: "versions" },
  { key: "u", label: "ComfyUI", page: "comfy", datasetSegment: "comfy" },
  { key: "r", label: "Runs", page: "runs", datasetSegment: "runs" },
  { key: "e", label: "Export", page: "export", datasetSegment: "export" },
];

export const GO_CHORD_BY_KEY: Record<string, GoChordTarget> = Object.fromEntries(
  GO_CHORD_TARGETS.map((t) => [t.key, t]),
);

/** Declarative shortcut catalog rendered by KeyboardShortcutsModal (`?`). */
export const SHORTCUT_GROUPS: ShortcutGroup[] = [
  {
    title: "Global & Split Panes",
    items: [
      { keys: ["?"], description: "Show or close this keyboard shortcuts guide" },
      { keys: ["` / §"], description: "Switch to next split pane (key above Tab)" },
      { keys: ["Shift", "` / §"], join: "+", description: "Switch to previous split pane" },
      { keys: ["Esc"], description: "Close the topmost dialog, popover, or menu" },
      { keys: ["↑", "↓"], join: "/", description: "Move through Sidebar, Categories, or Subfolders (→ enters page)" },
      { keys: ["←", "→"], join: "/", description: "Move across TopBar, card actions, and toolbar button strips" },
      { keys: ["←", "→", "↑", "↓"], join: "/", description: "Move across Datasets cards or rows (Enter opens)" },
      { keys: ["Tab"], description: "Move focus to the next interactive control" },
      { keys: ["Shift", "Tab"], join: "+", description: "Move focus to the previous control" },
    ],
  },
  {
    title: "Go To Page (Chords)",
    note: "Press g, then the second key within 800 ms. Dataset pages require an active dataset.",
    items: [
      { keys: ["g", "d"], join: "then", description: "Datasets" },
      { keys: ["g", "g"], join: "then", description: "Gallery" },
      { keys: ["g", "f"], join: "then", description: "File Browser" },
      { keys: ["g", "c"], join: "then", description: "Captioning" },
      { keys: ["g", "q"], join: "then", description: "Score images (Quality)" },
      { keys: ["g", "s"], join: "then", description: "Stats" },
      { keys: ["g", "h"], join: "then", description: "Health" },
      { keys: ["g", "a"], join: "then", description: "Analyst (Chat)" },
      { keys: ["g", "v"], join: "then", description: "Versions" },
      { keys: ["g", "u"], join: "then", description: "ComfyUI" },
      { keys: ["g", "r"], join: "then", description: "Runs" },
      { keys: ["g", "e"], join: "then", description: "Export" },
      { keys: ["g", "b"], join: "then", description: "Booru Browser" },
      { keys: ["g", ","], join: "then", description: "Settings" },
      { keys: ["g", "l"], join: "then", description: "Logs" },
    ],
  },
  {
    title: "Gallery Grid",
    items: [
      { keys: ["←", "→", "↑", "↓"], join: "/", description: "Move focus between image tiles" },
      { keys: ["Home", "End"], join: "/", description: "Jump to first or last tile on the page" },
      { keys: ["Space"], description: "Toggle selection on the focused tile" },
      { keys: ["Shift", "Arrows"], join: "+", description: "Extend or adjust selection range" },
      { keys: ["Shift", "Space"], join: "+", description: "Range-select from the last anchor" },
      { keys: ["Enter"], description: "Open focused image in detail view" },
      { keys: ["Ctrl", "A"], join: "+", description: "Select all images on the current page" },
      { keys: ["PgUp", "PgDn"], join: "/", description: "Previous or next gallery page" },
      { keys: ["Delete"], description: "Delete selected images (with confirmation)" },
    ],
  },
  {
    title: "File Browser",
    items: [
      { keys: ["↑", "↓"], join: "/", description: "Move through files and folders (previews media)" },
      { keys: ["Home", "End"], join: "/", description: "Jump to first or last entry" },
      { keys: ["Enter"], description: "Open focused folder" },
      { keys: ["Backspace"], description: "Go to parent folder" },
      { keys: ["F2"], description: "Rename focused file or folder" },
      { keys: ["Delete"], description: "Delete focused file or folder" },
      { keys: ["Shift", "F10"], join: "+", description: "Open context menu for focused entry" },
    ],
  },
  {
    title: "Image & Video Detail",
    note: "Single-key label hotkeys ([a–z, 0–9]) can be configured in Settings → Labels.",
    items: [
      { keys: ["←", "→"], join: "/", description: "Previous or next image / video" },
      { keys: ["Backspace"], description: "Go back to Gallery / previous view" },
      { keys: ["Space"], description: "Toggle selection on the open image" },
      { keys: ["Delete"], description: "Delete open image or video (with confirmation)" },
      { keys: ["Esc"], description: "Exit draw-box / SAM point annotation mode" },
    ],
  },
  {
    title: "Compare View",
    items: [
      { keys: ["Backspace"], description: "Go back to Gallery / previous view" },
      { keys: ["+", "-"], join: "/", description: "Zoom in or out (with a pane focused)" },
      { keys: ["0"], description: "Fit image to pane" },
      { keys: ["←", "→", "↑", "↓"], join: "/", description: "Pan zoomed image (or slide A/B divider)" },
      { keys: ["Space"], description: "Hold to flip to image B in A/B Flip mode" },
    ],
  },
];
