/** The goal fields' draft and its parsing, shared by `GoalFields` and the two dataset dialogs. */

/** Bounds of `Dataset.target_resolution`, matching `backend/schemas/dataset.py`. */
export const TARGET_RESOLUTION_MIN = 64;
export const TARGET_RESOLUTION_MAX = 16384;
/** The target resolution when a dataset sets none: 1024 px short side, matching
 *  `health_service.DEFAULT_TARGET_SHORT_SIDE`. */
export const DEFAULT_TARGET_RESOLUTION = 1024;
export const GOAL_MAX_LEN = 2000;
/** Bounds of `Dataset.caption_token_limit`, matching `backend/schemas/dataset.py`. */
export const CAPTION_TOKEN_LIMIT_MIN = 16;
export const CAPTION_TOKEN_LIMIT_MAX = 4096;
/** The caption token limit when a dataset sets none: CLIP's 77, as
 *  `dataset_service.DEFAULT_CAPTION_TOKEN_LIMIT`. */
export const DEFAULT_CAPTION_TOKEN_LIMIT = 77;

/** The dialogs' draft: the goal text, and the target and token limit as typed ("" = none set). */
export interface GoalDraft {
  goal: string;
  target: string;
  tokenLimit: string;
}

export function goalDraftOf(
  goal: string | undefined, target: number | null | undefined, tokenLimit: number | null | undefined,
): GoalDraft {
  return {
    goal: goal ?? "",
    target: target == null ? "" : String(target),
    tokenLimit: tokenLimit == null ? "" : String(tokenLimit),
  };
}

/** The draft's target as the API takes it: null for blank, a number when valid,
 *  undefined when what was typed is not a valid target (the dialog then refuses). */
export function parseTarget(target: string): number | null | undefined {
  return parseBounded(target, TARGET_RESOLUTION_MIN, TARGET_RESOLUTION_MAX);
}

/** The draft's caption token limit as the API takes it, by the same rule as `parseTarget`. */
export function parseTokenLimit(limit: string): number | null | undefined {
  return parseBounded(limit, CAPTION_TOKEN_LIMIT_MIN, CAPTION_TOKEN_LIMIT_MAX);
}

function parseBounded(typed: string, min: number, max: number): number | null | undefined {
  const t = typed.trim();
  if (t === "") return null;
  if (!/^\d+$/.test(t)) return undefined;
  const n = Number(t);
  return n >= min && n <= max ? n : undefined;
}
