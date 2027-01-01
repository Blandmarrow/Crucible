export interface ChartZoomOverlayProps {
  startX: number;
  endX: number;
  plotLeft: number;
  plotRight: number;
  plotTop: number;
  plotHeight: number;
}

export default function ChartZoomOverlay({
  startX,
  endX,
  plotLeft,
  plotRight,
  plotTop,
  plotHeight,
}: ChartZoomOverlayProps) {
  const clamp = (x: number) => Math.min(plotRight, Math.max(plotLeft, x));
  const x1 = clamp(startX);
  const x2 = clamp(endX);
  const left = Math.min(x1, x2);
  const right = Math.max(x1, x2);
  const width = Math.max(0, right - left);
  const safeHeight = Math.max(0, plotHeight);
  const bottom = plotTop + safeHeight;

  return (
    <g
      className="training-chart-brush"
      data-testid="training-chart-brush"
      pointerEvents="none"
    >
      <rect
        className="training-chart-brush-fill"
        x={left}
        y={plotTop}
        width={width}
        height={safeHeight}
      />
      <line
        className="training-chart-brush-edge"
        x1={left}
        y1={plotTop}
        x2={left}
        y2={bottom}
      />
      <line
        className="training-chart-brush-edge"
        x1={right}
        y1={plotTop}
        x2={right}
        y2={bottom}
      />
    </g>
  );
}
