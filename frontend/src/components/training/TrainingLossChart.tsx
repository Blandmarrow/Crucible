import { useRef } from "react";
import { ChevronDown, ChevronRight, Maximize2 } from "lucide-react";
import { useTrainingChartState } from "../../hooks/useTrainingChartState";
import type { TrainingRunDetail, TrainingRunSummary } from "../../types/training";
import ChartExpandModal from "./ChartExpandModal";
import ClipTrajectoryPanel from "./ClipTrajectoryPanel";
import LossChartToolbar from "./LossChartToolbar";
import LossCurvePlot from "./LossCurvePlot";
import "./training-charts.css";

export interface TrainingLossChartProps {
  datasetId?: string;
  runA: TrainingRunSummary | null;
  runB: TrainingRunSummary | null;
  detailA: TrainingRunDetail | null;
  detailB: TrainingRunDetail | null;
  stepA: number | null;
  stepB: number | null;
  onSelectCheckpointStep: (slot: "A" | "B", step: number) => void;
  open: boolean;
  onToggleOpen: () => void;
}

export default function TrainingLossChart({
  datasetId,
  runA,
  runB,
  detailA,
  detailB,
  stepA,
  stepB,
  onSelectCheckpointStep,
  open,
  onToggleOpen,
}: TrainingLossChartProps) {
  const svgWrapRef = useRef<HTMLDivElement | null>(null);
  const chart = useTrainingChartState({
    datasetId,
    runA,
    runB,
    detailA,
    detailB,
    stepA,
    stepB,
    open,
    onToggleOpen,
    svgWrapRef,
  });

  const chartContent =
    chart.activeTab === "clip" ? (
      <ClipTrajectoryPanel
        runA={runA}
        runB={runB}
        detailA={detailA}
        detailB={detailB}
        stepA={stepA}
        stepB={stepB}
        scopeChoice={chart.clipScopeChoice}
        onScopeChange={chart.handleClipScopeChange}
        enabledCurves={chart.clipEnabledCurves}
        onToggleCurve={chart.handleToggleClipCurve}
        scorerChoice={chart.clipScorerChoice}
        onScorerChange={chart.setClipScorerChoice}
        onSelectCheckpointStep={onSelectCheckpointStep}
        expanded={chart.expanded}
        xRange={chart.clipZoom}
        onZoomChange={chart.setClipZoom}
      />
    ) : chart.series.length === 0 ? (
      <div className="py-5 px-4 text-center text-fg-mute text-[12.5px]">
        Neither selected run has a loss curve yet. Import an AI-Toolkit run (
        <span className="mono">loss_log.db</span>) or attach a CSV loss log when importing a
        Generic Folder run.
      </div>
    ) : (
      <div className={`training-loss-wrap${chart.expanded ? " is-expanded" : ""}`}>
        <LossChartToolbar
          series={chart.series}
          clipped={chart.bounds.clipped}
          smoothing={chart.smoothing}
          onSmoothingChange={chart.setSmoothingChoice}
          clipSpikes={chart.clipSpikes}
          onToggleClipSpikes={chart.toggleClipSpikes}
          hasStd={chart.hasStd}
          stdBandActive={chart.stdBandActive}
          onToggleStdBand={chart.toggleStdBand}
          hasLr={chart.hasLr}
          lrActive={chart.lrActive}
          lrScaled={chart.lrScaled}
          onToggleLr={chart.toggleLr}
          xAxisMode={chart.xAxisMode}
          xAxisAvail={chart.xAxisAvail}
          epochsApprox={chart.epochsApprox}
          onXAxisChange={chart.handleXAxisChange}
          secondaryKeys={chart.secondaryKeys}
          secondaryKey={chart.secondaryKey}
          secondarySlots={chart.secondarySlots}
          showSecondary={chart.showSecondary}
          secondaryOn={chart.secondaryOn}
          secondaryOnRightAxis={chart.secondaryOnRightAxis}
          onToggleSecondary={chart.setShowSecondary}
          onSelectSecondary={chart.handleSelectSecondary}
          xRange={chart.activeLossRange}
          fullXBounds={chart.fullXBounds}
          onZoomChange={chart.setLossZoom}
          hovered={chart.hovered}
        />
        <div
          ref={svgWrapRef}
          className={`training-chart-svg-stage${chart.expanded ? " is-expanded" : ""}`}
        >
          <LossCurvePlot
            series={chart.plottedSeries}
            chartW={chart.chartW}
            chartH={chart.expanded ? chart.chartH : undefined}
            xAxisMode={chart.xAxisMode}
            epochsApprox={chart.epochsApprox}
            smoothing={chart.smoothing}
            bounds={chart.bounds}
            fullXBounds={chart.fullXBounds}
            xRange={chart.activeLossRange}
            onZoomChange={chart.setLossZoom}
            allowBareWheel={chart.expanded}
            secondaryKey={chart.secondaryKey}
            secondaryOn={chart.secondaryOn}
            secondaryOnRightAxis={chart.secondaryOnRightAxis}
            secondaryBounds={chart.secondaryBounds}
            showStdBand={chart.stdBandActive}
            showLr={chart.lrActive}
            lrBounds={chart.lrBounds}
            stepA={stepA}
            stepB={stepB}
            hoverX={chart.hoverX}
            hovered={chart.hovered}
            onHoverXChange={chart.setHoverX}
            onSelectCheckpointStep={onSelectCheckpointStep}
          />
        </div>
      </div>
    );

  return (
    <section className="panel" data-testid="training-loss-panel">
      <div className="panel-h justify-between flex-wrap gap-2.5">
        <div className="row-flex gap-2.5 flex-wrap">
          <button
            type="button"
            className="training-panel-toggle"
            aria-expanded={open}
            onClick={onToggleOpen}
          >
            {open ? (
              <ChevronDown className="w-3.5 h-3.5 text-fg-dim" />
            ) : (
              <ChevronRight className="w-3.5 h-3.5 text-fg-dim" />
            )}
            <h3>{chart.activeTab === "loss" ? "Loss Curve Comparison" : "CLIP Trajectory"}</h3>
          </button>
          <div
            className="seg training-seg-sm"
            role="tablist"
            aria-label="Training chart mode"
            data-testid={chart.expanded ? undefined : "training-chart-tabs"}
          >
            <button
              type="button"
              role="tab"
              aria-selected={chart.activeTab === "loss"}
              data-testid={chart.expanded ? undefined : "training-chart-tab-loss"}
              onClick={() => chart.selectTab("loss")}
            >
              Loss
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={chart.activeTab === "clip"}
              data-testid={chart.expanded ? undefined : "training-chart-tab-clip"}
              onClick={() => chart.selectTab("clip")}
            >
              CLIP Trajectory
            </button>
          </div>
          <span className="mono text-[11px] text-fg-dim">
            Run A vs Run B · click checkpoint markers to jump samples
          </span>
        </div>
        <div className="row-flex gap-1.5">
          <span className="badge accent-fill">A</span>
          <span className="mono text-[11.5px] text-fg max-w-[160px] truncate">
            {runA?.name ?? "—"}
          </span>
          <span className="text-fg-dim text-[11px]">vs</span>
          <span className="badge training-badge-b">B</span>
          <span className="mono text-[11.5px] text-fg max-w-[160px] truncate">
            {runB?.name ?? "—"}
          </span>
          <button
            type="button"
            className="icon-btn"
            data-testid="training-chart-expand-btn"
            aria-label="Expand chart"
            title="Expand chart in larger dialog"
            disabled={!runA && !chart.distinctRunB}
            onClick={() => chart.setExpanded(true)}
          >
            <Maximize2 size={14} />
          </button>
        </div>
      </div>

      {open &&
        (chart.expanded ? (
          <div className="panel-b">
            <div
              className="training-chart-inline-placeholder"
              data-testid="training-chart-inline-placeholder"
            >
              <span>Chart expanded in dialog</span>
              <button
                type="button"
                className="btn sm"
                onClick={() => chart.setExpanded(false)}
              >
                Restore
              </button>
            </div>
          </div>
        ) : (
          <div className="panel-b" data-testid="training-loss-chart">
            {chartContent}
          </div>
        ))}

      {chart.expanded && (
        <ChartExpandModal
          activeTab={chart.activeTab}
          onSelectTab={chart.selectTab}
          runAName={runA?.name ?? null}
          runBName={chart.distinctRunB?.name ?? runB?.name ?? null}
          onClose={() => chart.setExpanded(false)}
        >
          <div className="training-chart-modal-slot" data-testid="training-loss-chart">
            {chartContent}
          </div>
        </ChartExpandModal>
      )}
    </section>
  );
}
