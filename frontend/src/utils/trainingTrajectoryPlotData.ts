import type { TrainingCheckpoint, TrainingRunDetail, TrainingRunSummary } from "../types/training";
import type { ChartXRange } from "./trainingChartZoom";
import {
  CLIP_LEFT_CURVES,
  computeAestheticRightYBounds,
  computeClipLeftYBounds,
  extractTrajectoryPoints,
  getAestheticValue,
  getLeftCurveValue,
  splitCurveSegments,
  type AestheticBaselineLine,
  type AestheticScorer,
  type ClipCurveId,
  type ThresholdLine,
  type TrajectoryAxisBounds,
  type TrajectoryCheckpointPoint,
  type TrajectorySeries,
} from "./trainingTrajectoryMath";

const STEP_EPS = 1e-6;

export function extractSampledSteps(
  checkpoints: ReadonlyArray<TrainingCheckpoint> | undefined,
): number[] | undefined {
  if (!checkpoints || checkpoints.length === 0) return undefined;
  const withSamples = checkpoints.filter(
    (ck) => Array.isArray(ck.samples) && ck.samples.length > 0,
  );
  const src = withSamples.length > 0 ? withSamples : checkpoints;
  return [...new Set(src.map((ck) => ck.step).filter(Number.isFinite))].sort((a, b) => a - b);
}

export function buildTrajectorySeries(
  slot: "A" | "B",
  run: TrainingRunSummary | null,
  detail: TrainingRunDetail | null,
): TrajectorySeries | null {
  if (!run) return null;
  const points = extractTrajectoryPoints(detail?.checkpoints);
  if (points.length === 0) return null;
  return {
    slot,
    run,
    datasetSummary: detail?.dataset_summary_json ?? run.dataset_summary_json,
    threshold: detail?.memorization_threshold ?? run.memorization_threshold ?? 0.92,
    points,
    sampledSteps: extractSampledSteps(detail?.checkpoints),
  };
}

export function computeCurveDataAvailability(
  visibleSeries: ReadonlyArray<TrajectorySeries>,
  activeScorer: AestheticScorer | null,
): Record<ClipCurveId, boolean> {
  const flags: Record<ClipCurveId, boolean> = {
    style: false,
    max_nn: false,
    mode_collapse: false,
    step0_delta: false,
    step_delta: false,
    aesthetic: activeScorer !== null,
  };
  for (const s of visibleSeries) {
    for (const pt of s.points) {
      for (const curve of CLIP_LEFT_CURVES) {
        if (!flags[curve.id] && getLeftCurveValue(pt, curve.id) !== null) {
          flags[curve.id] = true;
        }
      }
    }
  }
  return flags;
}

export interface ComputeClipZoomedYBoundsParams {
  visibleSeries: ReadonlyArray<TrajectorySeries>;
  activeRange: ChartXRange | null;
  xBounds: { minStep: number; maxStep: number };
  enabledCurves: Record<ClipCurveId, boolean>;
  aestheticActive: boolean;
  activeScorer: AestheticScorer | null;
  thresholds: ReadonlyArray<ThresholdLine>;
  baselines: ReadonlyArray<AestheticBaselineLine>;
}

function collectSegmentsInWindow(
  segments: ReadonlyArray<ReadonlyArray<{ step: number; val: number }>>,
  minStep: number,
  maxStep: number,
): number[] {
  const minS = minStep - STEP_EPS;
  const maxS = maxStep + STEP_EPS;
  const out: number[] = [];
  for (const seg of segments) {
    for (let i = 0; i < seg.length; i += 1) {
      const pt = seg[i];
      if (pt.step >= minS && pt.step <= maxS && Number.isFinite(pt.val)) {
        out.push(pt.val);
      }
      if (i === 0) continue;
      const prev = seg[i - 1];
      if (pt.step === prev.step) continue;
      const lo = Math.min(prev.step, pt.step);
      const hi = Math.max(prev.step, pt.step);
      for (const edge of [minStep, maxStep]) {
        if (lo < edge && hi > edge) {
          const interp = prev.val + ((edge - prev.step) / (pt.step - prev.step)) * (pt.val - prev.val);
          if (Number.isFinite(interp)) out.push(interp);
        }
      }
    }
  }
  return out;
}

export function computeClipZoomedYBounds({
  visibleSeries,
  activeRange,
  xBounds,
  enabledCurves,
  aestheticActive,
  activeScorer,
  thresholds,
  baselines,
}: ComputeClipZoomedYBoundsParams): {
  leftBounds: TrajectoryAxisBounds;
  rightBounds: TrajectoryAxisBounds;
} {
  const allPoints = visibleSeries.flatMap((s) => s.points);

  const collectLeftAll = (pts: ReadonlyArray<TrajectoryCheckpointPoint>) => {
    const vals: number[] = [];
    for (const pt of pts) {
      for (const curve of CLIP_LEFT_CURVES) {
        if (!enabledCurves[curve.id]) continue;
        const v = getLeftCurveValue(pt, curve.id);
        if (v !== null) vals.push(v);
      }
    }
    return vals;
  };
  const collectRightAll = (pts: ReadonlyArray<TrajectoryCheckpointPoint>) => {
    if (!aestheticActive || !activeScorer) return [];
    const vals: number[] = [];
    for (const pt of pts) {
      const av = getAestheticValue(pt, activeScorer);
      if (av !== null) vals.push(av);
    }
    return vals;
  };

  let leftVals: number[];
  let rightVals: number[];

  if (activeRange !== null) {
    leftVals = [];
    rightVals = [];
    for (const s of visibleSeries) {
      for (const curve of CLIP_LEFT_CURVES) {
        if (!enabledCurves[curve.id]) continue;
        const segments = splitCurveSegments(s.points, s.sampledSteps, (pt) =>
          getLeftCurveValue(pt, curve.id),
        );
        leftVals.push(...collectSegmentsInWindow(segments, xBounds.minStep, xBounds.maxStep));
      }
      if (aestheticActive && activeScorer) {
        const segments = splitCurveSegments(s.points, s.sampledSteps, (pt) =>
          getAestheticValue(pt, activeScorer),
        );
        rightVals.push(...collectSegmentsInWindow(segments, xBounds.minStep, xBounds.maxStep));
      }
    }
    if (leftVals.length === 0) leftVals = collectLeftAll(allPoints);
    if (rightVals.length === 0) rightVals = collectRightAll(allPoints);
  } else {
    leftVals = collectLeftAll(allPoints);
    rightVals = collectRightAll(allPoints);
  }

  return {
    leftBounds: computeClipLeftYBounds(
      leftVals,
      thresholds.map((t) => t.value),
    ),
    rightBounds: computeAestheticRightYBounds(
      rightVals,
      baselines.map((b) => b.value),
    ),
  };
}
