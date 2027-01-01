import { useId, type KeyboardEvent, type MouseEvent, type PointerEvent } from "react";
import { LOSS_SLOT_STYLES } from "../../utils/trainingChartMath";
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
  type TrajectoryCheckpointPoint,
  type TrajectorySeries,
} from "../../utils/trainingTrajectoryMath";
import { getVerdictLabel } from "../../utils/trainingVerdicts";
import { TrajectoryCurveLine } from "./ClipTrajectoryCurves";
import { ClipTrajectoryAxesAndLines } from "./ClipTrajectoryOverlays";
import { VerdictMarkerShape } from "./trainingMarkerShapes";

export interface ClipTrajectoryPlotProps {
  series: ReadonlyArray<TrajectorySeries>;
  chartW: number;
  xBounds: { minStep: number; maxStep: number };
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

interface PositionedTrajectoryDot {
  slot: "A" | "B";
  runName: string;
  point: TrajectoryCheckpointPoint;
  cx: number;
  cy: number;
  anchorColor: string;
  anchorText: string;
}

const CHART_H = 210;
const PAD = { l: 48, t: 14, b: 26 };
const CLIP_PAD = 4;
const PLOT_H = CHART_H - PAD.t - PAD.b;
const SVG_FONT = "Geist Mono, ui-monospace, monospace";
const Y_FRACS = [0, 1 / 3, 2 / 3, 1] as const;
const X_FRACS = [0, 0.25, 0.5, 0.75, 1] as const;

export default function ClipTrajectoryPlot({
  series,
  chartW,
  xBounds,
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
  const padR = aestheticActive ? 56 : 16;
  const plotW = Math.max(1, chartW - PAD.l - padR);
  const xSpan = xBounds.maxStep - xBounds.minStep || 1;
  const leftSpan = leftBounds.max - leftBounds.min || 0.1;
  const rightSpan = rightBounds.max - rightBounds.min || 1;

  const xOf = (step: number) => PAD.l + ((step - xBounds.minStep) / xSpan) * plotW;
  const yLeftOf = (v: number) => PAD.t + (1 - (v - leftBounds.min) / leftSpan) * PLOT_H;
  const yRightOf = (v: number) => PAD.t + (1 - (v - rightBounds.min) / rightSpan) * PLOT_H;

  const leftTicks = Y_FRACS.map((t) => leftBounds.min + t * leftSpan);
  const rightTicks = Y_FRACS.map((t) => rightBounds.min + t * rightSpan);
  const xTicks = X_FRACS.map((t) => xBounds.minStep + t * xSpan);
  const isSecondaryStyle = (slot: "A" | "B") => series.length > 1 && slot === "B";

  const rawDots: PositionedTrajectoryDot[] = series.flatMap((s) =>
    s.points.flatMap((pt) => {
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
          cy: Math.min(PAD.t + PLOT_H, Math.max(PAD.t, cy)),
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
    return gx >= PAD.l && gx <= chartW - padR ? [{ slot: s.slot, x: gx }] : [];
  });

  const handlePointerMove = (e: PointerEvent<SVGSVGElement>) => {
    const pt = clientToSvg(e.currentTarget, e.clientX, e.clientY, chartW, CHART_H);
    if (!pt) return;
    const ratio = Math.min(1, Math.max(0, (pt.x - PAD.l) / plotW));
    onHoverStepChange(xBounds.minStep + ratio * xSpan);
  };

  const handleDotClick = (e: MouseEvent<SVGGElement>, dot: PositionedTrajectoryDot) => {
    e.stopPropagation();
    const svg = e.currentTarget.ownerSVGElement;
    if (e.detail > 0 && svg) {
      const pt = clientToSvg(svg, e.clientX, e.clientY, chartW, CHART_H);
      if (pt) {
        let best = dot;
        let bestDist = Math.hypot(dot.cx - pt.x, dot.cy - pt.y);
        for (const cand of dots) {
          const dist = Math.hypot(cand.cx - pt.x, cand.cy - pt.y);
          if (dist + 0.01 < bestDist) {
            best = cand;
            bestDist = dist;
          }
        }
        onSelectCheckpointStep(best.slot, best.point.step);
        return;
      }
    }
    onSelectCheckpointStep(dot.slot, dot.point.step);
  };

  const handleDotKeyDown = (e: KeyboardEvent<SVGGElement>, slot: "A" | "B", step: number) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      e.stopPropagation();
      onSelectCheckpointStep(slot, step);
    }
  };

  return (
    <svg
      viewBox={`0 0 ${chartW} ${CHART_H}`}
      className="training-loss-svg training-clip-svg"
      data-testid="clip-trajectory-svg"
      role="group"
      aria-label="CLIP and aesthetic trajectory chart"
      onPointerMove={handlePointerMove}
      onPointerLeave={() => onHoverStepChange(null)}
    >
      <defs>
        <clipPath id={clipId}>
          <rect
            x={PAD.l - CLIP_PAD}
            y={PAD.t - CLIP_PAD}
            width={plotW + CLIP_PAD * 2}
            height={PLOT_H + CLIP_PAD * 2}
          />
        </clipPath>
      </defs>

      <ClipTrajectoryAxesAndLines
        chartW={chartW}
        chartH={CHART_H}
        padL={PAD.l}
        padT={PAD.t}
        padR={padR}
        plotH={PLOT_H}
        svgFont={SVG_FONT}
        leftTicks={leftTicks}
        rightTicks={rightTicks}
        xTicks={xTicks}
        aestheticActive={aestheticActive}
        activeScorer={activeScorer}
        seriesCount={series.length}
        thresholds={thresholds}
        baselines={baselines}
        hoverStep={hoverStep}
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

      <g>
        {activeGuides.map((guide) => (
          <line
            key={`guide-${guide.slot}`}
            data-testid={`clip-active-guide-${guide.slot}`}
            x1={guide.x}
            y1={PAD.t}
            x2={guide.x}
            y2={PAD.t + PLOT_H}
            stroke={LOSS_SLOT_STYLES[guide.slot].color}
            strokeOpacity="0.55"
            strokeWidth="1.25"
            strokeDasharray="4 3"
            pointerEvents="none"
          />
        ))}
        {dots.map((dot, idx) => {
          const secondary = isSecondaryStyle(dot.slot);
          const activeStep = dot.slot === "A" ? stepA : stepB;
          const isActive = activeStep !== null && dot.point.step === activeStep;
          const verdictLabel = getVerdictLabel(dot.point.checkpoint.verdict);
          const verdictPart = verdictLabel ? ` · ${verdictLabel}` : "";
          const ariaLabel = `Jump ${dot.slot} (${dot.runName}) samples to step ${dot.point.step}, ${dot.anchorText}${verdictPart}`;
          return (
            <g
              key={`${dot.slot}-${dot.point.checkpoint.id}`}
              role="button"
              tabIndex={0}
              className="training-ck-dot-btn"
              data-testid={`clip-ck-${dot.slot}-${dot.point.step}`}
              data-verdict={dot.point.checkpoint.verdict ?? "unrated"}
              data-marker-style={secondary ? "hollow" : "filled"}
              aria-label={ariaLabel}
              aria-pressed={isActive}
              onClick={(e) => handleDotClick(e, dot)}
              onKeyDown={(e) => handleDotKeyDown(e, dot.slot, dot.point.step)}
            >
              <title>{`${dot.runName} @ step ${dot.point.step} · ${dot.anchorText}${verdictPart} — click to jump samples`}</title>
              <circle cx={dot.cx} cy={dot.cy} r={hitRadii[idx]} fill="transparent" />
              {isActive && (
                <circle
                  data-testid={`clip-active-halo-${dot.slot}`}
                  cx={dot.cx}
                  cy={dot.cy}
                  r="8"
                  fill="none"
                  stroke={LOSS_SLOT_STYLES[dot.slot].color}
                  strokeWidth="1.75"
                  strokeOpacity="0.9"
                />
              )}
              <VerdictMarkerShape
                verdict={dot.point.checkpoint.verdict}
                cx={dot.cx}
                cy={dot.cy}
                isActive={isActive}
                dotColor={dot.anchorColor}
                hollow={secondary}
              />
            </g>
          );
        })}
      </g>
    </svg>
  );
}
