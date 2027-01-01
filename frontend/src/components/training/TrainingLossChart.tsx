import { useEffect, useMemo, useRef, useState } from "react";
import { ChevronDown, ChevronRight, Maximize2 } from "lucide-react";
import type { TrainingRunDetail, TrainingRunSummary } from "../../types/training";
import {
  buildXAxisMeta,
  defaultSmoothingForCount,
  findSecondaryMetricKeys,
  getXAxisAvailability,
  hasLossStd,
  nearestPointByX,
  validLossPoints,
  type LossSmoothingMode,
  type LossXAxisMode,
} from "../../utils/trainingChartMath";
import type { ChartXRange } from "../../utils/trainingChartZoom";
import { buildPlottedLossChart, type LossChartSeriesInput } from "../../utils/trainingLossPlotData";
import {
  DEFAULT_ENABLED_CLIP_CURVES,
  type AestheticScorer,
  type ClipCurveId,
  type ClipScopeMode,
} from "../../utils/trainingTrajectoryMeta";
import ChartExpandModal from "./ChartExpandModal";
import ClipTrajectoryPanel from "./ClipTrajectoryPanel";
import LossChartToolbar from "./LossChartToolbar";
import LossCurvePlot, { type HoveredLossItem } from "./LossCurvePlot";
import "./training-charts.css";

type ChartTab = "loss" | "clip";

