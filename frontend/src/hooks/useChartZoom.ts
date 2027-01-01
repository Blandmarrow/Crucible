import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type MouseEvent as ReactMouseEvent,
  type PointerEvent as ReactPointerEvent,
  type RefObject,
} from "react";
import {
  brushToZoomRange,
  panZoomRange,
  zoomRangeAround,
  type ChartXRange,
} from "../utils/trainingChartZoom";
import { clientToSvg } from "../utils/trainingSvgMath";

const BRUSH_ACTIVATION_PX = 6;
const WHEEL_ZOOM_SENSITIVITY = 0.0033;
const WHEEL_MAX_DELTA_PX = 120;
const WHEEL_LINE_PX = 16;
const DOT_BUTTON_SELECTOR = ".training-ck-dot-btn";

function normalizeWheelDeltaPx(e: WheelEvent, pageHeight: number): number {
  if (e.deltaMode === 1) return e.deltaY * WHEEL_LINE_PX;
  if (e.deltaMode === 2) return e.deltaY * Math.max(100, pageHeight);
  return e.deltaY;
}

export interface ChartBrushSelection {
  startX: number;
  currentX: number;
}

export interface UseChartZoomOptions {
  svgRef: RefObject<SVGSVGElement | null>;
  chartW: number;
  chartH: number;
  padL: number;
  plotW: number;
  viewMinX: number;
  viewMaxX: number;
  fullMinX: number;
  fullMaxX: number;
  xRange: ChartXRange | null;
  onZoomChange?: (range: ChartXRange | null) => void;
  minSpan?: number;
  allowBareWheel?: boolean;
  enabled?: boolean;
}

export interface UseChartZoomResult {
  brush: ChartBrushSelection | null;
  isBrushing: boolean;
  isPanning: boolean;
  onPointerDown: (e: ReactPointerEvent<SVGSVGElement>) => void;
  onPointerMove: (e: ReactPointerEvent<SVGSVGElement>) => void;
  onPointerUp: (e: ReactPointerEvent<SVGSVGElement>) => void;
  onPointerCancel: (e: ReactPointerEvent<SVGSVGElement>) => void;
  onMouseDown: (e: ReactMouseEvent<SVGSVGElement>) => void;
  onDoubleClick: (e: ReactMouseEvent<SVGSVGElement>) => void;
}

type ActiveGesture =
  | { kind: "brush-pending"; pointerId: number; startClientX: number; startSvgX: number }
  | { kind: "brushing"; pointerId: number; startSvgX: number; currentSvgX: number }
  | { kind: "panning"; pointerId: number; startSvgX: number; startRange: ChartXRange };

function trySetPointerCapture(el: SVGSVGElement, pointerId: number): void {
  try {
    el.setPointerCapture?.(pointerId);
  } catch {
    // Synthetic events in tests may not have an active pointer id to capture.
  }
}

function tryReleasePointerCapture(el: SVGSVGElement, pointerId: number): void {
  try {
    if (el.hasPointerCapture?.(pointerId)) el.releasePointerCapture(pointerId);
  } catch {
    // Ignore when pointer capture was not active or already released.
  }
}

