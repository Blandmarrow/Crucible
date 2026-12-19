import { useCallback, useEffect, useLayoutEffect, useRef, useState, type CSSProperties } from "react";
import { usePopover } from "./usePopover";

const EDGE_PAD = 8;
const GAP = 6;

interface Options {
  align?: "left" | "right";
  width?: number;
}

/**
 * Fixed-position, viewport-clamped popover built on `usePopover`.
 *
 * Used by `HelpTip` and `PageGuide` so panels inside scrolling cards, narrow
 * split panes, or `z-index: 60` modals never clip against a scrolling ancestor.
 * Keeps `usePopover`'s outside-click and Escape-returns-focus rules intact.
 */
export function useFixedPopover<T extends HTMLElement = HTMLSpanElement>({
  align = "left",
  width = 300,
}: Options = {}) {
  const { open, setOpen, anchorRef, triggerRef } = usePopover<T>({ captureEscape: true });
  const panelRef = useRef<HTMLDivElement>(null);
  const [panelStyle, setPanelStyle] = useState<CSSProperties>({
    position: "fixed",
    top: 0,
    left: 0,
    width,
    visibility: "hidden",
  });

  const reposition = useCallback(() => {
    const trigger = triggerRef.current;
    const panel = panelRef.current;
    if (!trigger || !panel) return;

    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const t = trigger.getBoundingClientRect();

    // If the trigger scrolled completely out of view, close the popover.
    if (t.bottom < 0 || t.top > vh || t.right < 0 || t.left > vw) {
      setOpen(false);
      return;
    }

    const effectiveWidth = Math.min(width, vw - EDGE_PAD * 2);

    // Horizontal alignment clamped into viewport
    let left = align === "right" ? t.right - effectiveWidth : t.left;
    if (left + effectiveWidth > vw - EDGE_PAD) left = vw - EDGE_PAD - effectiveWidth;
    if (left < EDGE_PAD) left = EDGE_PAD;

    // Vertical placement: prefer below, flip above if more room above.
    // Measure scrollHeight at effectiveWidth with no maxHeight cap so first-open
    // and post-resize measurements reflect the true wrapped height.
    const spaceBelow = vh - t.bottom - GAP - EDGE_PAD;
    const spaceAbove = t.top - GAP - EDGE_PAD;
    const prevWidth = panel.style.width;
    const prevMaxHeight = panel.style.maxHeight;
    panel.style.width = `${effectiveWidth}px`;
    panel.style.maxHeight = "";
    const naturalHeight = panel.scrollHeight;
    panel.style.width = prevWidth;
    panel.style.maxHeight = prevMaxHeight;
    const openAbove = naturalHeight > spaceBelow && spaceAbove > spaceBelow;
    const maxHeight = Math.max(120, openAbove ? spaceAbove : spaceBelow);
    const renderedHeight = Math.min(naturalHeight, maxHeight);
    const top = openAbove
      ? Math.max(EDGE_PAD, t.top - GAP - renderedHeight)
      : Math.min(vh - EDGE_PAD - renderedHeight, t.bottom + GAP);

    setPanelStyle({
      position: "fixed",
      left,
      top,
      width: effectiveWidth,
      maxHeight,
      overflowY: "auto",
      zIndex: 70,
      visibility: "visible",
    });
  }, [align, width, triggerRef, setOpen]);

  useLayoutEffect(() => {
    if (!open) return;
    reposition();
  }, [open, reposition]);

  useEffect(() => {
    if (!open) return;
    const onResize = () => reposition();
    const onScroll = (e: Event) => {
      if (panelRef.current && e.target instanceof Node && panelRef.current.contains(e.target)) {
        return;
      }
      reposition();
    };
    window.addEventListener("resize", onResize);
    window.addEventListener("scroll", onScroll, true);
    return () => {
      window.removeEventListener("resize", onResize);
      window.removeEventListener("scroll", onScroll, true);
    };
  }, [open, reposition]);

  return { open, setOpen, anchorRef, triggerRef, panelRef, panelStyle };
}
