import { RotateCcw, ZoomIn, ZoomOut } from "lucide-react";
import type { LossXAxisMode } from "../../utils/trainingChartAxis";
import {
  clampZoomRange,
  formatZoomWindow,
  zoomRangeAround,
  type ChartXRange,
} from "../../utils/trainingChartZoom";

const BUTTON_ZOOM_IN_FACTOR = 0.6;
const BUTTON_ZOOM_OUT_FACTOR = 1 / BUTTON_ZOOM_IN_FACTOR;

export interface ChartZoomControlsProps {
  xRange: ChartXRange | null;
  fullMinX: number;
  fullMaxX: number;
  xAxisMode: LossXAxisMode;
  minSpan?: number;
  testIdPrefix: string;
  onZoomChange: (range: ChartXRange | null) => void;
}

export default function ChartZoomControls({
  xRange,
  fullMinX,
  fullMaxX,
  xAxisMode,
  minSpan,
  testIdPrefix,
  onZoomChange,
}: ChartZoomControlsProps) {
  const hasSpan =
    Number.isFinite(fullMinX) && Number.isFinite(fullMaxX) && fullMaxX > fullMinX;
  const activeRange = hasSpan
    ? clampZoomRange(xRange, fullMinX, fullMaxX, minSpan)
    : null;
  const viewMin = activeRange ? activeRange.min : fullMinX;
  const viewMax = activeRange ? activeRange.max : fullMaxX;
  const center = (viewMin + viewMax) / 2;

  const nextZoomIn = hasSpan
    ? zoomRangeAround(
        activeRange,
        fullMinX,
        fullMaxX,
        center,
        BUTTON_ZOOM_IN_FACTOR,
        minSpan,
      )
    : null;
  const zoomInDisabled =
    !hasSpan ||
    nextZoomIn === null ||
    (activeRange !== null &&
      Math.abs(
        nextZoomIn.max - nextZoomIn.min - (activeRange.max - activeRange.min),
      ) <= 1e-9);

  const handleZoomIn = () => {
    if (!hasSpan) return;
    onZoomChange(nextZoomIn);
  };

  const handleZoomOut = () => {
    if (!activeRange) return;
    onZoomChange(
      zoomRangeAround(
        activeRange,
        fullMinX,
        fullMaxX,
        center,
        BUTTON_ZOOM_OUT_FACTOR,
        minSpan,
      ),
    );
  };

  return (
    <div
      className="training-chart-zoom-controls"
      role="group"
      aria-label="Chart zoom controls"
    >
      <button
        type="button"
        className="chip training-chart-chip training-zoom-btn"
        data-testid={`${testIdPrefix}-zoom-in`}
        aria-label="Zoom in"
        title="Zoom in"
        disabled={zoomInDisabled}
        onClick={handleZoomIn}
      >
        <ZoomIn size={12} aria-hidden="true" />
      </button>
      <button
        type="button"
        className="chip training-chart-chip training-zoom-btn"
        data-testid={`${testIdPrefix}-zoom-out`}
        aria-label="Zoom out"
        title="Zoom out"
        disabled={activeRange === null}
        onClick={handleZoomOut}
      >
        <ZoomOut size={12} aria-hidden="true" />
      </button>
      {activeRange !== null && (
        <>
          <span
            className="training-zoom-window mono training-tnum"
            data-testid={`${testIdPrefix}-zoom-window`}
            title="Visible X-axis window"
          >
            {formatZoomWindow(activeRange, xAxisMode)}
          </span>
          <button
            type="button"
            className="chip training-chart-chip training-zoom-btn"
            data-testid={`${testIdPrefix}-zoom-reset`}
            aria-label="Reset zoom"
            title="Reset zoom (or double-click chart)"
            onClick={() => onZoomChange(null)}
          >
            <RotateCcw size={12} aria-hidden="true" />
            <span>Reset</span>
          </button>
        </>
      )}
    </div>
  );
}
