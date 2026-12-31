import type {
  TrainingDatasetSummary,
  TrainingRunDetail,
  TrainingRunSummary,
} from "../types/training";
import {
  addDiffRow,
  asNum,
  asRec,
  DIFF_DASH,
  formatDiffVal,
  humanizeKey,
  isMissing,
  rawValuesEqual,
  signedDelta,
  type DeltaMode,
  type DiffValueKind,
  type RunDiffRow,
} from "./trainingDiffValues";

export type { RunDiffRow } from "./trainingDiffValues";

export interface RunComparisonDiff {
  changedCount: number;
  hasUnshownDifferences: boolean;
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

type HpSpec = readonly [string, string, number, readonly string[], DiffValueKind?, DeltaMode?];

const CONTAINERS = new Set(["model", "network", "train", "datasets", "sample"]);

// Paths: `$field` reads TrainingRunSummary, `section.key` reads nested map, bare `key` reads flat hyperparams.
const HP_SPECS: readonly HpSpec[] = [
  ["lr", "Learning rate", 100, ["train.lr", "lr", "learning_rate", "optimizer_arguments.learning_rate"], "lr"],
  ["base_model", "Base model", 98, ["$base_model", "model.name"]],
  ["base_model_arch", "Architecture", 97, ["$base_model_arch", "model.arch"]],
  ["rank", "LoRA rank", 96, ["network.linear", "linear", "rank", "network_dim", "lora_rank", "network_arguments.network_dim"], "int", 0],
  ["steps", "Steps", 95, ["train.steps", "steps", "max_train_steps", "train_arguments.max_train_steps"], "int", 0],
  ["optimizer", "Optimizer", 94, ["train.optimizer", "optimizer", "optimizer_type", "optimizer_arguments.optimizer_type"]],
  ["resolution", "Resolution", 93, ["dataset0.resolution", "resolution"], "res"],
  ["alpha", "LoRA alpha", 92, ["network.linear_alpha", "linear_alpha", "alpha", "network_alpha", "lora_alpha", "network_arguments.network_alpha"], "float", "auto"],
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
  ["conv_alpha", "Conv alpha", 75, ["network.conv_alpha", "conv_alpha"], "float", "auto"],
  ["do_differential_guidance", "Diff. guidance", 74, ["train.do_differential_guidance", "do_differential_guidance"], "bool"],
  ["differential_guidance_scale", "Diff. guidance scale", 73, ["train.differential_guidance_scale", "differential_guidance_scale"], "float", 2],
  ["blank_prompt_preservation", "Blank prompt pres.", 72, ["train.blank_prompt_preservation", "blank_prompt_preservation"], "bool"],
  ["diff_output_preservation", "Diff output pres.", 71, ["train.diff_output_preservation", "diff_output_preservation"], "bool"],
  ["diff_output_preservation_multiplier", "Diff output pres. mult", 70, ["train.diff_output_preservation_multiplier", "diff_output_preservation_multiplier"], "float", 2],
];

const CONSUMED_PATHS = new Set(HP_SPECS.flatMap(([, , , paths]) => paths));

function collectFlattened(
  rec: Record<string, unknown> | null,
  sec: string,
  prefix: string,
  byPath: Map<string, unknown>,
  extras: Map<string, unknown>,
  depth: number,
  skipTopContainers = false,
) {
  if (!rec) return;
  for (const [k, v] of Object.entries(rec)) {
    if (skipTopContainers && CONTAINERS.has(k)) continue;
    if (isMissing(v)) continue;
    const path = sec === "raw" ? k : `${sec}.${k}`;
    const outKey = prefix ? `${prefix}.${k}` : k;
    const nested = asRec(v);
    if (nested && depth > 1) {
      collectFlattened(nested, path, outKey, byPath, extras, depth - 1);
      continue;
    }
    byPath.set(path, v);
    if (!CONSUMED_PATHS.has(path) && !extras.has(outKey)) {
      extras.set(outKey, v);
    }
  }
}

/** Flatten canonical path values + remaining unconsumed hyperparams (2 levels deep) in one pass. */
function extractHp(run: TrainingRunSummary): {
  byPath: Map<string, unknown>;
  extras: Map<string, unknown>;
  datasetCount: number;
} {
  const raw = asRec(run.parsed_hyperparams_json) ?? {};
  const byPath = new Map<string, unknown>([
    ["$base_model", run.base_model],
    ["$base_model_arch", run.base_model_arch],
    ["$trainer", run.trainer],
  ]);
  const extras = new Map<string, unknown>();
  const rawDatasets = Array.isArray(raw.datasets) ? raw.datasets : [];

  collectFlattened(asRec(raw.train), "train", "", byPath, extras, 2);
  collectFlattened(asRec(raw.network), "network", "network", byPath, extras, 2);
  collectFlattened(asRec(rawDatasets[0]), "dataset0", "dataset", byPath, extras, 2);
  for (let i = 1; i < rawDatasets.length; i += 1) {
    collectFlattened(asRec(rawDatasets[i]), `dataset${i}`, `dataset ${i + 1}`, byPath, extras, 2);
  }
  collectFlattened(asRec(raw.model), "model", "model", byPath, extras, 2);
  collectFlattened(asRec(raw.sample), "sample", "sample", byPath, extras, 2);
  collectFlattened(raw, "raw", "", byPath, extras, 2, true);

  return { byPath, extras, datasetCount: rawDatasets.length };
}

function buildHyperparamRows(runA: TrainingRunSummary, runB: TrainingRunSummary): RunDiffRow[] {
  const [hpA, hpB] = [extractHp(runA), extractHp(runB)];
  const rows: RunDiffRow[] = [];
  const pick = (m: Map<string, unknown>, paths: readonly string[]) =>
    paths.map((p) => m.get(p)).find((v) => !isMissing(v));

  for (const [key, label, prio, paths, kind, dec] of HP_SPECS) {
    const [a, b] = [pick(hpA.byPath, paths), pick(hpB.byPath, paths)];
    const changed = !rawValuesEqual(a, b, kind);
    addDiffRow(
      rows, "hyperparams", key, label, formatDiffVal(a, kind), formatDiffVal(b, kind),
      changed, prio, dec !== undefined ? signedDelta(asNum(a), asNum(b), dec) : undefined,
    );
  }
  if (hpA.datasetCount > 1 || hpB.datasetCount > 1 || hpA.datasetCount !== hpB.datasetCount) {
    if (hpA.datasetCount > 0 || hpB.datasetCount > 0) {
      addDiffRow(
        rows, "hyperparams", "datasets_count", "Datasets",
        formatDiffVal(hpA.datasetCount, "int"), formatDiffVal(hpB.datasetCount, "int"),
        hpA.datasetCount !== hpB.datasetCount, 83,
        signedDelta(hpA.datasetCount, hpB.datasetCount, 0),
      );
    }
  }
  for (const key of [...new Set([...hpA.extras.keys(), ...hpB.extras.keys()])].sort((a, b) => a.localeCompare(b))) {
    const a = hpA.extras.get(key);
    const b = hpB.extras.get(key);
    const kind: DiffValueKind = key.endsWith(".resolution") ? "res" : "text";
    addDiffRow(
      rows, "hyperparams", `extra:${key}`, humanizeKey(key),
      formatDiffVal(a, kind), formatDiffVal(b, kind), !rawValuesEqual(a, b, kind), 40,
    );
  }
  return rows;
}

function formatCaptioned(sum: TrainingDatasetSummary | null | undefined): string {
  const [cnt, tot] = [asNum(sum?.numbers?.captioned_count), asNum(sum?.numbers?.image_count)];
  const ratio = asNum(sum?.numbers?.captioned_ratio) ?? (cnt !== null && tot !== null && tot > 0 ? cnt / tot : null);
  if (cnt === null && ratio === null) return DIFF_DASH;
  const pct = ratio !== null ? `${Math.round(ratio * 100)}%` : null;
  return cnt !== null && pct ? `${Math.round(cnt).toLocaleString()} (${pct})` : cnt !== null ? Math.round(cnt).toLocaleString() : pct!;
}

function formatShortSide(sum: TrainingDatasetSummary | null | undefined): string {
  const r = sum?.numbers?.resolution;
  if (!r || (r.min_short_side == null && r.median_short_side == null && r.max_short_side == null)) return DIFF_DASH;
  if (r.min_short_side != null && r.median_short_side != null && r.max_short_side != null) {
    return r.min_short_side === r.max_short_side
      ? `${r.median_short_side}px`
      : `${r.min_short_side} / ${r.median_short_side} / ${r.max_short_side}px`;
  }
  return r.median_short_side != null ? `med ${r.median_short_side}px` : `${r.min_short_side ?? r.max_short_side}px`;
}

function formatAxisDist(rawMap: Record<string, number> | undefined): string {
  const pairs = Object.entries(rawMap ?? {})
    .filter(([, c]) => typeof c === "number" && Number.isFinite(c) && c > 0)
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  const total = pairs.reduce((acc, [, c]) => acc + c, 0);
  if (total <= 0) return DIFF_DASH;
  const top = pairs.slice(0, 3).map(([k, c]) => `${k} ${Math.round((c / total) * 100)}%`);
  return pairs.length > 3 ? `${top.join(", ")} +${pairs.length - 3}` : top.join(", ");
}

function buildDatasetRows(runA: TrainingRunSummary, runB: TrainingRunSummary, hasAttributes: boolean): RunDiffRow[] {
  const [sumA, sumB] = [runA.dataset_summary_json, runB.dataset_summary_json];
  const [numA, numB] = [sumA?.numbers, sumB?.numbers];
  const rows: RunDiffRow[] = [];
  const fmtDirty = (v: boolean | null | undefined) => (typeof v === "boolean" ? (v ? "Dirty" : "Clean") : DIFF_DASH);

  addDiffRow(rows, "dataset", "source", "Snapshot source", formatDiffVal(numA?.source), formatDiffVal(numB?.source), !rawValuesEqual(numA?.source, numB?.source), 85);

  const verA = sumA?.identity?.version_name ?? runA.version_name;
  const verB = sumB?.identity?.version_name ?? runB.version_name;
  addDiffRow(rows, "dataset", "version_name", "Version", formatDiffVal(verA), formatDiffVal(verB), !rawValuesEqual(verA, verB), 91);

  const dirtyA = numA?.version_dirty ?? runA.version_dirty;
  const dirtyB = numB?.version_dirty ?? runB.version_dirty;
  addDiffRow(rows, "dataset", "version_dirty", "Version state", fmtDirty(dirtyA), fmtDirty(dirtyB), !rawValuesEqual(dirtyA, dirtyB, "bool"), 86);

  const [imgA, imgB] = [asNum(numA?.image_count), asNum(numB?.image_count)];
  addDiffRow(rows, "dataset", "image_count", "Images", formatDiffVal(imgA, "int"), formatDiffVal(imgB, "int"), !rawValuesEqual(imgA, imgB), 97, signedDelta(imgA, imgB, 0));

  const capRawA = [numA?.captioned_count ?? null, numA?.captioned_ratio ?? null];
  const capRawB = [numB?.captioned_count ?? null, numB?.captioned_ratio ?? null];
  addDiffRow(rows, "dataset", "captioned", "Captioned", formatCaptioned(sumA), formatCaptioned(sumB), !rawValuesEqual(capRawA, capRawB), 90, signedDelta(asNum(numA?.captioned_count), asNum(numB?.captioned_count), 0));

  const ssRawA = [numA?.resolution?.min_short_side ?? null, numA?.resolution?.median_short_side ?? null, numA?.resolution?.max_short_side ?? null];
  const ssRawB = [numB?.resolution?.min_short_side ?? null, numB?.resolution?.median_short_side ?? null, numB?.resolution?.max_short_side ?? null];
  addDiffRow(rows, "dataset", "short_side", "Short side (min/med/max)", formatShortSide(sumA), formatShortSide(sumB), !rawValuesEqual(ssRawA, ssRawB), 88, signedDelta(asNum(numA?.resolution?.median_short_side), asNum(numB?.resolution?.median_short_side), 0));

  const [tgtA, tgtB] = [asNum(numA?.target_resolution), asNum(numB?.target_resolution)];
  addDiffRow(rows, "dataset", "target_resolution", "Target resolution", formatDiffVal(tgtA, "res"), formatDiffVal(tgtB, "res"), !rawValuesEqual(tgtA, tgtB, "res"), 82, signedDelta(tgtA, tgtB, 0));

  const [tokA, tokB] = [asNum(numA?.caption_token_limit), asNum(numB?.caption_token_limit)];
  addDiffRow(rows, "dataset", "caption_token_limit", "Caption token limit", formatDiffVal(tokA, "int"), formatDiffVal(tokB, "int"), !rawValuesEqual(tokA, tokB), 80, signedDelta(tokA, tokB, 0));

  const [scA, scB] = [numA?.score_means ?? {}, numB?.score_means ?? {}];
  for (const sk of [...new Set([...Object.keys(scA), ...Object.keys(scB)])].sort((a, b) => a.localeCompare(b))) {
    const [a, b] = [asNum(scA[sk]), asNum(scB[sk])];
    const changed = !rawValuesEqual(a, b);
    const dec: 2 | 3 =
      changed && a !== null && b !== null && (a.toFixed(2) === b.toFixed(2) || Number(Math.abs(b - a).toFixed(2)) === 0)
        ? 3
        : 2;
    addDiffRow(
      rows, "dataset", `score:${sk}`, `${humanizeKey(sk)} mean`,
      a !== null ? a.toFixed(dec) : DIFF_DASH, b !== null ? b.toFixed(dec) : DIFF_DASH,
      changed, sk === "aesthetic" ? 84 : 72, signedDelta(a, b, dec),
    );
  }
  if (hasAttributes) {
    const [atA, atB] = [sumA?.tags?.attributes ?? {}, sumB?.tags?.attributes ?? {}];
    for (const axis of [...new Set([...Object.keys(atA), ...Object.keys(atB)])].sort((a, b) => a.localeCompare(b))) {
      addDiffRow(rows, "dataset", `attr:${axis}`, `Attr: ${axis}`, formatAxisDist(atA[axis]), formatAxisDist(atB[axis]), !rawValuesEqual(atA[axis], atB[axis]), 75);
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
  const hasUnshownDifferences =
    changed.length === 0 &&
    !rawValuesEqual(
      { base_model: runA.base_model, base_model_arch: runA.base_model_arch, trainer: runA.trainer, hp: runA.parsed_hyperparams_json, ds: runA.dataset_summary_json },
      { base_model: runB.base_model, base_model_arch: runB.base_model_arch, trainer: runB.trainer, hp: runB.parsed_hyperparams_json, ds: runB.dataset_summary_json },
    );
  return { changedCount: changed.length, hasUnshownDifferences, topDiffs, hyperparamRows, datasetRows, hasAttributes };
}

/** Aggregate recurring high-cosine / flagged training dataset images across loaded runs. */
export function aggregateHotCulprits(
  entries: ReadonlyArray<{ detail: TrainingRunDetail | null; runId: string; runName: string }>,
  deletingRunId: string | null,
  minCosine = 0.85,
  maxItems?: number,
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
  const sorted = [...byImage.entries()]
    .map(([imageId, a]) => ({
      imageId, maxCosine: a.maxCosine, flagged: a.flagged, hitCount: a.hitCount,
      worstStep: a.worstStep, worstRunName: a.worstRunName, steps: [...a.steps].sort((x, y) => x - y),
    }))
    .sort((a, b) => Number(b.flagged) - Number(a.flagged) || b.maxCosine - a.maxCosine || b.hitCount - a.hitCount || a.imageId.localeCompare(b.imageId));
  return maxItems === undefined ? sorted : sorted.slice(0, Math.max(0, maxItems));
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
