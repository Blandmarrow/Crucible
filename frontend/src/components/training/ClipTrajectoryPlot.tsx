import { useId, useRef, type PointerEvent } from "react";
import { useChartZoom } from "../../hooks/useChartZoom";
import { buildLinearFractions, buildNiceTicks, type ChartXRange } from "../../utils/trainingChartZoom";
import { clientToSvg, computeAdaptiveHitRadii } from "../../utils/trainingSvgMath";
import {
  CLIP_AESTHETIC_CURVE,
  CLIP_LEFT_CURVES,
  getAestheticValue,
  getLeftCurveValue,
  resolveCheckpointAnchor,
  splitCurveSegments,
  type AestheticBaselineLine,
  type AestheticScorer,
  type ClipCurveId,
  type ThresholdLine,
  type TrajectoryAxisBounds,
  type TrajectorySeries,
} from "../../utils/trainingTrajectoryMath";
import ChartZoomOverlay from "./ChartZoomOverlay";
import { TrajectoryCurveLine } from "./ClipTrajectoryCurves";
import { ClipTrajectoryDots, type PositionedTrajectoryDot } from "./ClipTrajectoryDots";
import { ClipTrajectoryAxesAndLines } from "./ClipTrajectoryOverlays";

export interface ClipTrajectoryPlotProps {
  series: ReadonlyArray<TrajectorySeries>;
  chartW: number;
  chartH?: number;
  xBounds: { minStep: number; maxStep: number };
  fullXBounds?: { minStep: number; maxStep: number };
  xRange?: ChartXRange | null;
  onZoomChange?: (next: ChartXRange | null) => void;
  allowBareWheel?: boolean;
  leftBounds: TrajectoryAxisBounds;
  rightBounds: TrajectoryAxisBounds;
  enabledCurves: Record<ClipCurveId, boolean>;
  aestheticActive: boolean;
  activeScorer: AestheticScorer | null;
  thresholds: ReadonlyArray<ThresholdLine>;
  baselines: ReadonlyArray<AestheticBaselineLine>;
  stepA: number | null;
  stepB: number | null;
  hoverStep: number | null;
  onHoverStepChange: (step: number | null) => void;
  onSelectCheckpointStep: (slot: "A" | "B", step: number) => void;
}

const DEFAULT_CHART_H = 210;
const PAD = { l: 48, t: 14, b: 26 };
const CLIP_PAD = 4;
const STEP_EPS = 1e-6;
const SVG_FONT = "Geist Mono, ui-monospace, monospace";

