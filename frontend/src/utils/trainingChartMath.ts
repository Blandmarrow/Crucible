import type { TrainingLossPoint } from "../types/training";
export {
  buildXAxisMeta,
  formatReadoutX,
  formatXAxisValue,
  getXAxisAvailability,
  LOSS_X_AXIS_OPTIONS,
  resolveCheckpointX,
  resolveDatasetImageCount,
  resolveSamplesPerStep,
  resolveXValue,
  type EpochKnot,
  type EpochSource,
  type LossXAxisMeta,
  type LossXAxisMode,
  type XAxisAvailability,
  type XAxisModeStatus,
  type XAxisSeriesInput,
} from "./trainingChartAxis";

export type LossSmoothingMode = "raw" | "ema60" | "ema85" | "ema95";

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

export const LOSS_SLOT_STYLES = {
  A: {
    color: "var(--accent)",
    dotColor: "var(--training-dot-a)",
    secondaryColor: "var(--training-sec-a)",
    lrColor: "var(--training-lr-a)",
  },
  B: {
    color: "var(--info)",
    dotColor: "var(--training-dot-b)",
    secondaryColor: "var(--training-sec-b)",
    lrColor: "var(--training-lr-b)",
  },
} as const;

export interface ClippedYBounds {
  minLoss: number;
  maxLoss: number;
  clipped: boolean;
  clipMin: number;
  clipMax: number;
}

export interface LrBounds {
  minLr: number;
  maxLr: number;
}

function linearPercentile(sorted: ReadonlyArray<number>, p: number): number {
  const idx = p * (sorted.length - 1);
  const lo = Math.floor(idx);
  const hi = Math.ceil(idx);
  return lo === hi ? sorted[lo] : sorted[lo] + (sorted[hi] - sorted[lo]) * (idx - lo);
}

export function validLossPoints(
  curve: TrainingLossPoint[] | null | undefined,
): TrainingLossPoint[] {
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
  seriesList: ReadonlyArray<{
    points: TrainingLossPoint[];
    summary: { metric_keys?: string[] } | null;
  }>,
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

export function nearestPointByX<T extends { x: number }>(
  points: ReadonlyArray<T>,
  targetX: number,
): T | null {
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

export function defaultSmoothingForCount(minPoints: number): LossSmoothingMode {
  return minPoints >= 20 ? "ema85" : "raw";
}

export function computeEmaValues(
  points: ReadonlyArray<TrainingLossPoint>,
  beta: number,
  clampBounds?: { min: number; max: number } | null,
): number[] {
  if (!points.length) return [];
  const clamp = (v: number) =>
    clampBounds ? Math.min(clampBounds.max, Math.max(clampBounds.min, v)) : v;
  const out = new Array<number>(points.length);
  out[0] = clamp(points[0].loss);
  for (let i = 1; i < points.length; i += 1) {
    out[i] = beta * out[i - 1] + (1 - beta) * clamp(points[i].loss);
  }
  return out;
}

export function computeClippedYBounds(
  primaryValues: number[],
  clipSpikes: boolean,
  secondaryValues: number[] = [],
): ClippedYBounds {
  const finitePrimary = primaryValues.filter(Number.isFinite);
  const finiteSecondary = secondaryValues.filter(Number.isFinite);
  if (!finitePrimary.length && !finiteSecondary.length) {
    return { minLoss: 0, maxLoss: 1, clipped: false, clipMin: 0, clipMax: 1 };
  }

  const primarySource = finitePrimary.length ? finitePrimary : finiteSecondary;
  const sorted = [...primarySource].sort((a, b) => a - b);
  const rawMin = sorted[0];
  const rawMax = sorted[sorted.length - 1];

  let baseMin = rawMin;
  let baseMax = rawMax;
  let clipped = false;
  if (clipSpikes && finitePrimary.length >= 4) {
    const p5 = linearPercentile(sorted, 0.05);
    const p95 = linearPercentile(sorted, 0.95);
    if (p95 > p5) {
      baseMin = p5;
      baseMax = p95;
      clipped = true;
    }
  }

  const padY = Math.max((baseMax - baseMin) * 0.08, 0.004);
  let minLoss = rawMin >= 0 ? Math.max(0, baseMin - padY) : baseMin - padY;
  let maxLoss = baseMax + padY;

  if (finiteSecondary.length > 0 && finitePrimary.length > 0) {
    const secMin = Math.min(...finiteSecondary);
    const secMax = Math.max(...finiteSecondary);
    const allNonNeg = rawMin >= 0 && secMin >= 0;
    const secPad = Math.max(
      (Math.max(maxLoss, secMax) - Math.min(minLoss, secMin)) * 0.06,
      0.004,
    );
    if (secMin < minLoss) minLoss = allNonNeg ? Math.max(0, secMin - secPad) : secMin - secPad;
    if (secMax > maxLoss) maxLoss = secMax + secPad;
  }

  return { minLoss, maxLoss, clipped, clipMin: baseMin, clipMax: baseMax };
}

export function computeLrBounds(values: number[]): LrBounds | null {
  const finite = values.filter(Number.isFinite);
  if (!finite.length) return null;
  const rawMin = Math.min(...finite);
  const rawMax = Math.max(...finite);
  if (rawMax === rawMin) {
    if (rawMax === 0) return { minLr: 0, maxLr: 1e-4 };
    const pad = Math.abs(rawMax) * 0.25;
    return {
      minLr: rawMin >= 0 ? Math.max(0, rawMin - pad) : rawMin - pad,
      maxLr: rawMax + pad,
    };
  }
  const pad = (rawMax - rawMin) * 0.08;
  return {
    minLr: rawMin >= 0 ? Math.max(0, rawMin - pad) : rawMin - pad,
    maxLr: rawMax + pad,
  };
}
