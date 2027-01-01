/**
 * Pure SVG coordinate mapping and adaptive hit-radius helpers shared by
 * `LossCurvePlot`, `LossCheckpointDots`, and `ClipTrajectoryPlot`.
 */

export function clientToSvg(
  svg: SVGSVGElement,
  clientX: number,
  clientY: number,
  chartW: number,
  chartH: number,
): { x: number; y: number } | null {
  const ctm = svg.getScreenCTM?.();
  if (ctm) {
    const pt = svg.createSVGPoint();
    pt.x = clientX;
    pt.y = clientY;
    const mapped = pt.matrixTransform(ctm.inverse());
    return { x: mapped.x, y: mapped.y };
  }
  const rect = svg.getBoundingClientRect();
  if (rect.width <= 0 || rect.height <= 0) return null;
  return {
    x: ((clientX - rect.left) / rect.width) * chartW,
    y: ((clientY - rect.top) / rect.height) * chartH,
  };
}

export function computeAdaptiveHitRadii(
  dots: ReadonlyArray<{ cx: number; cy: number }>,
): number[] {
  return dots.map((dot, idx) => {
    let minDist = Infinity;
    for (let j = 0; j < dots.length; j += 1) {
      if (j === idx) continue;
      const d = Math.hypot(dot.cx - dots[j].cx, dot.cy - dots[j].cy);
      if (d < minDist) minDist = d;
    }
    return Number.isFinite(minDist) ? Math.max(4, Math.min(10, minDist * 0.5)) : 10;
  });
}
