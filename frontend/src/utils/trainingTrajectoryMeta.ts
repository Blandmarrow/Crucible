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
  {
    id: "style",
    label: "Style Centroid",
    shortLabel: "Style",
    axis: "left",
    color: "var(--clip-curve-style)",
    description: "Mean cosine similarity to training corpus centroid (style absorption)",
  },
  {
    id: "max_nn",
    label: "Max-NN",
    shortLabel: "Max-NN",
    axis: "left",
    color: "var(--clip-curve-max-nn)",
    description: "Maximum nearest-neighbor cosine to any training image (potential memorization indicator)",
  },
  {
    id: "mode_collapse",
    label: "Mode Collapse",
    shortLabel: "Collapse",
    axis: "left",
    color: "var(--clip-curve-collapse)",
    description: "Mean pairwise cosine across distinct prompts at the same step",
  },
  {
    id: "step0_delta",
    label: "Step-0 Drift",
    shortLabel: "Step-0",
    axis: "left",
    color: "var(--clip-curve-step0)",
    description: "Mean cosine distance from step 0 baseline samples",
  },
  {
    id: "step_delta",
    label: "Step Δ",
    shortLabel: "Step Δ",
    axis: "left",
    color: "var(--clip-curve-stepd)",
    description: "Mean cosine distance from the previous sampled checkpoint's samples",
  },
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
  /** Sorted checkpoint steps that carry samples (used to break curves over Sync-cleared gaps). */
  sampledSteps?: number[];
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

export function formatAestheticScorerLabel(scorer: AestheticScorer): string {
  return scorer === "v2_5" ? "V2.5" : "LAION";
}
