import type { TrainingLossPoint } from "../../types/training";
import { buildPoly, LOSS_SLOT_STYLES, seriesHasLossStd } from "../../utils/trainingChartMath";

export interface OverlayPoint {
  point: TrainingLossPoint;
  x: number;
  rawLoss: number;
}

export interface StdBandSegments {
  polygons: string[];
  singleBars: Array<{ x: number; y1: number; y2: number }>;
}

/**
 * Build segmented `mean ± 1σ` polygon strings for contiguous runs where
 * `point.loss_std` is finite and non-negative (`>= 0`). Never bridges gaps
 * where `loss_std` is missing, non-finite, or negative.
 */
function buildStdBandSegments(
  points: ReadonlyArray<OverlayPoint>,
  xOf: (x: number) => number,
  yOf: (loss: number) => number,
): StdBandSegments {
  const polygons: string[] = [];
  const singleBars: Array<{ x: number; y1: number; y2: number }> = [];
  let run: Array<{ sx: number; yUpper: number; yLower: number }> = [];

  const flush = () => {
    if (run.length >= 2) {
      const upper = run.map((p) => `${p.sx.toFixed(1)},${p.yUpper.toFixed(1)}`);
      const lower = [...run].reverse().map((p) => `${p.sx.toFixed(1)},${p.yLower.toFixed(1)}`);
      polygons.push([...upper, ...lower].join(" "));
    } else if (run.length === 1) {
      singleBars.push({ x: run[0].sx, y1: run[0].yUpper, y2: run[0].yLower });
    }
    run = [];
  };

  for (const item of points) {
    const std = item.point.loss_std;
    if (typeof std === "number" && Number.isFinite(std) && std >= 0) {
      run.push({
        sx: xOf(item.x),
        yUpper: yOf(item.rawLoss + std),
        yLower: yOf(item.rawLoss - std),
      });
    } else {
      flush();
    }
  }
  flush();
  return { polygons, singleBars };
}

export function StdBandOverlay({
  slot,
  points,
  xOf,
  yOf,
}: {
  slot: "A" | "B";
  points: ReadonlyArray<OverlayPoint>;
  xOf: (x: number) => number;
  yOf: (loss: number) => number;
}) {
  if (!seriesHasLossStd(points.map((p) => p.point))) return null;
  const { polygons, singleBars } = buildStdBandSegments(points, xOf, yOf);
  if (!polygons.length && !singleBars.length) return null;
  const bandColor = LOSS_SLOT_STYLES[slot].bandColor;

  return (
    <g data-testid={`training-loss-std-band-${slot}`} pointerEvents="none">
      {polygons.map((poly, idx) => (
        <polygon
          key={`band-poly-${slot}-${idx}`}
          data-std-segment={idx}
          points={poly}
          fill={bandColor}
          stroke="none"
        />
      ))}
      {singleBars.map((bar, idx) => (
        <line
          key={`band-bar-${slot}-${idx}`}
          x1={bar.x}
          y1={bar.y1}
          x2={bar.x}
          y2={bar.y2}
          stroke={bandColor}
          strokeWidth="3"
          strokeLinecap="round"
        />
      ))}
    </g>
  );
}

function renderOverlayPath(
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
        data-testid={testId}
        fill="none"
        stroke={stroke}
        strokeOpacity={opacity}
        strokeWidth={width}
        strokeDasharray={dash}
        strokeLinejoin="round"
        points={buildPoly(pts, (p) => p.x, (p) => p.y)}
      />
    );
  }
  if (pts.length === 1) {
    return (
      <circle
        data-testid={testId}
        cx={pts[0].x}
        cy={pts[0].y}
        r="3.5"
        fill="none"
        stroke={stroke}
        strokeWidth={width}
        strokeDasharray="2 2"
      />
    );
  }
  return null;
}

export function LossSeriesOverlays({
  slot,
  points,
  secondaryKey,
  secondaryOn,
  lrVisible,
  xOf,
  ySecOf,
  yLrOf,
}: {
  slot: "A" | "B";
  points: ReadonlyArray<OverlayPoint>;
  secondaryKey: string | null;
  secondaryOn: boolean;
  lrVisible: boolean;
  xOf: (x: number) => number;
  ySecOf: (val: number) => number;
  yLrOf: (lr: number) => number;
}) {
  const style = LOSS_SLOT_STYLES[slot];
  const secPts =
    secondaryOn && secondaryKey
      ? points.flatMap((p) => {
          const val = p.point[secondaryKey];
          return typeof val === "number" && Number.isFinite(val)
            ? [{ x: xOf(p.x), y: ySecOf(val) }]
            : [];
        })
      : [];
  const lrPts = lrVisible
    ? points.flatMap((p) =>
        typeof p.point.lr === "number" && Number.isFinite(p.point.lr)
          ? [{ x: xOf(p.x), y: yLrOf(p.point.lr) }]
          : [],
      )
    : [];

  return (
    <>
      {renderOverlayPath(
        secPts,
        `training-loss-secondary-${slot}`,
        style.secondaryColor,
        "5 4",
        0.95,
        1.6,
      )}
      {renderOverlayPath(
        lrPts,
        `training-loss-lr-${slot}`,
        style.lrColor,
        "2 3",
        0.8,
        1.4,
      )}
    </>
  );
}
