export interface RunDiffRow {
  section: "hyperparams" | "dataset";
  key: string;
  label: string;
  valueA: string;
  valueB: string;
  changed: boolean;
  delta?: string;
  priority: number;
}

export type DiffValueKind = "lr" | "int" | "float" | "res" | "bool" | "trainer" | "text";
export type DeltaMode = 0 | 2 | "auto";

export const DIFF_DASH = "—";
const MAX_DISPLAY_LEN = 80;

export const asRec = (v: unknown): Record<string, unknown> | null =>
  v != null && typeof v === "object" && !Array.isArray(v)
    ? (v as Record<string, unknown>)
    : null;

export const isMissing = (v: unknown): boolean => v === undefined || v === null || v === "";

export const asNum = (v: unknown): number | null => {
  if (typeof v === "boolean") return null;
  const n =
    typeof v === "number" ? v : typeof v === "string" && v.trim() !== "" ? Number(v) : NaN;
  return Number.isFinite(n) ? n : null;
};

export const asBool = (v: unknown): boolean | null => {
  if (v === true || v === "true" || v === 1) return true;
  if (v === false || v === "false" || v === 0) return false;
  return null;
};

export const humanizeKey = (k: string): string => {
  const s = k.replace(/[._/]+/g, " ").trim();
  return s ? s[0].toUpperCase() + s.slice(1) : k;
};

const truncateDisplay = (text: string): string =>
  text.length > MAX_DISPLAY_LEN ? `${text.slice(0, MAX_DISPLAY_LEN - 1)}…` : text;

export function normalizeResList(v: unknown): number[] | null {
  if (Array.isArray(v)) {
    const nums = [
      ...new Set(v.map(asNum).filter((n): n is number => n !== null && n > 0)),
    ].sort((a, b) => a - b);
    return nums.length ? nums : null;
  }
  const n = asNum(v);
  return n !== null && n > 0 ? [n] : null;
}

export function rawValuesEqual(a: unknown, b: unknown, kind?: DiffValueKind): boolean {
  if (isMissing(a) && isMissing(b)) return true;
  if (isMissing(a) || isMissing(b)) return false;

  if (kind === "bool" || typeof a === "boolean" || typeof b === "boolean") {
    const ba = asBool(a);
    const bb = asBool(b);
    if (ba !== null && bb !== null) return ba === bb;
  }
  if (kind === "res") {
    const ra = normalizeResList(a);
    const rb = normalizeResList(b);
    if (ra && rb) {
      return ra.length === rb.length && ra.every((n, i) => Math.abs(n - rb[i]) <= 1e-9);
    }
  }
  const na = asNum(a);
  const nb = asNum(b);
  if (na !== null && nb !== null) {
    return Math.abs(na - nb) <= 1e-12 * Math.max(1, Math.abs(na), Math.abs(nb));
  }
  if (Array.isArray(a) && Array.isArray(b)) {
    return a.length === b.length && a.every((item, idx) => rawValuesEqual(item, b[idx]));
  }
  const recA = asRec(a);
  const recB = asRec(b);
  if (recA && recB) {
    const keysA = Object.keys(recA).filter((k) => !isMissing(recA[k]));
    const keysB = Object.keys(recB).filter((k) => !isMissing(recB[k]));
    if (keysA.length !== keysB.length) return false;
    return keysA.every((k) => rawValuesEqual(recA[k], recB[k]));
  }
  return String(a).trim() === String(b).trim();
}

export function signedDelta(
  a: number | null,
  b: number | null,
  dec: DeltaMode | 3 | 4,
): string | undefined {
  if (a === null || b === null || Math.abs(b - a) < 1e-12) return undefined;
  const abs = Math.abs(b - a);
  const sign = b > a ? "+" : "−";
  if (dec === "auto") {
    const text = Number.isInteger(abs)
      ? Math.round(abs).toLocaleString()
      : String(Number(abs.toPrecision(4)));
    return Number(abs.toPrecision(4)) === 0 ? undefined : `${sign}${text}`;
  }
  if (dec === 0) {
    const rounded = Math.round(abs);
    return rounded === 0 ? undefined : `${sign}${rounded.toLocaleString()}`;
  }
  const formatted = abs.toFixed(dec);
  return Number(formatted) === 0 ? undefined : `${sign}${formatted}`;
}

export function addDiffRow(
  rows: RunDiffRow[],
  section: RunDiffRow["section"],
  key: string,
  label: string,
  valueA: string,
  valueB: string,
  changed: boolean,
  priority: number,
  delta?: string,
) {
  if (valueA === DIFF_DASH && valueB === DIFF_DASH && !changed) return;
  rows.push({
    section,
    key,
    label,
    valueA,
    valueB,
    changed,
    delta: changed ? delta : undefined,
    priority,
  });
}

export function formatDiffVal(v: unknown, kind: DiffValueKind = "text"): string {
  if (isMissing(v)) return DIFF_DASH;
  if (kind === "lr") {
    if (Array.isArray(v)) {
      return v.map((item) => formatDiffVal(item, "lr")).filter((s) => s !== DIFF_DASH).join(", ") || DIFF_DASH;
    }
    const n = asNum(v);
    if (n === 0) return "0";
    if (n !== null && n > 0) {
      return n < 0.01
        ? n.toExponential(2).replace(/\.?0+e/, "e")
        : String(Number(n.toPrecision(3)));
    }
    return typeof v === "string" && v.trim() ? truncateDisplay(v.trim()) : DIFF_DASH;
  }
  if (kind === "res") {
    const u = normalizeResList(v);
    if (u) {
      if (u.length === 1) return `${Math.round(u[0])}px`;
      if (u.length <= 4) return `${u.map((n) => Math.round(n)).join("/")}px`;
      return `${Math.round(u[0])}–${Math.round(u[u.length - 1])}px`;
    }
    return typeof v === "string" && v.trim() ? truncateDisplay(v.trim()) : DIFF_DASH;
  }
  if (kind === "trainer") {
    return v === "aitoolkit" ? "AI-Toolkit" : v === "generic" ? "Generic" : String(v);
  }
  if (kind === "bool" || typeof v === "boolean") {
    const b = asBool(v);
    if (b !== null) return b ? "Yes" : "No";
  }
  if (kind === "int" || kind === "float" || typeof v === "number") {
    const n = asNum(v);
    if (n !== null) {
      return kind === "int" || (Number.isInteger(n) && kind !== "float")
        ? Math.round(n).toLocaleString()
        : String(Number(n.toPrecision(4)));
    }
  }
  if (Array.isArray(v)) {
    const parts = v.map((item) => formatDiffVal(item)).filter((s) => s !== DIFF_DASH);
    if (!parts.length) return DIFF_DASH;
    const joined = parts.join(", ");
    return joined.length <= MAX_DISPLAY_LEN ? joined : `${v.length} items (${truncateDisplay(joined)})`;
  }
  if (asRec(v)) return truncateDisplay(JSON.stringify(v));
  return truncateDisplay(String(v).trim()) || DIFF_DASH;
}
