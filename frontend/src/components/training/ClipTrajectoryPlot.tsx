import { useId, type KeyboardEvent, type MouseEvent, type PointerEvent } from "react";
import { buildPoly, LOSS_SLOT_STYLES } from "../../utils/trainingChartMath";
import {
  CLIP_AESTHETIC_CURVE,
  CLIP_LEFT_CURVES,
  formatAestheticScorerLabel,
  getAestheticValue,
  getLeftCurveValue,
  resolveCheckpointAnchor,
  type AestheticBaselineLine,
  type AestheticScorer,
  type ClipCurveId,
  type ThresholdLine,
  type TrajectoryAxisBounds,
  type TrajectoryCheckpointPoint,
  type TrajectorySeries,
} from "../../utils/trainingTrajectoryMath";
import { getVerdictLabel } from "../../utils/trainingVerdicts";
import {
  clientToSvgPoint,
  computeAdaptiveHitRadii,
  VerdictMarkerShape,
} from "./trainingMarkerShapes";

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

interface CurveLineProps {
  testId: string;
  slot: "A" | "B";
  scorer?: AestheticScorer;
  color: string;
  strokeWidth: string;
  pts: ReadonlyArray<{ step: number; val: number }>;
  xOf: (step: number) => number;
  yOf: (val: number) => number;
}

const CHART_H = 210;
const PAD = { l: 48, t: 14, b: 26 };
const PLOT_H = CHART_H - PAD.t - PAD.b;
const SVG_FONT = "Geist Mono, ui-monospace, monospace";
const Y_FRACS = [0, 1 / 3, 2 / 3, 1] as const;
const X_FRACS = [0, 0.25, 0.5, 0.75, 1] as const;

function formatRightTick(val: number): string {
  return Math.abs(val - Math.round(val)) < 0.05 ? String(Math.round(val)) : val.toFixed(1);
}

function TrajectoryCurveLine({ testId, slot, scorer, color, strokeWidth, pts, xOf, yOf }: CurveLineProps) {
  if (pts.length === 0) return null;
  const isB = slot === "B";
  const lineStyle = isB ? "dashed" : "solid";
  if (pts.length === 1) {
    return (
      <circle
        data-testid={testId} data-slot={slot} data-scorer={scorer} data-line-style={lineStyle}
        cx={xOf(pts[0].step)} cy={yOf(pts[0].val)} r="3.2"
        fill={isB ? "var(--surface-2)" : color} stroke={color} strokeWidth="1.6"
      />
    );
  }
  return (
    <g>
      <polyline
        data-testid={testId} data-slot={slot} data-scorer={scorer} data-line-style={lineStyle}
        fill="none" stroke={color} strokeWidth={strokeWidth} strokeDasharray={isB ? "6 4" : undefined}
        strokeLinejoin="round" strokeLinecap="round"
        points={buildPoly(pts, (p) => xOf(p.step), (p) => yOf(p.val))}
      />
      {pts.map((p) => (
        <circle
          key={p.step} cx={xOf(p.step)} cy={yOf(p.val)} r={isB ? "2.4" : "2.1"}
          fill={isB ? "var(--surface-2)" : color} stroke={color} strokeWidth={isB ? "1.3" : "0.6"}
          pointerEvents="none"
        />
      ))}
    </g>
  );
}

