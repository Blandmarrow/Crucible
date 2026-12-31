import type {
  TrainingDatasetSummary,
  TrainingRunDetail,
  TrainingRunSummary,
} from "../types/training";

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

export interface RunComparisonDiff {
  changedCount: number;
  topDiffs: RunDiffRow[];
  hyperparamRows: RunDiffRow[];
  datasetRows: RunDiffRow[];
  hasAttributes: boolean;
}

export interface HotCulpritEntry {
  imageId: string;
  maxCosine: number;
  flagged: boolean;
  hitCount: number;
  worstStep: number;
  worstRunName: string;
  steps: number[];
}

type Kind = "lr" | "int" | "float" | "res" | "bool" | "trainer" | "text";
type HpSpec = readonly [string, string, number, readonly string[], Kind?, (0 | 2)?];

const DASH = "—";
const CONTAINERS = new Set(["model", "network", "train", "datasets", "sample"]);

// Paths: `$field` reads TrainingRunSummary, `section.key` reads nested map, bare `key` reads flat hyperparams.
const HP_SPECS: readonly HpSpec[] = [
  ["lr", "Learning rate", 100, ["train.lr", "lr", "learning_rate"], "lr"],
  ["base_model", "Base model", 98, ["$base_model", "model.name"]],
  ["base_model_arch", "Architecture", 97, ["$base_model_arch", "model.arch"]],
  ["rank", "LoRA rank", 96, ["network.linear", "linear", "rank", "network_dim", "lora_rank"], "int", 0],
  ["steps", "Steps", 95, ["train.steps", "steps", "max_train_steps"], "int", 0],
  ["optimizer", "Optimizer", 94, ["train.optimizer", "optimizer", "optimizer_type"]],
  ["resolution", "Resolution", 93, ["dataset0.resolution", "resolution"], "res"],
  ["alpha", "LoRA alpha", 92, ["network.linear_alpha", "linear_alpha", "alpha", "network_alpha", "lora_alpha"], "int", 0],
  ["unet_lr", "UNet LR", 91, ["train.unet_lr", "unet_lr"], "lr"],
  ["text_encoder_lr", "Text encoder LR", 90, ["train.text_encoder_lr", "text_encoder_lr"], "lr"],
  ["batch_size", "Batch size", 89, ["train.batch_size", "batch_size", "train_batch_size"], "int", 0],
  ["lr_scheduler", "LR scheduler", 88, ["train.lr_scheduler", "lr_scheduler"]],
  ["gradient_accumulation", "Grad accum", 87, ["train.gradient_accumulation", "train.gradient_accumulation_steps", "gradient_accumulation", "gradient_accumulation_steps"], "int", 0],
  ["network_type", "Network type", 86, ["network.type", "network_type"]],
  ["trainer", "Trainer", 85, ["$trainer"], "trainer"],
  ["caption_dropout_rate", "Caption dropout", 84, ["dataset0.caption_dropout_rate", "caption_dropout_rate"], "float", 2],
  ["loss_type", "Loss type", 83, ["train.loss_type", "loss_type"]],
  ["num_repeats", "Repeats", 82, ["dataset0.num_repeats", "num_repeats"], "int", 0],
  ["train_text_encoder", "Train text encoder", 81, ["train.train_text_encoder", "train_text_encoder"], "bool"],
  ["noise_scheduler", "Noise scheduler", 80, ["train.noise_scheduler", "noise_scheduler"]],
  ["timestep_type", "Timestep type", 79, ["train.timestep_type", "timestep_type"]],
  ["dtype", "Precision", 78, ["train.dtype", "dtype"]],
  ["train_unet", "Train UNet", 77, ["train.train_unet", "train_unet"], "bool"],
  ["conv", "Conv rank", 76, ["network.conv", "conv", "conv_dim"], "int", 0],
  ["conv_alpha", "Conv alpha", 75, ["network.conv_alpha", "conv_alpha"], "int", 0],
  ["do_differential_guidance", "Diff. guidance", 74, ["train.do_differential_guidance", "do_differential_guidance"], "bool"],
  ["differential_guidance_scale", "Diff. guidance scale", 73, ["train.differential_guidance_scale", "differential_guidance_scale"], "float", 2],
  ["blank_prompt_preservation", "Blank prompt pres.", 72, ["train.blank_prompt_preservation", "blank_prompt_preservation"], "bool"],
  ["diff_output_preservation", "Diff output pres.", 71, ["train.diff_output_preservation", "diff_output_preservation"], "bool"],
  ["diff_output_preservation_multiplier", "Diff output pres. mult", 70, ["train.diff_output_preservation_multiplier", "diff_output_preservation_multiplier"], "float", 2],
];

