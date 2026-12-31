import type { TrainingLossPoint } from "../types/training";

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
