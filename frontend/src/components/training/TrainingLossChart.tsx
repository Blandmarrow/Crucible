import { useEffect, useMemo, useRef, useState } from "react";
import { ChevronDown, ChevronRight } from "lucide-react";
import type {
  TrainingCheckpoint, TrainingDatasetSummary, TrainingLossPoint,
  TrainingLossSummary, TrainingRunDetail, TrainingRunSummary,
} from "../../types/training";
import { formatLossSource } from "../../utils/trainingFormat";
import {
  buildXAxisMeta, computeClippedYBounds, computeEmaValues, computeLrBounds,
  defaultSmoothingForCount, EMA_BETA, findSecondaryMetricKeys, formatLr,
  formatReadoutX, getXAxisAvailability, LOSS_SLOT_STYLES, LOSS_SMOOTHING_OPTIONS,
  LOSS_X_AXIS_OPTIONS, nearestPointByX, resolveCheckpointX, resolveXValue, validLossPoints,
  type LossSmoothingMode, type LossXAxisMeta, type LossXAxisMode,
} from "../../utils/trainingChartMath";
import LossCurvePlot, {
  type HoveredLossItem, type PlottedCheckpointMarker, type PlottedLossPoint, type PlottedLossSeries,
} from "./LossCurvePlot";
import "./training-charts.css";

interface LossSeries {
  slot: "A" | "B";
  run: TrainingRunSummary;
  points: TrainingLossPoint[];
  summary: TrainingLossSummary | null;
  checkpoints: TrainingCheckpoint[];
  hyperparams: Record<string, unknown>;
  datasetSummary: TrainingDatasetSummary;
  xMeta: LossXAxisMeta;
}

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

