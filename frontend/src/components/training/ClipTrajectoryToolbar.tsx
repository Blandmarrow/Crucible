import { Info } from "lucide-react";
import type { ChartXRange } from "../../utils/trainingChartZoom";
import {
  ALL_CLIP_CURVES,
  CLIP_LEFT_CURVES,
  formatAestheticScorerLabel,
  getAestheticMin,
  getAestheticValue,
  getLeftCurveValue,
  type AestheticBaselineResolution,
  type AestheticScorer,
  type AestheticScorerAvailability,
  type ClipCurveId,
  type ClipScopeMode,
  type TrajectoryCheckpointPoint,
  type TrajectorySeries,
} from "../../utils/trainingTrajectoryMath";
import { getVerdictLabel } from "../../utils/trainingVerdicts";
import ChartZoomControls from "./ChartZoomControls";

export interface HoveredTrajectoryItem {
  series: TrajectorySeries;
  point: TrajectoryCheckpointPoint;
}

export interface ClipTrajectoryToolbarProps {
  scope: ClipScopeMode;
  hasDistinctB: boolean;
  onScopeChange: (scope: ClipScopeMode) => void;
  visibleSeries: ReadonlyArray<TrajectorySeries>;
  missingRunSlot: "A" | "B" | null;
  enabledCurves: Record<ClipCurveId, boolean>;
  curveHasData: Record<ClipCurveId, boolean>;
  onToggleCurve: (id: ClipCurveId) => void;
  scorerAvail: AestheticScorerAvailability;
  activeScorer: AestheticScorer | null;
  onScorerChange: (scorer: AestheticScorer) => void;
  aestheticActive: boolean;
  baselineResolution: AestheticBaselineResolution;
  xRange?: ChartXRange | null;
  fullXBounds?: { minStep: number; maxStep: number };
  onZoomChange?: (next: ChartXRange | null) => void;
}

export interface ClipTrajectoryReadoutProps {
  hovered: ReadonlyArray<HoveredTrajectoryItem>;
  enabledCurves: Record<ClipCurveId, boolean>;
  aestheticActive: boolean;
  activeScorer: AestheticScorer | null;
}

const SCOPE_OPTIONS: ReadonlyArray<{ value: ClipScopeMode; label: string }> = [
  { value: "A", label: "A" },
  { value: "B", label: "B" },
  { value: "AB", label: "A vs B" },
];

export function ClipTrajectoryReadout({
  hovered,
  enabledCurves,
  aestheticActive,
  activeScorer,
}: ClipTrajectoryReadoutProps) {
  return (
    <div
      className="training-loss-readout training-clip-readout mono training-tnum"
      data-testid="clip-trajectory-readout"
    >
      {hovered.length > 0 ? (
        hovered.map(({ series: s, point }) => {
          const verdictLabel = getVerdictLabel(point.checkpoint.verdict);
          const aesVal = aestheticActive && activeScorer ? getAestheticValue(point, activeScorer) : null;
          const aesMin = aestheticActive && activeScorer ? getAestheticMin(point, activeScorer) : null;
          return (
            <span key={s.slot} className="inline-flex items-center gap-2 flex-wrap">
              <strong className="text-fg">
                {s.slot} @{point.step.toLocaleString()}
              </strong>
              {CLIP_LEFT_CURVES.map((curve) => {
                if (!enabledCurves[curve.id]) return null;
                const val = getLeftCurveValue(point, curve.id);
                if (val === null) return null;
                return (
                  <span key={curve.id} className="inline-flex items-center gap-1">
                    <span
                      className="training-clip-curve-dot"
                      style={{ background: curve.color }}
                      aria-hidden="true"
                    />
                    {curve.shortLabel} {val.toFixed(3)}
                  </span>
                );
              })}
              {point.clip_nn_mean !== null && <span>nn-mean {point.clip_nn_mean.toFixed(3)}</span>}
              {aesVal !== null && activeScorer && (
                <span className="inline-flex items-center gap-1">
                  <span
                    className="training-clip-curve-dot"
                    style={{ background: "var(--clip-curve-aesthetic)" }}
                    aria-hidden="true"
                  />
                  {formatAestheticScorerLabel(activeScorer)} {aesVal.toFixed(2)}
                  {aesMin !== null ? ` (min ${aesMin.toFixed(2)})` : ""}
                </span>
              )}
              {verdictLabel && <span className="text-fg">· {verdictLabel}</span>}
            </span>
          );
        })
      ) : (
        <span
          className="text-fg-dim"
          title="Hover to inspect · drag horizontally to zoom · Shift-drag or middle-drag to pan · Ctrl/Alt+wheel (or wheel in expanded dialog) to zoom · double-click to reset"
        >
          Hover to inspect · drag to zoom · click checkpoint markers to jump samples
        </span>
      )}
    </div>
  );
}

