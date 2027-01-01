import type { KeyboardEvent, MouseEvent } from "react";
import { LOSS_SLOT_STYLES } from "../../utils/trainingChartMath";
import { clientToSvg } from "../../utils/trainingSvgMath";
import type { TrajectoryCheckpointPoint } from "../../utils/trainingTrajectoryMath";
import { getVerdictLabel } from "../../utils/trainingVerdicts";
import { VerdictMarkerShape } from "./trainingMarkerShapes";

export interface PositionedTrajectoryDot {
  slot: "A" | "B";
  runName: string;
  point: TrajectoryCheckpointPoint;
  cx: number;
  cy: number;
  anchorColor: string;
  anchorText: string;
}

export interface ClipTrajectoryDotsProps {
  dots: ReadonlyArray<PositionedTrajectoryDot>;
  hitRadii: ReadonlyArray<number>;
  activeGuides: ReadonlyArray<{ slot: "A" | "B"; x: number }>;
  seriesCount: number;
  stepA: number | null;
  stepB: number | null;
  chartW: number;
  chartH: number;
  padT: number;
  plotH: number;
  onSelectCheckpointStep: (slot: "A" | "B", step: number) => void;
}

export function ClipTrajectoryDots({
  dots,
  hitRadii,
  activeGuides,
  seriesCount,
  stepA,
  stepB,
  chartW,
  chartH,
  padT,
  plotH,
  onSelectCheckpointStep,
}: ClipTrajectoryDotsProps) {
  const isSecondaryStyle = (slot: "A" | "B") => seriesCount > 1 && slot === "B";

  const handleDotClick = (e: MouseEvent<SVGGElement>, dot: PositionedTrajectoryDot) => {
    e.stopPropagation();
    const svg = e.currentTarget.ownerSVGElement;
    if (e.detail > 0 && svg) {
      const pt = clientToSvg(svg, e.clientX, e.clientY, chartW, chartH);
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
        onSelectCheckpointStep(best.slot, best.point.step);
        return;
      }
    }
    onSelectCheckpointStep(dot.slot, dot.point.step);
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
      {activeGuides.map((guide) => (
        <line
          key={`guide-${guide.slot}`}
          data-testid={`clip-active-guide-${guide.slot}`}
          x1={guide.x}
          y1={padT}
          x2={guide.x}
          y2={padT + plotH}
          stroke={LOSS_SLOT_STYLES[guide.slot].color}
          strokeOpacity="0.55"
          strokeWidth="1.25"
          strokeDasharray="4 3"
          pointerEvents="none"
        />
      ))}
      {dots.map((dot, idx) => {
        const secondary = isSecondaryStyle(dot.slot);
        const activeStep = dot.slot === "A" ? stepA : stepB;
        const isActive = activeStep !== null && dot.point.step === activeStep;
        const verdictLabel = getVerdictLabel(dot.point.checkpoint.verdict);
        const verdictPart = verdictLabel ? ` · ${verdictLabel}` : "";
        const ariaLabel = `Jump ${dot.slot} (${dot.runName}) samples to step ${dot.point.step}, ${dot.anchorText}${verdictPart}`;
        return (
          <g
            key={`${dot.slot}-${dot.point.checkpoint.id}`}
            role="button"
            tabIndex={0}
            className="training-ck-dot-btn"
            data-testid={`clip-ck-${dot.slot}-${dot.point.step}`}
            data-verdict={dot.point.checkpoint.verdict ?? "unrated"}
            data-marker-style={secondary ? "hollow" : "filled"}
            aria-label={ariaLabel}
            aria-pressed={isActive}
            onClick={(e) => handleDotClick(e, dot)}
            onKeyDown={(e) => handleDotKeyDown(e, dot.slot, dot.point.step)}
          >
            <title>{`${dot.runName} @ step ${dot.point.step} · ${dot.anchorText}${verdictPart} — click to jump samples`}</title>
            <circle cx={dot.cx} cy={dot.cy} r={hitRadii[idx]} fill="transparent" />
            {isActive && (
              <circle
                data-testid={`clip-active-halo-${dot.slot}`}
                cx={dot.cx}
                cy={dot.cy}
                r="8"
                fill="none"
                stroke={LOSS_SLOT_STYLES[dot.slot].color}
                strokeWidth="1.75"
                strokeOpacity="0.9"
              />
            )}
            <VerdictMarkerShape
              verdict={dot.point.checkpoint.verdict}
              cx={dot.cx}
              cy={dot.cy}
              isActive={isActive}
              dotColor={dot.anchorColor}
              hollow={secondary}
            />
          </g>
        );
      })}
    </g>
  );
}
