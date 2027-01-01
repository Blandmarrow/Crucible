import { useEffect, useMemo, useRef, useState } from "react";
import type { TrainingCheckpoint, TrainingRunDetail, TrainingRunSummary } from "../../types/training";
import { clampZoomRange, type ChartXRange } from "../../utils/trainingChartZoom";
import {
  chooseDefaultAestheticScorer,
  CLIP_LEFT_CURVES,
  computeAestheticRightYBounds,
  computeClipLeftYBounds,
  computeStepXBounds,
  detectAvailableScorers,
  extractTrajectoryPoints,
  findNearestTrajectoryPoint,
  getAestheticValue,
  getLeftCurveValue,
  resolveAestheticBaseline,
  resolveThresholdLines,
  type AestheticScorer,
  type ClipCurveId,
  type ClipScopeMode,
  type TrajectoryCheckpointPoint,
  type TrajectorySeries,
} from "../../utils/trainingTrajectoryMath";
import ClipTrajectoryPlot from "./ClipTrajectoryPlot";
import ClipTrajectoryToolbar, {
  ClipTrajectoryReadout,
  type HoveredTrajectoryItem,
} from "./ClipTrajectoryToolbar";

export interface ClipTrajectoryPanelProps {
  runA: TrainingRunSummary | null;
  runB: TrainingRunSummary | null;
  detailA: TrainingRunDetail | null;
  detailB: TrainingRunDetail | null;
  stepA: number | null;
  stepB: number | null;
  scopeChoice: ClipScopeMode;
  onScopeChange: (scope: ClipScopeMode) => void;
  enabledCurves: Record<ClipCurveId, boolean>;
  onToggleCurve: (id: ClipCurveId) => void;
  scorerChoice: AestheticScorer | null;
  onScorerChange: (scorer: AestheticScorer) => void;
  onSelectCheckpointStep: (slot: "A" | "B", step: number) => void;
  expanded?: boolean;
  xRange?: ChartXRange | null;
  onZoomChange?: (next: ChartXRange | null) => void;
}

const DEFAULT_CHART_W = 760;
const MIN_CHART_W = 420;
const DEFAULT_CHART_H = 210;
const MIN_EXPANDED_CHART_H = 340;
const STEP_EPS = 1e-6;

function extractSampledSteps(checkpoints: ReadonlyArray<TrainingCheckpoint> | undefined): number[] | undefined {
  if (!checkpoints || checkpoints.length === 0) return undefined;
  const withSamples = checkpoints.filter((ck) => Array.isArray(ck.samples) && ck.samples.length > 0);
  const src = withSamples.length > 0 ? withSamples : checkpoints;
  return [...new Set(src.map((ck) => ck.step).filter(Number.isFinite))].sort((a, b) => a - b);
}