const CONSUMED_PATHS = new Set(HP_SPECS.flatMap(([, , , paths]) => paths));

const asRec = (v: unknown): Record<string, unknown> | null =>
  v != null && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : null;

const asNum = (v: unknown): number | null => {
  const n = typeof v === "number" ? v : typeof v === "string" && v.trim() !== "" ? Number(v) : NaN;
  return Number.isFinite(n) ? n : null;
};

const humanize = (k: string): string => {
  const s = k.replace(/[._/]+/g, " ").trim();
  return s ? s[0].toUpperCase() + s.slice(1) : k;
};

const signedDelta = (a: number | null, b: number | null, dec: number): string | undefined => {
  if (a === null || b === null || Math.abs(b - a) < 1e-9) return undefined;
  const abs = Math.abs(b - a);
  return `${b > a ? "+" : "−"}${dec === 0 ? Math.round(abs).toLocaleString() : abs.toFixed(dec)}`;
};

function addRow(
  rows: RunDiffRow[], section: RunDiffRow["section"], key: string, label: string,
  valueA: string, valueB: string, priority: number, delta?: string,
) {
  if (valueA === DASH && valueB === DASH) return;
  const changed = valueA !== valueB;
  rows.push({ section, key, label, valueA, valueB, changed, delta: changed ? delta : undefined, priority });
}

function formatVal(v: unknown, kind: Kind = "text"): string {
  if (v === undefined || v === null || v === "") return DASH;
  if (kind === "lr") {
    const n = asNum(v);
    return n !== null && n > 0
      ? (n < 0.01 ? n.toExponential(2).replace(/\.?0+e/, "e") : String(Number(n.toPrecision(3))))
      : (typeof v === "string" && v.trim() ? v.trim() : DASH);
  }
  if (kind === "res") {
    if (Array.isArray(v)) {
      const u = [...new Set(v.map(asNum).filter((n): n is number => n !== null && n > 0))].sort((a, b) => a - b);
      return u.length === 0 ? DASH : u.length === 1 ? `${u[0]}px` : u.length === 2 ? `${u[0]}/${u[1]}px` : `${u[0]}–${u[u.length - 1]}px`;
    }
    const n = asNum(v);
    return n !== null && n > 0 ? `${Math.round(n)}px` : (typeof v === "string" && v.trim() ? v.trim() : DASH);
  }
  if (kind === "trainer") return v === "aitoolkit" ? "AI-Toolkit" : v === "generic" ? "Generic" : String(v);
  if (kind === "bool" || typeof v === "boolean") {
    if (v === true || v === "true" || v === 1) return "Yes";
    if (v === false || v === "false" || v === 0) return "No";
  }
  if (kind === "int" || kind === "float" || typeof v === "number") {
    const n = asNum(v);
    if (n !== null) return kind === "int" || (Number.isInteger(n) && kind !== "float") ? Math.round(n).toLocaleString() : String(Number(n.toPrecision(4)));
  }
  if (Array.isArray(v)) return v.map((i) => formatVal(i)).filter((s) => s !== DASH).join(", ") || DASH;
  return String(v).trim() || DASH;
}

const isShortScalar = (v: unknown): boolean =>
  typeof v === "boolean" ||
  (typeof v === "number" && Number.isFinite(v)) ||
  (typeof v === "string" && v.trim().length > 0 && v.trim().length <= 60) ||
  (Array.isArray(v) && v.length > 0 && v.length <= 4 &&
    v.every((i) => typeof i === "number" || typeof i === "string" || typeof i === "boolean") &&
    formatVal(v).length <= 60);

