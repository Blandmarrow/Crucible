import type {
  TrainerId,
  TrainingCheckpoint,
  TrainingDatasetSummary,
  TrainingLossPoint,
} from "../types/training";

export type LossXAxisMode = "steps" | "epochs" | "samples";
export type EpochSource = "logged" | "computed" | "none";

export const LOSS_X_AXIS_OPTIONS: ReadonlyArray<{ value: LossXAxisMode; label: string }> = [
  { value: "steps", label: "Steps" },
  { value: "epochs", label: "Epochs" },
  { value: "samples", label: "Samples" },
];

export interface EpochKnot {
  step: number;
  epoch: number;
}

export interface LossXAxisMeta {
  samplesPerStep: number | null;
  datasetImageCount: number | null;
  imagesPerEpoch: number | null;
  multiDataset: boolean;
  hasLoggedEpochs: boolean;
  epochSource: EpochSource;
  epochKnots: ReadonlyArray<EpochKnot>;
}

export interface XAxisModeStatus {
  available: boolean;
  reason: string | null;
}

export type XAxisAvailability = Record<LossXAxisMode, XAxisModeStatus>;

export interface XAxisSeriesInput {
  points: ReadonlyArray<TrainingLossPoint>;
  hyperparams: Record<string, unknown> | null | undefined;
  datasetSummary: TrainingDatasetSummary | null | undefined;
  trainer?: TrainerId;
}

function asRecord(val: unknown): Record<string, unknown> | null {
  return val != null && typeof val === "object" && !Array.isArray(val)
    ? (val as Record<string, unknown>)
    : null;
}

function asPositiveFinite(val: unknown): number | null {
  if (typeof val === "number" && Number.isFinite(val) && val > 0) return val;
  if (typeof val === "string" && val.trim() !== "") {
    const n = Number(val);
    if (Number.isFinite(n) && n > 0) return n;
  }
  return null;
}

function trimZeros(text: string): string {
  return text.includes(".") ? text.replace(/\.?0+$/, "") : text;
}

export function resolveSamplesPerStep(
  hp: Record<string, unknown> | null | undefined,
  trainer?: TrainerId,
): number | null {
  if (!hp) return null;
  const train = asRecord(hp.train);
  const batchSize = asPositiveFinite(
    train?.batch_size ?? hp.batch_size ?? hp.train_batch_size ?? train?.train_batch_size,
  );
  if (batchSize === null) return null;
  const gradAccum =
    trainer === "aitoolkit"
      ? (asPositiveFinite(train?.gradient_accumulation ?? hp.gradient_accumulation) ?? 1)
      : (asPositiveFinite(
          train?.gradient_accumulation ??
            train?.gradient_accumulation_steps ??
            hp.gradient_accumulation ??
            hp.gradient_accumulation_steps,
        ) ?? 1);
  return batchSize * gradAccum;
}

export function resolveDatasetImageCount(
  summary: TrainingDatasetSummary | null | undefined,
): number | null {
  const nums = summary?.numbers;
  return nums
    ? (asPositiveFinite(nums.export_image_count) ?? asPositiveFinite(nums.image_count))
    : null;
}

function buildEpochKnots(points: ReadonlyArray<TrainingLossPoint>): EpochKnot[] {
  const withEpoch = points
    .filter((p) => typeof p.epoch === "number" && Number.isFinite(p.epoch))
    .sort((a, b) => a.step - b.step);
  if (!withEpoch.length) return [];

  const knots: EpochKnot[] = [];
  for (const pt of withEpoch) {
    const prev = knots[knots.length - 1];
    if (!prev || pt.epoch !== prev.epoch) {
      knots.push({ step: pt.step, epoch: pt.epoch as number });
    }
  }
  if (knots.length === 1) return points.length === 1 ? knots : [];
  for (let i = 1; i < knots.length; i += 1) {
    if (knots[i].step <= knots[i - 1].step || knots[i].epoch <= knots[i - 1].epoch) return [];
  }
  return knots;
}

