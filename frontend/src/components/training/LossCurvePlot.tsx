import { useId, useRef, type PointerEvent } from "react";
import type { TrainingCheckpoint, TrainingLossPoint } from "../../types/training";
import {
  buildPoly,
  LOSS_SLOT_STYLES,
  type AxisBounds,
  type LossSmoothingMode,
  type LossXAxisMode,
  type LrBounds,
} from "../../utils/trainingChartMath";
import { buildLinearFractions, buildNiceTicks, type ChartXRange } from "../../utils/trainingChartZoom";
import { clientToSvg } from "../../utils/trainingSvgMath";
import { useChartZoom } from "../../hooks/useChartZoom";
import ChartZoomOverlay from "./ChartZoomOverlay";
import LossCheckpointDots, {
  type ActiveGuideLine,
  type PositionedCheckpointDot,
} from "./LossCheckpointDots";
import { LossCurveAxes, LossCurveHoverOverlay } from "./LossCurveAxes";
import { LossSeriesOverlays, StdBandOverlay } from "./LossCurveOverlays";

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
  chartH?: number;
  xAxisMode: LossXAxisMode;
  epochsApprox?: boolean;
  smoothing: LossSmoothingMode;
  bounds: { minX: number; maxX: number; minLoss: number; maxLoss: number };
  fullXBounds?: { minX: number; maxX: number };
  xRange?: ChartXRange | null;
  onZoomChange?: (range: ChartXRange | null) => void;
  allowBareWheel?: boolean;
  secondaryKey: string | null;
  secondaryOn: boolean;
  secondaryOnRightAxis: boolean;
  secondaryBounds: AxisBounds | null;
  showStdBand: boolean;
  showLr: boolean;
  lrBounds: LrBounds | null;
  stepA: number | null;
  stepB: number | null;
  hoverX: number | null;
  hovered: ReadonlyArray<HoveredLossItem>;
  onHoverXChange: (x: number | null) => void;
  onSelectCheckpointStep: (slot: "A" | "B", step: number) => void;
}

const DEFAULT_CHART_H = 196;
const PAD = { l: 48, t: 12, b: 26 };
const SVG_FONT = "Geist Mono, ui-monospace, monospace";
const COMPACT_Y_FRACS = [0, 0.33, 0.66, 1] as const;

