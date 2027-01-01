import type { TrainingCheckpoint } from "../types/training";
import {
  ALL_CLIP_CURVES,
  CLIP_AESTHETIC_CURVE,
  CLIP_LEFT_CURVES,
  DEFAULT_ENABLED_CLIP_CURVES,
  formatAestheticScorerLabel,
  type AestheticBaselineLine,
  type AestheticBaselineResolution,
  type AestheticScorer,
  type AestheticScorerAvailability,
  type ClipCurveId,
  type ClipCurveMeta,
  type ClipLeftCurveId,
  type ClipScopeMode,
  type ThresholdLine,
  type TrajectoryAxisBounds,
  type TrajectoryCheckpointPoint,
  type TrajectorySeries,
} from "./trainingTrajectoryMeta";

export {
  ALL_CLIP_CURVES,
  CLIP_AESTHETIC_CURVE,
  CLIP_LEFT_CURVES,
  DEFAULT_ENABLED_CLIP_CURVES,
  formatAestheticScorerLabel,
  type AestheticBaselineLine,
  type AestheticBaselineResolution,
  type AestheticScorer,
  type AestheticScorerAvailability,
  type ClipCurveId,
  type ClipCurveMeta,
  type ClipLeftCurveId,
  type ClipScopeMode,
  type ThresholdLine,
  type TrajectoryAxisBounds,
  type TrajectoryCheckpointPoint,
  type TrajectorySeries,
};

const LEFT_CURVE_FIELD: Record<ClipLeftCurveId, keyof TrajectoryCheckpointPoint> = {
  style: "clip_style_mean",
  max_nn: "clip_nn_max",
  mode_collapse: "clip_inter_prompt_sim",
  step0_delta: "clip_step0_delta",
  step_delta: "clip_step_delta",
};

function readMetric(
  metrics: Record<string, unknown> | null | undefined,
  key: string,
): number | null {
  if (!metrics) return null;
  const val = metrics[key];
  return typeof val === "number" && Number.isFinite(val) ? val : null;
}

export function extractTrajectoryPoints(
  checkpoints: ReadonlyArray<TrainingCheckpoint> | null | undefined,
): TrajectoryCheckpointPoint[] {
  if (!checkpoints || checkpoints.length === 0) return [];
  const out: TrajectoryCheckpointPoint[] = [];
  for (const ck of checkpoints) {
    if (!Number.isFinite(ck.step)) continue;
    const m = ck.metrics_json;
    const pt: TrajectoryCheckpointPoint = {
      checkpoint: ck,
      step: ck.step,
      clip_nn_mean: readMetric(m, "clip_nn_mean"),
      clip_nn_max: readMetric(m, "clip_nn_max"),
      clip_style_mean: readMetric(m, "clip_style_mean"),
      clip_memorization_gap: readMetric(m, "clip_memorization_gap"),
      clip_step0_delta: readMetric(m, "clip_step0_delta"),
      clip_step_delta: readMetric(m, "clip_step_delta"),
      clip_inter_prompt_sim: readMetric(m, "clip_inter_prompt_sim"),
      laion_aesthetic_mean: readMetric(m, "laion_aesthetic_mean"),
      laion_aesthetic_min: readMetric(m, "laion_aesthetic_min"),
      v2_5_aesthetic_mean: readMetric(m, "v2_5_aesthetic_mean"),
      v2_5_aesthetic_min: readMetric(m, "v2_5_aesthetic_min"),
    };
    const hasAny =
      pt.clip_style_mean !== null ||
      pt.clip_nn_max !== null ||
      pt.clip_nn_mean !== null ||
      pt.clip_memorization_gap !== null ||
      pt.clip_step0_delta !== null ||
      pt.clip_step_delta !== null ||
      pt.clip_inter_prompt_sim !== null ||
      pt.laion_aesthetic_mean !== null ||
      pt.v2_5_aesthetic_mean !== null;
    if (hasAny) out.push(pt);
  }
  out.sort((a, b) => a.step - b.step || a.checkpoint.id.localeCompare(b.checkpoint.id));
  return out;
}