export default function TrainingLossChart({
  runA, runB, detailA, detailB, stepA, stepB, onSelectCheckpointStep, open, onToggleOpen,
}: TrainingLossChartProps) {
  const [showSecondary, setShowSecondary] = useState(false);
  const [selectedSecondary, setSelectedSecondary] = useState("");
  const [clipSpikes, setClipSpikes] = useState(false);
  const [showLr, setShowLr] = useState(false);
  const [xAxisChoice, setXAxisChoice] = useState<LossXAxisMode>("steps");
  const [smoothingChoice, setSmoothingChoice] = useState<LossSmoothingMode | null>(null);
  const [hoverX, setHoverX] = useState<number | null>(null);
  const [chartW, setChartW] = useState(DEFAULT_CHART_W);
  const svgWrapRef = useRef<HTMLDivElement | null>(null);

  const distinctRunB = runB && runB.id !== runA?.id ? runB : null;

  const series = useMemo<LossSeries[]>(() => {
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

  useEffect(() => {
    const el = svgWrapRef.current;
    if (!el) return;
    const syncWidth = () => {
      const w = Math.round(el.getBoundingClientRect().width);
      if (w > 0) setChartW(Math.max(MIN_CHART_W, w));
    };
    syncWidth();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(syncWidth);
    observer.observe(el);
    return () => observer.disconnect();
  }, [open, hasSeries, runA?.id, runB?.id]);

  const secondaryKeys = useMemo(() => findSecondaryMetricKeys(series), [series]);
  const secondaryKey = secondaryKeys.includes(selectedSecondary) ? selectedSecondary : (secondaryKeys[0] ?? null);
  const secondaryOn = showSecondary && secondaryKey !== null;
  const secondarySlots = secondaryKey
    ? series.filter((s) => s.points.some((pt) => typeof pt[secondaryKey] === "number" && Number.isFinite(pt[secondaryKey])))
    : [];

  const { plottedSeries, bounds, lrBounds } = useMemo(() => {
    const allX: number[] = [];
    const primaryYValues: number[] = [];
    const secondaryYValues: number[] = [];
    const lrValues: number[] = [];

    const prepped = series.map((s) => {
      const resolvedPts: Array<{ point: TrainingLossPoint; x: number }> = [];
      for (const point of s.points) {
        if (typeof point.lr === "number" && Number.isFinite(point.lr)) lrValues.push(point.lr);
        const x = resolveXValue(point.step, point.epoch, xAxisMode, s.xMeta);
        if (x === null) continue;
        allX.push(x);
        primaryYValues.push(point.loss);
        if (secondaryOn && secondaryKey) {
          const v = point[secondaryKey];
          if (typeof v === "number" && Number.isFinite(v)) secondaryYValues.push(v);
        }
        resolvedPts.push({ point, x });
      }
      const checkpoints: PlottedCheckpointMarker[] = [];
      for (const ck of s.checkpoints) {
        if (ck.loss_mean == null || !Number.isFinite(ck.loss_mean)) continue;
        const x = resolveCheckpointX(ck, s.points, xAxisMode, s.xMeta);
        if (x !== null) {
          allX.push(x);
          if (!clipSpikes) primaryYValues.push(ck.loss_mean);
          checkpoints.push({ checkpoint: ck, x, lossMean: ck.loss_mean });
        }
      }
      const activeStep = s.slot === "A" ? stepA : stepB;
      const activeCk = activeStep !== null ? s.checkpoints.find((ck) => ck.step === activeStep) : undefined;
      const activeGuideX =
        activeStep === null
          ? null
          : resolveCheckpointX({ step: activeStep, epoch: activeCk?.epoch ?? null }, s.points, xAxisMode, s.xMeta);
      return { s, resolvedPts, checkpoints, activeGuideX };
    });

    const yBounds = computeClippedYBounds(primaryYValues, clipSpikes, secondaryYValues);
    const emaClamp =
      clipSpikes && yBounds.clipped ? { min: yBounds.clipMin, max: yBounds.clipMax } : null;

    const plotted: PlottedLossSeries[] = prepped.map(({ s, resolvedPts, checkpoints, activeGuideX }) => {
      const smoothed =
        smoothing === "raw"
          ? null
          : computeEmaValues(
              resolvedPts.map((r) => r.point),
              EMA_BETA[smoothing],
              emaClamp,
            );
      const points: PlottedLossPoint[] = resolvedPts.map(({ point, x }, idx) => ({
        point,
        x,
        rawLoss: point.loss,
        smoothedLoss: smoothed ? smoothed[idx] : point.loss,
      }));
      return { slot: s.slot, runName: s.run.name, points, checkpoints, activeGuideX };
    });

    const minX = allX.length ? Math.min(0, ...allX) : 0;
    const rawMaxX = allX.length ? Math.max(...allX) : 100;
    const maxX = rawMaxX > minX ? rawMaxX : minX + 1;
    return {
      plottedSeries: plotted,
      bounds: { minX, maxX, ...yBounds },
      lrBounds: computeLrBounds(lrValues),
    };
  }, [series, smoothing, xAxisMode, secondaryOn, secondaryKey, clipSpikes, stepA, stepB]);

  const hasLr = lrBounds !== null;
  const lrActive = showLr && hasLr;
  const isSmoothed = smoothing !== "raw";
  const hovered = useMemo<HoveredLossItem[]>(() => {
    if (hoverX === null) return [];
    return plottedSeries.flatMap((s) => {
      const item = nearestPointByX(s.points, hoverX);
      return item ? [{ series: s, item }] : [];
    });
  }, [hoverX, plottedSeries]);

  return (
    <section className="panel" data-testid="training-loss-panel">
      <div className="panel-h justify-between flex-wrap gap-2.5">
        <div className="row-flex">
          <button type="button" className="training-panel-toggle" aria-expanded={open} onClick={onToggleOpen}>
            {open ? <ChevronDown className="w-3.5 h-3.5 text-fg-dim" /> : <ChevronRight className="w-3.5 h-3.5 text-fg-dim" />}
            <h3>Loss Curve Comparison</h3>
          </button>
          <span className="mono text-[11px] text-fg-dim">Run A vs Run B · click checkpoint markers to jump samples</span>
        </div>
        <div className="row-flex gap-1.5">
          <span className="badge accent-fill">A</span>
          <span className="mono text-[11.5px] text-fg max-w-[160px] truncate">{runA?.name ?? "—"}</span>
          <span className="text-fg-dim text-[11px]">vs</span>
          <span className="badge training-badge-b">B</span>
          <span className="mono text-[11.5px] text-fg max-w-[160px] truncate">{runB?.name ?? "—"}</span>
        </div>
      </div>

      {open && (
        <div className="panel-b" data-testid="training-loss-chart">
          {series.length === 0 ? (
            <div className="py-5 px-4 text-center text-fg-mute text-[12.5px]">
              Neither selected run has a loss curve yet. Import an AI-Toolkit run (<span className="mono">loss_log.db</span>) or attach a CSV loss log when importing a Generic Folder run.
            </div>
          ) : (
            <div className="training-loss-wrap">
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
                        <span className="mono training-tnum text-[11px] text-fg-dim">min {minVal.toFixed(3)} @ {minStep} · final {finalVal.toFixed(3)}</span>
                      </span>
                    );
                  })}
                </div>
                {bounds.clipped && (
                  <span className="training-clip-caption mono" data-testid="training-loss-clip-caption">Y clipped p5–p95</span>
                )}
              </div>

              <div className="training-chart-controls">
                <select
                  className="select training-select-sm" data-testid="training-loss-smoothing" aria-label="Loss smoothing"
                  value={smoothing} onChange={(e) => setSmoothingChoice(e.target.value as LossSmoothingMode)}
                >
                  {LOSS_SMOOTHING_OPTIONS.map((opt) => <option key={opt.value} value={opt.value}>{opt.label}</option>)}
                </select>
                <button
                  type="button" className={`chip training-chart-chip${clipSpikes ? " on" : ""}`}
                  data-testid="training-loss-clip-toggle" aria-pressed={clipSpikes} onClick={() => setClipSpikes((v) => !v)}
                >
                  Clip spikes (p5–p95)
                </button>
                <button
                  type="button" className={`chip training-chart-chip${lrActive ? " on" : ""}`}
                  data-testid="training-loss-lr-toggle" aria-pressed={lrActive} disabled={!hasLr}
                  title={hasLr ? "Overlay learning rate on right Y-axis" : "No learning rate logged in plotted runs"}
                  onClick={() => setShowLr((v) => !v)}
                >
                  LR
                </button>
                <div className="seg training-seg-sm" role="group" aria-label="Loss chart X-axis" data-testid="training-loss-xaxis">
                  {LOSS_X_AXIS_OPTIONS.map((opt) => (
                    <button
                      key={opt.value} type="button" aria-pressed={xAxisMode === opt.value} disabled={!xAxisAvail[opt.value].available}
                      title={xAxisAvail[opt.value].reason ?? `Plot X-axis in ${opt.label.toLowerCase()}`}
                      onClick={() => setXAxisChoice(opt.value)}
                    >
                      {opt.label}
                    </button>
                  ))}
                </div>
                {secondaryKey && (
                  <div className="inline-flex items-center gap-1.5 text-[11px] text-fg-mute select-none ml-auto">
                    <label className="inline-flex items-center gap-1.5 cursor-pointer">
                      <input type="checkbox" className="checkbox" checked={showSecondary} onChange={(e) => setShowSecondary(e.target.checked)} />
                      <span className="inline-flex items-center gap-1" aria-hidden="true">
                        {secondarySlots.map((s) => (
                          <span key={s.slot} className="training-loss-swatch-dashed" style={{ borderTopColor: LOSS_SLOT_STYLES[s.slot].secondaryColor }} />
                        ))}
                      </span>
                      <span>{secondaryKeys.length > 1 ? "Show" : `Show ${secondaryKey} (dashed)`}</span>
                    </label>
                    {secondaryKeys.length > 1 && (
                      <>
                        <select
                          className="select training-select-sm" aria-label="Secondary loss metric" value={secondaryKey}
                          onChange={(e) => { setSelectedSecondary(e.target.value); setShowSecondary(true); }}
                        >
                          {secondaryKeys.map((k) => <option key={k} value={k}>{k}</option>)}
                        </select>
                        <span>(dashed)</span>
                      </>
                    )}
                  </div>
                )}
              </div>

              <div className="training-loss-readout mono training-tnum">
                {hovered.length > 0 ? (
                  hovered.map(({ series: s, item }) => {
                    const lrText = formatLr(item.point.lr);
                    const secVal = secondaryOn && secondaryKey ? item.point[secondaryKey] : undefined;
                    return (
                      <span key={s.slot} className="inline-flex items-center gap-1.5">
                        <span className="training-loss-swatch" style={{ background: LOSS_SLOT_STYLES[s.slot].color }} />
                        <strong className="text-fg">{s.slot}</strong>
                        <span>{formatReadoutX(item.x, item.point.step, xAxisMode, epochsApprox)}</span>
                        <span>{isSmoothed ? `ema ${item.smoothedLoss.toFixed(4)} (raw ${item.rawLoss.toFixed(4)})` : `loss ${item.rawLoss.toFixed(4)}`}</span>
                        {typeof secVal === "number" && Number.isFinite(secVal) && <span>{secondaryKey} {secVal.toFixed(4)}</span>}
                        {lrText && <span>lr {lrText}</span>}
                      </span>
                    );
                  })
                ) : (
                  <span className="text-fg-dim">Hover chart to inspect step, loss, and learning rate · click checkpoint dots to jump samples</span>
                )}
              </div>

              <div ref={svgWrapRef} className="w-full">
                <LossCurvePlot
                  series={plottedSeries} chartW={chartW} xAxisMode={xAxisMode} epochsApprox={epochsApprox}
                  smoothing={smoothing} bounds={bounds} secondaryKey={secondaryKey} secondaryOn={secondaryOn}
                  showLr={lrActive} lrBounds={lrBounds} stepA={stepA} stepB={stepB}
                  hoverX={hoverX} hovered={hovered} onHoverXChange={setHoverX}
                  onSelectCheckpointStep={onSelectCheckpointStep}
                />
              </div>
            </div>
          )}
        </div>
      )}
    </section>
  );
}
