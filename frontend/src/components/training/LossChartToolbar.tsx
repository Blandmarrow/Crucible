import type {
  TrainingLossPoint, TrainingLossSummary, TrainingRunSummary,
} from "../../types/training";
import { formatLossSource } from "../../utils/trainingFormat";
import {
  formatLr, formatMetricValue, formatReadoutX, LOSS_SLOT_STYLES,
  LOSS_SMOOTHING_OPTIONS, LOSS_X_AXIS_OPTIONS,
  type LossSmoothingMode, type LossXAxisMode, type XAxisAvailability,
} from "../../utils/trainingChartMath";
import type { ChartXRange } from "../../utils/trainingChartZoom";
import ChartZoomControls from "./ChartZoomControls";
import type { HoveredLossItem } from "./LossCurvePlot";

export interface LossLegendSeries {
  slot: "A" | "B";
  run: TrainingRunSummary;
  points: TrainingLossPoint[];
  summary: TrainingLossSummary | null;
}

export interface LossChartToolbarProps {
  series: ReadonlyArray<LossLegendSeries>;
  clipped: boolean;
  smoothing: LossSmoothingMode;
  onSmoothingChange: (mode: LossSmoothingMode) => void;
  clipSpikes: boolean;
  onToggleClipSpikes: () => void;
  hasStd: boolean;
  stdBandActive: boolean;
  onToggleStdBand: () => void;
  hasLr: boolean;
  lrActive: boolean;
  lrScaled: boolean;
  onToggleLr: () => void;
  xAxisMode: LossXAxisMode;
  xAxisAvail: XAxisAvailability;
  epochsApprox: boolean;
  onXAxisChange: (mode: LossXAxisMode) => void;
  secondaryKeys: ReadonlyArray<string>;
  secondaryKey: string | null;
  secondarySlots: ReadonlyArray<{ slot: "A" | "B" }>;
  showSecondary: boolean;
  secondaryOn: boolean;
  secondaryOnRightAxis: boolean;
  onToggleSecondary: (checked: boolean) => void;
  onSelectSecondary: (key: string) => void;
  xRange?: ChartXRange | null;
  fullXBounds?: { minX: number; maxX: number };
  onZoomChange?: (range: ChartXRange | null) => void;
  hovered: ReadonlyArray<HoveredLossItem>;
}

