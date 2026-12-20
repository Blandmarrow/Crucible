import { memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Maximize2, X } from "lucide-react";
import {
  DEFAULT_W,
  SLOT_H,
  TITLE_H,
  linkColor,
  nodeOff,
  parseWorkflow,
  promptHighlight,
  slotPoint,
  widgetText,
  type ParsedWorkflow,
  type PromptHighlight,
  type WfNode,
} from "../../utils/comfyWorkflow";
import type { GenerationMetadata } from "../../types";
import { isSelfActivationKey } from "../../utils/keyboard";

/**
 * A read-only picture of a ComfyUI UI-format workflow, in plain SVG.
 *
 * Pan and zoom write one `transform` on a single `<g>` straight from the pointer
 * handlers, so dragging never re-renders the nodes (a few hundred nodes stay
 * smooth). React state is only the selected node. The nodes themselves are a
 * memoised layer that re-renders only when the selection or highlight changes.
 *
 * Colours come from the theme tokens (`var(--surface-2)` and so on) so both
 * themes work; only the per-data-type link hues are fixed.
 */

const POS_COLOR = "var(--good)";
const NEG_COLOR = "var(--bad)";
const SAMPLER_COLOR = "var(--info)";
const MIN_K = 0.05;
const MAX_K = 4;

interface View { x: number; y: number; k: number }

const sideColor = (s: "pos" | "neg" | "both") => (s === "neg" ? NEG_COLOR : POS_COLOR);

function linkPath(x1: number, y1: number, x2: number, y2: number): string {
  const dx = Math.max(40, Math.abs(x2 - x1) * 0.5);
  return `M${x1} ${y1}C${x1 + dx} ${y1} ${x2 - dx} ${y2} ${x2} ${y2}`;
}

function clip(text: string, widthPx: number, charPx: number): string {
  const max = Math.max(3, Math.floor(widthPx / charPx));
  return text.length > max ? `${text.slice(0, max - 1)}…` : text;
}

const NodeLayer = memo(function NodeLayer({
  wf,
  hl,
  selected,
  onSelect,
}: {
  wf: ParsedWorkflow;
  hl: PromptHighlight | null;
  selected: string | null;
  onSelect: (id: string, viaKeyboard?: boolean) => void;
}) {
  return (
    <>
      {wf.nodes.map((n) => {
        const off = nodeOff(n.mode);
        const side = hl?.nodes.get(n.id);
        const isSampler = hl?.sampler === n.id;
        const outline = isSampler ? SAMPLER_COLOR : side ? sideColor(side) : null;
        const isSel = selected === n.id;
        const bodyH = n.collapsed ? 0 : n.h;
        const w = n.collapsed ? Math.min(n.w, DEFAULT_W * 0.7) : n.w;
        const slotRows = n.collapsed ? 0 : Math.max(n.inputs.length, n.outputs.length);
        const nodeLabel = `${n.title} (${n.type}) #${n.id}${off ? ` - ${off}` : ""}`;
        return (
          <g
            key={n.id}
            data-testid="workflow-node"
            data-node-id={n.id}
            data-node-type={n.type}
            role="button"
            tabIndex={0}
            aria-label={nodeLabel}
            aria-pressed={isSel}
            opacity={off ? 0.4 : 1}
            style={{ cursor: "pointer" }}
            onClick={(e) => { e.stopPropagation(); onSelect(n.id); }}
            onKeyDown={(e) => {
              if (isSelfActivationKey(e)) {
                e.preventDefault();
                e.stopPropagation();
                onSelect(n.id, true);
              }
            }}
          >
            <title>{nodeLabel}</title>
            <rect
              x={n.x}
              y={n.y - TITLE_H}
              width={w}
              height={TITLE_H + bodyH}
              rx={6}
              fill="var(--surface-2)"
              // The selection is drawn in the text colour: the accent is green in the
              // dark theme, which would read as "on the positive prompt path".
              stroke={isSel ? "var(--fg)" : outline ?? "var(--line-2)"}
              strokeWidth={isSel || outline ? 3 : 1.5}
              strokeDasharray={off === "bypassed" ? "6 4" : undefined}
            />
            <rect x={n.x} y={n.y - TITLE_H} width={w} height={TITLE_H} rx={6} fill="var(--surface-3)" />
            <text x={n.x + 10} y={n.y - TITLE_H / 2 + 5} fontSize={13} fontWeight={600} fill="var(--fg)">
              {clip(n.title + (off ? ` (${off})` : ""), w - 16, 7.4)}
            </text>
            {slotRows > 0 && (
              <>
                {n.inputs.map((s, i) => {
                  const [cx, cy] = slotPoint(n, "in", i);
                  return (
                    <g key={`i${i}`}>
                      <circle cx={cx + 8} cy={cy} r={4} fill={linkColor(s.type) ?? "var(--fg-dim)"} />
                      <text x={cx + 17} y={cy + 4} fontSize={11} fill="var(--fg-mute)">
                        {clip(s.name, w / 2 - 18, 6.2)}
                      </text>
                    </g>
                  );
                })}
                {n.outputs.map((s, i) => {
                  const [cx, cy] = slotPoint(n, "out", i);
                  return (
                    <g key={`o${i}`}>
                      <circle cx={cx - 8} cy={cy} r={4} fill={linkColor(s.type) ?? "var(--fg-dim)"} />
                      <text x={cx - 17} y={cy + 4} fontSize={11} textAnchor="end" fill="var(--fg-mute)">
                        {clip(s.name, w / 2 - 18, 6.2)}
                      </text>
                    </g>
                  );
                })}
                {/* Widget count hint under the slots, when the body has the room. */}
                {n.widgets.length > 0 && n.h > slotRows * SLOT_H + 22 && (
                  <text x={n.x + 10} y={n.y + n.h - 8} fontSize={11} fill="var(--fg-dim)">
                    {`${n.widgets.length} widget value${n.widgets.length === 1 ? "" : "s"}`}
                  </text>
                )}
              </>
            )}
          </g>
        );
      })}
    </>
  );
});

