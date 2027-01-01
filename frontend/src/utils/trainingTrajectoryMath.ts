import type {
  TrainingCheckpoint,
  TrainingDatasetSummary,
  TrainingRunSummary,
} from "../types/training";

export type ClipScopeMode = "A" | "B" | "AB";
export type AestheticScorer = "v2_5" | "laion";
export type ClipLeftCurveId =
  | "style"
  | "max_nn"
  | "mode_collapse"
  | "step0_delta"
  | "step_delta";
export type ClipCurveId = ClipLeftCurveId | "aesthetic";

export interface ClipCurveMeta {
  id: ClipCurveId;
  label: string;
  shortLabel: string;
  axis: "left" | "right";
  color: string;
  description: string;
}

export const CLIP_LEFT_CURVES: ReadonlyArray<ClipCurveMeta & { id: ClipLeftCurveId }> = [
  { id: "style", label: "Style Centroid", shortLabel: "Style", axis: "left", color: "var(--clip-curve-style)", description: "Mean cosine similarity to training corpus centroid (style absorption)" },
  { id: "max_nn", label: "Max-NN", shortLabel: "Max-NN", axis: "left", color: "var(--clip-curve-max-nn)", description: "Maximum nearest-neighbor cosine to any training image (memorization peak)" },
  { id: "mode_collapse", label: "Mode Collapse", shortLabel: "Collapse", axis: "left", color: "var(--clip-curve-collapse)", description: "Mean pairwise cosine across distinct prompts at the same step" },
  { id: "step0_delta", label: "Step-0 Drift", shortLabel: "Step-0", axis: "left", color: "var(--clip-curve-step0)", description: "Mean cosine distance from step 0 baseline samples" },
  { id: "step_delta", label: "Step Δ", shortLabel: "Step Δ", axis: "left", color: "var(--clip-curve-stepd)", description: "Mean cosine distance from the previous checkpoint's samples" },
];

export const CLIP_AESTHETIC_CURVE: ClipCurveMeta & { id: "aesthetic" } = {
  id: "aesthetic",
  label: "Aesthetic",
  shortLabel: "Aesthetic",
  axis: "right",
  color: "var(--clip-curve-aesthetic)",
  description: "Mean checkpoint sample aesthetic score (1–10 right axis)",
};

export const ALL_CLIP_CURVES: ReadonlyArray<ClipCurveMeta> = [
  ...CLIP_LEFT_CURVES,
  CLIP_AESTHETIC_CURVE,
];

export const DEFAULT_ENABLED_CLIP_CURVES: Record<ClipCurveId, boolean> = {
  style: true,
  max_nn: true,
  mode_collapse: true,
  step0_delta: true,
  step_delta: true,
  aesthetic: true,
};

export interface TrajectoryCheckpointPoint {
  checkpoint: TrainingCheckpoint;
  step: number;
  clip_nn_mean: number | null;
  clip_nn_max: number | null;
  clip_style_mean: number | null;
  clip_memorization_gap: number | null;
  clip_step0_delta: number | null;
  clip_step_delta: number | null;
  clip_inter_prompt_sim: number | null;
  laion_aesthetic_mean: number | null;
  laion_aesthetic_min: number | null;
  v2_5_aesthetic_mean: number | null;
  v2_5_aesthetic_min: number | null;
}

export interface TrajectorySeries {
  slot: "A" | "B";
  run: TrainingRunSummary;
  datasetSummary: TrainingDatasetSummary;
  threshold: number;
  points: TrajectoryCheckpointPoint[];
}

export interface AestheticScorerAvailability {
  hasV25: boolean;
  hasLaion: boolean;
}

export interface AestheticBaselineLine {
  key: string;
  slot: "A" | "B" | "AB";
  label: string;
  value: number;
  scorer: AestheticScorer;
}

export interface AestheticBaselineResolution {
  baselines: AestheticBaselineLine[];
  disclaimer: string | null;
}

export interface ThresholdLine {
  key: string;
  label: string;
  value: number;
}

export interface TrajectoryAxisBounds {
  min: number;
  max: number;
}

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

export function formatAestheticScorerLabel(scorer: AestheticScorer): string {
  return scorer === "v2_5" ? "V2.5" : "LAION";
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

function buildMismatchDisclaimer(scorer: AestheticScorer, datasetModel: string | null | undefined): string {
  const plottedLabel = scorer === "v2_5" ? "Aesthetic V2.5" : "LAION";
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
    const mean = s.datasetSummary?.numbers?.score_means?.aesthetic;
    if (typeof mean !== "number" || !Number.isFinite(mean)) continue;
    const dsModel = s.datasetSummary?.numbers?.aesthetic_model ?? null;
    if ((scorer === "v2_5" && dsModel === "v2_5") || (scorer === "laion" && dsModel === "laion")) {
      rawBaselines.push({ slot: s.slot, value: mean });
    } else {
      const msg = buildMismatchDisclaimer(scorer, dsModel);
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