export default function LossChartToolbar({
  series, clipped, smoothing, onSmoothingChange, clipSpikes, onToggleClipSpikes,
  hasStd, stdBandActive, onToggleStdBand, hasLr, lrActive, lrScaled, onToggleLr,
  xAxisMode, xAxisAvail, epochsApprox, onXAxisChange, secondaryKeys, secondaryKey,
  secondarySlots, showSecondary, secondaryOn, secondaryOnRightAxis,
  onToggleSecondary, onSelectSecondary, xRange, fullXBounds, onZoomChange, hovered,
}: LossChartToolbarProps) {
  const isSmoothed = smoothing !== "raw";
  const lrTitle = !hasLr
    ? "No learning rate logged in plotted runs"
    : lrScaled && secondaryKey
      ? `Learning rate normalized across plot height (right Y-axis shows ${secondaryKey}); hover for exact lr`
      : "Overlay learning rate on right Y-axis";
  const secondarySuffix = secondaryOn && secondaryOnRightAxis ? "dashed · right axis" : "dashed";

  return (
    <>
      <div className="training-loss-legend">
        <div className="row-flex gap-3.5">
          {series.map((s) => {
            const minPt = s.points.reduce((a, b) => (b.loss < a.loss ? b : a), s.points[0]);
            const minVal = s.summary?.min_loss ?? minPt.loss;
            const minStep = s.summary?.min_loss_step ?? minPt.step;
            const finalVal = s.summary?.final_loss ?? s.points[s.points.length - 1].loss;
            return (
              <span key={s.slot} className="inline-flex items-center gap-1.5 flex-wrap">
                <span className="training-loss-swatch" style={{ background: LOSS_SLOT_STYLES[s.slot].color }} />
                <strong className="mono text-fg">{s.slot}: {s.run.name}</strong>
                <span className="badge solid text-[10px]">{formatLossSource(s.summary?.source)}</span>
                <span className="mono training-tnum text-[11px] text-fg-dim">
                  min {minVal.toFixed(3)} @ {minStep} · final {finalVal.toFixed(3)}
                </span>
              </span>
            );
          })}
        </div>
        <div className="row-flex gap-2">
          {lrScaled && (
            <span
              className="training-lr-scaled-caption mono"
              data-testid="training-loss-lr-scaled-legend"
              title={lrTitle}
            >
              LR (scaled)
            </span>
          )}
          {clipped && (
            <span className="training-clip-caption mono" data-testid="training-loss-clip-caption">
              Y clipped p5–p95
            </span>
          )}
        </div>
      </div>

      <div className="training-chart-controls">
        <select
          className="select training-select-sm" data-testid="training-loss-smoothing" aria-label="Loss smoothing"
          value={smoothing} onChange={(e) => onSmoothingChange(e.target.value as LossSmoothingMode)}
        >
          {LOSS_SMOOTHING_OPTIONS.map((opt) => (
            <option key={opt.value} value={opt.value}>{opt.label}</option>
          ))}
        </select>

        <button
          type="button" className={`chip training-chart-chip${clipSpikes ? " on" : ""}`}
          data-testid="training-loss-clip-toggle" aria-pressed={clipSpikes} onClick={onToggleClipSpikes}
        >
          Clip spikes (p5–p95)
        </button>

        {hasStd && (
          <button
            type="button" className={`chip training-chart-chip${stdBandActive ? " on" : ""}`}
            data-testid="training-loss-std-toggle" aria-pressed={stdBandActive}
            title="Show ±1σ bucket standard deviation band behind loss curves" onClick={onToggleStdBand}
          >
            ±σ band
          </button>
        )}

        <button
          type="button" className={`chip training-chart-chip${lrActive ? " on" : ""}`}
          data-testid="training-loss-lr-toggle" aria-pressed={lrActive} disabled={!hasLr}
          title={lrTitle} onClick={onToggleLr}
        >
          {lrScaled ? "LR (scaled)" : "LR"}
        </button>

        <div
          className="seg training-seg-sm"
          role="group"
          aria-label="Loss chart X-axis"
          data-testid="training-loss-xaxis"
        >
          {LOSS_X_AXIS_OPTIONS.map((opt) => (
            <button
              key={opt.value} type="button" aria-pressed={xAxisMode === opt.value}
              disabled={!xAxisAvail[opt.value].available}
              title={xAxisAvail[opt.value].reason ?? `Plot X-axis in ${opt.label.toLowerCase()}`}
              onClick={() => onXAxisChange(opt.value)}
            >
              {opt.label}
            </button>
          ))}
        </div>

        {onZoomChange && fullXBounds && (
          <ChartZoomControls
            xRange={xRange ?? null}
            fullMinX={fullXBounds.minX}
            fullMaxX={fullXBounds.maxX}
            xAxisMode={xAxisMode}
            testIdPrefix="training-loss"
            onZoomChange={onZoomChange}
          />
        )}

        {secondaryKey && (
          <div className="inline-flex items-center gap-1.5 text-[11px] text-fg-mute select-none ml-auto">
            <label className="inline-flex items-center gap-1.5 cursor-pointer">
              <input
                type="checkbox"
                className="checkbox"
                checked={showSecondary}
                onChange={(e) => onToggleSecondary(e.target.checked)}
              />
              <span className="inline-flex items-center gap-1" aria-hidden="true">
                {secondarySlots.map((s) => (
                  <span
                    key={s.slot}
                    className="training-loss-swatch-dashed"
                    style={{ borderTopColor: LOSS_SLOT_STYLES[s.slot].secondaryColor }}
                  />
                ))}
              </span>
              <span>{secondaryKeys.length > 1 ? "Show" : `Show ${secondaryKey} (${secondarySuffix})`}</span>
            </label>
            {secondaryKeys.length > 1 && (
              <>
                <select
                  className="select training-select-sm" aria-label="Secondary loss metric"
                  value={secondaryKey} onChange={(e) => onSelectSecondary(e.target.value)}
                >
                  {secondaryKeys.map((k) => <option key={k} value={k}>{k}</option>)}
                </select>
                <span>({secondarySuffix})</span>
              </>
            )}
          </div>
        )}
      </div>

      <div className="training-loss-readout mono training-tnum" data-testid="training-loss-readout">
        {hovered.length > 0 ? (
          hovered.map(({ series: s, item }) => {
            const lrText = formatLr(item.point.lr);
            const secVal = secondaryOn && secondaryKey ? item.point[secondaryKey] : undefined;
            const std = item.point.loss_std;
            const stdText = typeof std === "number" && Number.isFinite(std) && std > 0 ? ` ±${std.toFixed(4)}` : "";
            return (
              <span key={s.slot} className="inline-flex items-center gap-1.5">
                <span className="training-loss-swatch" style={{ background: LOSS_SLOT_STYLES[s.slot].color }} />
                <strong className="text-fg">{s.slot}</strong>
                <span>{formatReadoutX(item.x, item.point.step, xAxisMode, epochsApprox)}</span>
                <span>
                  {isSmoothed
                    ? `ema ${item.smoothedLoss.toFixed(4)} (raw ${item.rawLoss.toFixed(4)}${stdText})`
                    : `loss ${item.rawLoss.toFixed(4)}${stdText}`}
                </span>
                {typeof secVal === "number" && Number.isFinite(secVal) && (
                  <span>
                    {secondaryKey} {Math.abs(secVal) < 10 ? secVal.toFixed(4) : formatMetricValue(secVal)}
                  </span>
                )}
                {lrText && <span>lr {lrText}</span>}
              </span>
            );
          })
        ) : (
          <span
            className="text-fg-dim"
            title="Hover to inspect · drag horizontally to zoom · Shift-drag or middle-drag to pan · Ctrl/Alt+wheel (or wheel in expanded dialog) to zoom · double-click to reset"
          >
            Hover to inspect · drag to zoom · click checkpoint dots to jump samples
          </span>
        )}
      </div>
    </>
  );
}
