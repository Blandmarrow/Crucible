import type {
  TrainingImportPreview,
  TrainingRunDetail,
  TrainingRunStatus,
  TrainingRunSummary,
  TrainingRunUpdate,
  TrainingSyncDiff,
} from "../types/training";

export type TrainingStatusFilter = "all" | TrainingRunStatus | "memorized" | "unchecked";
export type TrainingRunsViewMode = "cards" | "table";
export type TrainingCompareMode = "compare" | "steps";
export type ImportRunInitialTab = "aitoolkit" | "generic" | "notes";

export interface SyncNotice {
  runId: string;
  runName: string;
  diff: TrainingSyncDiff;
}

export interface ImportWarningsNotice {
  runId: string;
  runName: string;
  warnings: string[];
}

export interface RunDetailFetchState {
  isLoading: boolean;
  isError: boolean;
  error: unknown;
  refetch: () => void;
}

export interface MemorizationAlertSummary {
  flaggedRunCount: number;
  flaggedRunNames: string[];
  totalFlaggedSamples: number;
  topRunId: string;
  topRunName: string;
  topCulpritImageId: string | null;
  topCosine: number | null;
  threshold: number;
}

export const INITIAL_TRAINING_FILTERS = {
  search: "",
  modelFilter: "all",
  statusFilter: "all" as TrainingStatusFilter,
  promptSearch: "",
  flaggedOnly: false,
};

export const INITIAL_TRAINING_SELECTION = {
  compareAId: null as string | null,
  compareBId: null as string | null,
  stepRunId: null as string | null,
  stepA: null as number | null,
  stepB: null as number | null,
};

export const EXAMPLE_STEP_FILENAMES = [
  "sample_step_000500_00.png",
  "step-1000_prompt0.jpg",
  "001500__00_1710000000.png",
  "epoch_02_step2000.webp",
];

export const TRAINING_IMPORT_TABS: readonly [ImportRunInitialTab, string][] = [
  ["aitoolkit", "AI-Toolkit"],
  ["generic", "Generic Folder"],
  ["notes", "Notes-Only Run"],
];

/** Resolve `version_dirty` for an import given the chosen export, version, and sidecar. */
export function resolveImportVersionDirty(
  exportId: string,
  versionId: string,
  chosenExport: { version_id: string | null; version_dirty: boolean | null } | null,
  sidecar: { export_id: string | null; version_id: string | null; version_dirty: boolean | null } | null | undefined,
): boolean | null {
  if (!exportId) return null;
  if (chosenExport) {
    return (versionId || null) === (chosenExport.version_id ?? null)
      ? chosenExport.version_dirty
      : null;
  }
  if (sidecar && sidecar.export_id === exportId && (versionId || null) === (sidecar.version_id ?? null)) {
    return sidecar.version_dirty;
  }
  return null;
}

/** Human-readable label for `loss_summary_json.source`. */
export function formatLossSource(source: string | null | undefined): string {
  if (!source) return "—";
  if (source === "aitoolkit_db") return "loss_log.db";
  if (source === "csv") return "CSV";
  return source;
}

export interface EditRunFormValues {
  name: string;
  status: TrainingRunStatus;
  parentRunId: string;
  exportId: string;
  versionId: string;
  baseModel: string;
  baseModelArch: string;
}

/** Synchronously update a run's summary in the cached runs list (and child `parent_run_name` on rename). */
export function patchRunSummaryInList(
  list: TrainingRunSummary[] | undefined,
  updated: TrainingRunSummary,
  prependIfMissing = false,
): TrainingRunSummary[] | undefined {
  if (!list) return prependIfMissing ? [stripDetailFields(updated)] : list;
  const prev = list.find((r) => r.id === updated.id);
  const nextSummary = stripDetailFields(updated);
  if (!prev) {
    return prependIfMissing ? [nextSummary, ...list] : list;
  }
  const renamed = prev.name !== updated.name;
  return list.map((r) => {
    if (r.id === updated.id) return nextSummary;
    if (renamed && r.parent_run_id === updated.id) {
      return { ...r, parent_run_name: updated.name };
    }
    return r;
  });
}