function resolveKnotEpoch(step: number, knots: ReadonlyArray<EpochKnot>): number | null {
  if (!knots.length) return null;
  if (knots.length === 1) return knots[0].epoch;
  if (step <= knots[0].step) {
    if (step === knots[0].step) return knots[0].epoch;
    const slope = (knots[1].epoch - knots[0].epoch) / (knots[1].step - knots[0].step);
    return knots[0].epoch + (step - knots[0].step) * slope;
  }
  const last = knots[knots.length - 1];
  const prev = knots[knots.length - 2];
  if (step >= last.step) {
    if (step === last.step) return last.epoch;
    const slope = (last.epoch - prev.epoch) / (last.step - prev.step);
    return last.epoch + (step - last.step) * slope;
  }
  for (let i = 0; i < knots.length - 1; i += 1) {
    const a = knots[i];
    const b = knots[i + 1];
    if (step >= a.step && step <= b.step) {
      return a.epoch + ((step - a.step) / (b.step - a.step)) * (b.epoch - a.epoch);
    }
  }
  return null;
}

function resolveImagesPerEpoch(
  hp: Record<string, unknown> | null | undefined,
  datasetImageCount: number | null,
  trainer?: TrainerId,
): { imagesPerEpoch: number | null; multiDataset: boolean } {
  const rawDatasets = Array.isArray(hp?.datasets) ? hp.datasets : null;
  const multiDataset = rawDatasets !== null && rawDatasets.length > 1;
  if (multiDataset || datasetImageCount === null) {
    return { imagesPerEpoch: null, multiDataset };
  }
  const ds0 = rawDatasets && rawDatasets.length > 0 ? asRecord(rawDatasets[0]) : null;
  const numRepeats = asPositiveFinite(ds0?.num_repeats ?? hp?.num_repeats) ?? 1;
  const rawRes = ds0?.resolution ?? hp?.resolution;
  let resCount = 1;
  if (trainer === "aitoolkit" && Array.isArray(rawRes)) {
    const distinct = new Set(
      rawRes.map(asPositiveFinite).filter((n): n is number => n !== null),
    );
    if (distinct.size > 0) resCount = distinct.size;
  }
  return { imagesPerEpoch: datasetImageCount * numRepeats * resCount, multiDataset: false };
}

export function buildXAxisMeta(input: XAxisSeriesInput): LossXAxisMeta {
  const samplesPerStep = resolveSamplesPerStep(input.hyperparams, input.trainer);
  const datasetImageCount = resolveDatasetImageCount(input.datasetSummary);
  const { imagesPerEpoch, multiDataset } = resolveImagesPerEpoch(
    input.hyperparams,
    datasetImageCount,
    input.trainer,
  );
  const epochKnots = buildEpochKnots(input.points);
  const epochSource: EpochSource =
    epochKnots.length > 0
      ? "logged"
      : samplesPerStep !== null && imagesPerEpoch !== null
        ? "computed"
        : "none";
  return {
    samplesPerStep,
    datasetImageCount,
    imagesPerEpoch,
    multiDataset,
    hasLoggedEpochs: epochSource === "logged",
    epochSource,
    epochKnots,
  };
}

export function resolveXValue(
  step: number,
  _epoch: number | null | undefined,
  mode: LossXAxisMode,
  meta: LossXAxisMeta,
): number | null {
  if (mode === "steps") return step;
  if (mode === "samples") return meta.samplesPerStep != null ? step * meta.samplesPerStep : null;
  if (meta.epochSource === "logged") return resolveKnotEpoch(step, meta.epochKnots);
  if (
    meta.epochSource === "computed" &&
    meta.samplesPerStep != null &&
    meta.imagesPerEpoch != null
  ) {
    return (step * meta.samplesPerStep) / meta.imagesPerEpoch;
  }
  return null;
}

export function resolveCheckpointX(
  ck: Pick<TrainingCheckpoint, "step" | "epoch">,
  _points: TrainingLossPoint[],
  mode: LossXAxisMode,
  meta: LossXAxisMeta,
): number | null {
  return resolveXValue(ck.step, ck.epoch, mode, meta);
}

