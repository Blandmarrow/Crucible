import {
  formatLr,
  formatMetricValue,
  formatXAxisValue,
  LOSS_SLOT_STYLES,
  type LossXAxisMode,
} from "../../utils/trainingChartMath";

export interface LossCurveAxesProps {
  chartW: number;
  baseH: number;
  effectiveChartH: number;
  padL: number;
  padR: number;
  plotW: number;
  svgFont: string;
  yTicks: ReadonlyArray<number>;
  xTicks: ReadonlyArray<number>;
  xTickStep?: number;
  secTicks: ReadonlyArray<number>;
  lrTicks: ReadonlyArray<number>;
  lrTickStep?: number;
  decimals: number;
  xAxisMode: LossXAxisMode;
  showApproxAxis: boolean;
  secRightVisible: boolean;
  secondaryKey: string | null;
  secSpan: number | undefined;
  lrVisible: boolean;
  xOf: (x: number) => number;
  yOf: (loss: number) => number;
  yRightOf: (val: number) => number;
  yLrOf: (lr: number) => number;
}

export function LossCurveAxes({
  chartW,
  baseH,
  effectiveChartH,
  padL,
  padR,
  plotW,
  svgFont,
  yTicks,
  xTicks,
  xTickStep,
  secTicks,
  lrTicks,
  lrTickStep,
  decimals,
  xAxisMode,
  showApproxAxis,
  secRightVisible,
  secondaryKey,
  secSpan,
  lrVisible,
  xOf,
  yOf,
  yRightOf,
  yLrOf,
}: LossCurveAxesProps) {
  return (
    <>
      {yTicks.map((v, i) => (
        <g key={`y-${i}`}>
          <line
            x1={padL}
            y1={yOf(v)}
            x2={chartW - padR}
            y2={yOf(v)}
            stroke="var(--line)"
            strokeDasharray="3 3"
          />
          <text
            x={padL - 6}
            y={yOf(v) + 3.5}
            textAnchor="end"
            fill="var(--fg-dim)"
            fontFamily={svgFont}
            fontSize="10"
          >
            {v.toFixed(decimals)}
          </text>
        </g>
      ))}

      {secRightVisible ? (
        <g data-testid="training-loss-right-axis" data-axis-metric={secondaryKey ?? undefined}>
          {secTicks.map((v, i) => (
            <text
              key={`sec-y-${i}`}
              x={chartW - padR + 6}
              y={yRightOf(v) + 3.5}
              textAnchor="start"
              fill="var(--fg-dim)"
              fontFamily={svgFont}
              fontSize="10"
            >
              {formatMetricValue(v, secSpan)}
            </text>
          ))}
        </g>
      ) : lrVisible ? (
        <g data-testid="training-loss-lr-axis">
          {lrTicks.map((v, i) => (
            <text
              key={`lr-y-${i}`}
              x={chartW - padR + 6}
              y={yLrOf(v) + 3.5}
              textAnchor="start"
              fill="var(--fg-dim)"
              fontFamily={svgFont}
              fontSize="10"
            >
              {formatLr(v, lrTickStep) ?? ""}
            </text>
          ))}
        </g>
      ) : null}

      {xTicks.map((xVal, i) => (
        <text
          key={`x-${i}`}
          x={xOf(xVal)}
          y={baseH - 7}
          textAnchor="middle"
          fill="var(--fg-dim)"
          fontFamily={svgFont}
          fontSize="10"
        >
          {formatXAxisValue(xVal, xAxisMode, xTickStep)}
        </text>
      ))}

      {showApproxAxis && (
        <text
          data-testid="training-loss-epochs-approx"
          x={padL + plotW / 2}
          y={effectiveChartH - 3}
          textAnchor="middle"
          fill="var(--fg-dim)"
          fontFamily={svgFont}
          fontSize="10"
        >
          Epochs (approx.)
        </text>
      )}
    </>
  );
}

export interface VisibleHoverDot {
  slot: "A" | "B";
  cx: number;
  cy: number;
}

export interface LossCurveHoverOverlayProps {
  showHoverCrosshair: boolean;
  hoverSvgX: number | null;
  padT: number;
  plotH: number;
  visibleHoverDots: ReadonlyArray<VisibleHoverDot>;
}

export function LossCurveHoverOverlay({
  showHoverCrosshair,
  hoverSvgX,
  padT,
  plotH,
  visibleHoverDots,
}: LossCurveHoverOverlayProps) {
  if (!showHoverCrosshair && visibleHoverDots.length === 0) return null;
  return (
    <g pointerEvents="none">
      {showHoverCrosshair && hoverSvgX !== null && (
        <line
          x1={hoverSvgX}
          y1={padT}
          x2={hoverSvgX}
          y2={padT + plotH}
          stroke="var(--line-2)"
          strokeDasharray="3 3"
        />
      )}
      {visibleHoverDots.map((dot) => (
        <circle
          key={`h-${dot.slot}`}
          cx={dot.cx}
          cy={dot.cy}
          r="4.5"
          fill={LOSS_SLOT_STYLES[dot.slot].color}
          stroke="var(--fg)"
          strokeWidth="1.5"
        />
      ))}
    </g>
  );
}