function stripDetailFields(updated: TrainingRunSummary): TrainingRunSummary {
  const copy = { ...updated } as Record<string, unknown>;
  delete copy.raw_config_text;
  delete copy.checkpoints;
  delete copy.warnings;
  return copy as unknown as TrainingRunSummary;
}

/** Diff EditRunModal draft against its mount-time initial snapshot to produce a minimal PATCH body. */
export function buildTrainingRunUpdatePatch(
  initial: EditRunFormValues,
  draft: EditRunFormValues,
  chosenExport: { version_id: string | null; version_dirty: boolean | null } | null,
): TrainingRunUpdate {
  const patch: TrainingRunUpdate = {};
  const nextName = draft.name.trim();
  if (nextName !== initial.name.trim()) patch.name = nextName;
  if (draft.status !== initial.status) patch.status = draft.status;
  if (draft.parentRunId !== initial.parentRunId) patch.parent_run_id = draft.parentRunId || null;
  const exportChanged = draft.exportId !== initial.exportId;
  const versionChanged = draft.versionId !== initial.versionId;
  if (exportChanged) patch.export_id = draft.exportId || null;
  if (versionChanged) patch.version_id = draft.versionId || null;
  if (exportChanged || versionChanged) {
    patch.version_dirty =
      chosenExport && (draft.versionId || null) === (chosenExport.version_id ?? null)
        ? chosenExport.version_dirty
        : null;
  }
  const nextBaseModel = draft.baseModel.trim();
  if (nextBaseModel !== initial.baseModel.trim()) patch.base_model = nextBaseModel || null;
  const nextArch = draft.baseModelArch.trim();
  if (nextArch !== initial.baseModelArch.trim()) patch.base_model_arch = nextArch || null;
  return patch;
}

/** Collect up to `max` deduplicated sample filenames (matched + unmatched) for the step-regex tester. */
export function extractPreviewFilenames(
  preview: Pick<TrainingImportPreview, "checkpoints" | "unmatched_sample_filenames">,
  max = 6,
): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  const push = (name: string) => {
    if (!name || seen.has(name) || out.length >= max) return;
    seen.add(name);
    out.push(name);
  };
  for (const ck of preview.checkpoints) {
    for (const s of ck.samples) {
      push(s.source_filename);
      if (out.length >= max) return out;
    }
  }
  for (const name of preview.unmatched_sample_filenames ?? []) {
    push(name);
    if (out.length >= max) return out;
  }
  return out;
}

/** Synchronously update one checkpoint's saved `notes` inside a cached `TrainingRunDetail`. */
export function patchCheckpointNotesInDetail(
  detail: TrainingRunDetail | undefined,
  checkpointId: string,
  notes: string,
): TrainingRunDetail | undefined {
  if (!detail) return detail;
  return {
    ...detail,
    checkpoints: detail.checkpoints.map((ck) =>
      ck.id === checkpointId ? { ...ck, notes } : ck,
    ),
  };
}

/** Return the highest CLIP nearest-neighbor cosine across a run's samples, or `null`. */
export function getRunMaxCosine(
  run: TrainingRunSummary,
  detail?: TrainingRunDetail | null,
): number | null {
  const source =
    detail && detail.id === run.id
      ? detail
      : "checkpoints" in run
        ? (run as TrainingRunDetail)
        : null;
  if (!source?.checkpoints?.length) return null;

  let maxCosine: number | null = null;
  for (const ck of source.checkpoints) {
    for (const sample of ck.samples) {
      if (sample.nn_cosine != null && Number.isFinite(sample.nn_cosine)) {
        if (maxCosine === null || sample.nn_cosine > maxCosine) {
          maxCosine = sample.nn_cosine;
        }
      }
    }
  }
  return maxCosine;
}

