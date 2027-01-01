import { formatXAxisValue, type LossXAxisMode } from "./trainingChartAxis";

export interface ChartXRange {
  min: number;
  max: number;
}

const FULL_SPAN_SNAP_RATIO = 0.995;
const MIN_SPAN_RATIO = 0.01;
const DEFAULT_MIN_SPAN = 1e-6;

function resolveEffectiveMinSpan(fullSpan: number, minSpan?: number): number {
  const floor =
    minSpan != null && Number.isFinite(minSpan) && minSpan > 0
      ? minSpan
      : DEFAULT_MIN_SPAN;
  return Math.max(fullSpan * MIN_SPAN_RATIO, floor);
}

export function clampZoomRange(
  range: ChartXRange | null | undefined,
  fullMin: number,
  fullMax: number,
  minSpan?: number,
): ChartXRange | null {
  if (!range) return null;
  if (
    !Number.isFinite(range.min) ||
    !Number.isFinite(range.max) ||
    !Number.isFinite(fullMin) ||
    !Number.isFinite(fullMax)
  ) {
    return null;
  }
  const fullSpan = fullMax - fullMin;
  if (fullSpan <= 0) return null;

  const effMinSpan = resolveEffectiveMinSpan(fullSpan, minSpan);
  const lo = Math.min(range.min, range.max);
  const hi = Math.max(range.min, range.max);

  let min = Math.max(fullMin, Math.min(fullMax, lo));
  let max = Math.max(fullMin, Math.min(fullMax, hi));

  if (max - min < effMinSpan) {
    const center = (min + max) / 2;
    min = center - effMinSpan / 2;
    max = center + effMinSpan / 2;
    if (min < fullMin) {
      min = fullMin;
      max = Math.min(fullMax, fullMin + effMinSpan);
    } else if (max > fullMax) {
      max = fullMax;
      min = Math.max(fullMin, fullMax - effMinSpan);
    }
  }

  if (max - min >= fullSpan * FULL_SPAN_SNAP_RATIO) return null;
  return { min, max };
}

export function zoomRangeAround(
  current: ChartXRange | null,
  fullMin: number,
  fullMax: number,
  anchorX: number,
  factor: number,
  minSpan?: number,
): ChartXRange | null {
  if (
    !Number.isFinite(fullMin) ||
    !Number.isFinite(fullMax) ||
    fullMax <= fullMin ||
    !Number.isFinite(factor) ||
    factor <= 0
  ) {
    return clampZoomRange(current, fullMin, fullMax, minSpan);
  }

  const fullSpan = fullMax - fullMin;
  const base = clampZoomRange(current, fullMin, fullMax, minSpan) ?? {
    min: fullMin,
    max: fullMax,
  };
  const baseSpan = base.max - base.min;
  const effMinSpan = resolveEffectiveMinSpan(fullSpan, minSpan);

  const safeAnchor = Number.isFinite(anchorX)
    ? Math.max(base.min, Math.min(base.max, anchorX))
    : (base.min + base.max) / 2;
  const frac = baseSpan > 0 ? (safeAnchor - base.min) / baseSpan : 0.5;
  const nextSpan = Math.max(effMinSpan, baseSpan * factor);

  if (nextSpan >= fullSpan * FULL_SPAN_SNAP_RATIO) return null;

  let nextMin = safeAnchor - frac * nextSpan;
  let nextMax = nextMin + nextSpan;
  if (nextMin < fullMin) {
    nextMin = fullMin;
    nextMax = Math.min(fullMax, fullMin + nextSpan);
  } else if (nextMax > fullMax) {
    nextMax = fullMax;
    nextMin = Math.max(fullMin, fullMax - nextSpan);
  }

  return clampZoomRange({ min: nextMin, max: nextMax }, fullMin, fullMax, minSpan);
}

export function panZoomRange(
  current: ChartXRange | null,
  fullMin: number,
  fullMax: number,
  deltaX: number,
): ChartXRange | null {
  if (!current) return null;
  if (
    !Number.isFinite(current.min) ||
    !Number.isFinite(current.max) ||
    !Number.isFinite(fullMin) ||
    !Number.isFinite(fullMax)
  ) {
    return null;
  }
  const fullSpan = fullMax - fullMin;
  if (fullSpan <= 0) return null;

  const lo = Math.min(current.min, current.max);
  const hi = Math.max(current.min, current.max);
  const span = hi - lo;
  if (span >= fullSpan * FULL_SPAN_SNAP_RATIO) return null;

  const shift = Number.isFinite(deltaX) ? deltaX : 0;
  let nextMin = lo + shift;
  let nextMax = nextMin + span;
  if (nextMin < fullMin) {
    nextMin = fullMin;
    nextMax = fullMin + span;
  }
  if (nextMax > fullMax) {
    nextMax = fullMax;
    nextMin = fullMax - span;
  }

  return {
    min: Math.max(fullMin, nextMin),
    max: Math.min(fullMax, nextMax),
  };
}

export function brushToZoomRange(
  x1: number,
  x2: number,
  fullMin: number,
  fullMax: number,
  minSpan?: number,
): ChartXRange | null {
  if (!Number.isFinite(x1) || !Number.isFinite(x2)) return null;
  return clampZoomRange(
    { min: Math.min(x1, x2), max: Math.max(x1, x2) },
    fullMin,
    fullMax,
    minSpan,
  );
}

function formatZoomStepValue(val: number): string {
  if (!Number.isFinite(val)) return "—";
  if (Math.abs(val) >= 100_000) return formatXAxisValue(val, "steps");
  return Math.round(val).toLocaleString();
}

export function formatZoomWindow(
  range: ChartXRange,
  xAxisMode: LossXAxisMode,
): string {
  if (!Number.isFinite(range.min) || !Number.isFinite(range.max)) return "—";
  const lo = Math.min(range.min, range.max);
  const hi = Math.max(range.min, range.max);
  if (xAxisMode === "steps") {
    return `${formatZoomStepValue(lo)}–${formatZoomStepValue(hi)}`;
  }
  if (xAxisMode === "epochs") {
    return `${formatXAxisValue(lo, "epochs")}–${formatXAxisValue(hi, "epochs")} ep`;
  }
  return `${formatXAxisValue(lo, "samples")}–${formatXAxisValue(hi, "samples")}`;
}

export function buildLinearFractions(count: number): number[] {
  if (!Number.isFinite(count)) return [];
  const n = Math.floor(count);
  if (n <= 0) return [];
  if (n === 1) return [0];
  return Array.from({ length: n }, (_, i) => i / (n - 1));
}