export default function ClipTrajectoryPanel({
  runA,
  runB,
  detailA,
  detailB,
  stepA,
  stepB,
  scopeChoice,
  onScopeChange,
  enabledCurves,
  onToggleCurve,
  scorerChoice,
  onScorerChange,
  onSelectCheckpointStep,
  expanded = false,
  xRange = null,
  onZoomChange,
}: ClipTrajectoryPanelProps) {
  const distinctRunB = runB && runB.id !== runA?.id ? runB : null;
  const [hoverStep, setHoverStep] = useState<number | null>(null);
  const [chartW, setChartW] = useState(DEFAULT_CHART_W);
  const [chartH, setChartH] = useState(expanded ? MIN_EXPANDED_CHART_H : DEFAULT_CHART_H);
  const svgWrapRef = useRef<HTMLDivElement | null>(null);

  const seriesA = useMemo<TrajectorySeries | null>(() => {
    if (!runA) return null;
    const points = extractTrajectoryPoints(detailA?.checkpoints);
    if (points.length === 0) return null;
    return {
      slot: "A",
      run: runA,
      datasetSummary: detailA?.dataset_summary_json ?? runA.dataset_summary_json,
      threshold: detailA?.memorization_threshold ?? runA.memorization_threshold ?? 0.92,
      points,
      sampledSteps: extractSampledSteps(detailA?.checkpoints),
    };
  }, [runA, detailA]);

  const seriesB = useMemo<TrajectorySeries | null>(() => {
    if (!distinctRunB) return null;
    const points = extractTrajectoryPoints(detailB?.checkpoints);
    if (points.length === 0) return null;
    return {
      slot: "B",
      run: distinctRunB,
      datasetSummary: detailB?.dataset_summary_json ?? distinctRunB.dataset_summary_json,
      threshold: detailB?.memorization_threshold ?? distinctRunB.memorization_threshold ?? 0.92,
      points,
      sampledSteps: extractSampledSteps(detailB?.checkpoints),
    };
  }, [distinctRunB, detailB]);

  const hasAnyTrajectory = seriesA !== null || seriesB !== null;
  const scope: ClipScopeMode = distinctRunB ? scopeChoice : "A";

  const visibleSeries = useMemo<TrajectorySeries[]>(() => {
    const out: TrajectorySeries[] = [];
    if ((scope === "A" || scope === "AB") && seriesA) out.push(seriesA);
    if ((scope === "B" || scope === "AB") && seriesB) out.push(seriesB);
    return out;
  }, [scope, seriesA, seriesB]);

  const missingRunSlot: "A" | "B" | null =
    scope === "AB" && distinctRunB !== null
      ? seriesA === null && seriesB !== null
        ? "A"
        : seriesB === null && seriesA !== null
          ? "B"
          : null
      : null;

  useEffect(() => {
    const el = svgWrapRef.current;
    if (!el) return;
    const syncSize = () => {
      const rect = el.getBoundingClientRect();
      const w = Math.round(rect.width);
      if (w > 0) setChartW(Math.max(MIN_CHART_W, w));
      if (expanded) {
        setChartH(Math.max(MIN_EXPANDED_CHART_H, Math.round(rect.height)));
      } else {
        setChartH(DEFAULT_CHART_H);
      }
    };
    syncSize();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(syncSize);
    observer.observe(el);
    return () => observer.disconnect();
  }, [expanded, hasAnyTrajectory, visibleSeries.length, runA?.id, distinctRunB?.id]);

  const scorerAvail = useMemo(() => detectAvailableScorers(visibleSeries), [visibleSeries]);
  const defaultScorer = useMemo(
    () =>
      chooseDefaultAestheticScorer(
        scorerAvail,
        visibleSeries.map((s) => s.datasetSummary?.numbers?.aesthetic_model),
      ),
    [scorerAvail, visibleSeries],
  );
  const activeScorer: AestheticScorer | null =
    scorerChoice === "v2_5" && scorerAvail.hasV25
      ? "v2_5"
      : scorerChoice === "laion" && scorerAvail.hasLaion
        ? "laion"
        : defaultScorer;

  const curveHasData = useMemo<Record<ClipCurveId, boolean>>(() => {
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
  }, [visibleSeries, activeScorer]);

  const aestheticActive = enabledCurves.aesthetic && activeScorer !== null;
  const baselineResolution = useMemo(
    () =>
      aestheticActive
        ? resolveAestheticBaseline(visibleSeries, activeScorer)
        : { baselines: [], disclaimer: null },
    [aestheticActive, visibleSeries, activeScorer],
  );
  const thresholds = useMemo(
    () => (enabledCurves.max_nn && curveHasData.max_nn ? resolveThresholdLines(visibleSeries) : []),
    [enabledCurves.max_nn, curveHasData.max_nn, visibleSeries],
  );

  const fullXBounds = useMemo(() => computeStepXBounds(visibleSeries), [visibleSeries]);
  const activeRange = useMemo(
    () => clampZoomRange(xRange, fullXBounds.minStep, fullXBounds.maxStep, 1),
    [xRange, fullXBounds.minStep, fullXBounds.maxStep],
  );
  const xBounds = useMemo(
    () => (activeRange ? { minStep: activeRange.min, maxStep: activeRange.max } : fullXBounds),
    [activeRange, fullXBounds],
  );

  const { leftBounds, rightBounds } = useMemo(() => {
    const minS = xBounds.minStep - STEP_EPS;
    const maxS = xBounds.maxStep + STEP_EPS;
    const allPoints = visibleSeries.flatMap((s) => s.points);
    const inRange = activeRange
      ? allPoints.filter((pt) => pt.step >= minS && pt.step <= maxS)
      : allPoints;
    const sourcePoints = inRange.length > 0 ? inRange : allPoints;

    const collectLeft = (pts: ReadonlyArray<TrajectoryCheckpointPoint>) => {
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
    const collectRight = (pts: ReadonlyArray<TrajectoryCheckpointPoint>) => {
      if (!aestheticActive || !activeScorer) return [];
      const vals: number[] = [];
      for (const pt of pts) {
        const av = getAestheticValue(pt, activeScorer);
        if (av !== null) vals.push(av);
      }
      return vals;
    };

    let leftVals = collectLeft(sourcePoints);
    if (leftVals.length === 0 && sourcePoints !== allPoints) leftVals = collectLeft(allPoints);
    let rightVals = collectRight(sourcePoints);
    if (rightVals.length === 0 && sourcePoints !== allPoints) rightVals = collectRight(allPoints);

    return {
      leftBounds: computeClipLeftYBounds(
        leftVals,
        thresholds.map((t) => t.value),
      ),
      rightBounds: computeAestheticRightYBounds(
        rightVals,
        baselineResolution.baselines.map((b) => b.value),
      ),
    };
  }, [
    visibleSeries,
    activeRange,
    xBounds,
    enabledCurves,
    aestheticActive,
    activeScorer,
    thresholds,
    baselineResolution.baselines,
  ]);

  const hovered = useMemo<HoveredTrajectoryItem[]>(() => {
    if (hoverStep === null) return [];
    const minS = xBounds.minStep - STEP_EPS;
    const maxS = xBounds.maxStep + STEP_EPS;
    return visibleSeries.flatMap((s) => {
      const scoped = activeRange
        ? s.points.filter((pt) => pt.step >= minS && pt.step <= maxS)
        : s.points;
      const point = findNearestTrajectoryPoint(scoped.length > 0 ? scoped : s.points, hoverStep);
      return point ? [{ series: s, point }] : [];
    });
  }, [hoverStep, visibleSeries, activeRange, xBounds]);

  const effectiveChartH = expanded ? Math.max(MIN_EXPANDED_CHART_H, chartH) : DEFAULT_CHART_H;

  if (!hasAnyTrajectory) {
    return (
      <div
        className="py-5 px-4 text-center text-fg-mute text-[12.5px]"
        data-testid="clip-trajectory-empty"
      >
        Neither selected run has CLIP trajectory metrics yet. Run a{" "}
        <strong className="text-fg">CLIP Check</strong> on a run with checkpoints to plot Style
        Centroid, Max-NN, Mode Collapse, Step Drift, and Aesthetic curves.
      </div>
    );
  }

  return (
    <div
      className={`training-loss-wrap${expanded ? " is-expanded" : ""}`}
      data-testid="training-clip-trajectory"
    >
      <ClipTrajectoryToolbar
        scope={scope}
        hasDistinctB={distinctRunB !== null}
        onScopeChange={onScopeChange}
        visibleSeries={visibleSeries}
        missingRunSlot={missingRunSlot}
        enabledCurves={enabledCurves}
        curveHasData={curveHasData}
        onToggleCurve={onToggleCurve}
        scorerAvail={scorerAvail}
        activeScorer={activeScorer}
        onScorerChange={onScorerChange}
        aestheticActive={aestheticActive}
        baselineResolution={baselineResolution}
        fullXBounds={fullXBounds}
        xRange={activeRange}
        onZoomChange={onZoomChange}
      />

      {visibleSeries.length === 0 ? (
        <div
          className="py-6 px-4 text-center text-fg-mute text-[12px]"
          data-testid="clip-trajectory-scope-empty"
        >
          Run {scope} has no CLIP trajectory metrics yet. Run a CLIP Check on it or switch scope.
        </div>
      ) : (
        <>
          <div
            ref={svgWrapRef}
            className={expanded ? "training-chart-svg-stage is-expanded" : "w-full"}
          >
            <ClipTrajectoryPlot
              series={visibleSeries}
              chartW={chartW}
              chartH={expanded ? effectiveChartH : undefined}
              xBounds={xBounds}
              fullXBounds={fullXBounds}
              xRange={activeRange}
              onZoomChange={onZoomChange}
              allowBareWheel={Boolean(expanded)}
              leftBounds={leftBounds}
              rightBounds={rightBounds}
              enabledCurves={enabledCurves}
              aestheticActive={aestheticActive}
              activeScorer={activeScorer}
              thresholds={thresholds}
              baselines={baselineResolution.baselines}
              stepA={stepA}
              stepB={stepB}
              hoverStep={hoverStep}
              onHoverStepChange={setHoverStep}
              onSelectCheckpointStep={onSelectCheckpointStep}
            />
          </div>
          <ClipTrajectoryReadout
            hovered={hovered}
            enabledCurves={enabledCurves}
            aestheticActive={aestheticActive}
            activeScorer={activeScorer}
          />
        </>
      )}
    </div>
  );
}