/** Format an ISO UTC timestamp as a concise local string (`—` when null/invalid). */
export function formatSyncTimestamp(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "—";
  const now = new Date();
  const sameYear = d.getFullYear() === now.getFullYear();
  return d.toLocaleString(undefined, {
    ...(sameYear ? {} : { year: "numeric" }),
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export const runModelLabel = (run: TrainingRunSummary): string =>
  run.base_model_arch || run.base_model || "";

export function runFinalLoss(run: TrainingRunSummary): number | null {
  const val = run.loss_summary_json?.final_loss ?? run.loss_curve_json?.at(-1)?.loss;
  return val != null && Number.isFinite(val) ? val : null;
}

export function matchesTrainingRunQuery(r: TrainingRunSummary, q: string): boolean {
  if (!q) return true;
  return [r.name, r.version_name, r.notes, r.base_model, r.base_model_arch, r.parent_run_name, r.trainer]
    .filter(Boolean)
    .join(" ")
    .toLowerCase()
    .includes(q);
}

/** True when a run has samples that still need a CLIP memorization check. */
export function runNeedsClipCheck(run: TrainingRunSummary): boolean {
  if (run.sample_count <= 0) return false;
  return (
    run.memorization_checked_at == null ||
    run.unchecked_sample_count > 0 ||
    run.memorization_corpus_embedded === 0
  );
}

/** Pick the active step for a run detail, falling back to the latest sampled step. */
export function resolveRunStep(
  detail: TrainingRunDetail | null,
  preferred: number | null,
): number | null {
  const cks = detail?.checkpoints ?? [];
  if (cks.length === 0) return null;
  if (preferred != null && cks.some((c) => c.step === preferred)) return preferred;
  const withSamples = cks.filter((c) => c.samples.length > 0);
  const pool = withSamples.length > 0 ? withSamples : cks;
  return pool.reduce((best, c) => (c.step > best.step ? c : best), pool[0]).step;
}

/** Format the Sync completion toast, respecting loss-only updates and warnings. */
export function formatSyncToast(runName: string, diff: TrainingSyncDiff): string {
  const parts = [
    diff.checkpoints_added > 0 && `+${diff.checkpoints_added} ckpt`,
    diff.checkpoints_updated > 0 && `${diff.checkpoints_updated} updated ckpt`,
    diff.samples_added > 0 && `+${diff.samples_added} samples`,
    diff.samples_updated > 0 && `${diff.samples_updated} updated samples`,
    diff.loss_updated &&
      (diff.loss_steps_total != null
        ? `loss log at ${diff.loss_steps_total.toLocaleString()} steps`
        : "loss log updated"),
  ].filter(Boolean);
  const warnCount = diff.warnings?.length ?? 0;
  const warnSuffix =
    warnCount > 0 ? ` (${warnCount} ${warnCount === 1 ? "warning" : "warnings"})` : "";

  if (parts.length > 0) {
    return `Synced "${runName}": ${parts.join(", ")}${warnSuffix}`;
  }
  if (warnCount > 0) {
    return `Synced "${runName}" with ${warnCount} ${warnCount === 1 ? "warning" : "warnings"}`;
  }
  return `Synced "${runName}" — already up to date`;
}

/** Aggregate the top memorization alert across every flagged run with loaded details. */
export function computeMemorizationAlert(
  runs: TrainingRunSummary[],
  detailById: Record<string, TrainingRunDetail | undefined>,
): MemorizationAlertSummary | null {
  const flaggedRuns = runs.filter((r) => r.memorization_flagged_count > 0);
  if (flaggedRuns.length === 0) return null;
  let topRun = flaggedRuns[0];
  let topCulpritImageId: string | null = null;
  let topCosine: number | null = null;
  for (const run of flaggedRuns) {
    for (const ck of detailById[run.id]?.checkpoints ?? []) {
      for (const s of ck.samples) {
        if (
          s.nn_flagged &&
          s.nn_cosine != null &&
          (topCosine === null || s.nn_cosine > topCosine)
        ) {
          topCosine = s.nn_cosine;
          topCulpritImageId = s.nn_image_id;
          topRun = run;
        }
      }
    }
  }
  return {
    flaggedRunCount: flaggedRuns.length,
    flaggedRunNames: flaggedRuns.map((r) => r.name),
    totalFlaggedSamples: flaggedRuns.reduce((sum, r) => sum + r.memorization_flagged_count, 0),
    topRunId: topRun.id,
    topRunName: topRun.name,
    topCulpritImageId,
    topCosine,
    threshold: topRun.memorization_threshold ?? 0.92,
  };
}