export default function ClipTrajectoryPlot({
  series, chartW, xBounds, leftBounds, rightBounds, enabledCurves, aestheticActive,
  activeScorer, thresholds, baselines, stepA, stepB, hoverStep, onHoverStepChange, onSelectCheckpointStep,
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

  const rawDots: PositionedTrajectoryDot[] = series.flatMap((s) =>
    s.points.flatMap((pt) => {
      const anchor = resolveCheckpointAnchor(pt, enabledCurves, aestheticActive ? activeScorer : null);
      if (!anchor) return [];
      const cy = anchor.axis === "left" ? yLeftOf(anchor.value) : yRightOf(anchor.value);
      const valText = anchor.axis === "left" ? anchor.value.toFixed(3) : anchor.value.toFixed(2);
      return [{
        slot: s.slot, runName: s.run.name, point: pt, cx: xOf(pt.step),
        cy: Math.min(PAD.t + PLOT_H, Math.max(PAD.t, cy)),
        anchorColor: anchor.color, anchorText: `${anchor.curveId} ${valText}`,
      }];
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
    const pt = clientToSvgPoint(e.currentTarget, e.clientX, e.clientY, chartW, CHART_H);
    if (!pt) return;
    const ratio = Math.min(1, Math.max(0, (pt.x - PAD.l) / plotW));
    onHoverStepChange(xBounds.minStep + ratio * xSpan);
  };

  const handleDotClick = (e: MouseEvent<SVGGElement>, dot: PositionedTrajectoryDot) => {
    e.stopPropagation();
    const svg = e.currentTarget.ownerSVGElement;
    if (e.detail > 0 && svg) {
      const pt = clientToSvgPoint(svg, e.clientX, e.clientY, chartW, CHART_H);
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
          <rect x={PAD.l} y={PAD.t} width={plotW} height={PLOT_H} />
        </clipPath>
      </defs>

      <g data-testid="clip-trajectory-left-axis">
        {leftTicks.map((v, i) => (
          <g key={`ly-${i}`}>
            <line x1={PAD.l} y1={yLeftOf(v)} x2={chartW - padR} y2={yLeftOf(v)} stroke="var(--line)" strokeDasharray="3 3" />
            <text x={PAD.l - 6} y={yLeftOf(v) + 3.5} textAnchor="end" fill="var(--fg-dim)" fontFamily={SVG_FONT} fontSize="10">
              {v.toFixed(2)}
            </text>
          </g>
        ))}
      </g>

      {aestheticActive && activeScorer && (
        <g data-testid="clip-trajectory-right-axis" data-scorer={activeScorer}>
          {rightTicks.map((v, i) => (
            <text key={`ry-${i}`} x={chartW - padR + 6} y={yRightOf(v) + 3.5} textAnchor="start" fill="var(--clip-curve-aesthetic)" fontFamily={SVG_FONT} fontSize="10">
              {formatRightTick(v)}
            </text>
          ))}
        </g>
      )}

      {xTicks.map((stepVal, i) => (
        <text key={`x-${i}`} x={xOf(stepVal)} y={CHART_H - 7} textAnchor="middle" fill="var(--fg-dim)" fontFamily={SVG_FONT} fontSize="10">
          {Math.round(stepVal).toLocaleString()}
        </text>
      ))}

      {thresholds.map((thr) => {
        const y = yLeftOf(thr.value);
        if (y < PAD.t - 1 || y > PAD.t + PLOT_H + 1) return null;
        return (
          <g key={`thr-${thr.key}`} data-testid="clip-threshold-line" data-threshold={thr.value.toFixed(2)} pointerEvents="none">
            <line
              x1={PAD.l} y1={y} x2={chartW - padR} y2={y}
              stroke="var(--bad)" strokeOpacity="0.82" strokeWidth="1.25" strokeDasharray="5 4"
            />
            <text x={chartW - padR - 4} y={Math.max(PAD.t + 9, y - 3)} textAnchor="end" fill="var(--bad)" fontFamily={SVG_FONT} fontSize="9.5">
              {thr.label}
            </text>
          </g>
        );
      })}

      {aestheticActive && baselines.map((b) => {
        const y = yRightOf(b.value);
        if (y < PAD.t - 1 || y > PAD.t + PLOT_H + 1) return null;
        const prefix = series.length > 1 && b.slot !== "AB" ? `ds ${b.slot}` : "ds avg";
        return (
          <g key={`base-${b.key}`} data-testid="clip-aesthetic-baseline" data-slot={b.slot} data-scorer={b.scorer} data-value={b.value.toFixed(2)} pointerEvents="none">
            <line
              x1={PAD.l} y1={y} x2={chartW - padR} y2={y}
              stroke="var(--clip-curve-aesthetic)" strokeOpacity="0.85" strokeWidth="1.25" strokeDasharray="4 4"
            />
            <text x={PAD.l + 4} y={Math.max(PAD.t + 9, y - 3)} textAnchor="start" fill="var(--clip-curve-aesthetic)" fontFamily={SVG_FONT} fontSize="9.5">
              {`${prefix} (${formatAestheticScorerLabel(b.scorer)}) ${b.value.toFixed(2)}`}
            </text>
          </g>
        );
      })}

      <g clipPath={`url(#${clipId})`}>
        {series.map((s) => (
          <g key={s.slot}>
            {CLIP_LEFT_CURVES.map((curve) => {
              if (!enabledCurves[curve.id]) return null;
              const pts = s.points.flatMap((pt) => {
                const val = getLeftCurveValue(pt, curve.id);
                return val !== null ? [{ step: pt.step, val }] : [];
              });
              return (
                <TrajectoryCurveLine
                  key={`${s.slot}-${curve.id}`}
                  testId={`clip-curve-${s.slot}-${curve.id}`}
                  slot={s.slot}
                  color={curve.color}
                  strokeWidth={curve.id === "style" || curve.id === "max_nn" ? "2" : "1.6"}
                  pts={pts}
                  xOf={xOf}
                  yOf={yLeftOf}
                />
              );
            })}
            {aestheticActive && activeScorer && (
              <TrajectoryCurveLine
                testId={`clip-curve-${s.slot}-aesthetic`}
                slot={s.slot}
                scorer={activeScorer}
                color={CLIP_AESTHETIC_CURVE.color}
                strokeWidth="1.9"
                pts={s.points.flatMap((pt) => {
                  const val = getAestheticValue(pt, activeScorer);
                  return val !== null ? [{ step: pt.step, val }] : [];
                })}
                xOf={xOf}
                yOf={yRightOf}
              />
            )}
          </g>
        ))}
      </g>

      <g>
        {activeGuides.map((guide) => (
          <line
            key={`guide-${guide.slot}`} data-testid={`clip-active-guide-${guide.slot}`}
            x1={guide.x} y1={PAD.t} x2={guide.x} y2={PAD.t + PLOT_H}
            stroke={LOSS_SLOT_STYLES[guide.slot].color} strokeOpacity="0.55" strokeWidth="1.25" strokeDasharray="4 3" pointerEvents="none"
          />
        ))}
        {dots.map((dot, idx) => {
          const isB = dot.slot === "B";
          const activeStep = dot.slot === "A" ? stepA : stepB;
          const isActive = activeStep !== null && dot.point.step === activeStep;
          const verdictLabel = getVerdictLabel(dot.point.checkpoint.verdict);
          const verdictPart = verdictLabel ? ` · ${verdictLabel}` : "";
          return (
            <g
              key={`${dot.slot}-${dot.point.checkpoint.id}`}
              role="button" tabIndex={0} className="training-ck-dot-btn"
              data-testid={`clip-ck-${dot.slot}-${dot.point.step}`}
              data-verdict={dot.point.checkpoint.verdict ?? "unrated"}
              data-marker-style={isB ? "hollow" : "filled"}
              aria-label={`Jump ${dot.slot} (${dot.runName}) samples to step ${dot.point.step}, ${dot.anchorText}${verdictPart}`}
              aria-pressed={isActive}
              onClick={(e) => handleDotClick(e, dot)}
              onKeyDown={(e) => handleDotKeyDown(e, dot.slot, dot.point.step)}
            >
              <title>{`${dot.runName} @ step ${dot.point.step} · ${dot.anchorText}${verdictPart} — click to jump samples`}</title>
              <circle cx={dot.cx} cy={dot.cy} r={hitRadii[idx]} fill="transparent" />
              {isActive && (
                <circle
                  data-testid={`clip-active-halo-${dot.slot}`}
                  cx={dot.cx} cy={dot.cy} r="8" fill="none"
                  stroke={LOSS_SLOT_STYLES[dot.slot].color} strokeWidth="1.75" strokeOpacity="0.9"
                />
              )}
              <VerdictMarkerShape verdict={dot.point.checkpoint.verdict} cx={dot.cx} cy={dot.cy} isActive={isActive} dotColor={dot.anchorColor} hollow={isB} />
            </g>
          );
        })}
      </g>

      {hoverStep !== null && (
        <line x1={xOf(hoverStep)} y1={PAD.t} x2={xOf(hoverStep)} y2={PAD.t + PLOT_H} stroke="var(--line-2)" strokeDasharray="3 3" pointerEvents="none" />
      )}
    </svg>
  );
}