export interface TrainingLossChartProps {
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

const DEFAULT_CHART_W = 760;
const MIN_CHART_W = 420;
const DEFAULT_CHART_H = 196;
const RANGE_EPS = 1e-6;

export default function TrainingLossChart({
  runA, runB, detailA, detailB, stepA, stepB, onSelectCheckpointStep, open, onToggleOpen,
}: TrainingLossChartProps) {
  const [activeTab, setActiveTab] = useState<ChartTab>("loss");
  const [expanded, setExpanded] = useState(false);
  const [showSecondary, setShowSecondary] = useState(false);
  const [selectedSecondary, setSelectedSecondary] = useState("");
  const [clipSpikes, setClipSpikes] = useState(false);
  const [showStdBand, setShowStdBand] = useState(false);
  const [showLr, setShowLr] = useState(false);
  const [xAxisChoice, setXAxisChoice] = useState<LossXAxisMode>("steps");
  const [smoothingChoice, setSmoothingChoice] = useState<LossSmoothingMode | null>(null);
  const [clipScopeChoice, setClipScopeChoice] = useState<ClipScopeMode>("AB");
  const [clipEnabledCurves, setClipEnabledCurves] = useState<Record<ClipCurveId, boolean>>(
    DEFAULT_ENABLED_CLIP_CURVES,
  );
  const [clipScorerChoice, setClipScorerChoice] = useState<AestheticScorer | null>(null);
  const [lossZoom, setLossZoom] = useState<ChartXRange | null>(null);
  const [clipZoom, setClipZoom] = useState<ChartXRange | null>(null);
  const [hoverX, setHoverX] = useState<number | null>(null);
  const [chartW, setChartW] = useState(DEFAULT_CHART_W);
  const [chartH, setChartH] = useState(DEFAULT_CHART_H);
  const svgWrapRef = useRef<HTMLDivElement | null>(null);

  const distinctRunB = runB && runB.id !== runA?.id ? runB : null;

  const series = useMemo<LossChartSeriesInput[]>(() => {
    const entries: Array<["A" | "B", TrainingRunSummary | null, TrainingRunDetail | null]> = [
      ["A", runA, detailA],
      ["B", distinctRunB, detailB],
    ];
    return entries.flatMap(([slot, run, detail]) => {
      if (!run) return [];
      const points = validLossPoints(detail?.loss_curve_json ?? run.loss_curve_json);
      if (!points.length) return [];
      const hyperparams = detail?.parsed_hyperparams_json ?? run.parsed_hyperparams_json;
      const datasetSummary = detail?.dataset_summary_json ?? run.dataset_summary_json;
      return [{
        slot, run, points, hyperparams, datasetSummary,
        summary: detail?.loss_summary_json ?? run.loss_summary_json,
        checkpoints: detail?.checkpoints ?? [],
        xMeta: buildXAxisMeta({ points, hyperparams, datasetSummary, trainer: run.trainer }),
      }];
    });
  }, [runA, distinctRunB, detailA, detailB]);

  const hasSeries = series.length > 0;
  const minPoints = useMemo(
    () => (series.length ? series.reduce((m, s) => Math.min(m, s.points.length), Infinity) : 0),
    [series],
  );
  const smoothing: LossSmoothingMode = smoothingChoice ?? defaultSmoothingForCount(minPoints);

  const xAxisAvail = useMemo(
    () =>
      getXAxisAvailability(
        series.map((s) => ({
          points: s.points,
          hyperparams: s.hyperparams,
          datasetSummary: s.datasetSummary,
          trainer: s.run.trainer,
        })),
      ),
    [series],
  );
  const xAxisMode: LossXAxisMode = xAxisAvail[xAxisChoice].available ? xAxisChoice : "steps";
  const epochsApprox =
    xAxisMode === "epochs" && series.some((s) => s.xMeta.epochSource === "computed");

  const lossResetKey = `${runA?.id ?? ""}|${distinctRunB?.id ?? ""}|${xAxisMode}`;
  const clipResetKey = `${runA?.id ?? ""}|${distinctRunB?.id ?? ""}|${clipScopeChoice}`;
  const [prevLossResetKey, setPrevLossResetKey] = useState(lossResetKey);
  const [prevClipResetKey, setPrevClipResetKey] = useState(clipResetKey);
  if (prevLossResetKey !== lossResetKey) {
    setPrevLossResetKey(lossResetKey);
    if (lossZoom !== null) setLossZoom(null);
  }
  if (prevClipResetKey !== clipResetKey) {
    setPrevClipResetKey(clipResetKey);
    if (clipZoom !== null) setClipZoom(null);
  }

  useEffect(() => {
    const el = svgWrapRef.current;
    if (!el) return;
    const syncSize = () => {
      const rect = el.getBoundingClientRect();
      const w = Math.round(rect.width);
      if (w > 0) setChartW(Math.max(MIN_CHART_W, w));
      if (expanded) {
        setChartH(Math.max(DEFAULT_CHART_H, Math.round(rect.height) - (epochsApprox ? 14 : 0)));
      } else {
        setChartH(DEFAULT_CHART_H);
      }
    };
    syncSize();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(syncSize);
    observer.observe(el);
    return () => observer.disconnect();
  }, [open, expanded, activeTab, hasSeries, epochsApprox, runA?.id, runB?.id]);

  const secondaryKeys = useMemo(() => findSecondaryMetricKeys(series), [series]);
  const secondaryKey = secondaryKeys.includes(selectedSecondary) ? selectedSecondary : (secondaryKeys[0] ?? null);
  const secondaryOn = showSecondary && secondaryKey !== null;
  const secondarySlots = secondaryKey
    ? series.filter((s) => s.points.some((pt) => typeof pt[secondaryKey] === "number" && Number.isFinite(pt[secondaryKey])))
    : [];
  const hasStd = useMemo(() => hasLossStd(series), [series]);
  const stdBandActive = showStdBand && hasStd;

  const {
    plottedSeries, bounds, fullXBounds, isZoomed,
    secondaryOnRightAxis, secondaryBounds, lrBounds,
  } = useMemo(
    () =>
      buildPlottedLossChart({
        series, smoothing, xAxisMode, secondaryOn, secondaryKey,
        clipSpikes, stdBandActive, stepA, stepB, xRange: lossZoom,
      }),
    [series, smoothing, xAxisMode, secondaryOn, secondaryKey, clipSpikes, stdBandActive, stepA, stepB, lossZoom],
  );
  const activeLossRange: ChartXRange | null = isZoomed ? { min: bounds.minX, max: bounds.maxX } : null;

  const hasLr = lrBounds !== null;
  const lrActive = showLr && hasLr;
  const lrScaled = lrActive && secondaryOnRightAxis;
  const hovered = useMemo<HoveredLossItem[]>(() => {
    if (hoverX === null) return [];
    return plottedSeries.flatMap((s) => {
      const candidates = isZoomed
        ? s.points.filter((p) => p.x >= bounds.minX - RANGE_EPS && p.x <= bounds.maxX + RANGE_EPS)
        : s.points;
      const item = nearestPointByX(candidates.length > 0 ? candidates : s.points, hoverX);
      return item ? [{ series: s, item }] : [];
    });
  }, [hoverX, plottedSeries, isZoomed, bounds.minX, bounds.maxX]);

  const selectTab = (tab: ChartTab) => {
    setActiveTab(tab);
    if (!open && !expanded) onToggleOpen();
  };

  const handleXAxisChange = (mode: LossXAxisMode) => {
    setXAxisChoice(mode);
    setLossZoom(null);
  };
  const handleClipScopeChange = (scope: ClipScopeMode) => {
    setClipScopeChoice(scope);
    setClipZoom(null);
  };

  const chartContent =
    activeTab === "clip" ? (
      <ClipTrajectoryPanel
        runA={runA} runB={runB} detailA={detailA} detailB={detailB} stepA={stepA} stepB={stepB}
        scopeChoice={clipScopeChoice} onScopeChange={handleClipScopeChange}
        enabledCurves={clipEnabledCurves}
        onToggleCurve={(id) => setClipEnabledCurves((cur) => ({ ...cur, [id]: !cur[id] }))}
        scorerChoice={clipScorerChoice} onScorerChange={setClipScorerChoice}
        onSelectCheckpointStep={onSelectCheckpointStep}
        expanded={expanded} xRange={clipZoom} onZoomChange={setClipZoom}
      />
    ) : series.length === 0 ? (
      <div className="py-5 px-4 text-center text-fg-mute text-[12.5px]">
        Neither selected run has a loss curve yet. Import an AI-Toolkit run (<span className="mono">loss_log.db</span>) or attach a CSV loss log when importing a Generic Folder run.
      </div>
    ) : (
      <div className={`training-loss-wrap${expanded ? " is-expanded" : ""}`}>
        <LossChartToolbar
          series={series} clipped={bounds.clipped} smoothing={smoothing} onSmoothingChange={setSmoothingChoice}
          clipSpikes={clipSpikes} onToggleClipSpikes={() => setClipSpikes((v) => !v)}
          hasStd={hasStd} stdBandActive={stdBandActive} onToggleStdBand={() => setShowStdBand((v) => !v)}
          hasLr={hasLr} lrActive={lrActive} lrScaled={lrScaled} onToggleLr={() => setShowLr((v) => !v)}
          xAxisMode={xAxisMode} xAxisAvail={xAxisAvail} epochsApprox={epochsApprox} onXAxisChange={handleXAxisChange}
          secondaryKeys={secondaryKeys} secondaryKey={secondaryKey} secondarySlots={secondarySlots}
          showSecondary={showSecondary} secondaryOn={secondaryOn} secondaryOnRightAxis={secondaryOnRightAxis}
          onToggleSecondary={setShowSecondary}
          onSelectSecondary={(key) => { setSelectedSecondary(key); setShowSecondary(true); }}
          xRange={activeLossRange} fullXBounds={fullXBounds} onZoomChange={setLossZoom}
          hovered={hovered}
        />
        <div ref={svgWrapRef} className={`training-chart-svg-stage${expanded ? " is-expanded" : ""}`}>
          <LossCurvePlot
            series={plottedSeries} chartW={chartW} chartH={expanded ? chartH : undefined}
            xAxisMode={xAxisMode} epochsApprox={epochsApprox} smoothing={smoothing}
            bounds={bounds} fullXBounds={fullXBounds} xRange={activeLossRange}
            onZoomChange={setLossZoom} allowBareWheel={expanded}
            secondaryKey={secondaryKey} secondaryOn={secondaryOn}
            secondaryOnRightAxis={secondaryOnRightAxis} secondaryBounds={secondaryBounds}
            showStdBand={stdBandActive} showLr={lrActive} lrBounds={lrBounds}
            stepA={stepA} stepB={stepB} hoverX={hoverX} hovered={hovered}
            onHoverXChange={setHoverX} onSelectCheckpointStep={onSelectCheckpointStep}
          />
        </div>
      </div>
    );

  return (
    <section className="panel" data-testid="training-loss-panel">
      <div className="panel-h justify-between flex-wrap gap-2.5">
        <div className="row-flex gap-2.5 flex-wrap">
          <button type="button" className="training-panel-toggle" aria-expanded={open} onClick={onToggleOpen}>
            {open ? <ChevronDown className="w-3.5 h-3.5 text-fg-dim" /> : <ChevronRight className="w-3.5 h-3.5 text-fg-dim" />}
            <h3>{activeTab === "loss" ? "Loss Curve Comparison" : "CLIP Trajectory"}</h3>
          </button>
          <div
            className="seg training-seg-sm"
            role="tablist"
            aria-label="Training chart mode"
            data-testid={expanded ? undefined : "training-chart-tabs"}
          >
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "loss"}
              data-testid={expanded ? undefined : "training-chart-tab-loss"}
              onClick={() => selectTab("loss")}
            >
              Loss
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "clip"}
              data-testid={expanded ? undefined : "training-chart-tab-clip"}
              onClick={() => selectTab("clip")}
            >
              CLIP Trajectory
            </button>
          </div>
          <span className="mono text-[11px] text-fg-dim">Run A vs Run B · click checkpoint markers to jump samples</span>
        </div>
        <div className="row-flex gap-1.5">
          <span className="badge accent-fill">A</span>
          <span className="mono text-[11.5px] text-fg max-w-[160px] truncate">{runA?.name ?? "—"}</span>
          <span className="text-fg-dim text-[11px]">vs</span>
          <span className="badge training-badge-b">B</span>
          <span className="mono text-[11.5px] text-fg max-w-[160px] truncate">{runB?.name ?? "—"}</span>
          <button
            type="button"
            className="icon-btn"
            data-testid="training-chart-expand-btn"
            aria-label="Expand chart"
            title="Expand chart in larger dialog"
            disabled={!runA && !distinctRunB}
            onClick={() => setExpanded(true)}
          >
            <Maximize2 size={14} />
          </button>
        </div>
      </div>

      {open && (
        expanded ? (
          <div className="panel-b">
            <div
              className="training-chart-inline-placeholder"
              data-testid="training-chart-inline-placeholder"
            >
              <span>Chart expanded in dialog</span>
              <button
                type="button"
                className="btn sm"
                onClick={() => setExpanded(false)}
              >
                Restore
              </button>
            </div>
          </div>
        ) : (
          <div className="panel-b" data-testid="training-loss-chart">
            {chartContent}
          </div>
        )
      )}

      {expanded && (
        <ChartExpandModal
          activeTab={activeTab}
          onSelectTab={selectTab}
          runAName={runA?.name ?? null}
          runBName={distinctRunB?.name ?? runB?.name ?? null}
          onClose={() => setExpanded(false)}
        >
          <div className="flex-1 min-h-0 flex flex-col" data-testid="training-loss-chart">
            {chartContent}
          </div>
        </ChartExpandModal>
      )}
    </section>
  );
}
