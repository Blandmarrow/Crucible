import type { FilterSpec } from "../api/health";

/**
 * A gallery deep link to "the images this filter selects" (M12): a `FilterSpec` plus
 * the label its chip shows. Carried as `?filter=<encoded>` in the routed gallery and
 * as `PaneView.filter` inside a pane, applied once on arrival and then consumed. See
 * `docs/dev/gallery/state.md` § The `?filter=` deep link.
 */
export interface FilterLink {
  label: string;
  spec: FilterSpec;
}

type Kind =
  | "bool"
  | "int"
  | "num"
  | "str"
  | "flag"
  | "scoreField"
  | "scoreFilters"
  | "captionMatch"
  | "subfolder"
  | "labelIds"
  | "labelMatch"
  | "licenseIds"
  | "runId"
  | "yesNo"
  | "typical"
  | "setPart"
  | "attrFilter";

/** Every key a link may carry, and what its value must be. Closed: an unknown key or a
 *  wrong value rejects the whole link rather than half-applying it, since an ignored
 *  key would show more images than the link promised. Mirrors
 *  `backend/schemas/health.py::FilterSpec`. */
export const FILTER_SPEC_KINDS: Record<keyof FilterSpec, Kind> = {
  captioned: "bool",
  search: "str",
  min_score: "num",
  max_score: "num",
  max_score_lt: "num",
  score_field: "scoreField",
  score_is_null: "bool",
  quality_flag: "flag",
  file_size_min: "int",
  file_size_max: "int",
  mp_min: "num",
  mp_max: "num",
  ar_min: "num",
  ar_max: "num",
  short_side_max: "int",
  scores_stale: "bool",
  in_rejects: "bool",
  format_filter: "str",
  score_filters: "scoreFilters",
  subfolder: "subfolder",
  source_video_id: "runId",
  detection_label: "str",
  detection_label_exact: "str",
  detection_score_min: "num",
  detection_score_max: "num",
  detection_score_null: "bool",
  mask_coverage_min: "num",
  mask_coverage_max: "num",
  detection_count_min: "int",
  detection_count_max: "int",
  caption_words_min: "int",
  caption_words_max: "int",
  caption_tokens_min: "int",
  caption_tokens_max: "int",
  license_filter: "licenseIds",
  license_missing: "bool",
  label_filter: "labelIds",
  label_match: "labelMatch",
  label_missing: "bool",
  caption_match: "captionMatch",
  look_for_run: "runId",
  look_for_answer: "yesNo",
  content_group: "runId",
  content_typical: "typical",
  image_set: "runId",
  image_set_part: "setPart",
  attr_filter: "attrFilter",
  attr_stale: "bool",
};

/** `utils.ALLOWED_FLAG_KEYS` and `services/image_filters.py::_ALLOWED_SCORE_FIELDS`: a value
 *  outside them is a 400 from `GET /images/`, which would leave the gallery reading
 *  "No images found" with the chip still on. Checked here so such a link is refused. */
export const QUALITY_FLAG_KEYS: readonly string[] = [
  "is_blurry", "is_noisy", "is_uniform", "has_watermark", "is_duplicate", "is_nsfw", "has_ai_artifacts", "has_negations", "gate_rejected",
];
const SCORE_FIELD_KEYS: readonly string[] = [
  "aesthetic_score", "blur_score", "noise_score", "uniformity_score", "watermark_score",
  "color_score", "saturation_score", "luminance_score", "style_similarity_score",
];
/** `utils.CAPTION_MATCH_VALUES`. */
const CAPTION_MATCH_KEYS: readonly string[] = ["no", "unchecked", "stale", "needs_check"];

/** Keys that a toolbar control holds once a link is applied, so a chip never carries
 *  them (`license_missing: false`, `label_missing: false`, and multi-element
 *  `license_filter` excepted, since toolbar selects cannot express them). */
const CONTROL_KEYS = new Set([
  "captioned", "search", "quality_flag", "subfolder", "label_filter", "label_match",
  "content_group", "content_typical", "score_filters", "detection_label", "source_video_id",
  "attr_filter", "attr_stale",
]);

const LABEL_MAX = 200;
// A bound well past any real count, pixel size or file size in bytes, and inside SQLite's integer range.
const INT_MAX = 1_000_000_000_000;

