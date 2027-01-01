import type { CheckpointVerdict } from "../../types/training";

export interface VerdictMarkerShapeProps {
  verdict: CheckpointVerdict | null | undefined;
  cx: number;
  cy: number;
  isActive: boolean;
  dotColor: string;
  clipped?: "high" | "low" | null;
  /** Hollow variant (surface fill + colored stroke) used for Run B in A vs B CLIP trajectories. */
  hollow?: boolean;
}

export function starPoints(cx: number, cy: number, outerR: number, innerR: number): string {
  const pts: string[] = [];
  for (let i = 0; i < 10; i += 1) {
    const angle = -Math.PI / 2 + (i * Math.PI) / 5;
    const r = i % 2 === 0 ? outerR : innerR;
    pts.push(`${(cx + r * Math.cos(angle)).toFixed(1)},${(cy + r * Math.sin(angle)).toFixed(1)}`);
  }
  return pts.join(" ");
}

export function trianglePoints(cx: number, cy: number, r: number): string {
  const topY = cy - r;
  const botY = cy + r * 0.78;
  const halfW = r * 0.96;
  return `${cx.toFixed(1)},${topY.toFixed(1)} ${(cx + halfW).toFixed(1)},${botY.toFixed(1)} ${(cx - halfW).toFixed(1)},${botY.toFixed(1)}`;
}

export function crossPath(cx: number, cy: number, d: number): string {
  const x1 = (cx - d).toFixed(1);
  const x2 = (cx + d).toFixed(1);
  const y1 = (cy - d).toFixed(1);
  const y2 = (cy + d).toFixed(1);
  return `M${x1} ${y1}L${x2} ${y2}M${x2} ${y1}L${x1} ${y2}`;
}

export function clientToSvgPoint(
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

export function VerdictMarkerShape({
  verdict,
  cx,
  cy,
  isActive,
  dotColor,
  clipped = null,
  hollow = false,
}: VerdictMarkerShapeProps) {
  const dash = clipped ? "2 1.5" : undefined;

  if (verdict === "sweet_spot") {
    return (
      <polygon
        className="training-ck-dot-core"
        points={starPoints(cx, cy, isActive ? 7 : 6.2, isActive ? 3.1 : 2.7)}
        fill={hollow ? "var(--surface-2)" : "var(--good)"}
        stroke={hollow ? "var(--good)" : "var(--surface-2)"}
        strokeWidth={hollow ? "1.8" : "1.2"}
        strokeLinejoin="round"
        strokeDasharray={dash}
      />
    );
  }

  if (verdict === "underfit") {
    return (
      <circle
        className="training-ck-dot-core training-ck-dot-ring"
        cx={cx}
        cy={cy}
        r={isActive ? 4.8 : 4.2}
        fill="var(--surface-2)"
        stroke="var(--info)"
        strokeWidth="2.2"
        strokeDasharray={dash ?? (hollow ? "2.5 1.5" : undefined)}
      />
    );
  }

  if (verdict === "overcooked") {
    return (
      <polygon
        className="training-ck-dot-core"
        points={trianglePoints(cx, cy, isActive ? 5.8 : 5.2)}
        fill={hollow ? "var(--surface-2)" : "var(--orange)"}
        stroke={hollow ? "var(--orange)" : "var(--surface-2)"}
        strokeWidth={hollow ? "1.8" : "1.3"}
        strokeLinejoin="round"
        strokeDasharray={dash}
      />
    );
  }

  if (verdict === "artifacted") {
    return (
      <>
        <circle
          className="training-ck-dot-core"
          cx={cx}
          cy={cy}
          r={isActive ? 5.2 : 4.7}
          fill={hollow ? "var(--surface-2)" : "var(--bad)"}
          stroke={hollow ? "var(--bad)" : "var(--surface-2)"}
          strokeWidth={hollow ? "1.8" : "1.4"}
          strokeDasharray={dash}
        />
        <path
          d={crossPath(cx, cy, isActive ? 2.3 : 2)}
          fill="none"
          stroke={hollow ? "var(--bad)" : "var(--surface-2)"}
          strokeWidth="1.5"
          strokeLinecap="round"
          pointerEvents="none"
        />
      </>
    );
  }

  return (
    <circle
      className="training-ck-dot-core"
      cx={cx}
      cy={cy}
      r={isActive ? 4.5 : 4}
      fill={hollow ? "var(--surface-2)" : dotColor}
      stroke={hollow ? dotColor : "var(--surface-2)"}
      strokeWidth={hollow ? "2" : "1.5"}
      strokeDasharray={dash}
    />
  );
}
