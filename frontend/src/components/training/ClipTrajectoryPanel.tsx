import { useEffect, useMemo, useRef, useState } from "react";
import type { TrainingRunDetail, TrainingRunSummary } from "../../types/training";
import {
  chooseDefaultAestheticScorer,
  CLIP_LEFT_CURVES,
  computeAestheticRightYBounds,
  computeClipLeftYBounds,
  computeStepXBounds,
  DEFAULT_ENABLED_CLIP_CURVES,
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
  type TrajectorySeries,
} from "../../utils/trainingTrajectoryMath";
import ClipTrajectoryPlot from "./ClipTrajectoryPlot";
import ClipTrajectoryToolbar, { type HoveredTrajectoryItem } from "./ClipTrajectoryToolbar";

export interface ClipTrajectoryPanelProps {
  runA: TrainingRunSummary | null;
  runB: TrainingRunSummary | null;
  detailA: TrainingRunDetail | null;
  detailB: TrainingRunDetail | null;
  stepA: number | null;
  stepB: number | null;
  onSelectCheckpointStep: (slot: "A" | "B", step: number) => void;
}

const DEFAULT_CHART_W = 760;
const MIN_CHART_W = 420;

export default function ClipTrajectoryPanel({
  runA,
  runB,
  detailA,
  detailB,
  stepA,
  stepB,
  onSelectCheckpointStep,
}: ClipTrajectoryPanelProps) {
  const distinctRunB = runB && runB.id !== runA?.id ? runB : null;
  const [scopeChoice, setScopeChoice] = useState<ClipScopeMode>("AB");
  const [enabledCurves, setEnabledCurves] = useState<Record<ClipCurveId, boolean>>(
    DEFAULT_ENABLED_CLIP_CURVES,
  );
  const [scorerChoice, setScorerChoice] = useState<AestheticScorer | null>(null);
  const [hoverStep, setHoverStep] = useState<number | null>(null);
  const [chartW, setChartW] = useState(DEFAULT_CHART_W);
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

  useEffect(() => {
    const el = svgWrapRef.current;
    if (!el) return;
    const syncWidth = () => {
      const w = Math.round(el.getBoundingClientRect().width);
      if (w > 0) setChartW(Math.max(MIN_CHART_W, w));
    };
    syncWidth();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(syncWidth);
    observer.observe(el);
    return () => observer.disconnect();
  }, [hasAnyTrajectory, visibleSeries.length, runA?.id, distinctRunB?.id]);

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
    () => (aestheticActive ? resolveAestheticBaseline(visibleSeries, activeScorer) : { baselines: [], disclaimer: null }),
    [aestheticActive, visibleSeries, activeScorer],
  );
  const thresholds = useMemo(
    () => (enabledCurves.max_nn && curveHasData.max_nn ? resolveThresholdLines(visibleSeries) : []),
    [enabledCurves.max_nn, curveHasData.max_nn, visibleSeries],
  );

  const { xBounds, leftBounds, rightBounds } = useMemo(() => {
    const leftVals: number[] = [];
    const rightVals: number[] = [];
    for (const s of visibleSeries) {
      for (const pt of s.points) {
        for (const curve of CLIP_LEFT_CURVES) {
          if (!enabledCurves[curve.id]) continue;
          const v = getLeftCurveValue(pt, curve.id);
          if (v !== null) leftVals.push(v);
        }
        if (aestheticActive && activeScorer) {
          const av = getAestheticValue(pt, activeScorer);
          if (av !== null) rightVals.push(av);
        }
      }
    }
    return {
      xBounds: computeStepXBounds(visibleSeries),
      leftBounds: computeClipLeftYBounds(
        leftVals,
        thresholds.map((t) => t.value),
      ),
      rightBounds: computeAestheticRightYBounds(
        rightVals,
        baselineResolution.baselines.map((b) => b.value),
      ),
    };
  }, [visibleSeries, enabledCurves, aestheticActive, activeScorer, thresholds, baselineResolution.baselines]);

  const hovered = useMemo<HoveredTrajectoryItem[]>(() => {
    if (hoverStep === null) return [];
    return visibleSeries.flatMap((s) => {
      const point = findNearestTrajectoryPoint(s.points, hoverStep);
      return point ? [{ series: s, point }] : [];
    });
  }, [hoverStep, visibleSeries]);

  const toggleCurve = (id: ClipCurveId) => {
    setEnabledCurves((cur) => ({ ...cur, [id]: !cur[id] }));
  };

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
    <div className="training-loss-wrap" data-testid="training-clip-trajectory">
      <ClipTrajectoryToolbar
        scope={scope}
        hasDistinctB={distinctRunB !== null}
        onScopeChange={setScopeChoice}
        visibleSeries={visibleSeries}
        enabledCurves={enabledCurves}
        curveHasData={curveHasData}
        onToggleCurve={toggleCurve}
        scorerAvail={scorerAvail}
        activeScorer={activeScorer}
        onScorerChange={setScorerChoice}
        aestheticActive={aestheticActive}
        baselineResolution={baselineResolution}
        hovered={hovered}
      />

      {visibleSeries.length === 0 ? (
        <div
          className="py-6 px-4 text-center text-fg-mute text-[12px]"
          data-testid="clip-trajectory-scope-empty"
        >
          Run {scope} has no CLIP trajectory metrics yet. Run a CLIP Check on it or switch scope.
        </div>
      ) : (
        <div ref={svgWrapRef} className="w-full">
          <ClipTrajectoryPlot
            series={visibleSeries}
            chartW={chartW}
            xBounds={xBounds}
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
      )}
    </div>
  );
}
