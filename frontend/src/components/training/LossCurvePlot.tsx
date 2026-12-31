import { useId, type KeyboardEvent, type PointerEvent } from "react";
import type { TrainingCheckpoint, TrainingLossPoint } from "../../types/training";
import {
  formatLr, formatXAxisValue, LOSS_SLOT_STYLES,
  type LossSmoothingMode, type LossXAxisMode, type LrBounds,
} from "../../utils/trainingChartMath";

export interface PlottedLossPoint {
  point: TrainingLossPoint;
  x: number;
  rawLoss: number;
  smoothedLoss: number;
}

export interface PlottedCheckpointMarker {
  checkpoint: TrainingCheckpoint;
  x: number;
  lossMean: number;
}

export interface PlottedLossSeries {
  slot: "A" | "B";
  runName: string;
  points: PlottedLossPoint[];
  checkpoints: PlottedCheckpointMarker[];
  activeGuideX: number | null;
}

export interface HoveredLossItem {
  series: PlottedLossSeries;
  item: PlottedLossPoint;
}

export interface LossCurvePlotProps {
  series: ReadonlyArray<PlottedLossSeries>;
  chartW: number;
  xAxisMode: LossXAxisMode;
  smoothing: LossSmoothingMode;
  bounds: { minX: number; maxX: number; minLoss: number; maxLoss: number };
  secondaryKey: string | null;
  secondaryOn: boolean;
  showLr: boolean;
  lrBounds: LrBounds | null;
  stepA: number | null;
  stepB: number | null;
  hoverX: number | null;
  hovered: ReadonlyArray<HoveredLossItem>;
  onHoverXChange: (x: number | null) => void;
  onSelectCheckpointStep: (slot: "A" | "B", step: number) => void;
}

const CHART_H = 196;
const PAD = { l: 48, t: 12, b: 26 };
const PLOT_H = CHART_H - PAD.t - PAD.b;
const SVG_FONT = "Geist Mono, ui-monospace, monospace";
const Y_FRACS = [0, 0.33, 0.66, 1] as const;
const X_FRACS = [0, 0.25, 0.5, 0.75, 1] as const;

function buildPoly<T>(items: ReadonlyArray<T>, getX: (v: T) => number, getY: (v: T) => number): string {
  return items.map((item) => `${getX(item).toFixed(1)},${getY(item).toFixed(1)}`).join(" ");
}

function renderOverlay(
  pts: ReadonlyArray<{ x: number; y: number }>,
  testId: string,
  stroke: string,
  dash: string,
  opacity: number,
  width: number,
) {
  if (pts.length > 1) {
    return (
      <polyline
        data-testid={testId} fill="none" stroke={stroke} strokeOpacity={opacity}
        strokeWidth={width} strokeDasharray={dash} strokeLinejoin="round"
        points={buildPoly(pts, (p) => p.x, (p) => p.y)}
      />
    );
  }
  if (pts.length === 1) {
    return <circle data-testid={testId} cx={pts[0].x} cy={pts[0].y} r="3.5" fill="none" stroke={stroke} strokeWidth={width} strokeDasharray="2 2" />;
  }
  return null;
}

