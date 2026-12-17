/**
 * Pure parsing of a ComfyUI *UI-format* workflow (the `workflow` PNG chunk) into
 * what the node graph draws. No React, no DOM, and it never throws: a workflow
 * is untrusted file content, and every field is read defensively.
 *
 * Two link shapes exist in the wild: the classic array
 * `[link_id, origin_id, origin_slot, target_id, target_slot, type]` and the newer
 * object `{id, origin_id, origin_slot, target_id, target_slot, type}`. Both are
 * read; anything else is dropped. A link whose end is not a known node is
 * dropped too (a dangling link), so the renderer never needs to check.
 */

export interface WfSlot {
  name: string;
  type: string;
  /** Widget name when this input is a widget that can also take a link. */
  widget?: string;
}

export interface WfWidget {
  name: string | null;
  value: unknown;
}

export interface WfNode {
  id: string;
  type: string;
  title: string;
  /** Top-left of the node body; the title bar sits above it (LiteGraph). */
  x: number;
  y: number;
  w: number;
  h: number;
  mode: number;
  collapsed: boolean;
  inputs: WfSlot[];
  outputs: WfSlot[];
  widgets: WfWidget[];
  isSubgraph: boolean;
}

export interface WfLink {
  id: string;
  from: string;
  fromSlot: number;
  to: string;
  toSlot: number;
  type: string;
}

export interface WfGroup {
  title: string;
  x: number;
  y: number;
  w: number;
  h: number;
  color: string | null;
}

export interface WfBounds {
  x: number;
  y: number;
  w: number;
  h: number;
}

export interface ParsedWorkflow {
  nodes: WfNode[];
  links: WfLink[];
  groups: WfGroup[];
  bounds: WfBounds;
}

/** LiteGraph geometry the renderer shares with the slot-position maths. */
export const TITLE_H = 30;
export const SLOT_H = 20;
export const DEFAULT_W = 220;
const DEFAULT_H = 80;