/** Flatten canonical path values + remaining unconsumed short scalar hyperparams in one pass. */
function extractHp(run: TrainingRunSummary): { byPath: Map<string, unknown>; extras: Map<string, unknown> } {
  const raw = asRec(run.parsed_hyperparams_json) ?? {};
  const byPath = new Map<string, unknown>([
    ["$base_model", run.base_model], ["$base_model_arch", run.base_model_arch], ["$trainer", run.trainer],
  ]);
  const extras = new Map<string, unknown>();
  const buckets: [string, string, Record<string, unknown> | null][] = [
    ["train", "", asRec(raw.train)], ["network", "network", asRec(raw.network)],
    ["dataset0", "dataset", Array.isArray(raw.datasets) ? asRec(raw.datasets[0]) : null],
    ["model", "model", asRec(raw.model)], ["raw", "", raw],
  ];
  for (const [sec, prefix, rec] of buckets) {
    for (const [k, v] of Object.entries(rec ?? {})) {
      if (sec === "raw" && CONTAINERS.has(k)) continue;
      const path = sec === "raw" ? k : `${sec}.${k}`;
      if (v !== undefined && v !== null && v !== "") byPath.set(path, v);
      if (!CONSUMED_PATHS.has(path) && isShortScalar(v)) {
        const outKey = prefix ? `${prefix}.${k}` : k;
        if (!extras.has(outKey)) extras.set(outKey, v);
      }
    }
  }
  return { byPath, extras };
}

function buildHyperparamRows(runA: TrainingRunSummary, runB: TrainingRunSummary): RunDiffRow[] {
  const [hpA, hpB] = [extractHp(runA), extractHp(runB)];
  const rows: RunDiffRow[] = [];
  const pick = (m: Map<string, unknown>, paths: readonly string[]) => paths.map((p) => m.get(p)).find((v) => v != null && v !== "");

  for (const [key, label, prio, paths, kind, dec] of HP_SPECS) {
    const [a, b] = [pick(hpA.byPath, paths), pick(hpB.byPath, paths)];
    addRow(rows, "hyperparams", key, label, formatVal(a, kind), formatVal(b, kind), prio, dec !== undefined ? signedDelta(asNum(a), asNum(b), dec) : undefined);
  }
  for (const key of [...new Set([...hpA.extras.keys(), ...hpB.extras.keys()])].sort((a, b) => a.localeCompare(b))) {
    addRow(rows, "hyperparams", `extra:${key}`, humanize(key), formatVal(hpA.extras.get(key)), formatVal(hpB.extras.get(key)), 40);
  }
  return rows;
}

function formatCaptioned(sum: TrainingDatasetSummary | null | undefined): string {
  const [cnt, tot] = [asNum(sum?.numbers?.captioned_count), asNum(sum?.numbers?.image_count)];
  const ratio = asNum(sum?.numbers?.captioned_ratio) ?? (cnt !== null && tot !== null && tot > 0 ? cnt / tot : null);
  if (cnt === null && ratio === null) return DASH;
  const pct = ratio !== null ? `${Math.round(ratio * 100)}%` : null;
  return cnt !== null && pct ? `${Math.round(cnt).toLocaleString()} (${pct})` : cnt !== null ? Math.round(cnt).toLocaleString() : pct!;
}

function formatShortSide(sum: TrainingDatasetSummary | null | undefined): string {
  const r = sum?.numbers?.resolution;
  if (!r || (r.min_short_side == null && r.median_short_side == null && r.max_short_side == null)) return DASH;
  if (r.min_short_side != null && r.median_short_side != null && r.max_short_side != null)
    return r.min_short_side === r.max_short_side ? `${r.median_short_side}px` : `${r.min_short_side} / ${r.median_short_side} / ${r.max_short_side}px`;
  return r.median_short_side != null ? `med ${r.median_short_side}px` : `${r.min_short_side ?? r.max_short_side}px`;
}