function ValueRow({ name, value }: { name: string | null; value: unknown }) {
  const text = widgetText(value);
  const long = text.length > 160 || text.split("\n").length > 4;
  const [expanded, setExpanded] = useState(false);
  const shown = long && !expanded ? `${text.slice(0, 160)}…` : text;
  return (
    <div style={{ padding: "6px 0", borderBottom: "1px solid var(--line)" }}>
      <div style={{ fontSize: 11, color: "var(--fg-dim)" }}>{name ?? "value"}</div>
      <div style={{ fontSize: 12, color: "var(--fg)", whiteSpace: "pre-wrap", wordBreak: "break-word", fontFamily: typeof value === "string" ? undefined : "monospace" }}>
        {shown === "" ? <span style={{ color: "var(--fg-dim)" }}>(empty)</span> : shown}
      </div>
      {long && (
        <button
          type="button"
          onClick={() => setExpanded(!expanded)}
          style={{ fontSize: 11, color: "var(--accent-text)", background: "none", border: 0, padding: 0, cursor: "pointer" }}
        >
          {expanded ? "Show less" : "Show all"}
        </button>
      )}
    </div>
  );
}

function NodePanel({ node, onClose }: { node: WfNode; onClose: () => void }) {
  const off = nodeOff(node.mode);
  return (
    <div
      data-testid="workflow-node-panel"
      style={{
        position: "absolute", top: 0, right: 0, bottom: 0, width: 300,
        background: "var(--surface-1)", borderLeft: "1px solid var(--line)",
        overflowY: "auto", padding: 12, fontSize: 12,
      }}
    >
      <div style={{ display: "flex", alignItems: "flex-start", gap: 8 }}>
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ fontSize: 13, fontWeight: 600, color: "var(--fg)", wordBreak: "break-word" }}>{node.title}</div>
          <div style={{ color: "var(--fg-mute)", wordBreak: "break-word" }}>
            {node.type} · #{node.id}{off ? ` · ${off}` : ""}
          </div>
        </div>
        <button className="icon-btn" aria-label="Close node details" onClick={onClose} style={{ width: 22, height: 22 }}>
          <X size={13} />
        </button>
      </div>
      <div style={{ marginTop: 8 }}>
        {node.widgets.length === 0 ? (
          <div style={{ color: "var(--fg-dim)" }}>No widget values.</div>
        ) : (
          node.widgets.map((w, i) => <ValueRow key={i} name={w.name} value={w.value} />)
        )}
      </div>
    </div>
  );
}

