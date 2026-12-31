import { useMemo } from "react";
import type { TrainingLossPoint } from "../../types/training";

export function validLossPoints(curve: TrainingLossPoint[] | null | undefined): TrainingLossPoint[] {
  return curve?.filter((p) => Number.isFinite(p.step) && Number.isFinite(p.loss)) ?? [];
}

export function formatLr(lr: number | undefined): string | null {
  if (lr == null || !Number.isFinite(lr)) return null;
  if (lr === 0) return "0";
  return Math.abs(lr) < 0.01 ? lr.toExponential(2).replace(/\.?0+e/, "e") : lr.toPrecision(3);
}

function hasFinite(points: TrainingLossPoint[], key: string): boolean {
  return points.some((p) => typeof p[key] === "number" && Number.isFinite(p[key]));
}

export function findSecondaryMetricKeys(
  seriesList: ReadonlyArray<{
    points: TrainingLossPoint[];
    summary: { metric_keys?: string[] } | null;
  }>,
): string[] {
  const keys: string[] = [];
  const add = (rawKey: string) => {
    const key = rawKey.replace(/\//g, "_");
    if (key === "loss" || keys.includes(key)) return;
    if (key !== "val_loss" && !key.startsWith("loss_")) return;
    if (seriesList.some((s) => hasFinite(s.points, key))) keys.push(key);
  };
  add("val_loss");
  for (const s of seriesList) {
    for (const k of s.summary?.metric_keys ?? []) add(k);
    for (const pt of s.points) {
      for (const k of Object.keys(pt)) add(k);
    }
  }
  return keys;
}

export function nearestPoint(points: TrainingLossPoint[], step: number): TrainingLossPoint | null {
  if (!points.length) return null;
  return points.reduce((best, pt) => (Math.abs(pt.step - step) < Math.abs(best.step - step) ? pt : best));
}

export function TrainingLossSparkline({
  curve,
  color = "var(--accent)",
  finalLoss,
}: {
  curve: TrainingLossPoint[] | null | undefined;
  color?: string;
  finalLoss?: number | null;
}) {
  const pts = useMemo(() => validLossPoints(curve), [curve]);
  const displayVal =
    finalLoss != null && Number.isFinite(finalLoss) ? finalLoss : pts.at(-1)?.loss ?? null;

  if (pts.length < 2) {
    return displayVal != null ? (
      <span className="mono training-tnum text-[11px] text-fg-mute">{displayVal.toFixed(3)}</span>
    ) : (
      <span className="mono text-[10.5px] text-fg-dim">No loss log</span>
    );
  }

  const w = 96;
  const h = 22;
  const pad = 2;
  const minX = Math.min(...pts.map((p) => p.step));
  const dx = Math.max(...pts.map((p) => p.step)) - minX || 1;
  const minY = Math.min(...pts.map((p) => p.loss));
  const dy = Math.max(...pts.map((p) => p.loss)) - minY || 0.01;
  const poly = pts
    .map((p) => `${(pad + ((p.step - minX) / dx) * (w - pad * 2)).toFixed(1)},${(h - pad - ((p.loss - minY) / dy) * (h - pad * 2)).toFixed(1)}`)
    .join(" ");
  const last = pts[pts.length - 1];
  const finalNum = displayVal ?? last.loss;

  return (
    <span
      className="inline-flex items-center gap-1.5"
      title={`Loss curve (${pts.length} pts · final ${finalNum.toFixed(3)} @ step ${last.step})`}
    >
      <svg width={w} height={h} viewBox={`0 0 ${w} ${h}`} className="block shrink-0" aria-hidden="true">
        <polyline fill="none" stroke={color} strokeWidth="1.5" strokeLinejoin="round" strokeLinecap="round" points={poly} />
      </svg>
      <span className="mono training-tnum text-[11px] text-fg">{finalNum.toFixed(3)}</span>
    </span>
  );
}
