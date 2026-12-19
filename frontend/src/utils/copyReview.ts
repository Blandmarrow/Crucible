import { useSyncExternalStore } from "react";

/**
 * TEMPORARY in-app Before / After copy-review harness (PR 1).
 * Removed cleanly in the pre-merge cleanup commit once review is complete.
 */
export type CopyReviewMode = "after" | "before";

const STORAGE_KEY = "crucible-copy-review-mode";
const listeners = new Set<() => void>();

function readInitialMode(): CopyReviewMode {
  try {
    return sessionStorage.getItem(STORAGE_KEY) === "before" ? "before" : "after";
  } catch {
    return "after";
  }
}

let currentMode: CopyReviewMode = readInitialMode();

export function getCopyMode(): CopyReviewMode {
  return currentMode;
}

export function setCopyMode(next: CopyReviewMode): void {
  if (currentMode === next) return;
  currentMode = next;
  try {
    sessionStorage.setItem(STORAGE_KEY, next);
  } catch {
    // ignore storage errors
  }
  listeners.forEach((fn) => fn());
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function useCopyMode(): CopyReviewMode {
  return useSyncExternalStore(subscribe, getCopyMode, () => "after");
}

export function useCopyText(after: string, before: string): string {
  return useCopyMode() === "before" ? before : after;
}