export default function LossCurvePlot({
  series,
  chartW,
  chartH,
  xAxisMode,
  epochsApprox = false,
  smoothing,
  bounds,
  fullXBounds,
  xRange = null,
  onZoomChange,
  allowBareWheel = false,
  secondaryKey,
  secondaryOn,
  secondaryOnRightAxis,
  secondaryBounds,
  showStdBand,
  showLr,
  lrBounds,
  stepA,
  stepB,
  hoverX,
  hovered,
  onHoverXChange,
  onSelectCheckpointStep,
}: LossCurvePlotProps) {
  const rawId = useId();
  const svgRef = useRef<SVGSVGElement | null>(null);
  const clipId = `loss-plot-clip-${rawId.replace(/[^a-zA-Z0-9_-]/g, "")}`;
  const showApproxAxis = xAxisMode === "epochs" && epochsApprox;
  const baseH = chartH ?? DEFAULT_CHART_H;
  const effectiveChartH = showApproxAxis ? baseH + 14 : baseH;
  const plotH = Math.max(120, baseH - PAD.t - PAD.b);
  const secRightVisible = secondaryOn && secondaryOnRightAxis && secondaryBounds !== null;
  const lrVisible = showLr && lrBounds !== null;
  const padR = secRightVisible || lrVisible ? 56 : 16;
  const plotW = Math.max(1, chartW - PAD.l - padR);
  const xSpan = bounds.maxX - bounds.minX || 1;
  const ySpan = bounds.maxLoss - bounds.minLoss || 0.01;
  const xOf = (x: number) => PAD.l + ((x - bounds.minX) / xSpan) * plotW;
  const yOf = (loss: number) => PAD.t + (1 - (loss - bounds.minLoss) / ySpan) * plotH;
  const yRightOf = (val: number) =>
    secondaryBounds
      ? PAD.t + (1 - (val - secondaryBounds.min) / (secondaryBounds.max - secondaryBounds.min || 1e-9)) * plotH
      : PAD.t + plotH / 2;
  const ySecOf = (val: number) => (secRightVisible ? yRightOf(val) : yOf(val));
  const yLrOf = (lr: number) =>
    lrBounds
      ? PAD.t + (1 - (lr - lrBounds.minLr) / (lrBounds.maxLr - lrBounds.minLr || 1e-9)) * plotH
      : PAD.t + plotH / 2;

  const yFracs = baseH >= 320 ? buildLinearFractions(6) : COMPACT_Y_FRACS;
  const yTicks = yFracs.map((t) => bounds.minLoss + t * (bounds.maxLoss - bounds.minLoss));
  const { ticks: xTicks, step: xTickStep } = buildNiceTicks(
    bounds.minX,
    bounds.maxX,
    chartW >= 900 ? 7 : 5,
    { integerOnly: xAxisMode === "steps" },
  );
  const secTicks = secondaryBounds
    ? yFracs.map((t) => secondaryBounds.min + t * (secondaryBounds.max - secondaryBounds.min))
    : [];
  const secSpan = secondaryBounds ? secondaryBounds.max - secondaryBounds.min : undefined;
  const lrTickResult = lrBounds
    ? buildNiceTicks(lrBounds.minLr, lrBounds.maxLr, baseH >= 320 ? 6 : 4)
    : null;
  const lrTicks = lrTickResult?.ticks ?? [];
  const lrTickStep = lrTickResult?.step;
  const decimals = bounds.maxLoss - bounds.minLoss < 0.02 ? 4 : 3;
  const isSmoothed = smoothing !== "raw";

  const fullMinX = fullXBounds?.minX ?? bounds.minX;
  const fullMaxX = fullXBounds?.maxX ?? bounds.maxX;
  const zoom = useChartZoom({
    svgRef,
    chartW,
    chartH: effectiveChartH,
    padL: PAD.l,
    plotW,
    viewMinX: bounds.minX,
    viewMaxX: bounds.maxX,
    fullMinX,
    fullMaxX,
    xRange: xRange ?? null,
    onZoomChange,
    allowBareWheel: Boolean(allowBareWheel),
    enabled: Boolean(onZoomChange),
  });

  const mapPointerToSvg = (svg: SVGSVGElement, clientX: number, clientY: number) =>
    clientToSvg(svg, clientX, clientY, chartW, effectiveChartH);

  const positionedDots: PositionedCheckpointDot[] = series.flatMap((s) =>
    s.checkpoints.map(({ checkpoint, x, lossMean }) => {
      const cx = xOf(x);
      const rawCy = yOf(lossMean);
      const clipped: "high" | "low" | null =
        rawCy < PAD.t ? "high" : rawCy > PAD.t + plotH ? "low" : null;
      const cy = Math.min(PAD.t + plotH, Math.max(PAD.t, rawCy));
      return { slot: s.slot, runName: s.runName, checkpoint, cx, cy, lossMean, clipped };
    }),
  );

  const activeGuides: ActiveGuideLine[] = series.flatMap((s) => {
    if (s.activeGuideX === null) return [];
    const gx = xOf(s.activeGuideX);
    return gx >= PAD.l && gx <= chartW - padR ? [{ slot: s.slot, x: gx }] : [];
  });

  const handlePointerDown = (e: PointerEvent<SVGSVGElement>) => {
    const target = e.target as Element | null;
    if (
      e.pointerType !== "touch" &&
      !target?.closest(".training-ck-dot-btn") &&
      xRange !== null &&
      ((e.button === 0 && e.shiftKey) || e.button === 1) &&
      hoverX !== null
    ) {
      onHoverXChange(null);
    }
    zoom.onPointerDown(e);
  };

  const handlePointerMove = (e: PointerEvent<SVGSVGElement>) => {
    zoom.onPointerMove(e);
    if (zoom.isBrushing || zoom.isPanning) {
      if (hoverX !== null) onHoverXChange(null);
      return;
    }
    const pt = mapPointerToSvg(e.currentTarget, e.clientX, e.clientY);
    if (!pt) return;
    const ratio = Math.min(1, Math.max(0, (pt.x - PAD.l) / plotW));
    onHoverXChange(bounds.minX + ratio * (bounds.maxX - bounds.minX));
  };

  const svgClassName = [
    "training-loss-svg",
    zoom.isPanning ? "training-chart-svg-panning" : "",
    xRange != null ? "training-chart-svg-zoomed" : "",
  ]
    .filter(Boolean)
    .join(" ");

  const hoverMinX = PAD.l - 0.5;
  const hoverMaxX = PAD.l + plotW + 0.5;
  const hoverSvgX = hoverX !== null ? xOf(hoverX) : null;
  const showHoverCrosshair =
    hoverSvgX !== null && hoverSvgX >= hoverMinX && hoverSvgX <= hoverMaxX;
  const visibleHoverDots =
    hoverX !== null && !zoom.isBrushing && !zoom.isPanning
      ? hovered.flatMap(({ series: s, item }) => {
          const cx = xOf(item.x);
          const cy = yOf(isSmoothed ? item.smoothedLoss : item.rawLoss);
          if (cx < hoverMinX || cx > hoverMaxX || cy < PAD.t || cy > PAD.t + plotH) return [];
          return [{ slot: s.slot, cx, cy }];
        })
      : [];

  return (
    <svg
      ref={svgRef}
      viewBox={`0 0 ${chartW} ${effectiveChartH}`}
      className={svgClassName}
      style={{ height: `${effectiveChartH}px` }}
      role="group"
      aria-label="Training loss curve comparison"
      onPointerDown={handlePointerDown}
      onPointerMove={handlePointerMove}
      onPointerUp={zoom.onPointerUp}
      onPointerCancel={zoom.onPointerCancel}
      onPointerLeave={() => onHoverXChange(null)}
      onMouseDown={zoom.onMouseDown}
      onDoubleClick={zoom.onDoubleClick}
    >
      <defs>
        <clipPath id={clipId}>
          <rect x={PAD.l} y={PAD.t} width={plotW} height={plotH} />
        </clipPath>
      </defs>

      <LossCurveAxes
        chartW={chartW}
        baseH={baseH}
        effectiveChartH={effectiveChartH}
        padL={PAD.l}
        padR={padR}
        plotW={plotW}
        svgFont={SVG_FONT}
        yTicks={yTicks}
        xTicks={xTicks}
        xTickStep={xTickStep}
        secTicks={secTicks}
        lrTicks={lrTicks}
        lrTickStep={lrTickStep}
        decimals={decimals}
        xAxisMode={xAxisMode}
        showApproxAxis={showApproxAxis}
        secRightVisible={secRightVisible}
        secondaryKey={secondaryKey}
        secSpan={secSpan}
        lrVisible={lrVisible}
        xOf={xOf}
        yOf={yOf}
        yRightOf={yRightOf}
        yLrOf={yLrOf}
      />

      <g clipPath={`url(#${clipId})`}>
        {showStdBand && series.map((s) => (
          <StdBandOverlay key={`band-${s.slot}`} slot={s.slot} points={s.points} xOf={xOf} yOf={yOf} />
        ))}
        {series.map((s) => {
          const style = LOSS_SLOT_STYLES[s.slot];
          const rawPath = buildPoly(s.points, (p) => xOf(p.x), (p) => yOf(p.rawLoss));
          const mainPath = isSmoothed ? buildPoly(s.points, (p) => xOf(p.x), (p) => yOf(p.smoothedLoss)) : rawPath;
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
              <LossSeriesOverlays
                slot={s.slot} points={s.points} secondaryKey={secondaryKey} secondaryOn={secondaryOn}
                lrVisible={lrVisible} xOf={xOf} ySecOf={ySecOf} yLrOf={yLrOf}
              />
            </g>
          );
        })}
      </g>

      <LossCheckpointDots
        dots={positionedDots}
        guides={activeGuides}
        padTop={PAD.t}
        plotHeight={plotH}
        stepA={stepA}
        stepB={stepB}
        mapPointerToSvg={mapPointerToSvg}
        onSelectCheckpointStep={onSelectCheckpointStep}
      />

      {zoom.brush !== null && (
        <ChartZoomOverlay
          startX={zoom.brush.startX}
          endX={zoom.brush.currentX}
          plotLeft={PAD.l}
          plotRight={PAD.l + plotW}
          plotTop={PAD.t}
          plotHeight={plotH}
        />
      )}

      {hoverX !== null && !zoom.isBrushing && !zoom.isPanning && (
        <LossCurveHoverOverlay
          showHoverCrosshair={showHoverCrosshair}
          hoverSvgX={hoverSvgX}
          padT={PAD.t}
          plotH={plotH}
          visibleHoverDots={visibleHoverDots}
        />
      )}
    </svg>
  );
}