function formatAxisDist(rawMap: Record<string, number> | undefined): string {
  const pairs = Object.entries(rawMap ?? {})
    .filter(([, c]) => typeof c === "number" && Number.isFinite(c) && c > 0)
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  const total = pairs.reduce((acc, [, c]) => acc + c, 0);
  if (total <= 0) return DASH;
  const top = pairs.slice(0, 3).map(([k, c]) => `${k} ${Math.round((c / total) * 100)}%`);
  return pairs.length > 3 ? `${top.join(", ")} +${pairs.length - 3}` : top.join(", ");
}

function buildDatasetRows(runA: TrainingRunSummary, runB: TrainingRunSummary, hasAttributes: boolean): RunDiffRow[] {
  const [sumA, sumB] = [runA.dataset_summary_json, runB.dataset_summary_json];
  const [numA, numB] = [sumA?.numbers, sumB?.numbers];
  const rows: RunDiffRow[] = [];
  const fmtDirty = (v: boolean | null | undefined) => (typeof v === "boolean" ? (v ? "Dirty" : "Clean") : DASH);

  addRow(rows, "dataset", "source", "Snapshot source", formatVal(numA?.source), formatVal(numB?.source), 85);
  addRow(rows, "dataset", "version_name", "Version", formatVal(sumA?.identity?.version_name ?? runA.version_name), formatVal(sumB?.identity?.version_name ?? runB.version_name), 91);
  addRow(rows, "dataset", "version_dirty", "Version state", fmtDirty(numA?.version_dirty ?? runA.version_dirty), fmtDirty(numB?.version_dirty ?? runB.version_dirty), 86);

  const [imgA, imgB] = [asNum(numA?.image_count), asNum(numB?.image_count)];
  addRow(rows, "dataset", "image_count", "Images", formatVal(imgA, "int"), formatVal(imgB, "int"), 97, signedDelta(imgA, imgB, 0));
  addRow(rows, "dataset", "captioned", "Captioned", formatCaptioned(sumA), formatCaptioned(sumB), 90, signedDelta(asNum(numA?.captioned_count), asNum(numB?.captioned_count), 0));
  addRow(rows, "dataset", "short_side", "Short side (min/med/max)", formatShortSide(sumA), formatShortSide(sumB), 88, signedDelta(asNum(numA?.resolution?.median_short_side), asNum(numB?.resolution?.median_short_side), 0));

  const [scA, scB] = [numA?.score_means ?? {}, numB?.score_means ?? {}];
  for (const sk of [...new Set([...Object.keys(scA), ...Object.keys(scB)])].sort((a, b) => a.localeCompare(b))) {
    const [a, b] = [asNum(scA[sk]), asNum(scB[sk])];
    addRow(rows, "dataset", `score:${sk}`, `${humanize(sk)} mean`, a !== null ? a.toFixed(2) : DASH, b !== null ? b.toFixed(2) : DASH, sk === "aesthetic" ? 84 : 72, signedDelta(a, b, 2));
  }
  if (hasAttributes) {
    const [atA, atB] = [sumA?.tags?.attributes ?? {}, sumB?.tags?.attributes ?? {}];
    for (const axis of [...new Set([...Object.keys(atA), ...Object.keys(atB)])].sort((a, b) => a.localeCompare(b))) {
      addRow(rows, "dataset", `attr:${axis}`, `Attr: ${axis}`, formatAxisDist(atA[axis]), formatAxisDist(atB[axis]), 75);
    }
  }
  return rows;
}

/** Compare hyperparameters and frozen dataset snapshots between two training runs. */
export function buildRunComparisonDiff(runA: TrainingRunSummary, runB: TrainingRunSummary): RunComparisonDiff {
  const hasAttributes = (runA.dataset_summary_json?.tags?.axis_count ?? 0) > 0 || (runB.dataset_summary_json?.tags?.axis_count ?? 0) > 0;
  const hyperparamRows = buildHyperparamRows(runA, runB);
  const datasetRows = buildDatasetRows(runA, runB, hasAttributes);
  const changed = [...hyperparamRows, ...datasetRows].filter((r) => r.changed);
  const topDiffs = [...changed].sort((a, b) => b.priority - a.priority || a.label.localeCompare(b.label)).slice(0, 4);
  return { changedCount: changed.length, topDiffs, hyperparamRows, datasetRows, hasAttributes };
}