export default function ClipTrajectoryToolbar({
  scope,
  hasDistinctB,
  onScopeChange,
  visibleSeries,
  missingRunSlot,
  enabledCurves,
  curveHasData,
  onToggleCurve,
  scorerAvail,
  activeScorer,
  onScorerChange,
  aestheticActive,
  baselineResolution,
  xRange = null,
  fullXBounds,
  onZoomChange,
}: ClipTrajectoryToolbarProps) {
  const showScorerSwitcher = scorerAvail.hasV25 && scorerAvail.hasLaion;
  const aestheticCurveEnabled = enabledCurves.aesthetic;

  return (
    <>
      <div className="training-loss-legend">
        <div className="row-flex gap-3 flex-wrap">
          <div
            className="seg training-seg-sm"
            role="group"
            aria-label="CLIP trajectory run scope"
            data-testid="clip-trajectory-scope"
          >
            {SCOPE_OPTIONS.map((opt) => {
              const disabled = opt.value !== "A" && !hasDistinctB;
              return (
                <button
                  key={opt.value}
                  type="button"
                  data-testid={`clip-scope-${opt.value}`}
                  aria-pressed={scope === opt.value}
                  disabled={disabled}
                  title={disabled ? "Select a second distinct run for Run B to compare" : `Show ${opt.label}`}
                  onClick={() => onScopeChange(opt.value)}
                >
                  {opt.label}
                </button>
              );
            })}
          </div>

          <div className="row-flex gap-3 flex-wrap">
            {visibleSeries.map((s) => {
              const isSecondary = visibleSeries.length > 1 && s.slot === "B";
              return (
                <span
                  key={s.slot}
                  className="inline-flex items-center gap-1.5"
                  data-testid={`clip-legend-slot-${s.slot}`}
                >
                  <span
                    className={`training-clip-slot-swatch${isSecondary ? " is-b" : " is-a"}`}
                    aria-hidden="true"
                  />
                  <strong className="mono text-fg">
                    {s.slot}: {s.run.name}
                  </strong>
                  <span className="mono text-[10.5px] text-fg-dim">
                    ({isSecondary ? "dashed · hollow" : "solid · filled"})
                  </span>
                </span>
              );
            })}
          </div>
        </div>

        <div className="row-flex gap-2 flex-wrap">
          {showScorerSwitcher ? (
            <div
              className={`seg training-seg-sm${aestheticCurveEnabled ? "" : " training-clip-scorer-muted"}`}
              role="group"
              aria-label="Aesthetic scorer"
              data-testid="clip-aesthetic-scorer-switch"
            >
              {(["v2_5", "laion"] as const).map((scorer) => (
                <button
                  key={scorer}
                  type="button"
                  data-testid={`clip-aesthetic-scorer-${scorer}`}
                  aria-pressed={activeScorer === scorer}
                  disabled={!aestheticCurveEnabled}
                  title={
                    aestheticCurveEnabled
                      ? `Plot ${formatAestheticScorerLabel(scorer)} aesthetic scores`
                      : "Enable the Aesthetic curve to switch scorers"
                  }
                  onClick={() => onScorerChange(scorer)}
                >
                  {formatAestheticScorerLabel(scorer)}
                </button>
              ))}
            </div>
          ) : activeScorer ? (
            <span
              className={`badge solid mono text-[10.5px]${aestheticCurveEnabled ? "" : " training-clip-scorer-muted"}`}
              data-testid="clip-aesthetic-scorer-badge"
            >
              Aesthetic: {formatAestheticScorerLabel(activeScorer)}
            </span>
          ) : null}

          {aestheticActive &&
            baselineResolution.baselines.map((b) => (
              <span
                key={b.key}
                className="training-clip-baseline-pill mono"
                data-testid="clip-trajectory-aesthetic-baseline-legend"
              >
                <span className="training-clip-baseline-swatch" aria-hidden="true" />
                {b.label}
              </span>
            ))}
        </div>
      </div>

      <div className="training-chart-controls" data-testid="clip-trajectory-curve-toggles">
        {ALL_CLIP_CURVES.map((curve) => {
          const hasData = curveHasData[curve.id];
          const pressed = enabledCurves[curve.id] && hasData;
          const label =
            curve.id === "aesthetic" && activeScorer
              ? `Aesthetic (${formatAestheticScorerLabel(activeScorer)})`
              : curve.label;
          return (
            <button
              key={curve.id}
              type="button"
              className={`chip training-chart-chip training-clip-curve-chip${pressed ? " on" : ""}`}
              data-testid={`clip-curve-toggle-${curve.id}`}
              aria-pressed={pressed}
              disabled={!hasData}
              title={hasData ? curve.description : `No ${curve.label} metrics recorded in current scope`}
              onClick={() => onToggleCurve(curve.id)}
            >
              <span
                className="training-clip-curve-dot"
                style={{ background: curve.color }}
                aria-hidden="true"
              />
              {label}
            </button>
          );
        })}
        {onZoomChange && fullXBounds && (
          <ChartZoomControls
            xRange={xRange ?? null}
            fullMinX={fullXBounds.minStep}
            fullMaxX={fullXBounds.maxStep}
            xAxisMode="steps"
            minSpan={1}
            testIdPrefix="clip-trajectory"
            onZoomChange={onZoomChange}
          />
        )}
      </div>

      {missingRunSlot && (
        <div
          className="training-clip-missing-note"
          data-testid="clip-trajectory-missing-run-note"
          role="note"
        >
          <Info size={12} className="shrink-0" aria-hidden="true" />
          <span>Run {missingRunSlot} has no CLIP numbers yet: run a CLIP Check.</span>
        </div>
      )}

      {aestheticActive && baselineResolution.disclaimer && (
        <div
          className="training-clip-disclaimer"
          data-testid="clip-trajectory-aesthetic-disclaimer"
          role="note"
        >
          <Info size={12} className="shrink-0" aria-hidden="true" />
          <span>{baselineResolution.disclaimer}</span>
        </div>
      )}
    </>
  );
}
