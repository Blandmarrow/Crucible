import type { KeyboardEvent, MouseEvent } from "react";
import type { CheckpointVerdict, TrainingCheckpoint } from "../../types/training";
import { formatLr, LOSS_SLOT_STYLES } from "../../utils/trainingChartMath";
import { getVerdictLabel } from "../../utils/trainingVerdicts";

export interface PositionedCheckpointDot {
  slot: "A" | "B";
  runName: string;
  checkpoint: TrainingCheckpoint;
  cx: number;
  cy: number;
  lossMean: number;
  clipped: "high" | "low" | null;
}

export interface ActiveGuideLine {
  slot: "A" | "B";
  x: number;
}

export interface LossCheckpointDotsProps {
  dots: ReadonlyArray<PositionedCheckpointDot>;
  guides: ReadonlyArray<ActiveGuideLine>;
  padTop: number;
  plotHeight: number;
  stepA: number | null;
  stepB: number | null;
  mapPointerToSvg: (
    svg: SVGSVGElement,
    clientX: number,
    clientY: number,
  ) => { x: number; y: number } | null;
  onSelectCheckpointStep: (slot: "A" | "B", step: number) => void;
}

function starPoints(cx: number, cy: number, outerR: number, innerR: number): string {
  const pts: string[] = [];
  for (let i = 0; i < 10; i += 1) {
    const angle = -Math.PI / 2 + (i * Math.PI) / 5;
    const r = i % 2 === 0 ? outerR : innerR;
    pts.push(`${(cx + r * Math.cos(angle)).toFixed(1)},${(cy + r * Math.sin(angle)).toFixed(1)}`);
  }
  return pts.join(" ");
}

function trianglePoints(cx: number, cy: number, r: number): string {
  const topY = cy - r;
  const botY = cy + r * 0.78;
  const halfW = r * 0.96;
  return `${cx.toFixed(1)},${topY.toFixed(1)} ${(cx + halfW).toFixed(1)},${botY.toFixed(1)} ${(cx - halfW).toFixed(1)},${botY.toFixed(1)}`;
}

function crossPath(cx: number, cy: number, d: number): string {
  const x1 = (cx - d).toFixed(1);
  const x2 = (cx + d).toFixed(1);
  const y1 = (cy - d).toFixed(1);
  const y2 = (cy + d).toFixed(1);
  return `M${x1} ${y1}L${x2} ${y2}M${x2} ${y1}L${x1} ${y2}`;
}