export function getLeftCurveValue(pt: TrajectoryCheckpointPoint, id: ClipLeftCurveId): number | null {
  return pt[LEFT_CURVE_FIELD[id]] as number | null;
}

export function getAestheticValue(pt: TrajectoryCheckpointPoint, scorer: AestheticScorer): number | null {
  return scorer === "v2_5" ? pt.v2_5_aesthetic_mean : pt.laion_aesthetic_mean;
}

export function getAestheticMin(pt: TrajectoryCheckpointPoint, scorer: AestheticScorer): number | null {
  return scorer === "v2_5" ? pt.v2_5_aesthetic_min : pt.laion_aesthetic_min;
}

export function detectAvailableScorers(
  seriesList: ReadonlyArray<{ points: ReadonlyArray<TrajectoryCheckpointPoint> }>,
): AestheticScorerAvailability {
  let hasV25 = false;
  let hasLaion = false;
  for (const s of seriesList) {
    for (const pt of s.points) {
      if (pt.v2_5_aesthetic_mean !== null) hasV25 = true;
      if (pt.laion_aesthetic_mean !== null) hasLaion = true;
      if (hasV25 && hasLaion) return { hasV25, hasLaion };
    }
  }
  return { hasV25, hasLaion };
}

export function chooseDefaultAestheticScorer(
  avail: AestheticScorerAvailability,
  datasetModels: ReadonlyArray<string | null | undefined>,
): AestheticScorer | null {
  if (!avail.hasV25 && !avail.hasLaion) return null;
  if (avail.hasV25 && !avail.hasLaion) return "v2_5";
  if (!avail.hasV25 && avail.hasLaion) return "laion";
  if (datasetModels[0] === "v2_5") return "v2_5";
  if (datasetModels[0] === "laion") return "laion";
  return datasetModels.some((m) => m === "v2_5") ? "v2_5" : "laion";
}

function buildMismatchDisclaimer(
  scorer: AestheticScorer,
  datasetModel: string | null | undefined,
  hasRecordedScorer: boolean,
): string {
  const plottedLabel = scorer === "v2_5" ? "Aesthetic V2.5" : "LAION";
  if (!hasRecordedScorer) {
    return "Dataset aesthetic baseline omitted: run was imported before the dataset scorer was recorded — re-import to show a baseline.";
  }
  if (datasetModel === "v2_5") {
    return `Dataset aesthetic baseline omitted: dataset was scored with Aesthetic V2.5, not ${plottedLabel} (scales are not comparable).`;
  }
  if (datasetModel === "laion") {
    return `Dataset aesthetic baseline omitted: dataset was scored with LAION, not ${plottedLabel} (scales are not comparable).`;
  }
  if (datasetModel === "mixed") {
    return `Dataset aesthetic baseline omitted: dataset mixes LAION and Aesthetic V2.5 scores (not comparable to ${plottedLabel}).`;
  }
  return `Dataset aesthetic baseline omitted: dataset aesthetic scorer is unknown (cannot verify match with ${plottedLabel}).`;
}