export function getXAxisAvailability(
  series: ReadonlyArray<XAxisSeriesInput>,
): XAxisAvailability {
  if (!series.length) {
    return {
      steps: { available: true, reason: null },
      epochs: { available: false, reason: "No plotted loss series" },
      samples: { available: false, reason: "No plotted loss series" },
    };
  }
  const metas = series.map(buildXAxisMeta);
  const suffix = series.length > 1 ? " for all plotted runs" : "";
  const missingBatch = metas.some((m) => m.samplesPerStep === null);
  const missingEpochs = metas.some((m) => m.epochSource === "none");
  const blockedByMultiDataset = metas.some(
    (m) => m.epochSource === "none" && m.multiDataset,
  );
  const missingOnlyImages =
    missingEpochs &&
    !blockedByMultiDataset &&
    metas.every((m) => m.epochSource !== "none" || m.samplesPerStep !== null);

  let epochsReason: string | null = null;
  if (missingEpochs) {
    epochsReason = blockedByMultiDataset
      ? `Epochs unavailable for multi-dataset runs without logged epochs${suffix}`
      : missingOnlyImages
        ? `Requires dataset image count (or logged epoch values)${suffix}`
        : `Requires logged epoch values or batch size + dataset image count${suffix}`;
  }
  return {
    steps: { available: true, reason: null },
    samples: missingBatch
      ? { available: false, reason: `Requires batch size in hyperparameters${suffix}` }
      : { available: true, reason: null },
    epochs: epochsReason
      ? { available: false, reason: epochsReason }
      : { available: true, reason: null },
  };
}

function decimalsForStep(step: number): number {
  if (!Number.isFinite(step) || step <= 0 || step >= 1) return 0;
  return Math.min(6, Math.max(0, Math.ceil(-Math.log10(step) - 1e-9)));
}

export function formatXAxisValue(
  val: number,
  mode: LossXAxisMode,
  step?: number,
): string {
  if (!Number.isFinite(val)) return "—";
  const abs = Math.abs(val);
  const hasStep = step != null && Number.isFinite(step) && step > 0;
  if (mode === "steps") {
    if (abs >= 100_000 && (!hasStep || step >= 100)) {
      const d = hasStep ? Math.min(3, Math.max(1, decimalsForStep(step / 1000))) : 1;
      return `${trimZeros((val / 1000).toFixed(d))}k`;
    }
    if (hasStep && step < 1) {
      return trimZeros(val.toFixed(decimalsForStep(step)));
    }
    return String(Math.round(val));
  }
  if (mode === "samples") {
    if (abs >= 1_000_000) {
      if (!hasStep) return `${trimZeros((val / 1_000_000).toFixed(1))}M`;
      const d = decimalsForStep(step / 1_000_000);
      if (d <= 3) return `${trimZeros((val / 1_000_000).toFixed(d))}M`;
    }
    if (abs >= 10_000) {
      if (!hasStep) return `${trimZeros((val / 1000).toFixed(1))}k`;
      const d = decimalsForStep(step / 1000);
      if (d <= 2) return `${trimZeros((val / 1000).toFixed(d))}k`;
      return Math.round(val).toLocaleString();
    }
    if (hasStep && step < 1) {
      return trimZeros(val.toFixed(decimalsForStep(step)));
    }
    return Math.round(val).toLocaleString();
  }
  if (hasStep) {
    return trimZeros(val.toFixed(decimalsForStep(step)));
  }
  if (abs >= 100) return String(Math.round(val));
  return abs >= 10 ? trimZeros(val.toFixed(1)) : trimZeros(val.toFixed(2));
}

export function formatReadoutX(
  x: number,
  step: number,
  mode: LossXAxisMode,
  approx = false,
): string {
  if (mode === "steps") return `step ${step}`;
  if (mode === "epochs") {
    return `${approx ? "approx. " : ""}epoch ${formatXAxisValue(x, "epochs")} (step ${step})`;
  }
  return `${formatXAxisValue(x, "samples")} samples (step ${step})`;
}
