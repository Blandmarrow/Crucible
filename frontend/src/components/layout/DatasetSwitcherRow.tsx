import { NavLink, useNavigate } from "react-router";
import { ChevronDown } from "lucide-react";
import { usePopover } from "../../hooks/usePopover";
import type { Dataset } from "../../types";

const SWITCHABLE_SUBPAGES = new Set([
  "gallery", "quality", "stats", "health", "chat",
  "captioning", "bulk-edit", "consolidate",
  "comfy", "runs", "versions", "export", "training",
]);

/* ── Dataset switcher row (Row 1 of Dataset + Version card) ── */
export default function DatasetSwitcherRow({
  datasetId,
  activeName,
  datasets,
  currentSegment,
}: {
  datasetId: string;
  activeName: string;
  datasets: Dataset[];
  currentSegment: string;
}) {
  const navigate = useNavigate();
  const { open, setOpen, anchorRef, triggerRef } = usePopover<HTMLDivElement>();
  const targetSubpage = SWITCHABLE_SUBPAGES.has(currentSegment) ? currentSegment : "gallery";

  function handleSelect(nextId: string) {
    setOpen(false);
    if (nextId !== datasetId) {
      navigate(`/datasets/${nextId}/${targetSubpage}`);
    }
  }

  return (
    <div ref={anchorRef} style={{ position: "relative" }}>
      <button
        ref={triggerRef}
        type="button"
        className="sidebar-switcher-btn"
        aria-label="Switch dataset"
        aria-expanded={open}
        aria-haspopup="dialog"
        data-testid="sidebar-dataset-switcher"
        title={`Switch dataset (${activeName})`}
        onClick={() => setOpen((v) => !v)}
        onKeyDown={(e) => {
          if (open && e.key === "ArrowDown") {
            e.preventDefault();
            e.stopPropagation();
            anchorRef.current?.querySelector<HTMLElement>(".sidebar-switcher-item")?.focus();
          }
        }}
      >
        <span style={{ flex: 1, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
          {activeName}
        </span>
        <ChevronDown
          size={13}
          style={{
            flexShrink: 0, color: "var(--fg-dim)",
            transform: open ? "rotate(180deg)" : "none",
            transition: "transform .15s",
          }}
        />
      </button>

      {open && (
        <div
          role="dialog"
          aria-label="Switch dataset"
          className="sidebar-switcher-popover"
          data-testid="sidebar-dataset-switcher-popover"
          onKeyDown={(e) => {
            if (e.key !== "ArrowDown" && e.key !== "ArrowUp" && e.key !== "Home" && e.key !== "End") return;
            const items = Array.from(
              e.currentTarget.querySelectorAll<HTMLElement>(".sidebar-switcher-item"),
            );
            if (items.length === 0) return;
            const active = document.activeElement as HTMLElement | null;
            const idx = active ? items.indexOf(active) : -1;
            e.preventDefault();
            e.stopPropagation();
            let next = 0;
            if (e.key === "ArrowDown") next = idx >= 0 ? (idx + 1) % items.length : 0;
            else if (e.key === "ArrowUp") next = idx >= 0 ? (idx - 1 + items.length) % items.length : items.length - 1;
            else if (e.key === "End") next = items.length - 1;
            items[next]?.focus();
          }}
        >
          {datasets.map((ds) => {
            const isCurrent = ds.id === datasetId;
            return (
              <button
                key={ds.id}
                type="button"
                className={`sidebar-switcher-item${isCurrent ? " active" : ""}`}
                aria-current={isCurrent ? "true" : undefined}
                onClick={() => handleSelect(ds.id)}
              >
                <span style={{ flex: 1, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                  {ds.name}
                </span>
                <span className="mono" style={{ fontSize: 10.5, color: "var(--fg-dim)", flexShrink: 0 }}>
                  {ds.image_count.toLocaleString()}
                </span>
              </button>
            );
          })}
          <div style={{ borderTop: "1px solid var(--line)", marginTop: 2, paddingTop: 2 }}>
            <NavLink
              to="/datasets"
              className="sidebar-switcher-item"
              style={{ color: "var(--accent-text)", justifyContent: "space-between" }}
              onClick={() => setOpen(false)}
            >
              <span>All datasets</span>
              <span aria-hidden="true">→</span>
            </NavLink>
          </div>
        </div>
      )}
    </div>
  );
}