export function resolveAestheticBaseline(
  seriesList: ReadonlyArray<TrajectorySeries>,
  scorer: AestheticScorer | null,
): AestheticBaselineResolution {
  if (!scorer || seriesList.length === 0) return { baselines: [], disclaimer: null };
  const multiSeries = seriesList.length > 1;
  const rawBaselines: Array<{ slot: "A" | "B"; value: number }> = [];
  const disclaimers: string[] = [];

  for (const s of seriesList) {
    const nums = s.datasetSummary?.numbers;
    const mean = nums?.score_means?.aesthetic;
    if (typeof mean !== "number" || !Number.isFinite(mean)) continue;
    const hasRecordedScorer = Boolean(nums && Object.prototype.hasOwnProperty.call(nums, "aesthetic_model"));
    const dsModel = hasRecordedScorer ? (nums?.aesthetic_model ?? null) : null;
    if (hasRecordedScorer && ((scorer === "v2_5" && dsModel === "v2_5") || (scorer === "laion" && dsModel === "laion"))) {
      rawBaselines.push({ slot: s.slot, value: mean });
    } else {
      const msg = buildMismatchDisclaimer(scorer, dsModel, hasRecordedScorer);
      disclaimers.push(multiSeries ? `Run ${s.slot}: ${msg}` : msg);
    }
  }

  const disclaimer = disclaimers.length > 0 ? disclaimers.join(" ") : null;
  const tag = formatAestheticScorerLabel(scorer);
  if (rawBaselines.length === 2 && Math.abs(rawBaselines[0].value - rawBaselines[1].value) < 0.005) {
    const avg = rawBaselines[0].value;
    return {
      baselines: [{ key: "AB", slot: "AB", label: `Dataset avg (${tag}) ${avg.toFixed(2)}`, value: avg, scorer }],
      disclaimer,
    };
  }
  return {
    baselines: rawBaselines.map((b) => ({
      key: b.slot,
      slot: b.slot,
      label: multiSeries
        ? `Dataset ${b.slot} (${tag}) ${b.value.toFixed(2)}`
        : `Dataset avg (${tag}) ${b.value.toFixed(2)}`,
      value: b.value,
      scorer,
    })),
    disclaimer,
  };
}

export function resolveThresholdLines(seriesList: ReadonlyArray<TrajectorySeries>): ThresholdLine[] {
  if (seriesList.length === 0) return [];
  if (seriesList.length === 2 && Math.abs(seriesList[0].threshold - seriesList[1].threshold) < 1e-4) {
    const v = seriesList[0].threshold;
    return [{ key: "AB", label: `thr ${v.toFixed(2)}`, value: v }];
  }
  return seriesList.map((s) => ({
    key: s.slot,
    label: seriesList.length > 1 ? `${s.slot} thr ${s.threshold.toFixed(2)}` : `thr ${s.threshold.toFixed(2)}`,
    value: s.threshold,
  }));
}

export function computeClipLeftYBounds(
  values: ReadonlyArray<number>,
  thresholds: ReadonlyArray<number> = [],
): TrajectoryAxisBounds {
  const finite = [...values, ...thresholds].filter(Number.isFinite);
  if (finite.length === 0) return { min: 0, max: 1 };
  const rawMin = Math.min(...finite);
  const rawMax = Math.max(...finite);
  const pad = Math.max((rawMax - rawMin) * 0.1, 0.04);
  let min = rawMin >= 0 ? Math.max(0, rawMin - pad) : Math.max(-1, rawMin - pad);
  let max = rawMax <= 1 ? Math.min(1, rawMax + pad) : rawMax + pad;
  if (max - min < 0.1) {
    const mid = (min + max) / 2;
    min = Math.max(rawMin >= 0 ? 0 : -1, mid - 0.05);
    max = Math.min(rawMax <= 1 ? 1 : mid + 0.05, min + 0.1);
  }
  return { min, max };
}

export function computeAestheticRightYBounds(
  values: ReadonlyArray<number>,
  baselines: ReadonlyArray<number> = [],
): TrajectoryAxisBounds {
  const finite = [...values, ...baselines].filter(Number.isFinite);
  if (finite.length === 0) return { min: 1, max: 10 };
  const rawMin = Math.min(...finite);
  const rawMax = Math.max(...finite);
  return { min: rawMin < 1 ? Math.floor(rawMin) : 1, max: rawMax > 10 ? Math.ceil(rawMax) : 10 };
}