export default function WorkflowGraph({
  workflow,
  trace,
}: {
  workflow: Record<string, unknown>;
  trace?: GenerationMetadata["trace"];
}) {
  const wf = useMemo(() => parseWorkflow(workflow), [workflow]);
  const hl = useMemo(() => (wf ? promptHighlight(wf, trace) : null), [wf, trace]);
  const byId = useMemo(() => new Map((wf?.nodes ?? []).map((n) => [n.id, n])), [wf]);
  const [selected, setSelected] = useState<string | null>(null);

  const svgRef = useRef<SVGSVGElement>(null);
  const gRef = useRef<SVGGElement>(null);
  const view = useRef<View>({ x: 0, y: 0, k: 1 });
  const moved = useRef(false);
  const fitted = useRef(false);

  const apply = useCallback(() => {
    const v = view.current;
    gRef.current?.setAttribute("transform", `translate(${v.x} ${v.y}) scale(${v.k})`);
  }, []);

  const fit = useCallback(() => {
    const svg = svgRef.current;
    if (!svg || !wf) return;
    const { width, height } = svg.getBoundingClientRect();
    if (width < 10 || height < 10) return;
    const b = wf.bounds;
    const k = Math.min(MAX_K, Math.max(MIN_K, Math.min(width / b.w, height / b.h) * 0.92));
    view.current = {
      k,
      x: (width - b.w * k) / 2 - b.x * k,
      y: (height - b.h * k) / 2 - b.y * k,
    };
    apply();
  }, [wf, apply]);

  // Fit once, as soon as the SVG has a real size (the dialog lays out after mount).
  useEffect(() => {
    const svg = svgRef.current;
    if (!svg || !wf) return;
    fitted.current = false;
    const tryFit = () => {
      if (fitted.current) return;
      const r = svg.getBoundingClientRect();
      if (r.width >= 10 && r.height >= 10) { fitted.current = true; fit(); }
    };
    tryFit();
    if (typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(tryFit);
    ro.observe(svg);
    return () => ro.disconnect();
  }, [wf, fit]);

  // Wheel zoom around the cursor. A native, non-passive listener: React's onWheel
  // is passive, so preventDefault there cannot stop the page behind from scrolling.
  useEffect(() => {
    const svg = svgRef.current;
    if (!svg) return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const r = svg.getBoundingClientRect();
      const px = e.clientX - r.left;
      const py = e.clientY - r.top;
      const v = view.current;
      const k = Math.min(MAX_K, Math.max(MIN_K, v.k * Math.exp(-e.deltaY * 0.0015)));
      const ratio = k / v.k;
      view.current = { k, x: px - (px - v.x) * ratio, y: py - (py - v.y) * ratio };
      apply();
    };
    svg.addEventListener("wheel", onWheel, { passive: false });
    return () => svg.removeEventListener("wheel", onWheel);
  }, [apply, wf]);

  const onPointerDown = (e: React.PointerEvent<SVGSVGElement>) => {
    if (e.button !== 0) return;
    moved.current = false;
    const sx = e.clientX;
    const sy = e.clientY;
    const start = { ...view.current };
    const svg = e.currentTarget;
    const pointerId = e.pointerId;
    const onMove = (m: PointerEvent) => {
      const dx = m.clientX - sx;
      const dy = m.clientY - sy;
      if (!moved.current && Math.hypot(dx, dy) < 4) return;
      if (!moved.current) {
        // Capture once it is a drag, not on press: a captured click goes to the SVG, not
        // the node under it. Uncaptured, a drag released over the backdrop ends in a
        // click on the overlay, which closes the dialog mid-pan.
        try { svg.setPointerCapture(pointerId); } catch { /* pointer already gone */ }
      }
      moved.current = true;
      view.current = { ...start, x: start.x + dx, y: start.y + dy };
      apply();
    };
    const onUp = () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      window.removeEventListener("pointercancel", onUp);
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    window.addEventListener("pointercancel", onUp);
  };

  const onSelect = useCallback((id: string, viaKeyboard = false) => {
    if (!viaKeyboard && moved.current) return; // the click that ends a drag is not a selection
    setSelected(id);
  }, []);

  const linkLayer = useMemo(() => {
    if (!wf) return null;
    return wf.links.map((l) => {
      const a = byId.get(l.from);
      const b = byId.get(l.to);
      if (!a || !b) return null;
      const [x1, y1] = slotPoint(a, "out", l.fromSlot);
      const [x2, y2] = slotPoint(b, "in", l.toSlot);
      const side = hl?.links.get(l.id);
      const faded = nodeOff(a.mode) || nodeOff(b.mode);
      return (
        <path
          key={l.id}
          d={linkPath(x1, y1, x2, y2)}
          fill="none"
          stroke={side ? sideColor(side) : linkColor(l.type) ?? "var(--fg-dim)"}
          strokeWidth={side ? 3.5 : 1.8}
          vectorEffect="non-scaling-stroke"
          opacity={side ? 1 : faded ? 0.2 : hl ? 0.55 : 0.8}
        />
      );
    });
  }, [wf, byId, hl]);

  if (!wf || wf.nodes.length === 0) {
    return (
      <div data-testid="workflow-graph" style={{ padding: 24, color: "var(--fg-mute)", fontSize: 13 }}>
        This workflow has no nodes to draw. The JSON tab shows its raw content.
      </div>
    );
  }

  const selNode = selected ? byId.get(selected) ?? null : null;

  return (
    <div data-testid="workflow-graph" style={{ position: "relative", width: "100%", height: "100%", overflow: "hidden" }}>
      <svg
        ref={svgRef}
        width="100%"
        height="100%"
        role="group"
        aria-label="Workflow node graph"
        style={{ display: "block", background: "var(--bg)", cursor: "grab", touchAction: "none", userSelect: "none" }}
        onPointerDown={onPointerDown}
        onClick={() => { if (!moved.current) setSelected(null); }}
      >
        <g ref={gRef}>
          {wf.groups.map((g, i) => (
            <g key={i}>
              <rect
                x={g.x} y={g.y} width={g.w} height={g.h} rx={8}
                fill={g.color ?? "var(--fg-dim)"} fillOpacity={0.1}
                stroke={g.color ?? "var(--fg-dim)"} strokeOpacity={0.45} strokeWidth={1.5}
              />
              <text x={g.x + 10} y={g.y + 22} fontSize={15} fontWeight={600} fill="var(--fg-mute)">
                {clip(g.title, g.w - 20, 8.5)}
              </text>
            </g>
          ))}
          {linkLayer}
          <NodeLayer wf={wf} hl={hl} selected={selected} onSelect={onSelect} />
        </g>
      </svg>

      <button
        type="button"
        className="btn btn-ghost"
        onClick={fit}
        style={{ position: "absolute", top: 8, left: 8, display: "inline-flex", alignItems: "center", gap: 4 }}
      >
        <Maximize2 size={12} />
        Fit
      </button>

      {hl && (
        <div
          data-testid="workflow-legend"
          style={{
            position: "absolute", left: 8, bottom: 8, display: "flex", gap: 12, padding: "5px 10px",
            background: "var(--surface-1)", border: "1px solid var(--line)", borderRadius: 6,
            fontSize: 11, color: "var(--fg-mute)",
          }}
        >
          <LegendItem color={POS_COLOR} label="Positive prompt path" />
          <LegendItem color={NEG_COLOR} label="Negative prompt path" />
          <LegendItem color={SAMPLER_COLOR} label="Sampler" />
        </div>
      )}

      {selNode && <NodePanel node={selNode} onClose={() => setSelected(null)} />}
    </div>
  );
}

function LegendItem({ color, label }: { color: string; label: string }) {
  return (
    <span style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
      <span style={{ width: 10, height: 10, borderRadius: 2, border: `2px solid ${color}` }} />
      {label}
    </span>
  );
}
