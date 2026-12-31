import { useId, type ReactNode } from "react";

import { usePopover } from "../../hooks/usePopover";
import { MENU_PANEL_STYLE } from "../common/menuStyle";
import type { FilterKey } from "../../constants/galleryOptions";

export interface FilterSection {
  key: FilterKey;
  title: string;
  /** Optional compact badge beside the section title (e.g. `CLIP est.` for Content group). */
  badge?: string;
  pinned: boolean;
  /** The real control. Ignored while `pinned`: the control is on the row then, and a
   *  second copy here would hold a second draft of the same filter. */
  control: ReactNode;
}

/**
 * The gallery's "Filters · N" button and the panel it opens: every filter except search,
 * sort and captions, each with a "Pin to row" toggle (M12 review pass, ruling 7).
 *
 * A non-modal `role="dialog"`, not a menu: it holds selects, inputs and a checklist, and
 * `role="menu"`'s arrow-key model has no room for any of them. Outside-click and Escape
 * come from `usePopover`.
 *
 * **Positioned against the filter group, not the button.** The wrapper `usePopover`
 * measures outside-clicks against is deliberately left `position: static`, so the panel's
 * `left: 0`, `top: 100%` and `width: min(640px, 100%)` resolve against the nearest
 * positioned ancestor — `GalleryPage`'s filter group around `GalleryFilterBar`, which is `position: relative`. The
 * panel then opens under the filters, and no wider than they are: in a narrow split
 * pane the grid below drops to one column with no measuring. The toolbar sets no
 * `overflow`, so nothing clips it (`docs/dev/menus-popovers.md` § placement).
 */
export default function FiltersPanel({
  sections, activeCount, canClear, onTogglePin, onClearAll, onReset,
}: {
  sections: FilterSection[];
  activeCount: number;
  /** Whether "Clear all" has anything to clear — the same predicate as the row's button. */
  canClear: boolean;
  onTogglePin: (key: FilterKey) => void;
  onClearAll: () => void;
  onReset: () => void;
}) {
  const { open, setOpen, anchorRef, triggerRef } = usePopover<HTMLDivElement>();
  const panelId = useId();

  const done = () => {
    setOpen(false);
    triggerRef.current?.focus();
  };

  return (
    <div ref={anchorRef} style={{ display: "inline-flex" }}>
      <button
        type="button"
        ref={triggerRef}
        className="btn"
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-controls={open ? panelId : undefined}
        onClick={() => setOpen((o) => !o)}
        style={{
          padding: "0 10px",
          gap: 8,
          fontWeight: 400,
          borderColor: activeCount > 0 ? "var(--accent)" : undefined,
        }}
      >
        {activeCount > 0 ? `Filters · ${activeCount}` : "Filters"}
        <svg width="10" height="6" viewBox="0 0 10 6" fill="none" stroke="var(--fg-mute)" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
          <path d="M1 1l4 4 4-4" />
        </svg>
      </button>

      {open && (
        <div
          id={panelId}
          role="dialog"
          aria-label="Filters"
          style={{
            ...MENU_PANEL_STYLE,
            position: "absolute", top: "calc(100% + 6px)", left: 0, zIndex: 1000,
            width: "min(640px, 100%)", padding: 0,
            display: "flex", flexDirection: "column",
            maxHeight: "min(70vh, 620px)",
          }}
        >
          <div style={{
            display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(260px, 1fr))",
            gap: "14px 18px", padding: 14, overflowY: "auto", minHeight: 0,
          }}>
            {sections.map((s) => (
              <section key={s.key} aria-label={s.title} style={{ display: "flex", flexDirection: "column", gap: 6, minWidth: 0 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                  <strong style={{ fontSize: 12.5, fontWeight: 600 }}>{s.title}</strong>
                  {s.badge && (
                    <span
                      className="badge clip-est-dashed"
                      style={{ fontSize: 10, padding: "1px 6px", lineHeight: 1.3 }}
                    >
                      {s.badge}
                    </span>
                  )}
                  {/* A toggle keeps one name and reports its state through `aria-pressed`.
                      The name starts with the visible words, so voice control can say them,
                      and then names the filter, since every section has the same button. */}
                  <button
                    type="button"
                    aria-pressed={s.pinned}
                    aria-label={`Pin to row: ${s.title}`}
                    title={s.pinned ? "Shown on the filter row; click to move it back in here" : "Show this filter on the row, for this dataset"}
                    onClick={() => onTogglePin(s.key)}
                    style={{
                      marginLeft: "auto", padding: "1px 8px", borderRadius: 10, fontSize: 11, cursor: "pointer",
                      background: s.pinned ? "var(--accent-glow)" : "transparent",
                      color: s.pinned ? "var(--accent-text)" : "var(--fg-mute)",
                      border: `1px solid ${s.pinned ? "var(--accent)" : "var(--line-2)"}`,
                      whiteSpace: "nowrap",
                    }}
                  >
                    {s.pinned && <span aria-hidden>✓ </span>}Pin to row
                  </button>
                </div>
                {s.pinned
                  ? <span style={{ fontSize: 12, color: "var(--fg-mute)" }}>On the filter row.</span>
                  : s.control}
              </section>
            ))}
          </div>

          <div style={{
            display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap",
            padding: "8px 14px", borderTop: "1px solid var(--line-2)",
          }}>
            <button type="button" className="btn ghost sm" disabled={!canClear} onClick={onClearAll}>
              Clear all
            </button>
            <button
              type="button"
              className="btn ghost sm"
              title="Revert sort, search, captions, subfolder and every filter to this dataset's defaults. Pins stay."
              onClick={onReset}
            >
              Reset sort and filters
            </button>
            <span style={{ marginLeft: "auto", fontSize: 11.5, color: "var(--fg-mute)" }}>
              Pins are kept per dataset.
            </span>
            <button type="button" className="btn primary sm" onClick={done}>Done</button>
          </div>
        </div>
      )}
    </div>
  );
}
