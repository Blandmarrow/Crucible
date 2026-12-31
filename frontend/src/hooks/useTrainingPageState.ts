import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import toast from "react-hot-toast";
import { datasetsApi } from "../api/datasets";
import { trainingApi, trainingRunDetailKey, trainingRunsKey } from "../api/training";
import { TERMINAL_JOB_STATUSES } from "../constants/jobs";
import { useJobStore } from "../store/jobStore";
import type {
  JobProgress,
  TrainingRunDetail,
  TrainingRunStatus,
  TrainingRunSummary,
  TrainingSyncDiff,
} from "../types";
import { apiErrorDetail } from "../utils/apiError";

export type TrainingStatusFilter = "all" | TrainingRunStatus | "memorized" | "unchecked";
export type TrainingRunsViewMode = "cards" | "table";
export type TrainingCompareMode = "compare" | "steps";
export type ImportRunInitialTab = "aitoolkit" | "generic" | "notes";

export interface SyncNotice {
  runId: string;
  runName: string;
  diff: TrainingSyncDiff;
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

type ActiveModal =
  | { kind: "import"; tab: ImportRunInitialTab }
  | { kind: "rawConfig" | "edit" | "clipCheck" | "delete"; runId: string }
  | null;

const INITIAL_FILTERS = {
  search: "", modelFilter: "all", statusFilter: "all" as TrainingStatusFilter,
  promptSearch: "", flaggedOnly: false,
};

const INITIAL_SELECTION = {
  compareAId: null as string | null, compareBId: null as string | null,
  stepRunId: null as string | null, stepA: null as number | null, stepB: null as number | null,
};

const waitTwoFrames = () =>
  new Promise<void>((r) => requestAnimationFrame(() => requestAnimationFrame(() => r())));

function resolveStep(detail: TrainingRunDetail | null, preferred: number | null): number | null {
  const cks = detail?.checkpoints ?? [];
  if (cks.length === 0) return null;
  if (preferred != null && cks.some((c) => c.step === preferred)) return preferred;
  const withSamples = cks.filter((c) => c.samples.length > 0);
  const pool = withSamples.length > 0 ? withSamples : cks;
  return pool.reduce((best, c) => (c.step > best.step ? c : best), pool[0]).step;
}

function formatSyncToast(runName: string, diff: TrainingSyncDiff): string {
  const parts = [
    diff.checkpoints_added > 0 && `+${diff.checkpoints_added} ckpt`,
    diff.checkpoints_updated > 0 && `${diff.checkpoints_updated} updated ckpt`,
    diff.samples_added > 0 && `+${diff.samples_added} samples`,
    diff.samples_updated > 0 && `${diff.samples_updated} updated samples`,
  ].filter(Boolean);
  return parts.length > 0
    ? `Synced "${runName}": ${parts.join(", ")}`
    : `Synced "${runName}" — already up to date`;
}

function computeMemorizationAlert(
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
        if (s.nn_flagged && s.nn_cosine != null && (topCosine === null || s.nn_cosine > topCosine)) {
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

export function useTrainingPageState(datasetId: string | undefined) {
  const qc = useQueryClient();
  const activeJobs = useJobStore((s) => s.activeJobs);

  const [runsOpen, setRunsOpen] = useState(true);
  const [lossOpen, setLossOpen] = useState(true);
  const [viewMode, setViewMode] = useState<TrainingRunsViewMode>("cards");
  const [compareMode, setCompareMode] = useState<TrainingCompareMode>("compare");
  const [filters, setFilters] = useState(INITIAL_FILTERS);
  const [selection, setSelection] = useState(INITIAL_SELECTION);
  const [syncingRunId, setSyncingRunId] = useState<string | null>(null);
  const [syncNotice, setSyncNotice] = useState<SyncNotice | null>(null);
  const [deletingRunId, setDeletingRunId] = useState<string | null>(null);
  const [deleteBusy, setDeleteBusy] = useState(false);
  const [activeModal, setActiveModal] = useState<ActiveModal>(null);

  // TrainingPage is unkeyed across dataset switches (pane header & sidebar switcher);
  // reset dataset-scoped filters, selections, banners, and open modals in place.
  const prevDatasetId = useRef(datasetId);
  useEffect(() => {
    if (datasetId === prevDatasetId.current) return;
    prevDatasetId.current = datasetId;
    setFilters(INITIAL_FILTERS);
    setSelection(INITIAL_SELECTION);
    setSyncingRunId(null);
    setSyncNotice(null);
    setDeletingRunId(null);
    setDeleteBusy(false);
    setActiveModal(null);
  }, [datasetId]);

  const datasetQuery = useQuery({
    queryKey: ["dataset", datasetId], queryFn: () => datasetsApi.get(datasetId!),
    enabled: !!datasetId, staleTime: 30_000,
  });

  const runsQuery = useQuery({
    queryKey: trainingRunsKey(datasetId ?? ""), queryFn: () => trainingApi.listRuns(datasetId!),
    enabled: !!datasetId, staleTime: 15_000,
  });

  const runs = useMemo(() => runsQuery.data ?? [], [runsQuery.data]);
  const runById = useMemo(() => new Map(runs.map((r) => [r.id, r])), [runs]);
  const runsWithSamples = runs.filter((r) => r.sample_count > 0);
  const defaultAId = runsWithSamples[0]?.id ?? runs[0]?.id ?? null;
  const defaultBId = runsWithSamples[1]?.id ?? runs[1]?.id ?? runs[0]?.id ?? null;
  const compareAId =
    selection.compareAId && runById.has(selection.compareAId) ? selection.compareAId : defaultAId;
  const compareBId =
    selection.compareBId && runById.has(selection.compareBId) ? selection.compareBId : defaultBId;
  const stepRunId =
    selection.stepRunId && runById.has(selection.stepRunId)
      ? selection.stepRunId
      : (compareBId ?? compareAId);

  const runA = compareAId ? (runById.get(compareAId) ?? null) : null;
  const runB = compareBId ? (runById.get(compareBId) ?? null) : null;
  const stepRun = stepRunId ? (runById.get(stepRunId) ?? null) : null;

  // Deduplicated detail fetches for active compare/step runs + first flagged run.
  const firstFlaggedId = runs.find((r) => r.memorization_flagged_count > 0)?.id ?? null;
  const detailIds = useMemo(
    () =>
      [...new Set([compareAId, compareBId, stepRunId, firstFlaggedId].filter((id): id is string => Boolean(id) && id !== deletingRunId))],
    [compareAId, compareBId, stepRunId, firstFlaggedId, deletingRunId],
  );

  const detailQueries = useQueries({
    queries: detailIds.map((id) => ({
      queryKey: trainingRunDetailKey(id), queryFn: () => trainingApi.getRun(id),
      enabled: !!datasetId && !!id, staleTime: 15_000,
    })),
  });

  const detailById = useMemo(() => {
    const map: Record<string, TrainingRunDetail | undefined> = {};
    detailIds.forEach((id, idx) => {
      if (detailQueries[idx]?.data) map[id] = detailQueries[idx].data;
    });
    return map;
  }, [detailIds, detailQueries]);

  const detailA = compareAId ? (detailById[compareAId] ?? null) : null;
  const detailB = compareBId ? (detailById[compareBId] ?? null) : null;
  const stepDetail = stepRunId ? (detailById[stepRunId] ?? null) : null;
  const stepA = resolveStep(detailA, selection.stepA);
  const stepB = resolveStep(detailB, selection.stepB);

  const invalidateTraining = useCallback(
    (runId?: string, includeAllDetails = false) => {
      if (datasetId) qc.invalidateQueries({ queryKey: trainingRunsKey(datasetId) });
      if (includeAllDetails) qc.invalidateQueries({ queryKey: ["training-run"] });
      else if (runId) qc.invalidateQueries({ queryKey: trainingRunDetailKey(runId) });
      qc.invalidateQueries({ queryKey: ["chat-preview"] });
    },
    [datasetId, qc],
  );

  // Track live `training_memorization` job for this dataset & refresh on completion.
  const activeClipJob = useMemo<JobProgress | null>(() => {
    if (!datasetId) return null;
    const list = [...activeJobs.values()];
    return list.find((p) => p.job_type === "training_memorization" && p.dataset_id === datasetId && !TERMINAL_JOB_STATUSES.has(p.status)) ?? null;
  }, [activeJobs, datasetId]);

  const seenTerminalClipJobs = useRef<Set<string>>(
    new Set(
      [...useJobStore.getState().activeJobs.entries()]
        .filter(([, p]) => p.job_type === "training_memorization" && TERMINAL_JOB_STATUSES.has(p.status) && !p.optimistic)
        .map(([id]) => id),
    ),
  );
  useEffect(() => {
    if (!datasetId) return;
    activeJobs.forEach((p, jobId) => {
      if (p.job_type !== "training_memorization" || p.dataset_id !== datasetId || !TERMINAL_JOB_STATUSES.has(p.status) || p.optimistic || seenTerminalClipJobs.current.has(jobId)) {
        return;
      }
      seenTerminalClipJobs.current.add(jobId);
      invalidateTraining(undefined, true);
      if (p.status === "completed") toast.success("CLIP memorization check complete", { id: `clip-${jobId}` });
      else if (p.status === "failed") toast.error(p.message ? `CLIP check failed: ${p.message}` : "CLIP check failed", { id: `clip-${jobId}` });
    });
  }, [activeJobs, datasetId, invalidateTraining]);

  const memorizationAlert = useMemo(() => computeMemorizationAlert(runs, detailById), [runs, detailById]);

  const onSelectRunA = useCallback((id: string) => setSelection((s) => ({ ...s, compareAId: id, stepA: null })), []);
  const onSelectRunB = useCallback((id: string) => setSelection((s) => ({ ...s, compareBId: id, stepB: null })), []);
  const onSelectCompare = useCallback(
    (slot: "A" | "B", runId: string) => (slot === "A" ? onSelectRunA(runId) : onSelectRunB(runId)),
    [onSelectRunA, onSelectRunB],
  );
  const onSwapRuns = useCallback(() => {
    setSelection((s) => ({ ...s, compareAId: compareBId, compareBId: compareAId, stepA: stepB, stepB: stepA }));
  }, [compareAId, compareBId, stepA, stepB]);

  const handleSaveNotes = useCallback(async (runId: string, notes: string) => {
    try {
      const updated = await trainingApi.updateRun(runId, { notes });
      qc.setQueryData(trainingRunDetailKey(runId), updated);
      invalidateTraining(runId);
      toast.success("Run notes saved");
    } catch (err) {
      toast.error(apiErrorDetail(err, "Failed to save run notes"));
    }
  }, [invalidateTraining, qc]);

  const handleSaveCheckpointNotes = useCallback(async (runId: string, checkpointId: string, notes: string) => {
    try {
      await trainingApi.updateCheckpoint(runId, checkpointId, { notes });
      qc.invalidateQueries({ queryKey: trainingRunDetailKey(runId) });
      qc.invalidateQueries({ queryKey: ["chat-preview"] });
      toast.success("Checkpoint notes saved");
    } catch (err) {
      toast.error(apiErrorDetail(err, "Failed to save checkpoint notes"));
    }
  }, [qc]);

  const handleSyncRun = useCallback(async (runId: string) => {
    if (syncingRunId) return;
    setSyncingRunId(runId);
    try {
      const res = await trainingApi.syncRun(runId);
      qc.setQueryData(trainingRunDetailKey(runId), res.run);
      setSyncNotice({ runId, runName: res.run.name, diff: res.diff });
      invalidateTraining(runId);
      toast.success(formatSyncToast(res.run.name, res.diff));
    } catch (err) {
      toast.error(apiErrorDetail(err, "Failed to sync training run"));
    } finally {
      setSyncingRunId(null);
    }
  }, [invalidateTraining, qc, syncingRunId]);

  const deleteRun = activeModal?.kind === "delete" ? (runById.get(activeModal.runId) ?? null) : null;

  // PM-025-safe delete: unmount all <img> tags for the deleted run across two RAF
  // ticks so Windows releases file handles before DELETE unlinks sample images.
  const handleConfirmDelete = useCallback(async () => {
    if (!deleteRun || !datasetId || deleteBusy) return;
    const target = deleteRun;
    setDeleteBusy(true);
    setDeletingRunId(target.id);
    try {
      await waitTwoFrames();
      await trainingApi.deleteRun(target.id);
      qc.setQueryData<TrainingRunSummary[]>(trainingRunsKey(datasetId), (prev) => prev?.filter((r) => r.id !== target.id));
      setSelection((s) => ({
        compareAId: s.compareAId === target.id ? null : s.compareAId,
        compareBId: s.compareBId === target.id ? null : s.compareBId,
        stepRunId: s.stepRunId === target.id ? null : s.stepRunId,
        stepA: s.compareAId === target.id ? null : s.stepA,
        stepB: s.compareBId === target.id ? null : s.stepB,
      }));
      setActiveModal(null);
      setSyncNotice((prev) => (prev?.runId === target.id ? null : prev));
      qc.removeQueries({ queryKey: ["training-run", target.id] });
      invalidateTraining(undefined, true);
      toast.success(`Deleted "${target.name}"`);
    } catch (err) {
      toast.error(apiErrorDetail(err, "Failed to delete training run"));
    } finally {
      setDeletingRunId(null);
      setDeleteBusy(false);
    }
  }, [datasetId, deleteBusy, deleteRun, invalidateTraining, qc]);

  const handleImported = useCallback((run: TrainingRunDetail) => {
    setSelection((s) =>
      runs.length === 0
        ? { ...s, compareAId: run.id, stepA: null, stepRunId: run.id }
        : { ...s, compareAId: s.compareAId ?? compareAId, compareBId: run.id, stepB: null, stepRunId: run.id },
    );
    setActiveModal(null);
    qc.setQueryData(trainingRunDetailKey(run.id), run);
    invalidateTraining();
    toast.success(`Imported "${run.name}"`);
  }, [compareAId, invalidateTraining, qc, runs.length]);

  const handleRunEdited = useCallback((updated: TrainingRunDetail) => {
    setActiveModal(null);
    qc.setQueryData(trainingRunDetailKey(updated.id), updated);
    invalidateTraining(updated.id);
    toast.success(`Updated "${updated.name}"`);
  }, [invalidateTraining, qc]);

  const handleClipCheckStarted = useCallback((jobId: string, runName: string) => {
    setActiveModal(null);
    if (datasetId) {
      useJobStore.getState().updateJob(jobId, {
        type: "progress", job_id: jobId, job_type: "training_memorization",
        dataset_id: datasetId, label: runName, status: "pending",
        done: 0, total: 0, percent: 0, message: `Starting CLIP memorization check for ${runName}…`,
      });
    }
    toast.success(`Started CLIP check for "${runName}"`);
  }, [datasetId]);

  const openModal = (kind: "rawConfig" | "edit" | "clipCheck" | "delete") => (runId: string) =>
    setActiveModal({ kind, runId });
  const modalRun = (kind: "rawConfig" | "edit" | "clipCheck") =>
    activeModal?.kind === kind ? (runById.get(activeModal.runId) ?? null) : null;
  const setFlaggedOnly = (flaggedOnly: boolean) => setFilters((f) => ({ ...f, flaggedOnly }));
  const openClipCheck = openModal("clipCheck");

  return {
    dataset: datasetQuery.data, runs,
    isLoading: runsQuery.isLoading, isError: runsQuery.isError,
    error: runsQuery.error, refetchRuns: runsQuery.refetch,
    detailById, activeClipJob, syncNotice,
    dismissSyncNotice: () => setSyncNotice(null),
    memorizationAlert, onSelectCompare, setFlaggedOnly, openClipCheck,
    openImportModal: (tab: ImportRunInitialTab = "aitoolkit") => setActiveModal({ kind: "import", tab }),
    closeModal: () => setActiveModal(null),
    importModalTab: activeModal?.kind === "import" ? activeModal.tab : null,
    rawConfigRun: modalRun("rawConfig"), editRun: modalRun("edit"),
    clipCheckRun: modalRun("clipCheck"), deleteRun, deleteBusy,
    handleImported, handleRunEdited, handleClipCheckStarted, handleConfirmDelete,
    runsPanelProps: {
      runs, detailById, compareAId, compareBId, open: runsOpen, onToggleOpen: () => setRunsOpen((v) => !v),
      viewMode, onViewModeChange: setViewMode,
      search: filters.search, onSearchChange: (search: string) => setFilters((f) => ({ ...f, search })),
      modelFilter: filters.modelFilter, onModelFilterChange: (modelFilter: string) => setFilters((f) => ({ ...f, modelFilter })),
      statusFilter: filters.statusFilter, onStatusFilterChange: (statusFilter: TrainingStatusFilter) => setFilters((f) => ({ ...f, statusFilter })),
      syncingRunId, onSelectCompare, onSaveNotes: handleSaveNotes, onSyncRun: handleSyncRun,
      onOpenRawConfig: openModal("rawConfig"), onOpenClipCheck: openClipCheck,
      onOpenEdit: openModal("edit"), onOpenDelete: openModal("delete"),
    },
    lossChartProps: { runA, runB, detailA, detailB, open: lossOpen, onToggleOpen: () => setLossOpen((v) => !v) },
    sampleCompareProps: {
      runs, compareMode, onCompareModeChange: setCompareMode,
      runA, detailA, stepA, onSelectRunA, onSelectStepA: (step: number) => setSelection((s) => ({ ...s, stepA: step })),
      runB, detailB, stepB, onSelectRunB, onSelectStepB: (step: number) => setSelection((s) => ({ ...s, stepB: step })),
      onSwapRuns, stepRun, stepDetail, onSelectStepRun: (id: string) => setSelection((s) => ({ ...s, stepRunId: id })),
      promptSearch: filters.promptSearch, onPromptSearchChange: (promptSearch: string) => setFilters((f) => ({ ...f, promptSearch })),
      flaggedOnly: filters.flaggedOnly, onFlaggedOnlyChange: setFlaggedOnly,
      deletingRunId, onSaveCheckpointNotes: handleSaveCheckpointNotes,
    },
  };
}