/** A subfolder becomes a path filter: no `..` segment, no leading separator. "" is the root. */
function validSubfolder(v: unknown): boolean {
  if (typeof v !== "string" || v.length > 500) return false;
  if (v.startsWith("/") || v.startsWith("\\")) return false;
  return !v.split(/[\\/]/).includes("..");
}

/** `label_filter` as `ImageFilterParams` takes it: a JSON array of 1-100 label ids. */
export function parseLabelIds(v: unknown): string[] | null {
  if (typeof v !== "string" || v.length > 10_000) return null;
  let arr: unknown;
  try { arr = JSON.parse(v); } catch { return null; }
  if (!Array.isArray(arr) || arr.length < 1 || arr.length > 100) return null;
  if (!arr.every((x) => typeof x === "string" && x.trim().length >= 1 && x.length <= 64)) return null;
  return arr as string[];
}

/** `license_filter` as `ImageFilterParams` takes it: a JSON array of 1+ non-empty ids. */
export function parseLicenseIds(v: unknown): string[] | null {
  if (typeof v !== "string" || v.length > 10_000) return null;
  let arr: unknown;
  try { arr = JSON.parse(v); } catch { return null; }
  if (!Array.isArray(arr) || arr.length < 1 || arr.length > 50) return null;
  if (!arr.every((x) => typeof x === "string" && x.trim().length >= 1 && x.length <= 200)) return null;
  return arr as string[];
}

export interface ParsedScoreFilter {
  field: string;
  min?: number;
  max?: number;
}

/** `score_filters` as `ImageFilterParams` takes it: a JSON array of `{field, min?, max?}`. */
export function parseScoreFilters(v: unknown): ParsedScoreFilter[] | null {
  if (typeof v !== "string" || v.length > 10_000) return null;
  let arr: unknown;
  try { arr = JSON.parse(v); } catch { return null; }
  if (!Array.isArray(arr) || arr.length < 1 || arr.length > 20) return null;
  const out: ParsedScoreFilter[] = [];
  for (const item of arr) {
    if (!item || typeof item !== "object" || Array.isArray(item)) return null;
    const { field, min, max } = item as { field?: unknown; min?: unknown; max?: unknown };
    if (typeof field !== "string" || !SCORE_FIELD_KEYS.includes(field)) return null;
    if (min !== undefined && min !== null && (typeof min !== "number" || !Number.isFinite(min))) return null;
    if (max !== undefined && max !== null && (typeof max !== "number" || !Number.isFinite(max))) return null;
    out.push({
      field,
      ...(typeof min === "number" ? { min } : {}),
      ...(typeof max === "number" ? { max } : {}),
    });
  }
  return out;
}

export interface ParsedAttrFilterClause {
  axis: string;
  op: "in" | "all" | "not_in" | "missing" | "present";
  values?: string[];
}

const ATTR_OPS = new Set(["in", "all", "not_in", "missing", "present"]);

/** `attr_filter` as `ImageFilterParams` takes it: a JSON array of `{axis, op, values?}`. */
export function parseAttrFilter(v: unknown): ParsedAttrFilterClause[] | null {
  if (typeof v !== "string" || v.length > 20_000) return null;
  let arr: unknown;
  try { arr = JSON.parse(v); } catch { return null; }
  if (!Array.isArray(arr) || arr.length < 1 || arr.length > 20) return null;
  const out: ParsedAttrFilterClause[] = [];
  for (const item of arr) {
    if (!item || typeof item !== "object" || Array.isArray(item)) return null;
    const { axis, op, values } = item as { axis?: unknown; op?: unknown; values?: unknown };
    if (typeof axis !== "string" || !axis.trim() || axis.length > 64) return null;
    const effOp = op === undefined ? "in" : op;
    if (typeof effOp !== "string" || !ATTR_OPS.has(effOp)) return null;
    if (effOp === "missing" || effOp === "present") {
      if (values !== undefined && (!Array.isArray(values) || values.length > 0)) return null;
      out.push({ axis: axis.trim().toLowerCase(), op: effOp as ParsedAttrFilterClause["op"] });
    } else {
      if (!Array.isArray(values) || values.length < 1 || values.length > 64) return null;
      if (!values.every((x) => typeof x === "string" && x.trim().length >= 1 && x.length <= 64)) return null;
      out.push({
        axis: axis.trim().toLowerCase(),
        op: effOp as ParsedAttrFilterClause["op"],
        values: (values as string[]).map((x) => x.trim().toLowerCase()),
      });
    }
  }
  return out;
}

