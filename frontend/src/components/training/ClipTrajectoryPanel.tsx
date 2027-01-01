import { useEffect, useMemo, useRef, useState } from "react";
import type { TrainingRunDetail, TrainingRunSummary } from "../../types/training";
import { clampZoomRange, type ChartXRange } from "../../utils/trainingChartZoom";
import {
  chooseDefaultAestheticScorer,
  computeStepXBounds,
  detectAvailableScorers,
  findNearestTrajectoryPoint,
  resolveAestheticBaseline,
  resolveThresholdLines,
  type AestheticScorer,
  type ClipCurveId,
  type ClipScopeMode,
  type TrajectorySeries,
} from "../../utils/trainingTrajectoryMath";
import {
  buildTrajectorySeries,
  computeClipZoomedYBounds,
  computeCurveDataAvailability,
} from "../../utils/trainingTrajectoryPlotData";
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
const STEP_EPS = 1e-6;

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
  const [prevExpanded, setPrevExpanded] = useState(expanded);
  if (prevExpanded !== expanded) {
    setPrevExpanded(expanded);
    if (hoverStep !== null) setHoverStep(null);
  }
  const [chartW, setChartW] = useState(DEFAULT_CHART_W);
  const [chartH, setChartH] = useState(DEFAULT_CHART_H);
  const svgWrapRef = useRef<HTMLDivElement | null>(null);

  const seriesA = useMemo<TrajectorySeries | null>(
    () => buildTrajectorySeries("A", runA, detailA),
    [runA, detailA],
  );

  const seriesB = useMemo<TrajectorySeries | null>(
    () => buildTrajectorySeries("B", distinctRunB, detailB),
    [distinctRunB, detailB],
  );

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
        setChartH(Math.max(DEFAULT_CHART_H, Math.round(rect.height)));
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

  const curveHasData = useMemo(
    () => computeCurveDataAvailability(visibleSeries, activeScorer),
    [visibleSeries, activeScorer],
  );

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

  const { leftBounds, rightBounds } = useMemo(
    () =>
      computeClipZoomedYBounds({
        visibleSeries,
        activeRange,
        xBounds,
        enabledCurves,
        aestheticActive,
        activeScorer,
        thresholds,
        baselines: baselineResolution.baselines,
      }),
    [
      visibleSeries,
      activeRange,
      xBounds,
      enabledCurves,
      aestheticActive,
      activeScorer,
      thresholds,
      baselineResolution.baselines,
    ],
  );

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
              chartH={expanded ? chartH : undefined}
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
