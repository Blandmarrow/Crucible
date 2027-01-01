import {
  formatAestheticScorerLabel,
  resolveJoinedLineLabels,
  type AestheticBaselineLine,
  type AestheticScorer,
  type ThresholdLine,
  type TrajectorySeries,
} from "../../utils/trainingTrajectoryMath";

export interface ClipTrajectoryAxesProps {
  chartW: number;
  chartH: number;
  padL: number;
  padT: number;
  padR: number;
  plotH: number;
  svgFont: string;
  leftTicks: ReadonlyArray<number>;
  rightTicks: ReadonlyArray<number>;
  xTicks: ReadonlyArray<number>;
  xTickStep?: number;
  aestheticActive: boolean;
  activeScorer: AestheticScorer | null;
  seriesCount: number;
  thresholds: ReadonlyArray<ThresholdLine>;
  baselines: ReadonlyArray<AestheticBaselineLine>;
  hoverStep: number | null;
  xOf: (step: number) => number;
  yLeftOf: (v: number) => number;
  yRightOf: (v: number) => number;
}

function formatRightTick(val: number): string {
  return Math.abs(val - Math.round(val)) < 0.05 ? String(Math.round(val)) : val.toFixed(1);
}

function formatStepTick(val: number, step?: number): string {
  if (step != null && Number.isFinite(step) && step > 0 && step < 1) {
    const d = Math.min(4, Math.max(1, Math.ceil(-Math.log10(step) - 1e-9)));
    return val.toFixed(d).replace(/\.?0+$/, "");
  }
  return Math.round(val).toLocaleString();
}

export function ClipTrajectoryAxesAndLines({
  chartW,
  chartH,
  padL,
  padT,
  padR,
  plotH,
  svgFont,
  leftTicks,
  rightTicks,
  xTicks,
  xTickStep,
  aestheticActive,
  activeScorer,
  seriesCount,
  thresholds,
  baselines,
  hoverStep,
  xOf,
  yLeftOf,
  yRightOf,
}: ClipTrajectoryAxesProps) {
  const clampLabelY = (y: number) => Math.min(padT + plotH - 2, Math.max(padT + 9, y - 3));

  const visibleThresholds = thresholds
    .map((thr) => ({ thr, y: yLeftOf(thr.value) }))
    .filter(({ y }) => y >= padT - 1 && y <= padT + plotH + 1);
  const thresholdLabelByAnchor = new Map(
    resolveJoinedLineLabels(
      visibleThresholds.map(({ thr, y }) => ({ key: thr.key, y: clampLabelY(y), text: thr.label })),
    ).map((lbl) => [lbl.anchorKey, lbl]),
  );

  const visibleBaselines = aestheticActive
    ? baselines
        .map((b) => ({ b, y: yRightOf(b.value) }))
        .filter(({ y }) => y >= padT - 1 && y <= padT + plotH + 1)
    : [];
  const baselineLabelByAnchor = new Map(
    resolveJoinedLineLabels(
      visibleBaselines.map(({ b, y }) => {
        const prefix = seriesCount > 1 && b.slot !== "AB" ? `ds ${b.slot}` : "ds avg";
        return {
          key: b.key,
          y: clampLabelY(y),
          text: `${prefix} (${formatAestheticScorerLabel(b.scorer)}) ${b.value.toFixed(2)}`,
        };
      }),
    ).map((lbl) => [lbl.anchorKey, lbl]),
  );

  const hoverLineX = hoverStep !== null ? xOf(hoverStep) : null;
  const showHoverLine =
    hoverLineX !== null && hoverLineX >= padL - 0.5 && hoverLineX <= chartW - padR + 0.5;

  return (
    <>
      <g data-testid="clip-trajectory-left-axis">
        {leftTicks.map((v, i) => (
          <g key={`ly-${i}`}>
            <line
              x1={padL}
              y1={yLeftOf(v)}
              x2={chartW - padR}
              y2={yLeftOf(v)}
              stroke="var(--line)"
              strokeDasharray="3 3"
            />
            <text
              x={padL - 6}
              y={yLeftOf(v) + 3.5}
              textAnchor="end"
              fill="var(--fg-dim)"
              fontFamily={svgFont}
              fontSize="10"
            >
              {v.toFixed(2)}
            </text>
          </g>
        ))}
      </g>

      {aestheticActive && activeScorer && (
        <g data-testid="clip-trajectory-right-axis" data-scorer={activeScorer}>
          {rightTicks.map((v, i) => (
            <text
              key={`ry-${i}`}
              x={chartW - padR + 6}
              y={yRightOf(v) + 3.5}
              textAnchor="start"
              fill="var(--clip-curve-aesthetic)"
              fontFamily={svgFont}
              fontSize="10"
            >
              {formatRightTick(v)}
            </text>
          ))}
        </g>
      )}

      {xTicks.map((stepVal, i) => (
        <text
          key={`x-${i}`}
          x={xOf(stepVal)}
          y={chartH - 7}
          textAnchor="middle"
          fill="var(--fg-dim)"
          fontFamily={svgFont}
          fontSize="10"
        >
          {formatStepTick(stepVal, xTickStep)}
        </text>
      ))}

      {visibleThresholds.map(({ thr, y }) => {
        const lbl = thresholdLabelByAnchor.get(thr.key);
        return (
          <g
            key={`thr-${thr.key}`}
            data-testid="clip-threshold-line"
            data-threshold={thr.value.toFixed(2)}
            pointerEvents="none"
          >
            <line
              x1={padL}
              y1={y}
              x2={chartW - padR}
              y2={y}
              stroke="var(--bad)"
              strokeOpacity="0.82"
              strokeWidth="1.25"
              strokeDasharray="5 4"
            />
            {lbl && (
              <text
                data-testid="clip-threshold-label"
                x={chartW - padR - 4}
                y={lbl.y}
                textAnchor="end"
                fill="var(--bad)"
                fontFamily={svgFont}
                fontSize="9.5"
              >
                {lbl.text}
              </text>
            )}
          </g>
        );
      })}

      {visibleBaselines.map(({ b, y }) => {
        const lbl = baselineLabelByAnchor.get(b.key);
        return (
          <g
            key={`base-${b.key}`}
            data-testid="clip-aesthetic-baseline"
            data-slot={b.slot}
            data-scorer={b.scorer}
            data-value={b.value.toFixed(2)}
            pointerEvents="none"
          >
            <line
              x1={padL}
              y1={y}
              x2={chartW - padR}
              y2={y}
              stroke="var(--clip-curve-aesthetic)"
              strokeOpacity="0.85"
              strokeWidth="1.25"
              strokeDasharray="4 4"
            />
            {lbl && (
              <text
                data-testid="clip-aesthetic-baseline-label"
                x={padL + 4}
                y={lbl.y}
                textAnchor="start"
                fill="var(--clip-curve-aesthetic)"
                fontFamily={svgFont}
                fontSize="9.5"
              >
                {lbl.text}
              </text>
            )}
          </g>
        );
      })}

      {showHoverLine && hoverLineX !== null && (
        <line
          x1={hoverLineX}
          y1={padT}
          x2={hoverLineX}
          y2={padT + plotH}
          stroke="var(--line-2)"
          strokeDasharray="3 3"
          pointerEvents="none"
        />
      )}
    </>
  );
}

export type { TrajectorySeries };