export default function LossCurvePlot({
  series, chartW, xAxisMode, smoothing, bounds, secondaryKey, secondaryOn,
  showLr, lrBounds, stepA, stepB, hoverX, hovered, onHoverXChange, onSelectCheckpointStep,
}: LossCurvePlotProps) {
  const rawId = useId();
  const clipId = `loss-plot-clip-${rawId.replace(/[^a-zA-Z0-9_-]/g, "")}`;
  const lrVisible = showLr && lrBounds !== null;
  const padR = lrVisible ? 56 : 16;
  const plotW = Math.max(1, chartW - PAD.l - padR);
  const xSpan = bounds.maxX - bounds.minX || 1;
  const ySpan = bounds.maxLoss - bounds.minLoss || 0.01;
  const xOf = (x: number) => PAD.l + ((x - bounds.minX) / xSpan) * plotW;
  const yOf = (loss: number) => PAD.t + (1 - (loss - bounds.minLoss) / ySpan) * PLOT_H;
  const yLrOf = (lr: number) =>
    lrBounds ? PAD.t + (1 - (lr - lrBounds.minLr) / (lrBounds.maxLr - lrBounds.minLr || 1e-9)) * PLOT_H : PAD.t + PLOT_H / 2;

  const yTicks = Y_FRACS.map((t) => bounds.minLoss + t * (bounds.maxLoss - bounds.minLoss));
  const xTicks = X_FRACS.map((t) => bounds.minX + t * (bounds.maxX - bounds.minX));
  const lrTicks = lrBounds ? Y_FRACS.map((t) => lrBounds.minLr + t * (lrBounds.maxLr - lrBounds.minLr)) : [];
  const decimals = bounds.maxLoss - bounds.minLoss < 0.02 ? 4 : 3;
  const isSmoothed = smoothing !== "raw";

  const handlePointerMove = (e: PointerEvent<SVGSVGElement>) => {
    const svg = e.currentTarget;
    let svgX: number;
    const ctm = svg.getScreenCTM?.();
    if (ctm) {
      const pt = svg.createSVGPoint();
      pt.x = e.clientX;
      pt.y = e.clientY;
      svgX = pt.matrixTransform(ctm.inverse()).x;
    } else {
      const rect = svg.getBoundingClientRect();
      if (rect.width <= 0) return;
      svgX = ((e.clientX - rect.left) / rect.width) * chartW;
    }
    const ratio = Math.min(1, Math.max(0, (svgX - PAD.l) / plotW));
    onHoverXChange(bounds.minX + ratio * (bounds.maxX - bounds.minX));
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
      className="training-loss-svg"
      role="group"
      aria-label="Training loss curve comparison"
      onPointerMove={handlePointerMove}
      onPointerLeave={() => onHoverXChange(null)}
    >
      <defs>
        <clipPath id={clipId}><rect x={PAD.l} y={PAD.t} width={plotW} height={PLOT_H} /></clipPath>
      </defs>

      {yTicks.map((v, i) => (
        <g key={`y-${i}`}>
          <line x1={PAD.l} y1={yOf(v)} x2={chartW - padR} y2={yOf(v)} stroke="var(--line)" strokeDasharray="3 3" />
          <text x={PAD.l - 6} y={yOf(v) + 3.5} textAnchor="end" fill="var(--fg-dim)" fontFamily={SVG_FONT} fontSize="10">{v.toFixed(decimals)}</text>
        </g>
      ))}

      {lrVisible && (
        <g data-testid="training-loss-lr-axis">
          {lrTicks.map((v, i) => (
            <text key={`lr-y-${i}`} x={chartW - padR + 6} y={yLrOf(v) + 3.5} textAnchor="start" fill="var(--fg-dim)" fontFamily={SVG_FONT} fontSize="10">
              {formatLr(v) ?? ""}
            </text>
          ))}
        </g>
      )}

      {xTicks.map((xVal, i) => (
        <text key={`x-${i}`} x={xOf(xVal)} y={CHART_H - 7} textAnchor="middle" fill="var(--fg-dim)" fontFamily={SVG_FONT} fontSize="10">
          {formatXAxisValue(xVal, xAxisMode)}
        </text>
      ))}

      <g clipPath={`url(#${clipId})`}>
        {series.map((s) => {
          const style = LOSS_SLOT_STYLES[s.slot];
          const rawPath = buildPoly(s.points, (p) => xOf(p.x), (p) => yOf(p.rawLoss));
          const mainPath = isSmoothed ? buildPoly(s.points, (p) => xOf(p.x), (p) => yOf(p.smoothedLoss)) : rawPath;
          const secPts = secondaryOn && secondaryKey
            ? s.points.flatMap((p) => (typeof p.point[secondaryKey] === "number" && Number.isFinite(p.point[secondaryKey]) ? [{ x: xOf(p.x), y: yOf(p.point[secondaryKey] as number) }] : []))
            : [];
          const lrPts = lrVisible
            ? s.points.flatMap((p) => (typeof p.point.lr === "number" && Number.isFinite(p.point.lr) ? [{ x: xOf(p.x), y: yLrOf(p.point.lr) }] : []))
            : [];

          return (
            <g key={s.slot}>
              {isSmoothed && s.points.length > 1 && (
                <polyline data-testid={`training-loss-raw-${s.slot}`} fill="none" stroke={style.color} strokeOpacity="0.22" strokeWidth="1.2" strokeLinejoin="round" strokeLinecap="round" points={rawPath} />
              )}
              {s.points.length > 1 ? (
                <polyline data-testid={`training-loss-curve-${s.slot}`} fill="none" stroke={style.color} strokeWidth="2" strokeLinejoin="round" strokeLinecap="round" points={mainPath} />
              ) : s.points.length === 1 ? (
                <circle cx={xOf(s.points[0].x)} cy={yOf(isSmoothed ? s.points[0].smoothedLoss : s.points[0].rawLoss)} r="3.5" fill={style.color} />
              ) : null}
              {renderOverlay(secPts, `training-loss-secondary-${s.slot}`, style.secondaryColor, "5 4", 0.95, 1.6)}
              {renderOverlay(lrPts, `training-loss-lr-${s.slot}`, style.lrColor, "2 3", 0.8, 1.4)}
            </g>
          );
        })}
      </g>

      {series.map((s) => {
        const style = LOSS_SLOT_STYLES[s.slot];
        const activeStep = s.slot === "A" ? stepA : stepB;
        const guideX = s.activeGuideX !== null ? xOf(s.activeGuideX) : null;
        return (
          <g key={`markers-${s.slot}`}>
            {guideX !== null && guideX >= PAD.l && guideX <= chartW - padR && (
              <line
                data-testid={`training-loss-active-guide-${s.slot}`}
                x1={guideX} y1={PAD.t} x2={guideX} y2={CHART_H - PAD.b}
                stroke={style.color} strokeOpacity="0.55" strokeWidth="1.25" strokeDasharray="4 3" pointerEvents="none"
              />
            )}
            {s.checkpoints.map(({ checkpoint: ck, x, lossMean }) => {
              const cx = xOf(x);
              const cy = yOf(lossMean);
              if (cy < PAD.t || cy > PAD.t + PLOT_H) return null;
              const isActive = activeStep !== null && ck.step === activeStep;
              const lrPart = ck.lr != null ? ` · lr ${formatLr(ck.lr)}` : "";
              return (
                <g
                  key={ck.id} role="button" tabIndex={0} className="training-ck-dot-btn"
                  data-testid={`training-loss-ck-${s.slot}-${ck.step}`}
                  aria-label={`Jump ${s.slot} (${s.runName}) samples to step ${ck.step}, loss ${lossMean.toFixed(3)}`}
                  aria-pressed={isActive}
                  onClick={(e) => { e.stopPropagation(); onSelectCheckpointStep(s.slot, ck.step); }}
                  onKeyDown={(e) => handleDotKeyDown(e, s.slot, ck.step)}
                >
                  <title>{`${s.runName} @ step ${ck.step} · loss ${lossMean.toFixed(3)}${lrPart} — click to jump samples`}</title>
                  <circle cx={cx} cy={cy} r="10" fill="transparent" />
                  {isActive && (
                    <circle data-testid={`training-loss-active-halo-${s.slot}`} cx={cx} cy={cy} r="8" fill="none" stroke={style.color} strokeWidth="1.75" strokeOpacity="0.9" />
                  )}
                  <circle className="training-ck-dot-core" cx={cx} cy={cy} r={isActive ? 4.5 : 4} fill={style.dotColor} stroke="var(--surface-2)" strokeWidth="1.5" />
                </g>
              );
            })}
          </g>
        );
      })}

      {hoverX !== null && (
        <g pointerEvents="none">
          <line x1={xOf(hoverX)} y1={PAD.t} x2={xOf(hoverX)} y2={CHART_H - PAD.b} stroke="var(--line-2)" strokeDasharray="3 3" />
          {hovered.map(({ series: s, item }) => {
            const cy = yOf(isSmoothed ? item.smoothedLoss : item.rawLoss);
            if (cy < PAD.t || cy > PAD.t + PLOT_H) return null;
            return <circle key={`h-${s.slot}`} cx={xOf(item.x)} cy={cy} r="4.5" fill={LOSS_SLOT_STYLES[s.slot].color} stroke="var(--fg)" strokeWidth="1.5" />;
          })}
        </g>
      )}
    </svg>
  );
}
