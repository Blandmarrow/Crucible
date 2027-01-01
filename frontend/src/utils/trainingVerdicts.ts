import type {
  CheckpointVerdict,
  TrainingCheckpoint,
  TrainingRunDetail,
  TrainingRunSummary,
} from "../types/training";
import { formatRunPace } from "./trainingDiff";

export interface CheckpointVerdictMeta {
  id: CheckpointVerdict;
  label: string;
  tone: "good" | "info" | "orange" | "bad";
  description: string;
}

export const CHECKPOINT_VERDICT_ORDER: readonly CheckpointVerdict[] = [
  "sweet_spot",
  "underfit",
  "overcooked",
  "artifacted",
];

export const CHECKPOINT_VERDICT_META: Record<CheckpointVerdict, CheckpointVerdictMeta> = {
  sweet_spot: {
    id: "sweet_spot",
    label: "Sweet spot",
    tone: "good",
    description: "Best balance of style and generalization",
  },
  underfit: {
    id: "underfit",
    label: "Underfit",
    tone: "info",
    description: "Concept not yet absorbed",
  },
  overcooked: {
    id: "overcooked",
    label: "Overcooked",
    tone: "orange",
    description: "Rigid, oversaturated, or losing prompt flexibility",
  },
  artifacted: {
    id: "artifacted",
    label: "Artifacted",
    tone: "bad",
    description: "Visual artifacts, noise, or distortion",
  },
};

export function getVerdictLabel(verdict: CheckpointVerdict | null | undefined): string | null {
  return verdict && verdict in CHECKPOINT_VERDICT_META
    ? CHECKPOINT_VERDICT_META[verdict].label
    : null;
}

export interface SweetSpotSummary {
  sweet_spot_steps: number[];
  best_checkpoint_step: number | null;
}

/** Derive sorted unique `sweet_spot_steps` and earliest `best_checkpoint_step`. */
export function computeSweetSpotSummary(
  checkpoints: ReadonlyArray<Pick<TrainingCheckpoint, "step" | "verdict">>,
): SweetSpotSummary {
  const seen = new Set<number>();
  for (const ck of checkpoints) {
    if (ck.verdict === "sweet_spot" && Number.isFinite(ck.step)) {
      seen.add(ck.step);
    }
  }
  const sweet_spot_steps = [...seen].sort((a, b) => a - b);
  return {
    sweet_spot_steps,
    best_checkpoint_step: sweet_spot_steps[0] ?? null,
  };
}

/** Synchronously patch a checkpoint's verdict and run sweet-spot summary in a cached detail. */
export function patchCheckpointVerdictInDetail(
  detail: TrainingRunDetail | undefined,
  checkpointId: string,
  verdict: CheckpointVerdict | null,
): TrainingRunDetail | undefined {
  if (!detail) return detail;
  const checkpoints = detail.checkpoints.map((ck) =>
    ck.id === checkpointId ? { ...ck, verdict } : ck,
  );
  const summary = computeSweetSpotSummary(checkpoints);
  return {
    ...detail,
    ...summary,
    checkpoints,
  };
}

/** Synchronously patch a run's `sweet_spot_steps` & `best_checkpoint_step` in the list cache. */
export function patchRunSweetSpotInList(
  list: TrainingRunSummary[] | undefined,
  runId: string,
  summary: SweetSpotSummary,
): TrainingRunSummary[] | undefined {
  if (!list) return list;
  return list.map((run) =>
    run.id === runId
      ? {
          ...run,
          sweet_spot_steps: summary.sweet_spot_steps,
          best_checkpoint_step: summary.best_checkpoint_step,
        }
      : run,
  );
}

function asPositiveNumber(value: unknown): number | null {
  if (typeof value === "number" && Number.isFinite(value) && value > 0) return value;
  if (typeof value === "string") {
    const trimmed = value.trim();
    if (!trimmed) return null;
    const parsed = Number(trimmed);
    if (Number.isFinite(parsed) && parsed > 0) return parsed;
  }
  return null;
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

/** Extract configured target training steps from `parsed_hyperparams_json`. */
export function resolveTargetSteps(
  run: Pick<TrainingRunSummary, "parsed_hyperparams_json">,
): number | null {
  const hp = asRecord(run.parsed_hyperparams_json);
  if (!hp) return null;
  const train = asRecord(hp.train);
  const trainArgs = asRecord(hp.train_arguments);
  const candidates: unknown[] = [
    train?.steps,
    train?.max_train_steps,
    hp.steps,
    hp.max_train_steps,
    trainArgs?.max_train_steps,
  ];
  for (const candidate of candidates) {
    const n = asPositiveNumber(candidate);
    if (n !== null) return Math.round(n);
  }
  return null;
}

/**
 * Read the server-computed current training step (`max(loss log last step, highest checkpoint step)`).
 */
export function resolveCurrentStep(
  run: Pick<TrainingRunSummary, "current_step">,
): number | null {
  const step = run.current_step;
  return typeof step === "number" && Number.isFinite(step) && step >= 0 ? step : null;
}

export interface RunProgressInfo {
  currentStep: number | null;
  targetSteps: number | null;
  percent: number | null;
  remainingSteps: number | null;
  secPerStep: number | null;
  elapsedSec: number | null;
  paceLabel: string | null;
  elapsedLabel: string | null;
  etaLabel: string | null;
  hasBar: boolean;
  hasTelemetry: boolean;
}

/**
 * Compute progress bar and pace/elapsed/ETA labels for a training run.
 * ETA is strictly `null` whenever `run.status !== "running"`.
 */
export function computeRunProgress(run: TrainingRunSummary): RunProgressInfo {
  const currentStep = resolveCurrentStep(run);
  const targetSteps = resolveTargetSteps(run);
  const hasBar = currentStep !== null && targetSteps !== null && targetSteps > 0;
  const percent = hasBar
    ? Math.max(0, Math.min(100, (currentStep / targetSteps) * 100))
    : null;
  const remainingSteps = hasBar ? Math.max(0, targetSteps - currentStep) : null;

  const summary = run.loss_summary_json;
  const recent = summary?.sec_per_step_recent;
  const median = summary?.sec_per_step_median;
  const secPerStep =
    typeof recent === "number" && Number.isFinite(recent) && recent > 0
      ? recent
      : typeof median === "number" && Number.isFinite(median) && median > 0
        ? median
        : null;
  const elapsedSec =
    typeof summary?.elapsed_sec === "number" &&
    Number.isFinite(summary.elapsed_sec) &&
    summary.elapsed_sec >= 0
      ? summary.elapsed_sec
      : null;

  const etaRemaining = run.status === "running" ? remainingSteps : null;
  const { paceLabel, elapsedLabel, etaLabel } = formatRunPace(
    secPerStep,
    elapsedSec,
    etaRemaining,
  );

  return {
    currentStep,
    targetSteps,
    percent,
    remainingSteps,
    secPerStep,
    elapsedSec,
    paceLabel,
    elapsedLabel,
    etaLabel: run.status === "running" ? etaLabel : null,
    hasBar,
    hasTelemetry:
      hasBar || paceLabel !== null || elapsedLabel !== null || etaLabel !== null,
  };
}
