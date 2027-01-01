import { buildPoly } from "../../utils/trainingChartMath";
import type { AestheticScorer } from "../../utils/trainingTrajectoryMath";

export interface TrajectoryCurveLineProps {
  testId: string;
  slot: "A" | "B";
  secondaryStyle: boolean;
  scorer?: AestheticScorer;
  markerShape?: "circle" | "diamond";
  color: string;
  strokeWidth: string;
  segments: ReadonlyArray<ReadonlyArray<{ step: number; val: number }>>;
  xOf: (step: number) => number;
  yOf: (val: number) => number;
}

function diamondPoints(cx: number, cy: number, r: number): string {
  return [
    `${cx.toFixed(1)},${(cy - r).toFixed(1)}`,
    `${(cx + r).toFixed(1)},${cy.toFixed(1)}`,
    `${cx.toFixed(1)},${(cy + r).toFixed(1)}`,
    `${(cx - r).toFixed(1)},${cy.toFixed(1)}`,
  ].join(" ");
}

function CurvePointMarker({
  cx,
  cy,
  color,
  secondaryStyle,
  markerShape,
  single,
  testId,
  slot,
  scorer,
  lineStyle,
}: {
  cx: number;
  cy: number;
  color: string;
  secondaryStyle: boolean;
  markerShape: "circle" | "diamond";
  single: boolean;
  testId?: string;
  slot?: "A" | "B";
  scorer?: AestheticScorer;
  lineStyle?: string;
}) {
  const fill = secondaryStyle ? "var(--surface-2)" : color;
  const strokeWidth = single ? "1.6" : secondaryStyle ? "1.3" : "0.6";
  if (markerShape === "diamond") {
    const r = single ? 4.0 : secondaryStyle ? 3.2 : 3.0;
    return (
      <polygon
        data-testid={testId}
        data-slot={slot}
        data-scorer={scorer}
        data-line-style={lineStyle}
        data-marker-shape="diamond"
        points={diamondPoints(cx, cy, r)}
        fill={fill}
        stroke={color}
        strokeWidth={strokeWidth}
        pointerEvents={single ? undefined : "none"}
      />
    );
  }
  const r = single ? "3.2" : secondaryStyle ? "2.4" : "2.1";
  return (
    <circle
      data-testid={testId}
      data-slot={slot}
      data-scorer={scorer}
      data-line-style={lineStyle}
      data-marker-shape="circle"
      cx={cx}
      cy={cy}
      r={r}
      fill={fill}
      stroke={color}
      strokeWidth={strokeWidth}
      pointerEvents={single ? undefined : "none"}
    />
  );
}

export function TrajectoryCurveLine({
  testId,
  slot,
  secondaryStyle,
  scorer,
  markerShape = "circle",
  color,
  strokeWidth,
  segments,
  xOf,
  yOf,
}: TrajectoryCurveLineProps) {
  const nonEmpty = segments.filter((seg) => seg.length > 0);
  if (nonEmpty.length === 0) return null;
  const lineStyle = secondaryStyle ? "dashed" : "solid";

  if (nonEmpty.length === 1 && nonEmpty[0].length === 1) {
    const pt = nonEmpty[0][0];
    return (
      <CurvePointMarker
        cx={xOf(pt.step)}
        cy={yOf(pt.val)}
        color={color}
        secondaryStyle={secondaryStyle}
        markerShape={markerShape}
        single
        testId={testId}
        slot={slot}
        scorer={scorer}
        lineStyle={lineStyle}
      />
    );
  }

  if (nonEmpty.length === 1) {
    const pts = nonEmpty[0];
    return (
      <g>
        <polyline
          data-testid={testId}
          data-slot={slot}
          data-scorer={scorer}
          data-line-style={lineStyle}
          data-marker-shape={markerShape}
          fill="none"
          stroke={color}
          strokeWidth={strokeWidth}
          strokeDasharray={secondaryStyle ? "6 4" : undefined}
          strokeLinejoin="round"
          strokeLinecap="round"
          points={buildPoly(pts, (p) => xOf(p.step), (p) => yOf(p.val))}
        />
        {pts.map((p) => (
          <CurvePointMarker
            key={p.step}
            cx={xOf(p.step)}
            cy={yOf(p.val)}
            color={color}
            secondaryStyle={secondaryStyle}
            markerShape={markerShape}
            single={false}
          />
        ))}
      </g>
    );
  }

  return (
    <g
      data-testid={testId}
      data-slot={slot}
      data-scorer={scorer}
      data-line-style={lineStyle}
      data-marker-shape={markerShape}
      data-segments={nonEmpty.length}
    >
      {nonEmpty.map((seg, idx) => (
        <g key={`${seg[0].step}-${idx}`}>
          {seg.length >= 2 && (
            <polyline
              data-testid={`${testId}-seg-${idx}`}
              fill="none"
              stroke={color}
              strokeWidth={strokeWidth}
              strokeDasharray={secondaryStyle ? "6 4" : undefined}
              strokeLinejoin="round"
              strokeLinecap="round"
              points={buildPoly(seg, (p) => xOf(p.step), (p) => yOf(p.val))}
            />
          )}
          {seg.map((p) => (
            <CurvePointMarker
              key={p.step}
              cx={xOf(p.step)}
              cy={yOf(p.val)}
              color={color}
              secondaryStyle={secondaryStyle}
              markerShape={markerShape}
              single={seg.length === 1}
            />
          ))}
        </g>
      ))}
    </g>
  );
}
