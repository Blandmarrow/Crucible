import type { KeyboardEvent as ReactKeyboardEvent } from "react";

type AnyKeyboardEvent = KeyboardEvent | ReactKeyboardEvent;

/**
 * True when a keyboard event originated in something the user is typing into.
 *
 * Every global key handler needs this guard, and `ImageDetailPage` had grown two
 * hand-rolled copies of it before the label hotkeys would have made a third. It
 * is load-bearing there: the caption editor is a `<textarea>` on that page, so
 * without the check, typing "a" into a caption would toggle a label.
 *
 * Intentionally matches *any* `<input>` (including checkboxes) so Space on an
 * inline checkbox does not also toggle image selection (`docs/dev/menus-popovers.md`).
 * Pass `{ includeVideo: true }` where arrow keys or playback keys must yield to
 * a focused `<video>` element.
 */
export function isTextEntryTarget(
  e: AnyKeyboardEvent,
  opts?: { includeVideo?: boolean },
): boolean {
  const el = e.target as HTMLElement | null;
  if (!el) return false;
  const tag = el.tagName;
  if (
    tag === "INPUT" ||
    tag === "TEXTAREA" ||
    tag === "SELECT" ||
    el.isContentEditable === true
  ) {
    return true;
  }
  if (opts?.includeVideo && tag === "VIDEO") return true;
  return false;
}

/**
 * True when any modal dialog (`useModalBehavior` / `ModalShell`) is mounted.
 * Keeps background page and global shortcuts inert whenever a modal is open.
 */
export function hasOpenModal(): boolean {
  return document.querySelector('[role="dialog"][aria-modal="true"]') !== null;
}

/**
 * True when the event target is inside an open menu or dialog/popover overlay.
 */
export function isInOverlay(e: AnyKeyboardEvent): boolean {
  const el = e.target as HTMLElement | null;
  return !!el?.closest?.('[role="menu"], [role="dialog"]');
}

/**
 * True when a plain Enter or Space press landed directly on the element itself
 * (never bubbling from a nested `<button>` or `<input>` inside a clickable card).
 */
export function isSelfActivationKey(e: ReactKeyboardEvent): boolean {
  if (e.target !== e.currentTarget) return false;
  if (e.altKey || e.ctrlKey || e.metaKey) return false;
  return e.key === "Enter" || e.key === " ";
}

/**
 * Horizontal toolbar arrow-key navigation (`ArrowLeft`, `ArrowRight`, `Home`, `End`,
 * plus optional `Escape` callback). Ignores text inputs, open menus/dialogs rendered
 * inside the toolbar, and hidden/inert/disabled controls.
 */
export function handleToolbarArrowKeys(
  e: ReactKeyboardEvent<HTMLElement>,
  opts?: { wrap?: boolean; onEscape?: (e: ReactKeyboardEvent<HTMLElement>) => void },
): boolean {
  if (e.ctrlKey || e.metaKey || e.altKey) return false;
  if (isTextEntryTarget(e)) return false;
  const target = e.target as HTMLElement | null;
  if (target?.closest?.('[role="menu"], [role="dialog"]')) return false;

  if (e.key === "Escape" && opts?.onEscape) {
    e.preventDefault();
    e.stopPropagation();
    opts.onEscape(e);
    return true;
  }

  if (e.key !== "ArrowRight" && e.key !== "ArrowLeft" && e.key !== "Home" && e.key !== "End") {
    return false;
  }

  const items = Array.from(
    e.currentTarget.querySelectorAll<HTMLElement>(
      'button:not(:disabled):not([tabindex="-1"]), a[href]:not([tabindex="-1"])',
    ),
  ).filter((el) => {
    if (el.closest("[inert], [aria-hidden='true'], [role='menu'], [role='dialog']")) return false;
    return el.getClientRects().length > 0;
  });

  if (items.length === 0) return false;
  const active = document.activeElement as HTMLElement | null;
  const idx = active ? items.indexOf(active) : -1;
  if (idx === -1) return false;

  let nextIdx = idx;
  if (e.key === "ArrowRight") {
    nextIdx = opts?.wrap ? (idx + 1) % items.length : Math.min(items.length - 1, idx + 1);
  } else if (e.key === "ArrowLeft") {
    nextIdx = opts?.wrap ? (idx - 1 + items.length) % items.length : Math.max(0, idx - 1);
  } else if (e.key === "Home") {
    nextIdx = 0;
  } else if (e.key === "End") {
    nextIdx = items.length - 1;
  }

  e.preventDefault();
  e.stopPropagation();
  items[nextIdx]?.focus();
  items[nextIdx]?.scrollIntoView({ block: "nearest", inline: "nearest" });
  return true;
}
