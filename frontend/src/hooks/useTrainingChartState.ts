import { useEffect, useMemo, useState, type RefObject } from "react";
import type { TrainingRunDetail, TrainingRunSummary } from "../types/training";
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
} from "../utils/trainingChartMath";
import type { ChartXRange } from "../utils/trainingChartZoom";
import {
  buildPlottedLossChart,
  type LossChartSeriesInput,
  type PlottedLossPointData,
  type PlottedLossSeriesData,
} from "../utils/trainingLossPlotData";
import {
  DEFAULT_ENABLED_CLIP_CURVES,
  type AestheticScorer,
  type ClipCurveId,
  type ClipScopeMode,
} from "../utils/trainingTrajectoryMeta";

export interface HoveredLossEntry {
  series: PlottedLossSeriesData;
  item: PlottedLossPointData;
}

export type ChartTab = "loss" | "clip";

const DEFAULT_CHART_W = 760;
const MIN_CHART_W = 420;
const DEFAULT_CHART_H = 196;
const RANGE_EPS = 1e-6;

export interface UseTrainingChartStateParams {
  datasetId?: string;
  runA: TrainingRunSummary | null;
  runB: TrainingRunSummary | null;
  detailA: TrainingRunDetail | null;
  detailB: TrainingRunDetail | null;
  stepA: number | null;
  stepB: number | null;
  open: boolean;
  onToggleOpen: () => void;
  svgWrapRef: RefObject<HTMLDivElement | null>;
}

export function useTrainingChartState({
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
}: UseTrainingChartStateParams) {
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
      return [
        {
          slot,
          run,
          points,
          hyperparams,
          datasetSummary,
          summary: detail?.loss_summary_json ?? run.loss_summary_json,
          checkpoints: detail?.checkpoints ?? [],
          xMeta: buildXAxisMeta({ points, hyperparams, datasetSummary, trainer: run.trainer }),
        },
      ];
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

  const [prevDatasetId, setPrevDatasetId] = useState(datasetId);
  if (prevDatasetId !== datasetId) {
    setPrevDatasetId(datasetId);
    if (expanded) setExpanded(false);
    if (hoverX !== null) setHoverX(null);
    if (lossZoom !== null) setLossZoom(null);
    if (clipZoom !== null) setClipZoom(null);
  }

  const setExpandedSafe = (next: boolean) => {
    setExpanded(next);
    setHoverX(null);
  };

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
  }, [open, expanded, activeTab, hasSeries, epochsApprox, runA?.id, runB?.id, svgWrapRef]);

  const secondaryKeys = useMemo(() => findSecondaryMetricKeys(series), [series]);
  const secondaryKey = secondaryKeys.includes(selectedSecondary)
    ? selectedSecondary
    : (secondaryKeys[0] ?? null);
  const secondaryOn = showSecondary && secondaryKey !== null;
  const secondarySlots = secondaryKey
    ? series.filter((s) =>
        s.points.some((pt) => typeof pt[secondaryKey] === "number" && Number.isFinite(pt[secondaryKey])),
      )
    : [];
  const hasStd = useMemo(() => hasLossStd(series), [series]);
  const stdBandActive = showStdBand && hasStd;

  const {
    plottedSeries,
    bounds,
    fullXBounds,
    isZoomed,
    secondaryOnRightAxis,
    secondaryBounds,
    lrBounds,
  } = useMemo(
    () =>
      buildPlottedLossChart({
        series,
        smoothing,
        xAxisMode,
        secondaryOn,
        secondaryKey,
        clipSpikes,
        stdBandActive,
        stepA,
        stepB,
        xRange: lossZoom,
      }),
    [
      series,
      smoothing,
      xAxisMode,
      secondaryOn,
      secondaryKey,
      clipSpikes,
      stdBandActive,
      stepA,
      stepB,
      lossZoom,
    ],
  );
  const activeLossRange: ChartXRange | null = isZoomed
    ? { min: bounds.minX, max: bounds.maxX }
    : null;

  const hasLr = lrBounds !== null;
  const lrActive = showLr && hasLr;
  const lrScaled = lrActive && secondaryOnRightAxis;
  const hovered = useMemo<HoveredLossEntry[]>(() => {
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

  const handleToggleClipCurve = (id: ClipCurveId) => {
    setClipEnabledCurves((cur) => ({ ...cur, [id]: !cur[id] }));
  };

  const handleSelectSecondary = (key: string) => {
    setSelectedSecondary(key);
    setShowSecondary(true);
  };

  return {
    activeTab,
    expanded,
    setExpanded: setExpandedSafe,
    distinctRunB,
    series,
    smoothing,
    setSmoothingChoice,
    clipSpikes,
    toggleClipSpikes: () => setClipSpikes((v) => !v),
    hasStd,
    stdBandActive,
    toggleStdBand: () => setShowStdBand((v) => !v),
    hasLr,
    lrActive,
    lrScaled,
    toggleLr: () => setShowLr((v) => !v),
    xAxisMode,
    xAxisAvail,
    epochsApprox,
    handleXAxisChange,
    secondaryKeys,
    secondaryKey,
    secondarySlots,
    showSecondary,
    secondaryOn,
    secondaryOnRightAxis,
    setShowSecondary,
    handleSelectSecondary,
    plottedSeries,
    bounds,
    fullXBounds,
    secondaryBounds,
    lrBounds,
    activeLossRange,
    setLossZoom,
    clipScopeChoice,
    handleClipScopeChange,
    clipEnabledCurves,
    handleToggleClipCurve,
    clipScorerChoice,
    setClipScorerChoice,
    clipZoom,
    setClipZoom,
    hoverX,
    setHoverX,
    hovered,
    chartW,
    chartH,
    selectTab,
  };
}
