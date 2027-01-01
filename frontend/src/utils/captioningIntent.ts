import { CAPTIONING_MODE_KEY } from "../constants/storage";
import type { Scope } from "../constants/captioningWorkflow";

export type CaptioningMode = "write" | "check";

/** Same-tab event fired when another view (Health, Analyst Chat, Image Detail) opens
 *  Captioning with a target mode (and optional one-shot Write scope), so an already-
 *  mounted CaptioningPage in split view switches immediately without remounting. */
export const CAPTIONING_MODE_EVENT = "crucible:captioning-mode";

export interface CaptioningIntentDetail {
  mode: CaptioningMode;
  scope?: Scope;
}

let pendingScope: Scope | null = null;

export function requestCaptioningOpen(mode: CaptioningMode, scope?: Scope): void {
  try {
    localStorage.setItem(CAPTIONING_MODE_KEY, mode);
  } catch {
    /* best effort */
  }
  if (scope) pendingScope = scope;
  window.dispatchEvent(
    new CustomEvent<CaptioningIntentDetail>(CAPTIONING_MODE_EVENT, { detail: { mode, scope } }),
  );
}

export function consumePendingCaptioningScope(): Scope | null {
  const next = pendingScope;
  pendingScope = null;
  return next;
}
