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
    bandColor: "var(--training-band-a)",
  },
  B: {
    color: "var(--info)",
    dotColor: "var(--training-dot-b)",
    secondaryColor: "var(--training-sec-b)",
    lrColor: "var(--training-lr-b)",
    bandColor: "var(--training-band-b)",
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

export interface NumericRange {
  min: number;
  max: number;
}

export interface AxisBounds {
  min: number;
  max: number;
}

const RESERVED_METRIC_KEYS = new Set([
  "step", "loss", "loss_std", "elapsed_sec", "lr", "epoch", "wall_time", "timestamp", "loss_loss",
]);

function linearPercentile(sorted: ReadonlyArray<number>, p: number): number {
  const idx = p * (sorted.length - 1);
  const lo = Math.floor(idx);
  const hi = Math.ceil(idx);
  return lo === hi ? sorted[lo] : sorted[lo] + (sorted[hi] - sorted[lo]) * (idx - lo);
}

function trimZeros(text: string): string {
  return text.includes(".") ? text.replace(/\.?0+$/, "") : text;
}

export function validLossPoints(
  curve: TrainingLossPoint[] | null | undefined,
): TrainingLossPoint[] {
  return curve?.filter((p) => Number.isFinite(p.step) && Number.isFinite(p.loss)) ?? [];
}

export function formatLr(lr: number | undefined, step?: number): string | null {
  if (lr == null || !Number.isFinite(lr)) return null;
  if (lr === 0) return "0";
  const abs = Math.abs(lr);
  const hasStep = step != null && Number.isFinite(step) && step > 0;
  if (abs < 0.01) {
    const digits = hasStep
      ? Math.min(6, Math.max(2, Math.floor(Math.log10(abs)) - Math.floor(Math.log10(step))))
      : 2;
    return lr.toExponential(digits).replace(/\.?0+e/, "e");
  }
  const sig = hasStep
    ? Math.min(7, Math.max(3, Math.floor(Math.log10(abs)) - Math.floor(Math.log10(step)) + 1))
    : 3;
  return lr.toPrecision(sig);
}

export function formatMetricValue(val: number | undefined, span?: number): string {
  if (val == null || !Number.isFinite(val)) return "—";
  if (val === 0) return "0";
  const abs = Math.abs(val);
  if (abs < 0.001) return val.toExponential(1).replace(/\.?0+e/, "e");
  if (abs >= 1_000_000) return `${trimZeros((val / 1_000_000).toFixed(1))}M`;
  if (abs >= 10_000) return `${trimZeros((val / 1000).toFixed(1))}k`;
  if (span != null && Number.isFinite(span) && span > 0 && span < 0.05 && abs < 100) {
    return trimZeros(val.toFixed(4));
  }
  if (abs >= 100) return String(Math.round(val));
  if (abs >= 10) return trimZeros(val.toFixed(1));
  if (abs >= 1) return trimZeros(val.toFixed(2));
  return abs >= 0.01 ? trimZeros(val.toFixed(3)) : trimZeros(val.toFixed(4));
}

function hasFinite(points: ReadonlyArray<TrainingLossPoint>, key: string): boolean {
  return points.some((p) => typeof p[key] === "number" && Number.isFinite(p[key]));
}

export function isSecondaryMetricKey(key: string): boolean {
  const lower = key.toLowerCase();
  if (RESERVED_METRIC_KEYS.has(lower)) return false;
  return (
    lower === "val_loss" ||
    lower.startsWith("loss_") ||
    lower.startsWith("ema_loss") ||
    lower.startsWith("grad_norm") ||
    lower.startsWith("grad_") ||
    lower.startsWith("timestep_") ||
    lower.startsWith("t_bucket_")
  );
}

export function findSecondaryMetricKeys(
  seriesList: ReadonlyArray<{
    points: TrainingLossPoint[];
    summary: { metric_keys?: string[] } | null;
  }>,
): string[] {
  const keys: string[] = [];
  const seen = new Set<string>();
  const add = (rawKey: string) => {
    const key = rawKey.replace(/\//g, "_");
    if (seen.has(key) || !isSecondaryMetricKey(key)) return;
    if (seriesList.some((s) => hasFinite(s.points, key))) {
      seen.add(key);
      keys.push(key);
    }
  };
  add("val_loss");
  for (const s of seriesList) {
    for (const k of s.summary?.metric_keys ?? []) add(k);
    for (const pt of s.points) {
      for (const k of Object.keys(pt)) add(k);
    }
  }
  keys.sort((a, b) => (a.toLowerCase() === "val_loss" ? 0 : 1) - (b.toLowerCase() === "val_loss" ? 0 : 1));
  return keys;
}

export function seriesHasLossStd(
  points: ReadonlyArray<TrainingLossPoint>,
): boolean {
  if (points.length < 4) return false;
  const interior = points.slice(1, -1);
  return (
    interior.every(
      (p) =>
        typeof p.loss_std === "number" &&
        Number.isFinite(p.loss_std) &&
        p.loss_std >= 0,
    ) && interior.some((p) => (p.loss_std ?? 0) > 0)
  );
}

export function hasLossStd(
  seriesList: ReadonlyArray<{ points: ReadonlyArray<TrainingLossPoint> }>,
): boolean {
  return seriesList.some((s) => seriesHasLossStd(s.points));
}

export function shouldUseRightAxis(
  key: string | null,
  primaryRange: NumericRange | null,
  secRange: NumericRange | null,
): boolean {
  if (!key) return false;
  const lower = key.toLowerCase();
  if (
    lower.startsWith("grad_norm") ||
    lower.startsWith("grad_") ||
    lower.startsWith("timestep_") ||
    lower.startsWith("t_bucket_")
  ) {
    return true;
  }
  if (
    !primaryRange || !secRange ||
    !Number.isFinite(primaryRange.min) || !Number.isFinite(primaryRange.max) ||
    !Number.isFinite(secRange.min) || !Number.isFinite(secRange.max)
  ) {
    return false;
  }
  const pMag = Math.max(Math.abs(primaryRange.min), Math.abs(primaryRange.max));
  const sMag = Math.max(Math.abs(secRange.min), Math.abs(secRange.max));
  if (pMag <= 0 || sMag <= 0) return false;
  const magRatio = Math.max(pMag / sMag, sMag / pMag);
  if (magRatio >= 5) return true;
  const pSpan = primaryRange.max - primaryRange.min;
  const sSpan = secRange.max - secRange.min;
  const combinedSpan = Math.max(primaryRange.max, secRange.max) - Math.min(primaryRange.min, secRange.min);
  return pSpan > 0 && sSpan > 0 && combinedSpan > 0 && pSpan / combinedSpan < 0.15 && magRatio >= 3;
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

export function computeAxisBounds(values: number[], zeroFallbackMax = 1): AxisBounds | null {
  const finite = values.filter(Number.isFinite);
  if (!finite.length) return null;
  const rawMin = Math.min(...finite);
  const rawMax = Math.max(...finite);
  if (rawMax === rawMin) {
    if (rawMax === 0) return { min: 0, max: zeroFallbackMax };
    const pad = Math.abs(rawMax) * 0.25;
    return { min: rawMin >= 0 ? Math.max(0, rawMin - pad) : rawMin - pad, max: rawMax + pad };
  }
  const pad = (rawMax - rawMin) * 0.08;
  return { min: rawMin >= 0 ? Math.max(0, rawMin - pad) : rawMin - pad, max: rawMax + pad };
}

export function computeLrBounds(values: number[]): LrBounds | null {
  const bounds = computeAxisBounds(values, 1e-4);
  return bounds ? { minLr: bounds.min, maxLr: bounds.max } : null;
}

export function buildPoly<T>(
  items: ReadonlyArray<T>,
  getX: (v: T) => number,
  getY: (v: T) => number,
): string {
  return items.map((item) => `${getX(item).toFixed(1)},${getY(item).toFixed(1)}`).join(" ");
}
