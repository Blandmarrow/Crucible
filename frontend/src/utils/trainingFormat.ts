import type {
  TrainingCheckpoint,
  TrainingDatasetSummary,
  TrainingRunStatus,
  TrainingSample,
} from "../types/training";
export {
  formatLossSource,
  formatSyncTimestamp,
  getRunMaxCosine,
} from "./trainingSummary";

export type TrainingBadgeTone = "good" | "info" | "warn" | "bad" | "solid";

export interface TrainingStatusMeta {
  label: string;
  tone: TrainingBadgeTone;
}

export const TRAINING_STATUS_META: Record<TrainingRunStatus, TrainingStatusMeta> = {
  running: { label: "Running", tone: "info" },
  completed: { label: "Completed", tone: "good" },
  stopped: { label: "Stopped", tone: "warn" },
  failed: { label: "Failed", tone: "bad" },
  notes_only: { label: "Notes only", tone: "solid" },
};

export function getTrainingStatusMeta(status: string): TrainingStatusMeta {
  if (Object.prototype.hasOwnProperty.call(TRAINING_STATUS_META, status)) {
    return TRAINING_STATUS_META[status as TrainingRunStatus];
  }
  return { label: status || "Unknown", tone: "solid" };
}

export const ATTRIBUTE_MIX_COLORS = [
  "var(--info)",
  "var(--warn)",
  "var(--accent)",
  "var(--orange)",
  "var(--accent-2)",
] as const;

export interface AttributeMixSegment {
  value: string;
  count: number;
  percent: number;
  color: string;
}

export interface AttributeMixSummary {
  axisKey: string;
  axisCount: number;
  total: number;
  segments: AttributeMixSegment[];
}

export interface StepRegexMatch {
  filename: string;
  step: number | null;
}

export interface StepRegexPreviewResult {
  valid: boolean;
  error?: string;
  matches: StepRegexMatch[];
}

export interface PromptComparisonRow {
  promptIndex: number;
  promptText: string;
  promptTextA: string;
  promptTextB: string;
  seed: number | null;
  seedA: number | null;
  seedB: number | null;
  promptsDiffer: boolean;
  sampleA: TrainingSample | null;
  sampleB: TrainingSample | null;
}

function asRecord(val: unknown): Record<string, unknown> | null {
  return val != null && typeof val === "object" && !Array.isArray(val)
    ? (val as Record<string, unknown>)
    : null;
}

function asFiniteNumber(val: unknown): number | null {
  if (typeof val === "number" && Number.isFinite(val)) return val;
  if (typeof val === "string" && val.trim() !== "") {
    const n = Number(val);
    if (Number.isFinite(n)) return n;
  }
  return null;
}

function formatLr(raw: unknown): string | null {
  const n = asFiniteNumber(raw);
  if (n !== null && n > 0) {
    if (n < 0.01) {
      return n.toExponential(2).replace(/\.?0+e/, "e");
    }
    return String(Number(n.toPrecision(3)));
  }
  if (typeof raw === "string" && raw.trim()) return raw.trim();
  return null;
}

function formatResolution(raw: unknown): string | null {
  if (Array.isArray(raw)) {
    const nums = raw
      .map(asFiniteNumber)
      .filter((n): n is number => n !== null && n > 0);
    if (nums.length === 0) return null;
    if (nums.length === 1) return `${nums[0]}px`;
    const unique = [...new Set(nums)].sort((a, b) => a - b);
    if (unique.length === 1) return `${unique[0]}px`;
    if (unique.length === 2) return `${unique[0]}/${unique[1]}px`;
    return `${unique[0]}–${unique[unique.length - 1]}px`;
  }
  const single = asFiniteNumber(raw);
  if (single !== null && single > 0) return `${single}px`;
  if (typeof raw === "string" && raw.trim()) return raw.trim();
  return null;
}

/**
 * Format concise, readable hyperparameter chips from `parsed_hyperparams_json`.
 * Handles both AI-Toolkit nested maps (`network`, `train`, `datasets[0]`) and
 * flat generic/manual hyperparameter keys.
 */
