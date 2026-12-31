import { useEffect, useMemo, useRef, useState, type PointerEvent } from "react";
import { ChevronDown, ChevronRight } from "lucide-react";
import type {
  TrainingCheckpoint,
  TrainingLossPoint,
  TrainingLossSummary,
  TrainingRunDetail,
  TrainingRunSummary,
} from "../../types/training";
import { formatLossSource } from "../../utils/trainingFormat";
import {
  findSecondaryMetricKeys,
  formatLr,
  nearestPoint,
  validLossPoints,
} from "../../utils/trainingChartMath";

interface LossSeries {
  slot: "A" | "B";
  run: TrainingRunSummary;
  color: string;
  dotColor: string;
  secondaryColor: string;
  points: TrainingLossPoint[];
  summary: TrainingLossSummary | null;
  checkpoints: TrainingCheckpoint[];
}

export interface TrainingLossChartProps {
  runA: TrainingRunSummary | null;
  runB: TrainingRunSummary | null;
  detailA: TrainingRunDetail | null;
  detailB: TrainingRunDetail | null;
  open: boolean;
  onToggleOpen: () => void;
}

const DEFAULT_CHART_W = 760;
const MIN_CHART_W = 420;
const CHART_H = 196;
const PAD = { l: 48, r: 16, t: 12, b: 26 };
const PLOT_H = CHART_H - PAD.t - PAD.b;
const SVG_FONT = "Geist Mono, ui-monospace, monospace";