export function useChartZoom(options: UseChartZoomOptions): UseChartZoomResult {
  const {
    svgRef, chartW, chartH, padL, plotW, viewMinX, viewMaxX,
    fullMinX, fullMaxX, xRange, onZoomChange, minSpan,
    allowBareWheel = false, enabled = true,
  } = options;

  const isEnabled =
    enabled &&
    onZoomChange != null &&
    plotW > 0 &&
    Number.isFinite(fullMinX) &&
    Number.isFinite(fullMaxX) &&
    fullMaxX > fullMinX;

  const [brush, setBrush] = useState<ChartBrushSelection | null>(null);
  const [panningActive, setPanningActive] = useState(false);

  const gestureRef = useRef<ActiveGesture | null>(null);
  const latestRef = useRef({ options, allowBareWheel, isEnabled });

  useEffect(() => {
    latestRef.current = { options, allowBareWheel, isEnabled };
  });

  const clampPlotSvgX = useCallback(
    (svgX: number) => Math.min(padL + plotW, Math.max(padL, svgX)),
    [padL, plotW],
  );

  const svgXToDataX = useCallback(
    (svgX: number) => {
      const ratio = Math.min(1, Math.max(0, (svgX - padL) / plotW));
      return viewMinX + ratio * (viewMaxX - viewMinX);
    },
    [padL, plotW, viewMinX, viewMaxX],
  );

  // Native non-passive wheel listener so inline scroll is never trapped when bare wheel is off.
  useEffect(() => {
    const el = svgRef.current;
    if (!el) return;

    const handleWheel = (e: WheelEvent) => {
      const { options: cfg, allowBareWheel: bare, isEnabled: active } = latestRef.current;
      if (!active || !cfg.onZoomChange) return;
      if (!(bare || e.ctrlKey || e.altKey)) return;
      if (e.deltaY === 0) return;

      e.preventDefault();
      if (gestureRef.current !== null) return;
      const pt = clientToSvg(el, e.clientX, e.clientY, cfg.chartW, cfg.chartH);
      if (!pt) return;

      const ratio = Math.min(1, Math.max(0, (pt.x - cfg.padL) / cfg.plotW));
      const anchorX = cfg.viewMinX + ratio * (cfg.viewMaxX - cfg.viewMinX);
      const deltaPx = normalizeWheelDeltaPx(e, cfg.chartH || 400);
      const clampedDelta = Math.max(-WHEEL_MAX_DELTA_PX, Math.min(WHEEL_MAX_DELTA_PX, deltaPx));
      const factor = Math.exp(clampedDelta * WHEEL_ZOOM_SENSITIVITY);
      cfg.onZoomChange(
        zoomRangeAround(cfg.xRange, cfg.fullMinX, cfg.fullMaxX, anchorX, factor, cfg.minSpan),
      );
    };

    el.addEventListener("wheel", handleWheel, { passive: false });
    return () => el.removeEventListener("wheel", handleWheel);
  }, [svgRef, isEnabled]);

  // Escape during an active brush cancels the brush before modal Escape handlers can fire.
  const isBrushing = brush !== null;
  useEffect(() => {
    if (!isBrushing) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      e.preventDefault();
      e.stopPropagation();
      const g = gestureRef.current;
      if (g && svgRef.current) {
        tryReleasePointerCapture(svgRef.current, g.pointerId);
      }
      gestureRef.current = null;
      setBrush(null);
    };
    window.addEventListener("keydown", handleKeyDown, { capture: true });
    return () => window.removeEventListener("keydown", handleKeyDown, { capture: true });
  }, [isBrushing, svgRef]);

  const onMouseDown = useCallback(
    (e: ReactMouseEvent<SVGSVGElement>) => {
      if (e.button !== 1 || !isEnabled) return;
      const target = e.target as Element | null;
      if (target?.closest(DOT_BUTTON_SELECTOR)) return;
      e.preventDefault();
    },
    [isEnabled],
  );

  const onPointerDown = useCallback(
    (e: ReactPointerEvent<SVGSVGElement>) => {
      if (!isEnabled) return;
      if (e.pointerType === "touch") return;

      if (gestureRef.current !== null) {
        tryReleasePointerCapture(e.currentTarget, gestureRef.current.pointerId);
        gestureRef.current = null;
      }
      setBrush(null);
      setPanningActive(false);

      const target = e.target as Element | null;
      if (target?.closest(DOT_BUTTON_SELECTOR)) return;

      const pt = clientToSvg(e.currentTarget, e.clientX, e.clientY, chartW, chartH);
      if (!pt) return;

      if (xRange !== null && ((e.button === 0 && e.shiftKey) || e.button === 1)) {
        e.preventDefault();
        trySetPointerCapture(e.currentTarget, e.pointerId);
        gestureRef.current = {
          kind: "panning",
          pointerId: e.pointerId,
          startSvgX: pt.x,
          startRange: { min: xRange.min, max: xRange.max },
        };
        setPanningActive(true);
        return;
      }

      if (e.button === 0 && !e.shiftKey) {
        if (pt.x < padL - 6 || pt.x > padL + plotW + 6) return;
        trySetPointerCapture(e.currentTarget, e.pointerId);
        gestureRef.current = {
          kind: "brush-pending",
          pointerId: e.pointerId,
          startClientX: e.clientX,
          startSvgX: clampPlotSvgX(pt.x),
        };
      }
    },
    [chartH, chartW, clampPlotSvgX, isEnabled, padL, plotW, xRange],
  );

  const onPointerMove = useCallback(
    (e: ReactPointerEvent<SVGSVGElement>) => {
      const gesture = gestureRef.current;
      if (!gesture || gesture.pointerId !== e.pointerId) return;

      if (gesture.kind === "panning") {
        if (e.pointerType !== "touch" && (e.buttons & 1) === 0 && (e.buttons & 4) === 0) {
          tryReleasePointerCapture(e.currentTarget, gesture.pointerId);
          gestureRef.current = null;
          setPanningActive(false);
          setBrush(null);
          return;
        }
      } else if (e.pointerType !== "touch" && (e.buttons & 1) === 0) {
        tryReleasePointerCapture(e.currentTarget, gesture.pointerId);
        gestureRef.current = null;
        setBrush(null);
        return;
      }

      const pt = clientToSvg(e.currentTarget, e.clientX, e.clientY, chartW, chartH);
      if (!pt) return;

      if (gesture.kind === "panning") {
        if (!onZoomChange) return;
        const deltaX = -((pt.x - gesture.startSvgX) / plotW) * (gesture.startRange.max - gesture.startRange.min);
        onZoomChange(panZoomRange(gesture.startRange, fullMinX, fullMaxX, deltaX));
        return;
      }

      const clampedX = clampPlotSvgX(pt.x);
      if (gesture.kind === "brush-pending") {
        if (Math.abs(e.clientX - gesture.startClientX) < BRUSH_ACTIVATION_PX) return;
        trySetPointerCapture(e.currentTarget, e.pointerId);
        gestureRef.current = {
          kind: "brushing",
          pointerId: e.pointerId,
          startSvgX: gesture.startSvgX,
          currentSvgX: clampedX,
        };
        setBrush({ startX: gesture.startSvgX, currentX: clampedX });
        return;
      }

      gesture.currentSvgX = clampedX;
      setBrush({ startX: gesture.startSvgX, currentX: clampedX });
    },
    [chartH, chartW, clampPlotSvgX, fullMaxX, fullMinX, onZoomChange, plotW],
  );

  const finishGesture = useCallback(
    (e: ReactPointerEvent<SVGSVGElement>, commit: boolean) => {
      const gesture = gestureRef.current;
      if (!gesture || gesture.pointerId !== e.pointerId) return;
      gestureRef.current = null;
      tryReleasePointerCapture(e.currentTarget, gesture.pointerId);
      setBrush(null);
      setPanningActive(false);

      if (gesture.kind === "brushing" && commit && onZoomChange) {
        const pt = clientToSvg(e.currentTarget, e.clientX, e.clientY, chartW, chartH);
        const endSvgX = pt ? clampPlotSvgX(pt.x) : gesture.currentSvgX;
        onZoomChange(
          brushToZoomRange(
            svgXToDataX(gesture.startSvgX),
            svgXToDataX(endSvgX),
            fullMinX,
            fullMaxX,
            minSpan,
          ),
        );
      }
    },
    [chartH, chartW, clampPlotSvgX, fullMaxX, fullMinX, minSpan, onZoomChange, svgXToDataX],
  );

  const onPointerUp = useCallback(
    (e: ReactPointerEvent<SVGSVGElement>) => finishGesture(e, true),
    [finishGesture],
  );
  const onPointerCancel = useCallback(
    (e: ReactPointerEvent<SVGSVGElement>) => finishGesture(e, false),
    [finishGesture],
  );

  const onDoubleClick = useCallback(
    (e: ReactMouseEvent<SVGSVGElement>) => {
      if (!isEnabled || !onZoomChange || xRange === null) return;
      const target = e.target as Element | null;
      if (target?.closest(DOT_BUTTON_SELECTOR)) return;
      onZoomChange(null);
    },
    [isEnabled, onZoomChange, xRange],
  );

  return {
    brush,
    isBrushing,
    isPanning: panningActive && xRange !== null,
    onPointerDown,
    onPointerMove,
    onPointerUp,
    onPointerCancel,
    onMouseDown,
    onDoubleClick,
  };
}
