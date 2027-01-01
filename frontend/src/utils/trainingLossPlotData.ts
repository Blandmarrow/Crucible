import type {
  TrainingCheckpoint,
  TrainingDatasetSummary,
  TrainingLossPoint,
  TrainingLossSummary,
  TrainingRunSummary,
} from "../types/training";
import {
  computeAxisBounds,
  computeClippedYBounds,
  computeEmaValues,
  computeLrBounds,
  EMA_BETA,
  resolveCheckpointX,
  resolveXValue,
  seriesHasLossStd,
  shouldUseRightAxis,
  type LossSmoothingMode,
  type LossXAxisMeta,
  type LossXAxisMode,
} from "./trainingChartMath";

export interface LossChartSeriesInput {
  slot: "A" | "B";
  run: TrainingRunSummary;
  points: TrainingLossPoint[];
  summary: TrainingLossSummary | null;
  checkpoints: TrainingCheckpoint[];
  hyperparams: Record<string, unknown>;
  datasetSummary: TrainingDatasetSummary;
  xMeta: LossXAxisMeta;
}

export interface PlottedLossPointData {
  point: TrainingLossPoint;
  x: number;
  rawLoss: number;
  smoothedLoss: number;
}

export interface PlottedCheckpointMarkerData {
  checkpoint: TrainingCheckpoint;
  x: number;
  lossMean: number;
}

export interface PlottedLossSeriesData {
  slot: "A" | "B";
  runName: string;
  points: PlottedLossPointData[];
  checkpoints: PlottedCheckpointMarkerData[];
  activeGuideX: number | null;
}

export interface BuildPlottedLossChartParams {
  series: ReadonlyArray<LossChartSeriesInput>;
  smoothing: LossSmoothingMode;
  xAxisMode: LossXAxisMode;
  secondaryOn: boolean;
  secondaryKey: string | null;
  clipSpikes: boolean;
  stdBandActive: boolean;
  stepA: number | null;
  stepB: number | null;
}

export function buildPlottedLossChart({
  series,
  smoothing,
  xAxisMode,
  secondaryOn,
  secondaryKey,
  clipSpikes,
  stdBandActive,
  stepA,
  stepB,
}: BuildPlottedLossChartParams) {
  const allX: number[] = [];
  const primaryYValues: number[] = [];
  const secondaryYValues: number[] = [];
  const lrValues: number[] = [];

  const prepped = series.map((s) => {
    const resolvedPts: Array<{ point: TrainingLossPoint; x: number }> = [];
    const widenForBand = stdBandActive && !clipSpikes && seriesHasLossStd(s.points);
    for (const point of s.points) {
      if (typeof point.lr === "number" && Number.isFinite(point.lr)) lrValues.push(point.lr);
      const x = resolveXValue(point.step, point.epoch, xAxisMode, s.xMeta);
      if (x === null) continue;
      allX.push(x);
      primaryYValues.push(point.loss);
      if (
        widenForBand &&
        typeof point.loss_std === "number" &&
        Number.isFinite(point.loss_std) &&
        point.loss_std >= 0
      ) {
        primaryYValues.push(point.loss + point.loss_std, point.loss - point.loss_std);
      }
      if (secondaryOn && secondaryKey) {
        const v = point[secondaryKey];
        if (typeof v === "number" && Number.isFinite(v)) secondaryYValues.push(v);
      }
      resolvedPts.push({ point, x });
    }
    const checkpoints: PlottedCheckpointMarkerData[] = [];
    for (const ck of s.checkpoints) {
      if (ck.loss_mean == null || !Number.isFinite(ck.loss_mean)) continue;
      const x = resolveCheckpointX(ck, s.points, xAxisMode, s.xMeta);
      if (x !== null) {
        allX.push(x);
        if (!clipSpikes) primaryYValues.push(ck.loss_mean);
        checkpoints.push({ checkpoint: ck, x, lossMean: ck.loss_mean });
      }
    }
    const activeStep = s.slot === "A" ? stepA : stepB;
    const activeCk = activeStep !== null ? s.checkpoints.find((ck) => ck.step === activeStep) : undefined;
    const activeGuideX =
      activeStep === null
        ? null
        : resolveCheckpointX(
            { step: activeStep, epoch: activeCk?.epoch ?? null },
            s.points,
            xAxisMode,
            s.xMeta,
          );
    return { s, resolvedPts, checkpoints, activeGuideX };
  });

  const primaryOnlyBounds = computeClippedYBounds(primaryYValues, clipSpikes);
  const secRange = secondaryYValues.length
    ? { min: Math.min(...secondaryYValues), max: Math.max(...secondaryYValues) }
    : null;
  const useRight =
    secondaryOn &&
    shouldUseRightAxis(
      secondaryKey,
      primaryYValues.length ? { min: primaryOnlyBounds.clipMin, max: primaryOnlyBounds.clipMax } : null,
      secRange,
    );
  const yBounds = useRight ? primaryOnlyBounds : computeClippedYBounds(primaryYValues, clipSpikes, secondaryYValues);
  const secAxisBounds = useRight ? computeAxisBounds(secondaryYValues) : null;
  const emaClamp =
    clipSpikes && yBounds.clipped
      ? { min: yBounds.clipMin, max: yBounds.clipMax }
      : null;

  const plotted: PlottedLossSeriesData[] = prepped.map(({ s, resolvedPts, checkpoints, activeGuideX }) => {
    const smoothed =
      smoothing === "raw"
        ? null
        : computeEmaValues(
            resolvedPts.map((r) => r.point),
            EMA_BETA[smoothing],
            emaClamp,
          );
    const points: PlottedLossPointData[] = resolvedPts.map(({ point, x }, idx) => ({
      point,
      x,
      rawLoss: point.loss,
      smoothedLoss: smoothed ? smoothed[idx] : point.loss,
    }));
    return { slot: s.slot, runName: s.run.name, points, checkpoints, activeGuideX };
  });

  const minX = allX.length ? Math.min(0, ...allX) : 0;
  const rawMaxX = allX.length ? Math.max(...allX) : 100;
  return {
    plottedSeries: plotted,
    bounds: { minX, maxX: rawMaxX > minX ? rawMaxX : minX + 1, ...yBounds },
    secondaryOnRightAxis: useRight && secAxisBounds !== null,
    secondaryBounds: secAxisBounds,
    lrBounds: computeLrBounds(lrValues),
  };
}
