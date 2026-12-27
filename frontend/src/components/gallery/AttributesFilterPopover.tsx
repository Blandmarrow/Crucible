import { useId } from "react";
import { SlidersHorizontal } from "lucide-react";

import type { AttrFilterClause, AttributeAxis } from "../../api/attributes";
import { usePopover } from "../../hooks/usePopover";

interface Props {
  axes: AttributeAxis[];
  clauses: AttrFilterClause[];
  attrStale: boolean | null;
  onChange: (clauses: AttrFilterClause[], attrStale: boolean | null) => void;
  /** Render inline inside a card (ExportPage) instead of as a toolbar popover (GalleryPage). */
  inline?: boolean;
}

/**
 * Faceted dataset attribute filter control. Hidden completely when `axes.length === 0`.
 * Used as a toolbar popover in `GalleryPage` and inline in `ExportPage`.
 */
export default function AttributesFilterPopover({ axes, clauses, attrStale, onChange, inline = false }: Props) {
  const popover = usePopover();
  const panelId = useId();

  if (axes.length === 0) return null;

  const clauseByAxis = new Map(clauses.map((c) => [c.axis, c]));
  const activeCount = clauses.length + (attrStale !== null ? 1 : 0);

  const setAxisClause = (axisKey: string, next: AttrFilterClause | null) => {
    const filtered = clauses.filter((c) => c.axis !== axisKey);
    onChange(next ? [...filtered, next] : filtered, attrStale);
  };

  const toggleValue = (axis: AttributeAxis, valueKey: string) => {
    const cur = clauseByAxis.get(axis.key);
    const curVals = cur && (cur.op === "in" || cur.op === "all" || cur.op === "not_in") ? (cur.values ?? []) : [];
    const nextVals = curVals.includes(valueKey)
      ? curVals.filter((v) => v !== valueKey)
      : [...curVals, valueKey];
    if (nextVals.length === 0) {
      setAxisClause(axis.key, null);
    } else {
      const nextOp = cur && (cur.op === "in" || cur.op === "all" || cur.op === "not_in") ? cur.op : "in";
      setAxisClause(axis.key, { axis: axis.key, op: nextOp, values: nextVals });
    }
  };

  const setOp = (axisKey: string, op: AttrFilterClause["op"]) => {
    const cur = clauseByAxis.get(axisKey);
    if (op === "missing" || op === "present") {
      if (cur?.op === op) {
        setAxisClause(axisKey, null);
      } else {
        setAxisClause(axisKey, { axis: axisKey, op });
      }
      return;
    }
    const vals = cur?.values ?? [];
    if (vals.length > 0) {
      setAxisClause(axisKey, { axis: axisKey, op, values: vals });
    }
  };

  const body = (
    <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
          <span style={{ fontSize: 11.5, color: "var(--fg-dim)", fontWeight: 500 }}>Staleness:</span>
          {(
            [
              { label: "Any", val: null },
              { label: "Stale only", val: true },
              { label: "Fresh only", val: false },
            ] as const
          ).map((opt) => (
            <button
              key={String(opt.val)}
              type="button"
              className={attrStale === opt.val ? "btn sm primary" : "btn sm"}
              style={{ fontSize: 11, padding: "2px 7px", height: "auto" }}
              onClick={() => onChange(clauses, opt.val)}
              data-testid={`attr-filter-stale-${opt.val === null ? "any" : String(opt.val)}`}
            >
              {opt.label}
            </button>
          ))}
        </div>
        {activeCount > 0 && (
          <button
            type="button"
            className="btn ghost sm"
            style={{ fontSize: 11 }}
            onClick={() => onChange([], null)}
            data-testid="attr-filter-clear"
          >
            Clear attributes
          </button>
        )}
      </div>

      <div style={{ display: "flex", flexDirection: "column", gap: 10, maxHeight: inline ? 280 : 340, overflowY: "auto" }}>
        {axes.map((axis) => {
          const cur = clauseByAxis.get(axis.key);
          const selectedVals = cur?.values ?? [];
          return (
            <div
              key={axis.id}
              style={{ borderTop: "1px solid var(--line)", paddingTop: 8, display: "flex", flexDirection: "column", gap: 6 }}
              data-testid={`attr-filter-axis-${axis.key}`}
            >
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 6 }}>
                <span style={{ fontSize: 12, fontWeight: 600 }}>
                  {axis.display_name}
                  <span style={{ fontSize: 11, color: "var(--fg-mute)", fontWeight: 400, marginLeft: 4 }}>
                    ({axis.tagged_count} tagged)
                  </span>
                </span>
                <div style={{ display: "flex", gap: 4 }}>
                  <button
                    type="button"
                    className={cur?.op === "missing" ? "btn sm primary" : "btn sm"}
                    style={{ fontSize: 10.5, padding: "1px 6px", height: "auto" }}
                    onClick={() => setOp(axis.key, "missing")}
                    data-testid={`attr-filter-${axis.key}-missing`}
                  >
                    Untagged
                  </button>
                  {selectedVals.length > 0 && (
                    <select
                      className="input"
                      aria-label={`${axis.display_name} match mode`}
                      value={cur?.op ?? "in"}
                      onChange={(e) => setOp(axis.key, e.target.value as AttrFilterClause["op"])}
                      style={{ fontSize: 10.5, padding: "1px 4px", height: 22, width: "auto" }}
                    >
                      <option value="in">Any</option>
                      {axis.kind === "multi" && <option value="all">All</option>}
                      <option value="not_in">Exclude</option>
                    </select>
                  )}
                </div>
              </div>

              <div style={{ display: "flex", flexWrap: "wrap", gap: 5 }}>
                {axis.allowed_values.map((v) => {
                  const active = selectedVals.includes(v.key);
                  const count = axis.value_counts[v.key] ?? 0;
                  return (
                    <button
                      key={v.key}
                      type="button"
                      className={active ? "btn sm primary" : "btn sm"}
                      style={{ fontSize: 11, padding: "2px 7px", height: "auto" }}
                      onClick={() => toggleValue(axis, v.key)}
                      data-testid={`attr-filter-${axis.key}-${v.key}`}
                    >
                      {v.label || v.key}
                      <span style={{ opacity: 0.7, marginLeft: 4 }}>{count}</span>
                    </button>
                  );
                })}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );

  if (inline) {
    return (
      <div className="card" style={{ padding: 12 }} data-testid="export-attributes-filter">
        {body}
      </div>
    );
  }

  return (
    <div ref={popover.anchorRef} style={{ position: "relative" }}>
      <button
        ref={popover.triggerRef}
        type="button"
        className={activeCount > 0 ? "btn sm primary" : "btn sm"}
        aria-expanded={popover.open}
        aria-controls={panelId}
        onClick={() => popover.setOpen((o) => !o)}
        style={{ whiteSpace: "nowrap" }}
        data-testid="gallery-attributes-filter-trigger"
      >
        <SlidersHorizontal size={12} />
        Attributes{activeCount > 0 ? ` (${activeCount})` : ""}
      </button>

      {popover.open && (
        <div
          id={panelId}
          role="dialog"
          aria-label="Filter by attributes"
          className="card"
          data-testid="gallery-attributes-filter-popover"
          style={{
            position: "absolute",
            top: "calc(100% + 6px)",
            left: 0,
            zIndex: 60,
            width: 380,
            maxWidth: "90vw",
            padding: 12,
            boxShadow: "var(--shadow-lg, 0 10px 30px rgba(0,0,0,0.35))",
          }}
        >
          {body}
        </div>
      )}
    </div>
  );
}
