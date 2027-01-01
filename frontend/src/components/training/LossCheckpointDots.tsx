import type { KeyboardEvent, MouseEvent } from "react";
import type { TrainingCheckpoint } from "../../types/training";
import { formatLr, LOSS_SLOT_STYLES } from "../../utils/trainingChartMath";
import { getVerdictLabel } from "../../utils/trainingVerdicts";
import { computeAdaptiveHitRadii } from "../../utils/trainingSvgMath";
import { VerdictMarkerShape } from "./trainingMarkerShapes";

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
  const hitRadii = computeAdaptiveHitRadii(dots);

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
            <VerdictMarkerShape
              verdict={dot.checkpoint.verdict}
              cx={dot.cx}
              cy={dot.cy}
              isActive={isActive}
              dotColor={style.dotColor}
              clipped={dot.clipped}
            />
          </g>
        );
      })}
    </g>
  );
}