/** Aggregate recurring high-cosine / flagged training dataset images across loaded runs. */
export function aggregateHotCulprits(
  entries: ReadonlyArray<{ detail: TrainingRunDetail | null; runId: string; runName: string }>,
  deletingRunId: string | null,
  minCosine = 0.85,
  maxItems = 8,
): HotCulpritEntry[] {
  const seenRuns = new Set<string>();
  const byImage = new Map<string, Omit<HotCulpritEntry, "imageId" | "steps"> & { worstFlagged: boolean; steps: Set<number> }>();

  for (const entry of entries) {
    if (!entry.detail || entry.runId === deletingRunId || entry.detail.id === deletingRunId || seenRuns.has(entry.detail.id)) continue;
    seenRuns.add(entry.detail.id);
    for (const ck of entry.detail.checkpoints) {
      for (const s of ck.samples) {
        if (!s.nn_image_id) continue;
        const cos = s.nn_cosine != null && Number.isFinite(s.nn_cosine) ? s.nn_cosine : null;
        if (!s.nn_flagged && (cos === null || cos < minCosine)) continue;
        const score = cos ?? 0;
        let acc = byImage.get(s.nn_image_id);
        if (!acc) {
          acc = { maxCosine: -1, flagged: false, hitCount: 0, worstStep: s.step, worstRunName: entry.runName, worstFlagged: false, steps: new Set() };
          byImage.set(s.nn_image_id, acc);
        }
        acc.hitCount += 1;
        acc.steps.add(s.step);
        if (s.nn_flagged) acc.flagged = true;
        if (score > acc.maxCosine || (score === acc.maxCosine && s.nn_flagged && !acc.worstFlagged)) {
          acc.maxCosine = score;
          acc.worstStep = s.step;
          acc.worstRunName = entry.runName;
          acc.worstFlagged = s.nn_flagged;
        }
      }
    }
  }
  return [...byImage.entries()]
    .map(([imageId, a]) => ({
      imageId, maxCosine: a.maxCosine, flagged: a.flagged, hitCount: a.hitCount,
      worstStep: a.worstStep, worstRunName: a.worstRunName, steps: [...a.steps].sort((x, y) => x - y),
    }))
    .sort((a, b) => Number(b.flagged) - Number(a.flagged) || b.maxCosine - a.maxCosine || b.hitCount - a.hitCount || a.imageId.localeCompare(b.imageId))
    .slice(0, Math.max(0, maxItems));
}

function formatDuration(totalSec: number): string {
  const sec = Math.max(0, Math.round(totalSec));
  if (sec < 60) return `${sec}s`;
  if (sec < 3600) return sec % 60 > 0 ? `${Math.floor(sec / 60)}m ${sec % 60}s` : `${Math.floor(sec / 60)}m`;
  return Math.floor((sec % 3600) / 60) > 0 ? `${Math.floor(sec / 3600)}h ${Math.floor((sec % 3600) / 60)}m` : `${Math.floor(sec / 3600)}h`;
}

/** Format live training pace (`s/it`), elapsed duration, and estimated time remaining. */
export function formatRunPace(
  secPerStep: number | null | undefined,
  elapsedSec?: number | null,
  remainingSteps?: number | null,
): { paceLabel: string | null; elapsedLabel: string | null; etaLabel: string | null } {
  const okPace = secPerStep != null && Number.isFinite(secPerStep) && secPerStep > 0;
  return {
    paceLabel: okPace ? `${secPerStep >= 10 ? secPerStep.toFixed(1) : secPerStep.toFixed(2)} s/it` : null,
    elapsedLabel: elapsedSec != null && Number.isFinite(elapsedSec) && elapsedSec >= 0 ? formatDuration(elapsedSec) : null,
    etaLabel: okPace && remainingSteps != null && Number.isFinite(remainingSteps) && remainingSteps > 0 ? `~${formatDuration(secPerStep * remainingSteps)}` : null,
  };
}
