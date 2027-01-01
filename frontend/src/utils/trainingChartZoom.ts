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

function formatZoomStepValue(val: number, span: number): string {
  if (!Number.isFinite(val)) return "—";
  if (Math.abs(val) >= 100_000) return formatXAxisValue(val, "steps", span / 4);
  if (span < 4 && span > 0) return formatXAxisValue(val, "steps", span / 4);
  return Math.round(val).toLocaleString();
}

export function formatZoomWindow(
  range: ChartXRange,
  xAxisMode: LossXAxisMode,
): string {
  if (!Number.isFinite(range.min) || !Number.isFinite(range.max)) return "—";
  const lo = Math.min(range.min, range.max);
  const hi = Math.max(range.min, range.max);
  const span = hi - lo;
  const stepHint = span > 0 ? span / 4 : undefined;
  if (xAxisMode === "steps") {
    return `${formatZoomStepValue(lo, span)}–${formatZoomStepValue(hi, span)}`;
  }
  if (xAxisMode === "epochs") {
    return `${formatXAxisValue(lo, "epochs", stepHint)}–${formatXAxisValue(hi, "epochs", stepHint)} ep`;
  }
  return `${formatXAxisValue(lo, "samples", stepHint)}–${formatXAxisValue(hi, "samples", stepHint)}`;
}

export function buildLinearFractions(count: number): number[] {
  if (!Number.isFinite(count)) return [];
  const n = Math.floor(count);
  if (n <= 0) return [];
  if (n === 1) return [0];
  return Array.from({ length: n }, (_, i) => i / (n - 1));
}

export interface NiceTicksResult {
  ticks: number[];
  step: number;
}

function snapNiceStep(rawStep: number): number {
  if (!Number.isFinite(rawStep) || rawStep <= 0) return 1;
  const exp = Math.floor(Math.log10(rawStep));
  const mag = Math.pow(10, exp);
  const norm = rawStep / mag;
  if (norm <= 1.5) return mag;
  if (norm <= 3) return 2 * mag;
  if (norm <= 7) return 5 * mag;
  return 10 * mag;
}

function stepDownNice(step: number): number {
  const exp = Math.floor(Math.log10(step));
  const mag = Math.pow(10, exp);
  const norm = Math.round(step / mag);
  if (norm >= 5) return 2 * mag;
  if (norm >= 2) return mag;
  return 0.5 * mag;
}

export function buildNiceTicks(
  min: number,
  max: number,
  targetCount: number,
  opts?: { integerOnly?: boolean },
): NiceTicksResult {
  if (!Number.isFinite(min) || !Number.isFinite(max)) {
    return { ticks: [], step: 1 };
  }
  const lo = Math.min(min, max);
  const hi = Math.max(min, max);
  const span = hi - lo;
  if (span <= 0) return { ticks: [lo], step: 1 };

  const desired = Math.max(2, Math.floor(targetCount));
  let step = snapNiceStep(span / (desired - 1));
  if (opts?.integerOnly && span >= 2 && step < 1) {
    step = 1;
  }

  const collect = (s: number): number[] => {
    const eps = Math.max(span * 1e-9, s * 1e-9);
    const startIdx = Math.ceil((lo - eps) / s);
    const endIdx = Math.floor((hi + eps) / s);
    const out: number[] = [];
    for (let k = startIdx; k <= endIdx && out.length < 32; k += 1) {
      const val = Number((k * s).toPrecision(12));
      out.push(Object.is(val, -0) ? 0 : val);
    }
    return out;
  };

  let ticks = collect(step);
  let guard = 0;
  while (ticks.length < 2 && guard < 4) {
    const nextStep = stepDownNice(step);
    if (opts?.integerOnly && span >= 2 && nextStep < 1) break;
    step = nextStep;
    ticks = collect(step);
    guard += 1;
  }

  if (ticks.length < 2) {
    return { ticks: [lo, hi], step: span };
  }
  return { ticks, step };
}