function isRecord(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

function num(v: unknown): number | null {
  return typeof v === "number" && Number.isFinite(v) ? v : null;
}

function str(v: unknown): string | null {
  if (typeof v === "string") return v;
  if (typeof v === "number" && Number.isFinite(v)) return String(v);
  return null;
}

/** `[a, b]` or `{0: a, 1: b}` (LiteGraph serialises some vectors both ways). */
function pair(v: unknown): [number, number] | null {
  if (Array.isArray(v)) {
    const a = num(v[0]);
    const b = num(v[1]);
    return a !== null && b !== null ? [a, b] : null;
  }
  if (isRecord(v)) {
    const a = num(v["0"]);
    const b = num(v["1"]);
    return a !== null && b !== null ? [a, b] : null;
  }
  return null;
}

function readSlots(raw: unknown): WfSlot[] {
  if (!Array.isArray(raw)) return [];
  const out: WfSlot[] = [];
  for (const s of raw) {
    if (!isRecord(s)) { out.push({ name: "", type: "*" }); continue; }
    const widget = isRecord(s.widget) ? str(s.widget.name) : null;
    out.push({
      name: str(s.label) ?? str(s.name) ?? "",
      type: str(s.type) ?? "*",
      ...(widget ? { widget } : {}),
    });
  }
  return out;
}

const CONTROL_VALUES = new Set(["fixed", "increment", "decrement", "randomize"]);

/**
 * Name `widgets_values` from the inputs that carry a `widget` key, in order.
 * ComfyUI inserts a hidden "control after generate" value after a seed widget
 * that has no input of its own, so a control word right after a seed is named
 * for what it is instead of shifting every later name by one.
 */
function readWidgets(raw: unknown, inputs: WfSlot[]): WfWidget[] {
  if (Array.isArray(raw)) {
    const names = inputs.filter((i) => i.widget).map((i) => i.widget as string);
    const out: WfWidget[] = [];
    let ni = 0;
    for (let i = 0; i < raw.length; i++) {
      const prev = out[out.length - 1];
      const afterSeed = prev && prev.name !== null && /seed/i.test(prev.name);
      if (afterSeed && typeof raw[i] === "string" && CONTROL_VALUES.has(raw[i] as string)) {
        out.push({ name: "control_after_generate", value: raw[i] });
        continue;
      }
      out.push({ name: ni < names.length ? names[ni] : null, value: raw[i] });
      ni++;
    }
    return out;
  }
  if (isRecord(raw)) {
    return Object.entries(raw).map(([name, value]) => ({ name, value }));
  }
  return [];
}

function readLinks(raw: unknown): WfLink[] {
  if (!Array.isArray(raw)) return [];
  const out: WfLink[] = [];
  for (const l of raw) {
    let id: string | null = null;
    let from: string | null = null;
    let to: string | null = null;
    let fromSlot: number | null = null;
    let toSlot: number | null = null;
    let type = "*";
    if (Array.isArray(l)) {
      id = str(l[0]);
      from = str(l[1]);
      fromSlot = num(l[2]);
      to = str(l[3]);
      toSlot = num(l[4]);
      type = str(l[5]) ?? "*";
    } else if (isRecord(l)) {
      id = str(l.id);
      from = str(l.origin_id);
      fromSlot = num(l.origin_slot);
      to = str(l.target_id);
      toSlot = num(l.target_slot);
      type = str(l.type) ?? "*";
    }
    if (from === null || to === null || fromSlot === null || toSlot === null) continue;
    out.push({ id: id ?? `${from}:${fromSlot}>${to}:${toSlot}`, from, fromSlot, to, toSlot, type });
  }
  return out;
}

/** Parse a UI-format workflow, or `null` when it has no `nodes` array at all. */
export function parseWorkflow(raw: unknown): ParsedWorkflow | null {
  try {
    if (!isRecord(raw) || !Array.isArray(raw.nodes)) return null;

    // Subgraph definitions: a node whose type is a subgraph id is drawn as one box
    // titled with the subgraph's name.
    const subgraphNames = new Map<string, string>();
    if (isRecord(raw.definitions) && Array.isArray(raw.definitions.subgraphs)) {
      for (const sg of raw.definitions.subgraphs) {
        if (isRecord(sg)) {
          const id = str(sg.id);
          if (id) subgraphNames.set(id, str(sg.name) ?? "Subgraph");
        }
      }
    }

    const nodes: WfNode[] = [];
    const seen = new Set<string>();
    raw.nodes.forEach((n, index) => {
      if (!isRecord(n)) return;
      const id = str(n.id);
      if (id === null || seen.has(id)) return;
      seen.add(id);
      const type = str(n.type) ?? "Unknown";
      const inputs = readSlots(n.inputs);
      const outputs = readSlots(n.outputs);
      const pos = pair(n.pos);
      const size = pair(n.size);
      const w = size && size[0] > 0 ? size[0] : DEFAULT_W;
      const h = size && size[1] > 0 ? size[1] : DEFAULT_H;
      // No saved position: a loose grid, so such nodes neither stack nor vanish.
      const x = pos ? pos[0] : (index % 6) * (DEFAULT_W + 40);
      const y = pos ? pos[1] : Math.floor(index / 6) * (DEFAULT_H + 80);
      const sgName = subgraphNames.get(type);
      const flags = isRecord(n.flags) ? n.flags : {};
      nodes.push({
        id,
        type,
        title: str(n.title) ?? sgName ?? type,
        x, y, w, h,
        mode: num(n.mode) ?? 0,
        collapsed: flags.collapsed === true,
        inputs,
        outputs,
        widgets: readWidgets(n.widgets_values, inputs),
        isSubgraph: sgName !== undefined,
      });
    });

    const links = readLinks(raw.links).filter((l) => seen.has(l.from) && seen.has(l.to));

    const groups: WfGroup[] = [];
    if (Array.isArray(raw.groups)) {
      for (const g of raw.groups) {
        if (!isRecord(g) || !Array.isArray(g.bounding) || g.bounding.length < 4) continue;
        const [x, y, w, h] = g.bounding.map(num);
        if (x === null || y === null || w === null || h === null) continue;
        groups.push({ title: str(g.title) ?? "", x, y, w, h, color: str(g.color) });
      }
    }

    return { nodes, links, groups, bounds: computeBounds(nodes, groups) };
  } catch {
    return null;
  }
}

function computeBounds(nodes: WfNode[], groups: WfGroup[]): WfBounds {
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  for (const n of nodes) {
    x0 = Math.min(x0, n.x);
    y0 = Math.min(y0, n.y - TITLE_H);
    x1 = Math.max(x1, n.x + n.w);
    y1 = Math.max(y1, n.y + (n.collapsed ? 0 : n.h));
  }
  for (const g of groups) {
    x0 = Math.min(x0, g.x);
    y0 = Math.min(y0, g.y);
    x1 = Math.max(x1, g.x + g.w);
    y1 = Math.max(y1, g.y + g.h);
  }
  if (!Number.isFinite(x0)) return { x: 0, y: 0, w: 1, h: 1 };
  return { x: x0, y: y0, w: Math.max(1, x1 - x0), h: Math.max(1, y1 - y0) };
}

/** Where a link attaches: the left edge for an input slot, the right for an output. */
export function slotPoint(n: WfNode, side: "in" | "out", slot: number): [number, number] {
  const x = side === "in" ? n.x : n.x + n.w;
  if (n.collapsed) return [x, n.y - TITLE_H / 2];
  return [x, n.y + SLOT_H / 2 + slot * SLOT_H];
}

export type PromptSide = "pos" | "neg" | "both";

export interface PromptHighlight {
  /** node id -> which path it is on. Includes the Reroute nodes walked through. */
  nodes: Map<string, PromptSide>;
  /** link id -> which path it is on. */
  links: Map<string, "pos" | "neg">;
  sampler: string | null;
}

/**
 * Mark the prompt paths from the backend's `trace` (API-graph node ids).
 *
 * The API graph has no `Reroute` nodes, so a UI link from an encoder to the
 * sampler may run encoder -> Reroute -> Reroute -> sampler. For each link into a
 * traced node, walk upstream through Reroutes to the first real node; when that
 * node is traced too, the whole chain (links and Reroutes) is highlighted.
 * Cycles of Reroutes are cut by a visited set.
 */
export function promptHighlight(
  wf: ParsedWorkflow,
  trace: { sampler?: string | number; positive?: (string | number)[]; negative?: (string | number)[] } | undefined,
): PromptHighlight | null {
  try {
    if (!trace) return null;
    const pos = new Set((trace.positive ?? []).map(String));
    const neg = new Set((trace.negative ?? []).map(String));
    const sampler = trace.sampler !== undefined && trace.sampler !== null ? String(trace.sampler) : null;
    if (pos.size === 0 && neg.size === 0 && sampler === null) return null;

    const byId = new Map(wf.nodes.map((n) => [n.id, n]));
    const incoming = new Map<string, WfLink[]>();
    for (const l of wf.links) {
      const arr = incoming.get(l.to);
      if (arr) arr.push(l); else incoming.set(l.to, [l]);
    }
    const sideOf = (id: string): PromptSide | null => {
      const p = pos.has(id);
      const n = neg.has(id);
      return p && n ? "both" : p ? "pos" : n ? "neg" : null;
    };
    const isReroute = (id: string) => byId.get(id)?.type === "Reroute";

    const nodes = new Map<string, PromptSide>();
    for (const id of [...pos, ...neg]) if (byId.has(id)) nodes.set(id, sideOf(id) as PromptSide);
    const links = new Map<string, "pos" | "neg">();

    const traced = new Set<string>([...pos, ...neg, ...(sampler ? [sampler] : [])]);
    for (const target of traced) {
      if (!byId.has(target)) continue;
      for (const first of incoming.get(target) ?? []) {
        // Walk upstream through Reroutes, remembering the chain.
        const chainLinks: WfLink[] = [first];
        const chainNodes: string[] = [];
        const visited = new Set<string>();
        let cur = first;
        while (isReroute(cur.from) && !visited.has(cur.from)) {
          visited.add(cur.from);
          chainNodes.push(cur.from);
          const next = (incoming.get(cur.from) ?? [])[0];
          if (!next) break;
          chainLinks.push(next);
          cur = next;
        }
        const origin = cur.from;
        if (isReroute(origin)) continue; // chain ended on a Reroute with no source
        const oSide = sideOf(origin);
        if (!oSide) continue;
        // The target decides which path a shared node's link belongs to.
        const tSide = sideOf(target);
        const side: "pos" | "neg" =
          oSide === "both" ? (tSide === "neg" ? "neg" : "pos") : oSide;
        for (const l of chainLinks) links.set(l.id, side);
        for (const r of chainNodes) nodes.set(r, side);
      }
    }
    return { nodes, links, sampler: sampler && byId.has(sampler) ? sampler : null };
  } catch {
    return null;
  }
}

/** Link/slot colour by ComfyUI data type. Hues are data, so fixed in both themes. */
const TYPE_COLORS: Record<string, string> = {
  MODEL: "#b39ddb",
  CLIP: "#e6c34a",
  VAE: "#e5694f",
  CONDITIONING: "#e0a060",
  LATENT: "#e05fa0",
  IMAGE: "#5aa9e6",
  MASK: "#6fcf97",
  STRING: "#4fd1c5",
  TEXT: "#4fd1c5",
  INT: "#8f9bd6",
  FLOAT: "#8f9bd6",
  CONTROL_NET: "#7bc47f",
  SAMPLER: "#d9a066",
  SIGMAS: "#c0c0c0",
  NOISE: "#b0b0b0",
  GUIDER: "#8fd6d6",
};

export function linkColor(type: string): string | null {
  return TYPE_COLORS[type.toUpperCase()] ?? null;
}

/** Mode 2 is muted, mode 4 is bypassed; either is "off" for the run. */
export function nodeOff(mode: number): "muted" | "bypassed" | null {
  return mode === 2 ? "muted" : mode === 4 ? "bypassed" : null;
}

/** Display form for a widget value in the side panel. */
export function widgetText(v: unknown): string {
  if (typeof v === "string") return v;
  if (v === null || v === undefined) return "";
  try {
    return typeof v === "object" ? JSON.stringify(v, null, 2) : String(v);
  } catch {
    return String(v);
  }
}