function renderMarkerShape(
  verdict: CheckpointVerdict | null | undefined,
  cx: number,
  cy: number,
  isActive: boolean,
  dotColor: string,
  clipped: "high" | "low" | null,
) {
  const dash = clipped ? "2 1.5" : undefined;

  if (verdict === "sweet_spot") {
    return (
      <polygon
        className="training-ck-dot-core"
        points={starPoints(cx, cy, isActive ? 7 : 6.2, isActive ? 3.1 : 2.7)}
        fill="var(--good)"
        stroke="var(--surface-2)"
        strokeWidth="1.2"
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
        strokeDasharray={dash}
      />
    );
  }

  if (verdict === "overcooked") {
    return (
      <polygon
        className="training-ck-dot-core"
        points={trianglePoints(cx, cy, isActive ? 5.8 : 5.2)}
        fill="var(--orange)"
        stroke="var(--surface-2)"
        strokeWidth="1.3"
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
          fill="var(--bad)"
          stroke="var(--surface-2)"
          strokeWidth="1.4"
          strokeDasharray={dash}
        />
        <path
          d={crossPath(cx, cy, isActive ? 2.3 : 2)}
          fill="none"
          stroke="var(--surface-2)"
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
      fill={dotColor}
      stroke="var(--surface-2)"
      strokeWidth="1.5"
      strokeDasharray={dash}
    />
  );
}

export default function LossCheckpointDots({
  dots,
  guides,
  padTop,
  plotHeight,
  stepA,
  stepB,
  mapPointerToSvg,
  onSelectCheckpointStep,
}: LossCheckpointDotsProps) {
  const hitRadii = dots.map((dot, idx) => {
    let minDist = Infinity;
    for (let j = 0; j < dots.length; j += 1) {
      if (j === idx) continue;
      const d = Math.hypot(dot.cx - dots[j].cx, dot.cy - dots[j].cy);
      if (d < minDist) minDist = d;
    }
    return Number.isFinite(minDist) ? Math.max(4, Math.min(10, minDist * 0.5)) : 10;
  });

  const handleDotClick = (e: MouseEvent<SVGGElement>, dot: PositionedCheckpointDot) => {
    e.stopPropagation();
    const svg = e.currentTarget.ownerSVGElement;
    if (e.detail > 0 && svg) {
      const pt = mapPointerToSvg(svg, e.clientX, e.clientY);
      if (pt) {
        let best = dot;
        let bestDist = Math.hypot(dot.cx - pt.x, dot.cy - pt.y);
        for (const cand of dots) {
          const dist = Math.hypot(cand.cx - pt.x, cand.cy - pt.y);
          if (dist + 0.01 < bestDist) {
            best = cand;
            bestDist = dist;
          }
        }
        onSelectCheckpointStep(best.slot, best.checkpoint.step);
        return;
      }
    }
    onSelectCheckpointStep(dot.slot, dot.checkpoint.step);
  };

  const handleDotKeyDown = (e: KeyboardEvent<SVGGElement>, slot: "A" | "B", step: number) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      e.stopPropagation();
      onSelectCheckpointStep(slot, step);
    }
  };

  return (
    <g>
      {guides.map((guide) => (
        <line
          key={`guide-${guide.slot}`}
          data-testid={`training-loss-active-guide-${guide.slot}`}
          x1={guide.x}
          y1={padTop}
          x2={guide.x}
          y2={padTop + plotHeight}
          stroke={LOSS_SLOT_STYLES[guide.slot].color}
          strokeOpacity="0.55"
          strokeWidth="1.25"
          strokeDasharray="4 3"
          pointerEvents="none"
        />
      ))}

      {dots.map((dot, idx) => {
        const style = LOSS_SLOT_STYLES[dot.slot];
        const activeStep = dot.slot === "A" ? stepA : stepB;
        const isActive = activeStep !== null && dot.checkpoint.step === activeStep;
        const lrPart = dot.checkpoint.lr != null ? ` · lr ${formatLr(dot.checkpoint.lr)}` : "";
        const verdictLabel = getVerdictLabel(dot.checkpoint.verdict);
        const verdictPart = verdictLabel ? ` · ${verdictLabel}` : "";
        const clipNote = dot.clipped ? " (clipped)" : "";
        return (
          <g
            key={`${dot.slot}-${dot.checkpoint.id}`}
            role="button"
            tabIndex={0}
            className="training-ck-dot-btn"
            data-testid={`training-loss-ck-${dot.slot}-${dot.checkpoint.step}`}
            data-verdict={dot.checkpoint.verdict ?? "unrated"}
            data-clipped={dot.clipped ?? undefined}
            aria-label={`Jump ${dot.slot} (${dot.runName}) samples to step ${dot.checkpoint.step}, loss ${dot.lossMean.toFixed(3)}${verdictPart}${clipNote}`}
            aria-pressed={isActive}
            onClick={(e) => handleDotClick(e, dot)}
            onKeyDown={(e) => handleDotKeyDown(e, dot.slot, dot.checkpoint.step)}
          >
            <title>{`${dot.runName} @ step ${dot.checkpoint.step} · loss ${dot.lossMean.toFixed(3)}${lrPart}${verdictPart}${clipNote} — click to jump samples`}</title>
            <circle cx={dot.cx} cy={dot.cy} r={hitRadii[idx]} fill="transparent" />
            {isActive && (
              <circle
                data-testid={`training-loss-active-halo-${dot.slot}`}
                cx={dot.cx}
                cy={dot.cy}
                r="8"
                fill="none"
                stroke={style.color}
                strokeWidth="1.75"
                strokeOpacity="0.9"
              />
            )}
            {renderMarkerShape(
              dot.checkpoint.verdict,
              dot.cx,
              dot.cy,
              isActive,
              style.dotColor,
              dot.clipped,
            )}
          </g>
        );
      })}
    </g>
  );
}