export function computeStepXBounds(seriesList: ReadonlyArray<TrajectorySeries>): { minStep: number; maxStep: number } {
  const steps = seriesList.flatMap((s) => s.points.map((pt) => pt.step));
  if (steps.length === 0) return { minStep: 0, maxStep: 100 };
  const minStep = Math.min(...steps);
  const maxStep = Math.max(...steps);
  return minStep === maxStep ? { minStep: Math.max(0, minStep - 100), maxStep: maxStep + 100 } : { minStep, maxStep };
}

export function findNearestTrajectoryPoint(
  points: ReadonlyArray<TrajectoryCheckpointPoint>,
  targetStep: number,
): TrajectoryCheckpointPoint | null {
  if (points.length === 0) return null;
  let best = points[0];
  let bestDist = Math.abs(best.step - targetStep);
  for (let i = 1; i < points.length; i += 1) {
    const dist = Math.abs(points[i].step - targetStep);
    if (dist < bestDist) {
      best = points[i];
      bestDist = dist;
    }
  }
  return best;
}

export function splitCurveSegments(
  points: ReadonlyArray<TrajectoryCheckpointPoint>,
  sampledSteps: ReadonlyArray<number> | undefined,
  getValue: (pt: TrajectoryCheckpointPoint) => number | null,
): Array<Array<{ step: number; val: number }>> {
  const valByStep = new Map<number, number>();
  const stepSet = new Set<number>();
  for (const pt of points) {
    stepSet.add(pt.step);
    const val = getValue(pt);
    if (val !== null) valByStep.set(pt.step, val);
  }
  if (sampledSteps) {
    for (const st of sampledSteps) stepSet.add(st);
  }
  const orderedSteps = [...stepSet].sort((a, b) => a - b);
  const segments: Array<Array<{ step: number; val: number }>> = [];
  let current: Array<{ step: number; val: number }> = [];
  for (const step of orderedSteps) {
    const val = valByStep.get(step);
    if (val !== undefined) {
      current.push({ step, val });
    } else if (current.length > 0) {
      segments.push(current);
      current = [];
    }
  }
  if (current.length > 0) segments.push(current);
  return segments;
}

export function resolveJoinedLineLabels(
  items: ReadonlyArray<{ key: string; y: number; text: string }>,
  minGapPx = 12,
): Array<{ key: string; anchorKey: string; y: number; text: string }> {
  if (items.length <= 1) {
    return items.map((item) => ({ ...item, anchorKey: item.key }));
  }
  const sorted = [...items].sort((a, b) => a.y - b.y);
  const out: Array<{ key: string; anchorKey: string; y: number; text: string }> = [];
  for (const item of sorted) {
    const prev = out[out.length - 1];
    if (prev && Math.abs(item.y - prev.y) < minGapPx) {
      out[out.length - 1] = {
        key: `${prev.key}-${item.key}`,
        anchorKey: prev.anchorKey,
        y: (prev.y + item.y) / 2,
        text: `${prev.text} · ${item.text}`,
      };
    } else {
      out.push({ ...item, anchorKey: item.key });
    }
  }
  return out;
}

export function resolveCheckpointAnchor(
  pt: TrajectoryCheckpointPoint,
  enabledCurves: Record<ClipCurveId, boolean>,
  activeScorer: AestheticScorer | null,
): { axis: "left" | "right"; value: number; curveId: ClipCurveId; color: string } | null {
  for (const curve of CLIP_LEFT_CURVES) {
    if (!enabledCurves[curve.id]) continue;
    const v = getLeftCurveValue(pt, curve.id);
    if (v !== null) return { axis: "left", value: v, curveId: curve.id, color: curve.color };
  }
  if (enabledCurves.aesthetic && activeScorer) {
    const v = getAestheticValue(pt, activeScorer);
    if (v !== null) {
      return { axis: "right", value: v, curveId: "aesthetic", color: CLIP_AESTHETIC_CURVE.color };
    }
  }
  return null;
}