function valid(kind: Kind, v: unknown): boolean {
  switch (kind) {
    case "bool": return typeof v === "boolean";
    case "int": return typeof v === "number" && Number.isInteger(v) && Math.abs(v) <= INT_MAX;
    case "num": return typeof v === "number" && Number.isFinite(v);
    case "str": return typeof v === "string" && v.length <= 500;
    case "flag": return typeof v === "string" && QUALITY_FLAG_KEYS.includes(v);
    case "scoreField": return typeof v === "string" && SCORE_FIELD_KEYS.includes(v);
    case "scoreFilters": return parseScoreFilters(v) !== null;
    case "subfolder": return validSubfolder(v);
    case "labelIds": return parseLabelIds(v) !== null;
    case "labelMatch": return v === "any" || v === "all";
    case "licenseIds": return parseLicenseIds(v) !== null;
    case "captionMatch": return typeof v === "string" && CAPTION_MATCH_KEYS.includes(v);
    case "runId": return typeof v === "string" && v.length >= 1 && v.length <= 36;
    case "yesNo": return v === "yes" || v === "no";
    case "typical": return v === "most" || v === "least";
    case "setPart": return v === "keep" || v === "extra" || v === "runner_up";
    case "attrFilter": return parseAttrFilter(v) !== null;
  }
}

/** A link's `FilterSpec`, checked; null when anything about it is wrong.
 *
 *  `asChip` is for a chip read back from the `gallery-state-*` blob: it must not hold
 *  a key a toolbar control owns, since it is spread last into the request and would
 *  override the control silently. */
export function sanitizeFilterSpec(raw: unknown, { asChip = false } = {}): FilterSpec | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const out: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(raw)) {
    if (v === null || v === undefined) continue;
    // Own keys only: `__proto__` or `constructor` must not find a kind on the prototype.
    if (!Object.hasOwn(FILTER_SPEC_KINDS, k)) return null;
    if (!valid(FILTER_SPEC_KINDS[k as keyof FilterSpec], v)) return null;
    if (asChip) {
      if (CONTROL_KEYS.has(k)) return null;
      if ((k === "license_missing" || k === "label_missing") && v === true) return null;
      if (k === "license_filter" && (parseLicenseIds(v)?.length ?? 0) === 1) return null;
    }
    out[k] = v;
  }
  if (Object.keys(out).length === 0) return null;
  // A narrowing key without what it narrows is a 400 from `GET /images/`: an empty grid
  // with the chip on. Refused whole instead, like any link that cannot mean what it says.
  if (out.content_typical !== undefined && out.content_group === undefined) return null;
  if (out.look_for_answer !== undefined && out.look_for_run === undefined) return null;
  if (out.image_set_part !== undefined && out.image_set === undefined) return null;
  if (out.label_missing === true && out.label_filter !== undefined) return null;
  return out as FilterSpec;
}

/** A link's spec and label, checked; null when anything about it is wrong. */
export function sanitizeFilterLink(raw: unknown, { asChip = false } = {}): FilterLink | null {
  if (!raw || typeof raw !== "object") return null;
  const { label, spec } = raw as { label?: unknown; spec?: unknown };
  if (typeof label !== "string" || !label.trim() || label.length > LABEL_MAX) return null;
  const cleanSpec = sanitizeFilterSpec(spec, { asChip });
  return cleanSpec ? { label, spec: cleanSpec } : null;
}

// base64url over UTF-8, so a label in any script survives the URL.
function toB64Url(text: string): string {
  const bytes = new TextEncoder().encode(text);
  let bin = "";
  for (const b of bytes) bin += String.fromCharCode(b);
  return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function fromB64Url(s: string): string {
  const b64 = s.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((s.length + 3) % 4);
  const bin = atob(b64);
  return new TextDecoder().decode(Uint8Array.from(bin, (c) => c.charCodeAt(0)));
}

export function encodeFilterLink(link: FilterLink): string {
  const spec = Object.fromEntries(Object.entries(link.spec).filter(([, v]) => v !== null && v !== undefined));
  return toB64Url(JSON.stringify({ label: link.label, spec }));
}

export function decodeFilterLink(encoded: string): FilterLink | null {
  try {
    return sanitizeFilterLink(JSON.parse(fromB64Url(encoded)));
  } catch {
    return null;
  }
}