export function formatHyperparamsChips(
  hp: Record<string, unknown> | null | undefined,
): string[] {
  if (!hp) return [];
  const chips: string[] = [];

  const network = asRecord(hp.network);
  const train = asRecord(hp.train);
  const firstDataset = Array.isArray(hp.datasets) ? asRecord(hp.datasets[0]) : null;

  const rank = asFiniteNumber(
    network?.linear ?? hp.linear ?? hp.rank ?? hp.network_dim ?? hp.lora_rank,
  );
  const alpha = asFiniteNumber(
    network?.linear_alpha ??
      hp.linear_alpha ??
      hp.alpha ??
      hp.network_alpha ??
      hp.lora_alpha,
  );
  if (rank !== null) {
    chips.push(alpha !== null ? `r${rank} / α${alpha}` : `r${rank}`);
  }

  const lr = formatLr(train?.lr ?? hp.lr ?? hp.learning_rate);
  if (lr) {
    chips.push(`lr ${lr}`);
  }

  const optimizerRaw = train?.optimizer ?? hp.optimizer ?? hp.optimizer_type;
  if (typeof optimizerRaw === "string" && optimizerRaw.trim()) {
    chips.push(optimizerRaw.trim());
  }

  const steps = asFiniteNumber(train?.steps ?? hp.steps ?? hp.max_train_steps);
  if (steps !== null && steps > 0) {
    chips.push(`${Math.round(steps).toLocaleString()} steps`);
  }

  const resolution = formatResolution(firstDataset?.resolution ?? hp.resolution);
  if (resolution) {
    chips.push(resolution);
  }

  return chips;
}

/**
 * Extract primary axis value percentages from `dataset_summary_json.tags.attributes`.
 * Returns `null` whenever `axis_count === 0` or no attributes exist (0-axis silence).
 */
export function extractAttributeMix(
  summary: TrainingDatasetSummary | null | undefined,
  preferredAxis?: string,
): AttributeMixSummary | null {
  const tags = summary?.tags;
  if (!tags) return null;
  const axisCount = tags.axis_count ?? 0;
  if (axisCount <= 0) return null;

  const attributes = tags.attributes;
  if (!attributes || typeof attributes !== "object") return null;

  const entries: { axisKey: string; total: number; counts: [string, number][] }[] = [];
  for (const [axisKey, rawMap] of Object.entries(attributes)) {
    if (!rawMap || typeof rawMap !== "object") continue;
    const counts: [string, number][] = [];
    let total = 0;
    for (const [valKey, rawCnt] of Object.entries(rawMap)) {
      const cnt = typeof rawCnt === "number" && Number.isFinite(rawCnt) ? rawCnt : 0;
      if (cnt > 0) {
        counts.push([valKey, cnt]);
        total += cnt;
      }
    }
    if (total > 0) {
      entries.push({ axisKey, total, counts });
    }
  }
  if (entries.length === 0) return null;

  let chosen = preferredAxis
    ? entries.find((e) => e.axisKey === preferredAxis)
    : undefined;
  if (!chosen) {
    entries.sort((a, b) => b.total - a.total || a.axisKey.localeCompare(b.axisKey));
    chosen = entries[0];
  }

  chosen.counts.sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  const segments: AttributeMixSegment[] = chosen.counts.map(([value, count], idx) => ({
    value,
    count,
    percent: Math.round((count / chosen.total) * 1000) / 10,
    color: ATTRIBUTE_MIX_COLORS[idx % ATTRIBUTE_MIX_COLORS.length],
  }));

  return {
    axisKey: chosen.axisKey,
    axisCount,
    total: chosen.total,
    segments,
  };
}

