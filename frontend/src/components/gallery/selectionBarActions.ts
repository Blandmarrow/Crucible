/**
 * The gallery selection bar's actions as the user arranges them (review pass ruling 6):
 * which ones show on the bar and in what order. The rest sit in the bar's More menu.
 * One choice for every dataset, saved on the server (`/app-data/selection-bar`).
 *
 * The ids are what the server stores, so an id is never renamed: a renamed id reads
 * as one action gone and a new one added, and the user's placement of it is lost.
 * Delete and Clear are not here: they stay fixed at the bar's right end.
 */

export const BAR_ACTIONS = [
  { id: "caption", label: "Caption" },
  { id: "check-captions", label: "Check captions" },
  { id: "score", label: "Score" },
  { id: "edit", label: "Edit" },
  { id: "labels", label: "Labels" },
  { id: "attributes", label: "Attributes" },
  { id: "move-to", label: "Move to" },
  { id: "compare", label: "Compare" },
  { id: "ask-analyst", label: "Ask the analyst" },
  { id: "content-examples", label: "Group examples" },
  { id: "merge-tags", label: "Merge tags" },
  { id: "upscale", label: "Upscale" },
  { id: "lut", label: "LUT" },
  { id: "detect", label: "Detect" },
  { id: "crop", label: "Crop" },
  { id: "remove-wm", label: "Remove WM" },
  { id: "re-extract", label: "Re-extract" },
  { id: "thumbnails", label: "Thumbnails" },
  { id: "provenance", label: "Set source/license" },
  { id: "move-to-dataset", label: "Move to Dataset" },
  { id: "copy-to-dataset", label: "Copy to Dataset" },
] as const;

export type BarActionId = (typeof BAR_ACTIONS)[number]["id"];

export const BAR_ACTION_LABELS: Record<BarActionId, string> = Object.fromEntries(
  BAR_ACTIONS.map((a) => [a.id, a.label]),
) as Record<BarActionId, string>;

const KNOWN = new Set<string>(BAR_ACTIONS.map((a) => a.id));
const isKnown = (id: unknown): id is BarActionId => typeof id === "string" && KNOWN.has(id);

/** Shown on the bar until the user customizes it. */
export const DEFAULT_SHOWN: readonly BarActionId[] = [
  "caption", "check-captions", "score", "edit", "labels", "attributes", "move-to", "compare", "ask-analyst", "content-examples",
];

/** Every action in the user's order, and which of them show on the bar. */
export interface SelectionBarChoice {
  order: BarActionId[];
  shown: BarActionId[];
}

/** What the server stores: the `v` lets a later shape be told apart. */
export interface SavedSelectionBar {
  v: 1;
  order: string[];
  shown: string[];
}

export const DEFAULT_CHOICE: SelectionBarChoice = {
  order: BAR_ACTIONS.map((a) => a.id),
  shown: [...DEFAULT_SHOWN],
};

/**
 * Reads a saved choice against the actions this build offers. An id the build no longer
 * has is dropped; an action the saved choice never named (one added since) is appended
 * at the end, shown only if it is shown by default. Anything unreadable, including
 * `null` (never saved), is the default.
 */
export function hydrateSelectionBar(saved: unknown): SelectionBarChoice {
  if (typeof saved !== "object" || saved === null) return DEFAULT_CHOICE;
  const s = saved as Partial<SavedSelectionBar>;
  if (s.v !== 1 || !Array.isArray(s.order) || !Array.isArray(s.shown)) return DEFAULT_CHOICE;
  const order = [...new Set(s.order.filter(isKnown))];
  const named = new Set<BarActionId>(order);
  const added = DEFAULT_CHOICE.order.filter((id) => !named.has(id));
  const shownSaved = new Set(s.shown.filter(isKnown));
  const shown = new Set<BarActionId>([...shownSaved, ...added.filter((id) => DEFAULT_SHOWN.includes(id))]);
  const fullOrder = [...order, ...added];
  return { order: fullOrder, shown: fullOrder.filter((id) => shown.has(id)) };
}

export function toSaved(choice: SelectionBarChoice): SavedSelectionBar {
  return { v: 1, order: [...choice.order], shown: [...choice.shown] };
}

/** Swaps the action at `index` with its neighbour `delta` away; out of range is a no-op. */
export function moveAction(choice: SelectionBarChoice, index: number, delta: -1 | 1): SelectionBarChoice {
  const j = index + delta;
  if (index < 0 || j < 0 || j >= choice.order.length) return choice;
  const order = [...choice.order];
  [order[index], order[j]] = [order[j], order[index]];
  const shownSet = new Set(choice.shown);
  return { order, shown: order.filter((id) => shownSet.has(id)) };
}

export function toggleShown(choice: SelectionBarChoice, id: BarActionId): SelectionBarChoice {
  const shownSet = new Set(choice.shown);
  if (shownSet.has(id)) shownSet.delete(id);
  else shownSet.add(id);
  return { order: choice.order, shown: choice.order.filter((x) => shownSet.has(x)) };
}
