import { buildPoly } from "../../utils/trainingChartMath";
import type { AestheticScorer } from "../../utils/trainingTrajectoryMath";

export interface TrajectoryCurveLineProps {
  testId: string;
  slot: "A" | "B";
  scorer?: AestheticScorer;
  color: string;
  strokeWidth: string;
  pts: ReadonlyArray<{ step: number; val: number }>;
  xOf: (step: number) => number;
  yOf: (val: number) => number;
}

export function TrajectoryCurveLine({
  testId,
  slot,
  scorer,
  color,
  strokeWidth,
  pts,
  xOf,
  yOf,
}: TrajectoryCurveLineProps) {
  if (pts.length === 0) return null;
  const isB = slot === "B";
  const lineStyle = isB ? "dashed" : "solid";
  if (pts.length === 1) {
    return (
      <circle
        data-testid={testId}
        data-slot={slot}
        data-scorer={scorer}
        data-line-style={lineStyle}
        cx={xOf(pts[0].step)}
        cy={yOf(pts[0].val)}
        r="3.2"
        fill={isB ? "var(--surface-2)" : color}
        stroke={color}
        strokeWidth="1.6"
      />
    );
  }
  return (
    <g>
      <polyline
        data-testid={testId}
        data-slot={slot}
        data-scorer={scorer}
        data-line-style={lineStyle}
        fill="none"
        stroke={color}
        strokeWidth={strokeWidth}
        strokeDasharray={isB ? "6 4" : undefined}
        strokeLinejoin="round"
        strokeLinecap="round"
        points={buildPoly(pts, (p) => xOf(p.step), (p) => yOf(p.val))}
      />
      {pts.map((p) => (
        <circle
          key={p.step}
          cx={xOf(p.step)}
          cy={yOf(p.val)}
          r={isB ? "2.4" : "2.1"}
          fill={isB ? "var(--surface-2)" : color}
          stroke={color}
          strokeWidth={isB ? "1.3" : "0.6"}
          pointerEvents="none"
        />
      ))}
    </g>
  );
}
