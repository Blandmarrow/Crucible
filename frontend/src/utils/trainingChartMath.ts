import type { TrainingCheckpoint, TrainingDatasetSummary, TrainingLossPoint } from "../types/training";

export type LossSmoothingMode = "raw" | "ema60" | "ema85" | "ema95";
export type LossXAxisMode = "steps" | "epochs" | "samples";

export const EMA_BETA: Record<Exclude<LossSmoothingMode, "raw">, number> = {
  ema60: 0.6,
  ema85: 0.85,
  ema95: 0.95,
};

export const LOSS_SMOOTHING_OPTIONS: ReadonlyArray<{ value: LossSmoothingMode; label: string }> = [
  { value: "raw", label: "Raw" },
  { value: "ema60", label: "EMA 0.6" },
  { value: "ema85", label: "EMA 0.85" },
  { value: "ema95", label: "EMA 0.95" },
];

export const LOSS_X_AXIS_OPTIONS: ReadonlyArray<{ value: LossXAxisMode; label: string }> = [
  { value: "steps", label: "Steps" },
  { value: "epochs", label: "Epochs" },
  { value: "samples", label: "Samples" },
];

export const LOSS_SLOT_STYLES = {
  A: { color: "var(--accent)", dotColor: "var(--training-dot-a)", secondaryColor: "var(--training-sec-a)", lrColor: "var(--training-lr-a)" },
  B: { color: "var(--info)", dotColor: "var(--training-dot-b)", secondaryColor: "var(--training-sec-b)", lrColor: "var(--training-lr-b)" },
} as const;

export interface LossXAxisMeta {
  samplesPerStep: number | null;
  datasetImageCount: number | null;
  hasLoggedEpochs: boolean;
}

export interface XAxisModeStatus {
  available: boolean;
  reason: string | null;
}

export type XAxisAvailability = Record<LossXAxisMode, XAxisModeStatus>;

export interface XAxisSeriesInput {
  points: ReadonlyArray<TrainingLossPoint>;
  hyperparams: Record<string, unknown> | null | undefined;
  datasetSummary: TrainingDatasetSummary | null | undefined;
}

export interface ClippedYBounds { minLoss: number; maxLoss: number; clipped: boolean }
export interface LrBounds { minLr: number; maxLr: number }

function asRecord(val: unknown): Record<string, unknown> | null {
  return val != null && typeof val === "object" && !Array.isArray(val) ? (val as Record<string, unknown>) : null;
}

function asPositiveFinite(val: unknown): number | null {
  if (typeof val === "number" && Number.isFinite(val) && val > 0) return val;
  if (typeof val === "string" && val.trim() !== "") {
    const n = Number(val);
    if (Number.isFinite(n) && n > 0) return n;
  }
  return null;
}

function linearPercentile(sorted: ReadonlyArray<number>, p: number): number {
  const idx = p * (sorted.length - 1);
  const lo = Math.floor(idx);
  const hi = Math.ceil(idx);
  return lo === hi ? sorted[lo] : sorted[lo] + (sorted[hi] - sorted[lo]) * (idx - lo);
}

function trimZeros(text: string): string {
  return text.includes(".") ? text.replace(/\.?0+$/, "") : text;
}

export function validLossPoints(curve: TrainingLossPoint[] | null | undefined): TrainingLossPoint[] {
  return curve?.filter((p) => Number.isFinite(p.step) && Number.isFinite(p.loss)) ?? [];
}

export function formatLr(lr: number | undefined): string | null {
  if (lr == null || !Number.isFinite(lr)) return null;
  if (lr === 0) return "0";
  return Math.abs(lr) < 0.01 ? lr.toExponential(2).replace(/\.?0+e/, "e") : lr.toPrecision(3);
}

function hasFinite(points: TrainingLossPoint[], key: string): boolean {
  return points.some((p) => typeof p[key] === "number" && Number.isFinite(p[key]));
}

