import { useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { usePopover } from "../../hooks/usePopover";
import { ContextMenuItem, type ContextMenuAction } from "./ContextMenu";
import { MENU_PANEL_STYLE } from "./menuStyle";

/** A run of entries under an optional heading; groups are drawn with a rule between. */
export interface MenuGroup {
  heading?: string;
  actions: ContextMenuAction[];
}

interface Props {
  /** The trigger's visible text; a caret is added after it. */
  label: ReactNode;
  /** The entries, as one group. Pass `groups` instead for headings and rules. */
  actions?: ContextMenuAction[];
  groups?: MenuGroup[];
  /** Which edge of the trigger the menu lines up with, when it fits. */
  align?: "left" | "right";
  /** Which side of the trigger the menu opens on: "above" for a trigger docked at
   *  the bottom of its pane, where a menu below would have no room. */
  placement?: "below" | "above";
  className?: string;
  title?: string;
  triggerAriaLabel?: string;
  testId?: string;
}

const EDGE_PAD = 8;
const GAP = 4;

/** The box that would cut the menu off: the nearest scrolling ancestor, else the window. */
function clipBox(el: HTMLElement): { left: number; right: number; top: number; bottom: number } {
  for (let p = el.parentElement; p; p = p.parentElement) {
    const { overflowX, overflowY } = getComputedStyle(p);
    if (/(auto|scroll|hidden|clip)/.test(overflowX + overflowY)) {
      const r = p.getBoundingClientRect();
      return { left: r.left, right: r.right, top: r.top, bottom: r.bottom };
    }
  }
  return { left: 0, right: window.innerWidth, top: 0, bottom: window.innerHeight };
}

/**
 * A button that opens a menu anchored to it (M6 §8d's *Add ▾*, the gallery selection
 * bar's *More*).
 *
 * The button-anchored sibling of `ContextMenu`, which is fixed at a pointer: the
 * entries are the same `ContextMenuAction`s rendered by the same `ContextMenuItem`,
 * and the open/close plumbing is `usePopover` (outside click, Escape returning focus
 * to the trigger). Like both of those, no arrow-key roving focus: Tab reaches the
 * entries. `GalleryActionButtons`'s select-all caret menu predates this and is a candidate
 * to move onto it.
 *
 * `align` is a preference: a toolbar that wraps can carry the trigger to the other
 * end of a line, so on open the menu measures itself and takes the other edge when
 * the preferred one would run past its scroller and be clipped. The same measurement
 * caps the menu's height at the room on its `placement` side, scrolling past that.
 *
 * An entry's `onClick` runs inside the click, so a hidden file input's `.click()`
 * keeps the user activation the browser's file picker needs.
 */
export default function MenuButton({
  label, actions, groups, align = "left", placement = "below",
  className = "btn ghost sm", title, triggerAriaLabel, testId,
}: Props) {
  const { open, setOpen, anchorRef, triggerRef } = usePopover<HTMLDivElement>();
  const panelRef = useRef<HTMLDivElement>(null);
  const [side, setSide] = useState(align);
  const [maxHeight, setMaxHeight] = useState<number | undefined>(undefined);
  const sections: MenuGroup[] = groups ?? [{ actions: actions ?? [] }];

  useLayoutEffect(() => {
    if (!open) return;
    const panel = panelRef.current;
    const trigger = triggerRef.current;
    if (!panel || !trigger) return;
    const box = clipBox(anchorRef.current ?? trigger);
    const t = trigger.getBoundingClientRect();
    const w = panel.getBoundingClientRect().width;
    const fitsRight = t.right - w >= box.left + EDGE_PAD; // opens leftward from the right edge
    const fitsLeft = t.left + w <= box.right - EDGE_PAD;  // opens rightward from the left edge
    if (align === "right" && !fitsRight && fitsLeft) setSide("left");
    else if (align === "left" && !fitsLeft && fitsRight) setSide("right");
    const room = placement === "above" ? t.top - box.top : box.bottom - t.bottom;
    setMaxHeight(Math.max(120, room - GAP - EDGE_PAD));
  }, [open, align, placement, anchorRef, triggerRef]);

  // Focus goes back to the trigger before the entry's dialog mounts, so the dialog
  // records the trigger, not a menu item about to unmount, as the element to hand
  // focus back to when it closes.
  const done = () => { setOpen(false); triggerRef.current?.focus(); };

  return (
    <div ref={anchorRef} style={{ position: "relative", display: "inline-flex" }}>
      <button
        ref={triggerRef}
        className={className}
        title={title}
        aria-label={triggerAriaLabel}
        data-testid={testId}
        aria-haspopup="menu"
        aria-expanded={open}
        // Each open starts from the preferred edge; the layout effect may then flip it.
        onClick={() => { setSide(align); setOpen((o) => !o); }}
      >
        {label}
        <svg width="10" height="10" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
          <path d={placement === "above" ? "M3 10l5-5 5 5" : "M3 6l5 5 5-5"} />
        </svg>
      </button>
      {open && (
        <div
          ref={panelRef}
          role="menu"
          aria-orientation="vertical"
          style={{
            position: "absolute", [side]: 0, zIndex: 1000,
            ...(placement === "above" ? { bottom: `calc(100% + ${GAP}px)` } : { top: `calc(100% + ${GAP}px)` }),
            maxHeight, overflowY: "auto",
            whiteSpace: "nowrap", ...MENU_PANEL_STYLE,
          }}
        >
          {sections.filter((g) => g.actions.length > 0).map((g, gi) => (
            <div key={g.heading ?? gi} role="group" aria-label={g.heading}>
              {gi > 0 && <div role="separator" style={{ borderTop: "1px solid var(--line-2)", margin: "4px 0" }} />}
              {g.heading && (
                <div
                  aria-hidden="true"
                  style={{
                    padding: "6px 14px 2px", fontSize: 11, color: "var(--fg-mute)",
                    textTransform: "uppercase", letterSpacing: "0.05em",
                  }}
                >
                  {g.heading}
                </div>
              )}
              {g.actions.map((a) => <ContextMenuItem key={a.label} action={a} onDone={done} />)}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
