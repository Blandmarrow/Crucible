import type { TrainingCheckpoint, TrainingSample } from "../types/training";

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

export interface StepPromptGroupItem {
  step: number;
  sample: TrainingSample;
}

export interface StepPromptGroup {
  promptIndex: number;
  promptText: string;
  seed: number | null;
  items: StepPromptGroupItem[];
}

export interface ZoomSampleItem {
  key: string;
  sample: TrainingSample;
  checkpoint: TrainingCheckpoint | null;
  label: string;
  badge?: string;
  pairedSample?: TrainingSample | null;
  pairedBadge?: string;
}

export interface BuildZoomSampleItemsOpts {
  mode: "compare" | "steps";
  runAName?: string | null;
  runBName?: string | null;
  ckA?: TrainingCheckpoint | null;
  ckB?: TrainingCheckpoint | null;
  comparisonRows?: PromptComparisonRow[];
  stepRunName?: string | null;
  stepCheckpoints?: TrainingCheckpoint[];
  stepGroups?: StepPromptGroup[];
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

/**
 * Group samples across checkpoints by `prompt_index` for step-progression view,
 * applying optional flagged-only and case-insensitive prompt search filters.
 */
export function buildStepPromptGroups(
  checkpoints: TrainingCheckpoint[],
  flaggedOnly: boolean,
  searchLower: string,
): StepPromptGroup[] {
  const map = new Map<number, StepPromptGroup>();
  for (const ck of checkpoints) {
    for (const sample of ck.samples) {
      if (flaggedOnly && !sample.nn_flagged) continue;
      const entry = map.get(sample.prompt_index) ?? {
        promptIndex: sample.prompt_index,
        promptText: sample.prompt_text,
        seed: sample.seed,
        items: [],
      };
      if (!entry.promptText && sample.prompt_text) entry.promptText = sample.prompt_text;
      if (entry.seed == null && sample.seed != null) entry.seed = sample.seed;
      entry.items.push({ step: ck.step, sample });
      map.set(sample.prompt_index, entry);
    }
  }
  return [...map.values()]
    .sort((a, b) => a.promptIndex - b.promptIndex)
    .filter(
      (g) =>
        !searchLower ||
        `${g.promptText} prompt #${g.promptIndex}`.toLowerCase().includes(searchLower),
    );
}

/**
 * Build ordered zoom-modal items for Compare A vs B (with paired-sample peek
 * metadata) or Step progression mode.
 */
export function buildZoomSampleItems(opts: BuildZoomSampleItemsOpts): ZoomSampleItem[] {
  const items: ZoomSampleItem[] = [];
  if (opts.mode === "compare") {
    const nameA = opts.runAName || "Run A";
    const nameB = opts.runBName || "Run B";
    const ckA = opts.ckA ?? null;
    const ckB = opts.ckB ?? null;
    for (const row of opts.comparisonRows ?? []) {
      if (row.sampleA) {
        items.push({
          key: `A:${row.sampleA.id}`,
          sample: row.sampleA,
          checkpoint: ckA,
          label: `A · ${nameA} @${row.sampleA.step} — #${row.sampleA.prompt_index}`,
          badge: `A @${row.sampleA.step}`,
          pairedSample: row.sampleB,
          pairedBadge: row.sampleB ? `B @${row.sampleB.step}` : undefined,
        });
      }
      if (row.sampleB) {
        items.push({
          key: `B:${row.sampleB.id}`,
          sample: row.sampleB,
          checkpoint: ckB,
          label: `B · ${nameB} @${row.sampleB.step} — #${row.sampleB.prompt_index}`,
          badge: `B @${row.sampleB.step}`,
          pairedSample: row.sampleA,
          pairedBadge: row.sampleA ? `A @${row.sampleA.step}` : undefined,
        });
      }
    }
  } else {
    const runName = opts.stepRunName || "Run";
    const ckById = new Map((opts.stepCheckpoints ?? []).map((ck) => [ck.id, ck]));
    for (const g of opts.stepGroups ?? []) {
      for (const { sample } of g.items) {
        items.push({
          key: `step:${sample.id}`,
          sample,
          checkpoint: ckById.get(sample.checkpoint_id) ?? null,
          label: `${runName} @${sample.step} — #${sample.prompt_index}`,
          badge: `@${sample.step}`,
        });
      }
    }
  }
  return items;
}