export default function TrainingLossChart({ runA, runB, detailA, detailB, open, onToggleOpen }: TrainingLossChartProps) {
  const [showSecondary, setShowSecondary] = useState(false);
  const [selectedSecondary, setSelectedSecondary] = useState<string>("");
  const [hoverStep, setHoverStep] = useState<number | null>(null);
  const [chartW, setChartW] = useState(DEFAULT_CHART_W);
  const svgWrapRef = useRef<HTMLDivElement | null>(null);

  const series = useMemo<LossSeries[]>(() => {
    const entries: Array<["A" | "B", TrainingRunSummary | null, TrainingRunDetail | null, string, string, string]> = [
      ["A", runA, detailA, "var(--accent)", "var(--training-dot-a)", "var(--training-sec-a)"],
      ["B", runB && runB.id !== runA?.id ? runB : null, detailB, "var(--info)", "var(--training-dot-b)", "var(--training-sec-b)"],
    ];
    return entries.flatMap(([slot, run, detail, color, dotColor, secondaryColor]) => {
      if (!run) return [];
      const points = validLossPoints(detail?.loss_curve_json ?? run.loss_curve_json);
      if (!points.length) return [];
      return [{
        slot,
        run,
        color,
        dotColor,
        secondaryColor,
        points,
        summary: detail?.loss_summary_json ?? run.loss_summary_json,
        checkpoints: detail?.checkpoints ?? [],
      }];
    });
  }, [runA, runB, detailA, detailB]);

  const hasSeries = series.length > 0;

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
  const secondaryKey =
    secondaryKeys.includes(selectedSecondary) ? selectedSecondary : (secondaryKeys[0] ?? null);
  const secondaryOn = showSecondary && secondaryKey !== null;
  const secondarySeries = useMemo(
    () =>
      secondaryKey
        ? series.filter((s) =>
            s.points.some((pt) => typeof pt[secondaryKey] === "number" && Number.isFinite(pt[secondaryKey])),
          )
        : [],
    [series, secondaryKey],
  );

  const bounds = useMemo(() => {
    const allPts = series.flatMap((s) => s.points);
    const ckValid = series.flatMap((s) =>
      s.checkpoints.filter((ck): ck is TrainingCheckpoint & { loss_mean: number } =>
        ck.loss_mean != null && Number.isFinite(ck.loss_mean),
      ),
    );
    const allX = [...allPts.map((p) => p.step), ...ckValid.map((ck) => ck.step)];
    const minStep = allX.length ? Math.min(0, ...allX) : 0;
    const maxStep = allX.length ? Math.max(...allX, minStep + 1) : 100;
    const allY = [...allPts.map((p) => p.loss), ...ckValid.map((ck) => ck.loss_mean)];
    if (secondaryOn && secondaryKey) {
      for (const p of allPts) {
        const v = p[secondaryKey];
        if (typeof v === "number" && Number.isFinite(v)) allY.push(v);
      }
    }
    const rawMin = allY.length ? Math.min(...allY) : 0;
    const rawMax = allY.length ? Math.max(...allY) : 1;
    const padY = Math.max((rawMax - rawMin) * 0.08, 0.004);
    return { minStep, maxStep, minLoss: Math.max(0, rawMin - padY), maxLoss: rawMax + padY };
  }, [series, secondaryOn, secondaryKey]);

  const plotW = chartW - PAD.l - PAD.r;
  const xOf = (step: number) => PAD.l + ((step - bounds.minStep) / (bounds.maxStep - bounds.minStep || 1)) * plotW;
  const yOf = (loss: number) => PAD.t + (1 - (loss - bounds.minLoss) / (bounds.maxLoss - bounds.minLoss || 0.01)) * PLOT_H;
  const yTicks = [0, 0.33, 0.66, 1].map((t) => bounds.minLoss + t * (bounds.maxLoss - bounds.minLoss));
  const xTicks = [0, 0.25, 0.5, 0.75, 1].map((t) => Math.round(bounds.minStep + t * (bounds.maxStep - bounds.minStep)));
  const decimals = bounds.maxLoss - bounds.minLoss < 0.02 ? 4 : 3;

  const handlePointerMove = (e: PointerEvent<SVGSVGElement>) => {
    const svg = e.currentTarget;
    let svgX: number;
    const ctm = svg.getScreenCTM?.();
    if (ctm) {
      const pt = svg.createSVGPoint();
      pt.x = e.clientX;
      pt.y = e.clientY;
      svgX = pt.matrixTransform(ctm.inverse()).x;
    } else {
      const rect = svg.getBoundingClientRect();
      if (rect.width <= 0) return;
      svgX = ((e.clientX - rect.left) / rect.width) * chartW;
    }
    const ratio = Math.min(1, Math.max(0, (svgX - PAD.l) / plotW));
    setHoverStep(bounds.minStep + ratio * (bounds.maxStep - bounds.minStep));
  };

  const hovered = useMemo(() => {
    if (hoverStep === null) return [];
    return series.flatMap((s) => {
      const point = nearestPoint(s.points, hoverStep);
      return point ? [{ series: s, point }] : [];
    });
  }, [hoverStep, series]);

  return (
    <section className="panel" data-testid="training-loss-panel">
      <div className="panel-h justify-between flex-wrap gap-2.5">
        <div className="row-flex">
          <button type="button" className="training-panel-toggle" aria-expanded={open} onClick={onToggleOpen}>
            {open ? <ChevronDown className="w-3.5 h-3.5 text-fg-dim" /> : <ChevronRight className="w-3.5 h-3.5 text-fg-dim" />}
            <h3>Loss Curve Comparison</h3>
          </button>
          <span className="mono text-[11px] text-fg-dim">Run A vs Run B · checkpoint markers plotted on curve</span>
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
                        <span className="training-loss-swatch" style={{ background: s.color }} />
                        <strong className="mono text-fg">{s.slot}: {s.run.name}</strong>
                        <span className="badge solid text-[10px]">{formatLossSource(s.summary?.source)}</span>
                        <span className="mono training-tnum text-[11px] text-fg-dim">
                          min {minVal.toFixed(3)} @ {minStep} · final {finalVal.toFixed(3)}
                        </span>
                      </span>
                    );
                  })}
                </div>
                {secondaryKey && (
                  <div className="inline-flex items-center gap-1.5 text-[11px] text-fg-mute select-none">
                    <label className="inline-flex items-center gap-1.5 cursor-pointer">
                      <input type="checkbox" className="checkbox" checked={showSecondary} onChange={(e) => setShowSecondary(e.target.checked)} />
                      <span className="inline-flex items-center gap-1" aria-hidden="true">
                        {secondarySeries.map((s) => (
                          <span
                            key={s.slot}
                            className="training-loss-swatch-dashed"
                            style={{ borderTopColor: s.secondaryColor }}
                          />
                        ))}
                      </span>
                      <span>{secondaryKeys.length > 1 ? "Show" : `Show ${secondaryKey} (dashed)`}</span>
                    </label>
                    {secondaryKeys.length > 1 && (
                      <>
                        <select
                          className="select training-select-sm"
                          aria-label="Secondary loss metric"
                          value={secondaryKey}
                          onChange={(e) => {
                            setSelectedSecondary(e.target.value);
                            setShowSecondary(true);
                          }}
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
                  hovered.map(({ series: s, point }) => {
                    const lrText = formatLr(point.lr);
                    const secVal = secondaryOn && secondaryKey ? point[secondaryKey] : undefined;
                    return (
                      <span key={s.slot} className="inline-flex items-center gap-1.5">
                        <span className="training-loss-swatch" style={{ background: s.color }} />
                        <strong className="text-fg">{s.slot}</strong>
                        <span>step {point.step}</span>
                        <span>loss {point.loss.toFixed(4)}</span>
                        {typeof secVal === "number" && Number.isFinite(secVal) && <span>{secondaryKey} {secVal.toFixed(4)}</span>}
                        {lrText && <span>lr {lrText}</span>}
                      </span>
                    );
                  })
                ) : (
                  <span className="text-fg-dim">Hover chart to inspect step, loss, and learning rate</span>
                )}
              </div>

              <div ref={svgWrapRef} className="w-full">
                <svg
                  viewBox={`0 0 ${chartW} ${CHART_H}`}
                  className="training-loss-svg"
                  role="img"
                  aria-label="Training loss curve comparison"
                  onPointerMove={handlePointerMove}
                  onPointerLeave={() => setHoverStep(null)}
                >
                  {yTicks.map((v, i) => (
                    <g key={`y-${i}`}>
                      <line x1={PAD.l} y1={yOf(v)} x2={chartW - PAD.r} y2={yOf(v)} stroke="var(--line)" strokeDasharray="3 3" />
                      <text x={PAD.l - 6} y={yOf(v) + 3.5} textAnchor="end" fill="var(--fg-dim)" fontFamily={SVG_FONT} fontSize="10">{v.toFixed(decimals)}</text>
                    </g>
                  ))}
                {xTicks.map((step, i) => (
                  <text key={`x-${i}`} x={xOf(step)} y={CHART_H - 7} textAnchor="middle" fill="var(--fg-dim)" fontFamily={SVG_FONT} fontSize="10">{step}</text>
                ))}
                {series.map((s) => {
                  const mainPath = s.points.map((p) => `${xOf(p.step).toFixed(1)},${yOf(p.loss).toFixed(1)}`).join(" ");
                  const secPts = secondaryOn && secondaryKey
                    ? s.points.filter((p) => typeof p[secondaryKey] === "number" && Number.isFinite(p[secondaryKey]))
                    : [];
                  const secPath = secPts.length > 1
                    ? secPts.map((p) => `${xOf(p.step).toFixed(1)},${yOf(p[secondaryKey!] as number).toFixed(1)}`).join(" ")
                    : "";
                  return (
                    <g key={s.slot}>
                      {s.points.length > 1 ? (
                        <polyline fill="none" stroke={s.color} strokeWidth="2" strokeLinejoin="round" strokeLinecap="round" points={mainPath} />
                      ) : (
                        <circle cx={xOf(s.points[0].step)} cy={yOf(s.points[0].loss)} r="3.5" fill={s.color} />
                      )}
                      {secPath ? (
                        <polyline
                          data-testid={`training-loss-secondary-${s.slot}`}
                          fill="none"
                          stroke={s.secondaryColor}
                          strokeOpacity="0.95"
                          strokeWidth="1.6"
                          strokeDasharray="5 4"
                          strokeLinejoin="round"
                          points={secPath}
                        />
                      ) : secPts.length === 1 && secondaryKey ? (
                        <circle
                          data-testid={`training-loss-secondary-${s.slot}`}
                          cx={xOf(secPts[0].step)}
                          cy={yOf(secPts[0][secondaryKey] as number)}
                          r="3.5"
                          fill="none"
                          stroke={s.secondaryColor}
                          strokeWidth="1.6"
                          strokeDasharray="2 2"
                        />
                      ) : null}
                      {s.checkpoints.map((ck) => {
                        if (ck.loss_mean == null || !Number.isFinite(ck.loss_mean)) return null;
                        const lrPart = ck.lr != null ? ` · lr ${formatLr(ck.lr)}` : "";
                        return (
                          <circle
                            key={ck.id}
                            data-testid={`training-loss-ck-${s.slot}-${ck.step}`}
                            cx={xOf(ck.step)}
                            cy={yOf(ck.loss_mean)}
                            r="4"
                            fill={s.dotColor}
                            stroke="var(--surface-2)"
                            strokeWidth="1.5"
                          >
                            <title>{`${s.run.name} @ step ${ck.step} · loss ${ck.loss_mean.toFixed(3)}${lrPart}`}</title>
                          </circle>
                        );
                      })}
                    </g>
                  );
                })}
                {hoverStep !== null && (
                  <g pointerEvents="none">
                    <line x1={xOf(hoverStep)} y1={PAD.t} x2={xOf(hoverStep)} y2={CHART_H - PAD.b} stroke="var(--line-2)" strokeDasharray="3 3" />
                    {hovered.map(({ series: s, point }) => (
                      <circle key={`h-${s.slot}`} cx={xOf(point.step)} cy={yOf(point.loss)} r="4.5" fill={s.color} stroke="var(--fg)" strokeWidth="1.5" />
                    ))}
                  </g>
                )}
              </svg>
              </div>
            </div>
          )}
        </div>
      )}
    </section>
  );
}