export default function ClipTrajectoryPlot({
  series,
  chartW,
  chartH,
  xBounds,
  fullXBounds,
  xRange = null,
  onZoomChange,
  allowBareWheel = false,
  leftBounds,
  rightBounds,
  enabledCurves,
  aestheticActive,
  activeScorer,
  thresholds,
  baselines,
  stepA,
  stepB,
  hoverStep,
  onHoverStepChange,
  onSelectCheckpointStep,
}: ClipTrajectoryPlotProps) {
  const rawId = useId();
  const clipId = `clip-traj-plot-${rawId.replace(/[^a-zA-Z0-9_-]/g, "")}`;
  const svgRef = useRef<SVGSVGElement | null>(null);

  const effectiveH = chartH ?? DEFAULT_CHART_H;
  const plotH = Math.max(120, effectiveH - PAD.t - PAD.b);
  const padR = aestheticActive ? 56 : 16;
  const plotW = Math.max(1, chartW - PAD.l - padR);
  const xSpan = xBounds.maxStep - xBounds.minStep || 1;
  const leftSpan = leftBounds.max - leftBounds.min || 0.1;
  const rightSpan = rightBounds.max - rightBounds.min || 1;
  const fullBounds = fullXBounds ?? xBounds;

  const zoom = useChartZoom({
    svgRef,
    chartW,
    chartH: effectiveH,
    padL: PAD.l,
    plotW,
    viewMinX: xBounds.minStep,
    viewMaxX: xBounds.maxStep,
    fullMinX: fullBounds.minStep,
    fullMaxX: fullBounds.maxStep,
    xRange: xRange ?? null,
    onZoomChange,
    minSpan: 1,
    allowBareWheel: Boolean(allowBareWheel),
    enabled: Boolean(onZoomChange),
  });

  const xOf = (step: number) => PAD.l + ((step - xBounds.minStep) / xSpan) * plotW;
  const yLeftOf = (v: number) => PAD.t + (1 - (v - leftBounds.min) / leftSpan) * plotH;
  const yRightOf = (v: number) => PAD.t + (1 - (v - rightBounds.min) / rightSpan) * plotH;

  const yFracs = buildLinearFractions(effectiveH >= 320 ? 6 : 4);
  const leftTicks = yFracs.map((t) => leftBounds.min + t * leftSpan);
  const rightTicks = yFracs.map((t) => rightBounds.min + t * rightSpan);
  const { ticks: xTicks, step: xTickStep } = buildNiceTicks(
    xBounds.minStep,
    xBounds.maxStep,
    chartW >= 900 ? 7 : 5,
    { integerOnly: true },
  );
  const isSecondaryStyle = (slot: "A" | "B") => series.length > 1 && slot === "B";

  const minDotStep = xBounds.minStep - STEP_EPS;
  const maxDotStep = xBounds.maxStep + STEP_EPS;
  const rawDots: PositionedTrajectoryDot[] = series.flatMap((s) =>
    s.points.flatMap((pt) => {
      if (pt.step < minDotStep || pt.step > maxDotStep) return [];
      const anchor = resolveCheckpointAnchor(pt, enabledCurves, aestheticActive ? activeScorer : null);
      if (!anchor) return [];
      const cy = anchor.axis === "left" ? yLeftOf(anchor.value) : yRightOf(anchor.value);
      const valText = anchor.axis === "left" ? anchor.value.toFixed(3) : anchor.value.toFixed(2);
      return [
        {
          slot: s.slot,
          runName: s.run.name,
          point: pt,
          cx: xOf(pt.step),
          cy: Math.min(PAD.t + plotH, Math.max(PAD.t, cy)),
          anchorColor: anchor.color,
          anchorText: `${anchor.curveId} ${valText}`,
        },
      ];
    }),
  );
  const dots: PositionedTrajectoryDot[] = rawDots.map((dot) => {
    const twin = rawDots.find(
      (o) => o.slot !== dot.slot && o.point.step === dot.point.step && Math.abs(o.cy - dot.cy) < 13,
    );
    if (!twin) return dot;
    const dx = dot.slot === "A" ? -6 : 6;
    return { ...dot, cx: Math.min(chartW - padR, Math.max(PAD.l, dot.cx + dx)) };
  });
  const hitRadii = computeAdaptiveHitRadii(dots);

  const activeGuides = series.flatMap((s) => {
    const activeStep = s.slot === "A" ? stepA : stepB;
    if (activeStep === null) return [];
    const gx = xOf(activeStep);
    return gx >= PAD.l - 0.5 && gx <= chartW - padR + 0.5 ? [{ slot: s.slot, x: gx }] : [];
  });

  const handlePointerDown = (e: PointerEvent<SVGSVGElement>) => {
    zoom.onPointerDown(e);
    const target = e.target as Element | null;
    if (
      e.pointerType !== "touch" &&
      !target?.closest(".training-ck-dot-btn") &&
      xRange !== null &&
      ((e.button === 0 && e.shiftKey) || e.button === 1) &&
      hoverStep !== null
    ) {
      onHoverStepChange(null);
    }
  };

  const handlePointerMove = (e: PointerEvent<SVGSVGElement>) => {
    zoom.onPointerMove(e);
    if (zoom.isBrushing || zoom.isPanning) {
      if (hoverStep !== null) onHoverStepChange(null);
      return;
    }
    const pt = clientToSvg(e.currentTarget, e.clientX, e.clientY, chartW, effectiveH);
    if (!pt) return;
    const ratio = Math.min(1, Math.max(0, (pt.x - PAD.l) / plotW));
    onHoverStepChange(xBounds.minStep + ratio * xSpan);
  };

  const svgClassName = [
    "training-loss-svg",
    "training-clip-svg",
    zoom.isPanning ? "training-chart-svg-panning" : "",
    xRange != null ? "training-chart-svg-zoomed" : "",
  ]
    .filter(Boolean)
    .join(" ");

  return (
    <svg
      ref={svgRef}
      viewBox={`0 0 ${chartW} ${effectiveH}`}
      style={{ height: `${effectiveH}px` }}
      className={svgClassName}
      data-testid="clip-trajectory-svg"
      role="group"
      aria-label="CLIP and aesthetic trajectory chart"
      onPointerDown={handlePointerDown}
      onPointerMove={handlePointerMove}
      onPointerUp={zoom.onPointerUp}
      onPointerCancel={zoom.onPointerCancel}
      onPointerLeave={() => onHoverStepChange(null)}
      onMouseDown={zoom.onMouseDown}
      onDoubleClick={zoom.onDoubleClick}
    >
      <defs>
        <clipPath id={clipId}>
          <rect
            x={PAD.l - CLIP_PAD}
            y={PAD.t - CLIP_PAD}
            width={plotW + CLIP_PAD * 2}
            height={plotH + CLIP_PAD * 2}
          />
        </clipPath>
      </defs>

      <ClipTrajectoryAxesAndLines
        chartW={chartW}
        chartH={effectiveH}
        padL={PAD.l}
        padT={PAD.t}
        padR={padR}
        plotH={plotH}
        svgFont={SVG_FONT}
        leftTicks={leftTicks}
        rightTicks={rightTicks}
        xTicks={xTicks}
        xTickStep={xTickStep}
        aestheticActive={aestheticActive}
        activeScorer={activeScorer}
        seriesCount={series.length}
        thresholds={thresholds}
        baselines={baselines}
        hoverStep={zoom.isBrushing || zoom.isPanning ? null : hoverStep}
        xOf={xOf}
        yLeftOf={yLeftOf}
        yRightOf={yRightOf}
      />

      <g clipPath={`url(#${clipId})`}>
        {series.map((s) => {
          const secondary = isSecondaryStyle(s.slot);
          return (
            <g key={s.slot}>
              {CLIP_LEFT_CURVES.map((curve) => {
                if (!enabledCurves[curve.id]) return null;
                const segments = splitCurveSegments(s.points, s.sampledSteps, (pt) =>
                  getLeftCurveValue(pt, curve.id),
                );
                return (
                  <TrajectoryCurveLine
                    key={`${s.slot}-${curve.id}`}
                    testId={`clip-curve-${s.slot}-${curve.id}`}
                    slot={s.slot}
                    secondaryStyle={secondary}
                    color={curve.color}
                    strokeWidth={curve.id === "style" || curve.id === "max_nn" ? "2" : "1.6"}
                    segments={segments}
                    xOf={xOf}
                    yOf={yLeftOf}
                  />
                );
              })}
              {aestheticActive && activeScorer && (
                <TrajectoryCurveLine
                  testId={`clip-curve-${s.slot}-aesthetic`}
                  slot={s.slot}
                  secondaryStyle={secondary}
                  scorer={activeScorer}
                  markerShape="diamond"
                  color={CLIP_AESTHETIC_CURVE.color}
                  strokeWidth="1.9"
                  segments={splitCurveSegments(s.points, s.sampledSteps, (pt) =>
                    getAestheticValue(pt, activeScorer),
                  )}
                  xOf={xOf}
                  yOf={yRightOf}
                />
              )}
            </g>
          );
        })}
      </g>

      <ClipTrajectoryDots
        dots={dots}
        hitRadii={hitRadii}
        activeGuides={activeGuides}
        seriesCount={series.length}
        stepA={stepA}
        stepB={stepB}
        chartW={chartW}
        chartH={effectiveH}
        padT={PAD.t}
        plotH={plotH}
        onSelectCheckpointStep={onSelectCheckpointStep}
      />

      {zoom.brush !== null && (
        <ChartZoomOverlay
          startX={zoom.brush.startX}
          endX={zoom.brush.currentX}
          plotLeft={PAD.l}
          plotRight={chartW - padR}
          plotTop={PAD.t}
          plotHeight={plotH}
        />
      )}
    </svg>
  );
}