export function findSecondaryMetricKeys(
  seriesList: ReadonlyArray<{ points: TrainingLossPoint[]; summary: { metric_keys?: string[] } | null }>,
): string[] {
  const keys: string[] = [];
  const add = (rawKey: string) => {
    const key = rawKey.replace(/\//g, "_");
    if (key === "loss" || keys.includes(key)) return;
    if (key !== "val_loss" && !key.startsWith("loss_")) return;
    if (seriesList.some((s) => hasFinite(s.points, key))) keys.push(key);
  };
  add("val_loss");
  for (const s of seriesList) {
    for (const k of s.summary?.metric_keys ?? []) add(k);
    for (const pt of s.points) {
      for (const k of Object.keys(pt)) add(k);
    }
  }
  return keys;
}

export function nearestPoint(points: TrainingLossPoint[], step: number): TrainingLossPoint | null {
  if (!points.length) return null;
  return points.reduce((best, pt) => (Math.abs(pt.step - step) < Math.abs(best.step - step) ? pt : best));
}

export function nearestPointByX<T extends { x: number }>(points: ReadonlyArray<T>, targetX: number): T | null {
  if (!points.length) return null;
  let best = points[0];
  let bestDist = Math.abs(best.x - targetX);
  for (let i = 1; i < points.length; i += 1) {
    const dist = Math.abs(points[i].x - targetX);
    if (dist < bestDist) {
      best = points[i];
      bestDist = dist;
    }
  }
  return best;
}

export function defaultSmoothingForCount(maxPoints: number): LossSmoothingMode {
  return maxPoints >= 20 ? "ema85" : "raw";
}

export function computeEmaValues(points: ReadonlyArray<TrainingLossPoint>, beta: number): number[] {
  if (!points.length) return [];
  const out = new Array<number>(points.length);
  out[0] = points[0].loss;
  for (let i = 1; i < points.length; i += 1) {
    out[i] = beta * out[i - 1] + (1 - beta) * points[i].loss;
  }
  return out;
}

export function computeClippedYBounds(values: number[], clipSpikes: boolean): ClippedYBounds {
  const finite = values.filter(Number.isFinite);
  if (!finite.length) return { minLoss: 0, maxLoss: 1, clipped: false };
  const sorted = [...finite].sort((a, b) => a - b);
  const rawMin = sorted[0];
  const rawMax = sorted[sorted.length - 1];
  if (clipSpikes && sorted.length >= 4) {
    const p5 = linearPercentile(sorted, 0.05);
    const p95 = linearPercentile(sorted, 0.95);
    if (p95 > p5) {
      const padY = Math.max((p95 - p5) * 0.08, 0.004);
      return { minLoss: rawMin >= 0 ? Math.max(0, p5 - padY) : p5 - padY, maxLoss: p95 + padY, clipped: true };
    }
  }
  const padY = Math.max((rawMax - rawMin) * 0.08, 0.004);
  return { minLoss: rawMin >= 0 ? Math.max(0, rawMin - padY) : rawMin - padY, maxLoss: rawMax + padY, clipped: false };
}

export function computeLrBounds(values: number[]): LrBounds | null {
  const finite = values.filter(Number.isFinite);
  if (!finite.length) return null;
  const rawMin = Math.min(...finite);
  const rawMax = Math.max(...finite);
  if (rawMax === rawMin) {
    if (rawMax === 0) return { minLr: 0, maxLr: 1e-4 };
    const pad = Math.abs(rawMax) * 0.25;
    return { minLr: rawMin >= 0 ? Math.max(0, rawMin - pad) : rawMin - pad, maxLr: rawMax + pad };
  }
  const pad = (rawMax - rawMin) * 0.08;
  return { minLr: rawMin >= 0 ? Math.max(0, rawMin - pad) : rawMin - pad, maxLr: rawMax + pad };
}

export function resolveSamplesPerStep(hp: Record<string, unknown> | null | undefined): number | null {
  if (!hp) return null;
  const train = asRecord(hp.train);
  const batchSize = asPositiveFinite(train?.batch_size ?? hp.batch_size);
  if (batchSize === null) return null;
  const gradAccum =
    asPositiveFinite(
      train?.gradient_accumulation ??
        train?.gradient_accumulation_steps ??
        hp.gradient_accumulation ??
        hp.gradient_accumulation_steps,
    ) ?? 1;
  return batchSize * gradAccum;
}

export function resolveDatasetImageCount(summary: TrainingDatasetSummary | null | undefined): number | null {
  const nums = summary?.numbers;
  return nums ? (asPositiveFinite(nums.export_image_count) ?? asPositiveFinite(nums.image_count)) : null;
}

export function buildXAxisMeta(input: XAxisSeriesInput): LossXAxisMeta {
  return {
    samplesPerStep: resolveSamplesPerStep(input.hyperparams),
    datasetImageCount: resolveDatasetImageCount(input.datasetSummary),
    hasLoggedEpochs:
      input.points.length > 0 && input.points.every((p) => typeof p.epoch === "number" && Number.isFinite(p.epoch)),
  };
}

export function resolveXValue(
  step: number,
  epoch: number | null | undefined,
  mode: LossXAxisMode,
  meta: LossXAxisMeta,
): number | null {
  if (mode === "steps") return step;
  if (mode === "samples") return meta.samplesPerStep != null ? step * meta.samplesPerStep : null;
  if (epoch != null && Number.isFinite(epoch)) return epoch;
  if (meta.samplesPerStep != null && meta.datasetImageCount != null) {
    return (step * meta.samplesPerStep) / meta.datasetImageCount;
  }
  return null;
}

function interpolateLoggedEpoch(points: ReadonlyArray<TrainingLossPoint>, step: number): number | null {
  let lo: TrainingLossPoint | null = null;
  let hi: TrainingLossPoint | null = null;
  for (const p of points) {
    if (typeof p.epoch !== "number" || !Number.isFinite(p.epoch)) continue;
    if (p.step === step) return p.epoch;
    if (p.step < step && (!lo || p.step > lo.step)) lo = p;
    if (p.step > step && (!hi || p.step < hi.step)) hi = p;
  }
  if (lo && hi && hi.step > lo.step) {
    return (lo.epoch as number) + ((step - lo.step) / (hi.step - lo.step)) * ((hi.epoch as number) - (lo.epoch as number));
  }
  return null;
}

export function resolveCheckpointX(
  ck: Pick<TrainingCheckpoint, "step" | "epoch">,
  points: TrainingLossPoint[],
  mode: LossXAxisMode,
  meta: LossXAxisMeta,
): number | null {
  if (mode === "epochs" && (ck.epoch == null || !Number.isFinite(ck.epoch)) && meta.hasLoggedEpochs) {
    const interpolated = interpolateLoggedEpoch(points, ck.step);
    if (interpolated !== null) return interpolated;
  }
  return resolveXValue(ck.step, ck.epoch, mode, meta);
}

export function getXAxisAvailability(series: ReadonlyArray<XAxisSeriesInput>): XAxisAvailability {
  if (!series.length) {
    return {
      steps: { available: true, reason: null },
      epochs: { available: false, reason: "No plotted loss series" },
      samples: { available: false, reason: "No plotted loss series" },
    };
  }
  const metas = series.map(buildXAxisMeta);
  const suffix = series.length > 1 ? " for all plotted runs" : "";
  const missingBatch = metas.some((m) => m.samplesPerStep === null);
  const missingEpochs = metas.some(
    (m) => !m.hasLoggedEpochs && (m.samplesPerStep === null || m.datasetImageCount === null),
  );
  const missingOnlyImages =
    missingEpochs && metas.every((m) => m.hasLoggedEpochs || m.samplesPerStep !== null);
  return {
    steps: { available: true, reason: null },
    samples: missingBatch
      ? { available: false, reason: `Requires batch_size in hyperparameters${suffix}` }
      : { available: true, reason: null },
    epochs: missingEpochs
      ? {
          available: false,
          reason: missingOnlyImages
            ? `Requires dataset image count (or logged epoch values)${suffix}`
            : `Requires logged epoch values or batch_size + dataset image count${suffix}`,
        }
      : { available: true, reason: null },
  };
}

export function formatXAxisValue(val: number, mode: LossXAxisMode): string {
  if (!Number.isFinite(val)) return "—";
  const abs = Math.abs(val);
  if (mode === "steps") return abs >= 100_000 ? `${trimZeros((val / 1000).toFixed(1))}k` : String(Math.round(val));
  if (mode === "samples") {
    if (abs >= 1_000_000) return `${trimZeros((val / 1_000_000).toFixed(1))}M`;
    if (abs >= 10_000) return `${trimZeros((val / 1000).toFixed(1))}k`;
    return Math.round(val).toLocaleString();
  }
  if (abs >= 100) return String(Math.round(val));
  return abs >= 10 ? trimZeros(val.toFixed(1)) : trimZeros(val.toFixed(2));
}

export function formatReadoutX(x: number, step: number, mode: LossXAxisMode): string {
  if (mode === "steps") return `step ${step}`;
  if (mode === "epochs") return `epoch ${formatXAxisValue(x, "epochs")} (step ${step})`;
  return `${formatXAxisValue(x, "samples")} samples (step ${step})`;
}
