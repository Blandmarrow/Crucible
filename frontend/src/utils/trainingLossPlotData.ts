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
import { clampZoomRange, type ChartXRange } from "./trainingChartZoom";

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
  xRange?: ChartXRange | null;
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
  xRange,
}: BuildPlottedLossChartParams) {
  const allX: number[] = [];
  const fullPrimaryYValues: number[] = [];
  const fullSecondaryYValues: number[] = [];
  const fullLrValues: number[] = [];

  const prepped = series.map((s) => {
    const resolvedPts: Array<{ point: TrainingLossPoint; x: number }> = [];
    const widenForBand = stdBandActive && !clipSpikes && seriesHasLossStd(s.points);
    for (const point of s.points) {
      if (typeof point.lr === "number" && Number.isFinite(point.lr)) fullLrValues.push(point.lr);
      const x = resolveXValue(point.step, point.epoch, xAxisMode, s.xMeta);
      if (x === null) continue;
      allX.push(x);
      fullPrimaryYValues.push(point.loss);
      if (
        widenForBand &&
        typeof point.loss_std === "number" &&
        Number.isFinite(point.loss_std) &&
        point.loss_std >= 0
      ) {
        fullPrimaryYValues.push(point.loss + point.loss_std, point.loss - point.loss_std);
      }
      if (secondaryOn && secondaryKey) {
        const v = point[secondaryKey];
        if (typeof v === "number" && Number.isFinite(v)) fullSecondaryYValues.push(v);
      }
      resolvedPts.push({ point, x });
    }
    const checkpoints: PlottedCheckpointMarkerData[] = [];
    for (const ck of s.checkpoints) {
      if (ck.loss_mean == null || !Number.isFinite(ck.loss_mean)) continue;
      const x = resolveCheckpointX(ck, s.points, xAxisMode, s.xMeta);
      if (x !== null) {
        allX.push(x);
        if (!clipSpikes) fullPrimaryYValues.push(ck.loss_mean);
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
    return { s, resolvedPts, checkpoints, activeGuideX, widenForBand };
  });

  const fullMinX = allX.length ? Math.min(0, ...allX) : 0;
  const rawMaxX = allX.length ? Math.max(...allX) : 100;
  const fullMaxX = rawMaxX > fullMinX ? rawMaxX : fullMinX + 1;

  const activeRange = clampZoomRange(xRange, fullMinX, fullMaxX);
  const viewMinX = activeRange ? activeRange.min : fullMinX;
  const viewMaxX = activeRange ? activeRange.max : fullMaxX;
  const eps = Math.max((viewMaxX - viewMinX) * 1e-6, 1e-9);
  const inView = (x: number) => x >= viewMinX - eps && x <= viewMaxX + eps;

  // Decide right-axis placement on full-series ranges so zooming never flips axes.
  const fullPrimaryBounds = computeClippedYBounds(fullPrimaryYValues, clipSpikes);
  const fullSecRange = fullSecondaryYValues.length
    ? { min: Math.min(...fullSecondaryYValues), max: Math.max(...fullSecondaryYValues) }
    : null;
  const useRight =
    secondaryOn &&
    shouldUseRightAxis(
      secondaryKey,
      fullPrimaryYValues.length ? { min: fullPrimaryBounds.clipMin, max: fullPrimaryBounds.clipMax } : null,
      fullSecRange,
    );
  const fullYBounds = useRight
    ? fullPrimaryBounds
    : computeClippedYBounds(fullPrimaryYValues, clipSpikes, fullSecondaryYValues);

  let effectivePrimaryY = fullPrimaryYValues;
  let effectiveSecondaryY = fullSecondaryYValues;
  let effectiveLr = fullLrValues;

  if (activeRange !== null) {
    const visiblePrimaryY: number[] = [];
    const visibleSecondaryY: number[] = [];
    const visibleLr: number[] = [];
    for (const { resolvedPts, checkpoints, widenForBand } of prepped) {
      for (const { point, x } of resolvedPts) {
        if (!inView(x)) continue;
        visiblePrimaryY.push(point.loss);
        if (
          widenForBand &&
          typeof point.loss_std === "number" &&
          Number.isFinite(point.loss_std) &&
          point.loss_std >= 0
        ) {
          visiblePrimaryY.push(point.loss + point.loss_std, point.loss - point.loss_std);
        }
        if (secondaryOn && secondaryKey) {
          const v = point[secondaryKey];
          if (typeof v === "number" && Number.isFinite(v)) visibleSecondaryY.push(v);
        }
        if (typeof point.lr === "number" && Number.isFinite(point.lr)) visibleLr.push(point.lr);
      }
      if (!clipSpikes) {
        for (const ck of checkpoints) {
          if (inView(ck.x)) visiblePrimaryY.push(ck.lossMean);
        }
      }
    }
    if (visiblePrimaryY.length > 0) effectivePrimaryY = visiblePrimaryY;
    if (visibleSecondaryY.length > 0) effectiveSecondaryY = visibleSecondaryY;
    if (visibleLr.length > 0) effectiveLr = visibleLr;
  }

  const yBounds =
    activeRange === null
      ? fullYBounds
      : useRight
        ? computeClippedYBounds(effectivePrimaryY, clipSpikes)
        : computeClippedYBounds(effectivePrimaryY, clipSpikes, effectiveSecondaryY);
  const secAxisBounds = useRight ? computeAxisBounds(effectiveSecondaryY) : null;

  // Keep EMA clamp anchored to full-series bounds so zoomed EMA matches unzoomed EMA continuously.
  const emaClamp =
    clipSpikes && fullYBounds.clipped
      ? { min: fullYBounds.clipMin, max: fullYBounds.clipMax }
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
    const visibleCheckpoints =
      activeRange === null ? checkpoints : checkpoints.filter((ck) => inView(ck.x));
    return {
      slot: s.slot,
      runName: s.run.name,
      points,
      checkpoints: visibleCheckpoints,
      activeGuideX,
    };
  });

  return {
    plottedSeries: plotted,
    bounds: { minX: viewMinX, maxX: viewMaxX, ...yBounds },
    fullXBounds: { minX: fullMinX, maxX: fullMaxX },
    isZoomed: activeRange !== null,
    secondaryOnRightAxis: useRight && secAxisBounds !== null,
    secondaryBounds: secAxisBounds,
    lrBounds: computeLrBounds(effectiveLr),
  };
}