const MAX_CLIENT_STEP_REGEX_LEN = 500;
const LEADING_INLINE_I_RE = /^\(\?i\)/;
const PYTHON_NAMED_GROUP_RE = /\(\?P<([A-Za-z_][A-Za-z0-9_]*)>/g;

/**
 * Safely preview a step-extraction regular expression against sample filenames.
 * Mirrors the backend's first-digit-capture rule and translates a leading Python
 * `(?i)` flag and `(?P<name>...)` named groups into JS RegExp syntax.
 */
export function testStepRegexOnFilenames(
  pattern: string,
  filenames: string[],
): StepRegexPreviewResult {
  const trimmed = pattern.trim();
  if (!trimmed) {
    return { valid: false, error: "Enter a step regular expression", matches: [] };
  }
  if (trimmed.length > MAX_CLIENT_STEP_REGEX_LEN) {
    return {
      valid: false,
      error: `Pattern exceeds ${MAX_CLIENT_STEP_REGEX_LEN} characters`,
      matches: [],
    };
  }

  let flags = "";
  let body = trimmed;
  if (LEADING_INLINE_I_RE.test(body)) {
    flags = "i";
    body = body.slice(4);
  }
  body = body.replace(PYTHON_NAMED_GROUP_RE, "(?<$1>");

  let re: RegExp;
  try {
    re = new RegExp(body, flags);
  } catch (err) {
    const message = err instanceof Error ? err.message : "Invalid regular expression";
    return { valid: false, error: message, matches: [] };
  }

  const matches: StepRegexMatch[] = filenames.map((filename) => {
    const m = re.exec(filename);
    if (!m) return { filename, step: null };
    let digits: string | null = null;
    for (let i = 1; i < m.length; i += 1) {
      if (m[i] != null && /^\d+$/.test(m[i])) {
        digits = m[i];
        break;
      }
    }
    if (digits === null && /^\d+$/.test(m[0])) {
      digits = m[0];
    }
    if (digits === null) return { filename, step: null };
    const parsed = Number(digits);
    const step = Number.isSafeInteger(parsed) && parsed >= 0 ? parsed : null;
    return { filename, step };
  });

  return { valid: true, matches };
}

/**
 * Align samples by `prompt_index` across two checkpoints for side-by-side
 * comparison, preserving prompt text and seed from whichever side has them.
 */
export function buildPromptComparisonRows(
  ckA: TrainingCheckpoint | null | undefined,
  ckB: TrainingCheckpoint | null | undefined,
): PromptComparisonRow[] {
  const mapA = new Map<number, TrainingSample>();
  const mapB = new Map<number, TrainingSample>();
  const indices = new Set<number>();

  for (const s of ckA?.samples ?? []) {
    mapA.set(s.prompt_index, s);
    indices.add(s.prompt_index);
  }
  for (const s of ckB?.samples ?? []) {
    mapB.set(s.prompt_index, s);
    indices.add(s.prompt_index);
  }

  return [...indices]
    .sort((a, b) => a - b)
    .map((promptIndex) => {
      const sampleA = mapA.get(promptIndex) ?? null;
      const sampleB = mapB.get(promptIndex) ?? null;
      const promptTextA = sampleA?.prompt_text ?? "";
      const promptTextB = sampleB?.prompt_text ?? "";
      const promptsDiffer = Boolean(sampleA && sampleB && promptTextA !== promptTextB);
      return {
        promptIndex,
        promptText: promptTextA || promptTextB,
        promptTextA,
        promptTextB,
        seed: sampleA?.seed ?? sampleB?.seed ?? null,
        seedA: sampleA?.seed ?? null,
        seedB: sampleB?.seed ?? null,
        promptsDiffer,
        sampleA,
        sampleB,
      };
    });
}

export function formatSampleMetaLine(s: TrainingSample, includeCosine = false): string {
  return [
    s.seed != null ? `seed ${s.seed}` : "no seed",
    s.width && s.height ? `${s.width}×${s.height}` : null,
    includeCosine ? (s.nn_cosine != null ? `cos ${s.nn_cosine.toFixed(3)}` : "unchecked") : null,
  ]
    .filter(Boolean)
    .join(" · ");
}
