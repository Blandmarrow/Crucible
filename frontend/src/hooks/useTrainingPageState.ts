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
  TrainingRunSummary,
} from "../types";
import { apiErrorDetail } from "../utils/apiError";
import {
  computeMemorizationAlert, formatSyncToast, INITIAL_TRAINING_FILTERS, INITIAL_TRAINING_SELECTION,
  patchCheckpointNotesInDetail, patchRunSummaryInList, resolveRunStep,
  type ImportRunInitialTab, type ImportWarningsNotice, type RunDetailFetchState,
  type SyncNotice, type TrainingCompareMode, type TrainingRunsViewMode, type TrainingStatusFilter,
} from "../utils/trainingSummary";

export type {
  ImportRunInitialTab, ImportWarningsNotice, MemorizationAlertSummary, RunDetailFetchState,
  SyncNotice, TrainingCompareMode, TrainingRunsViewMode, TrainingStatusFilter,
} from "../utils/trainingSummary";

type ActiveModal =
  | { kind: "import"; tab: ImportRunInitialTab }
  | { kind: "rawConfig" | "edit" | "clipCheck" | "delete"; runId: string }
  | null;

const waitTwoFrames = () =>
  new Promise<void>((r) => requestAnimationFrame(() => requestAnimationFrame(() => r())));

export function useTrainingPageState(datasetId: string | undefined) {
  const qc = useQueryClient();
  const activeJobs = useJobStore((s) => s.activeJobs);

  const [runsOpen, setRunsOpen] = useState(true);
  const [lossOpen, setLossOpen] = useState(true);
  const [viewMode, setViewMode] = useState<TrainingRunsViewMode>("cards");
  const [compareMode, setCompareMode] = useState<TrainingCompareMode>("compare");
  const [filters, setFilters] = useState(INITIAL_TRAINING_FILTERS);
  const [selection, setSelection] = useState(INITIAL_TRAINING_SELECTION);
  const [syncingRunId, setSyncingRunId] = useState<string | null>(null);
  const [syncNotice, setSyncNotice] = useState<SyncNotice | null>(null);
  const [importWarnings, setImportWarnings] = useState<ImportWarningsNotice | null>(null);
  const [deletingRunId, setDeletingRunId] = useState<string | null>(null);
  const [deleteBusy, setDeleteBusy] = useState(false);
  const [activeModal, setActiveModal] = useState<ActiveModal>(null);

  // TrainingPage is unkeyed across dataset switches (pane header & sidebar switcher);
  // reset dataset-scoped filters, selections, banners, and open modals in place.
  const prevDatasetId = useRef(datasetId);
  useEffect(() => {
    if (datasetId === prevDatasetId.current) return;
    prevDatasetId.current = datasetId;
    setFilters(INITIAL_TRAINING_FILTERS);
    setSelection(INITIAL_TRAINING_SELECTION);
    setSyncingRunId(null);
    setSyncNotice(null);
    setImportWarnings(null);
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

  // Deduplicated detail fetches for active compare/step runs + every flagged run.
  const flaggedRunIds = useMemo(
    () => runs.filter((r) => r.memorization_flagged_count > 0).map((r) => r.id),
    [runs],
  );
  const detailIds = useMemo(
    () =>
      [...new Set([compareAId, compareBId, stepRunId, ...flaggedRunIds].filter((id): id is string => Boolean(id) && id !== deletingRunId))],
    [compareAId, compareBId, stepRunId, flaggedRunIds, deletingRunId],
  );

  const detailQueries = useQueries({
    queries: detailIds.map((id) => ({
      queryKey: trainingRunDetailKey(id), queryFn: () => trainingApi.getRun(id),
      enabled: !!datasetId && !!id, staleTime: 15_000,
    })),
  });

  const { detailById, detailStateById } = useMemo(() => {
    const byId: Record<string, TrainingRunDetail | undefined> = {};
    const states: Record<string, RunDetailFetchState> = {};
    detailIds.forEach((id, idx) => {
      const q = detailQueries[idx];
      if (!q) return;
      if (q.data) byId[id] = q.data;
      states[id] = {
        isLoading: q.isLoading,
        isError: q.isError,
        error: q.error,
        refetch: () => { void q.refetch(); },
      };
    });
    return { detailById: byId, detailStateById: states };
  }, [detailIds, detailQueries]);

  const detailA = compareAId ? (detailById[compareAId] ?? null) : null;
  const detailB = compareBId ? (detailById[compareBId] ?? null) : null;
  const stepDetail = stepRunId ? (detailById[stepRunId] ?? null) : null;
  const detailAState = compareAId ? (detailStateById[compareAId] ?? null) : null;
  const detailBState = compareBId ? (detailStateById[compareBId] ?? null) : null;
  const stepDetailState = stepRunId ? (detailStateById[stepRunId] ?? null) : null;
  const stepA = resolveRunStep(detailA, selection.stepA);
  const stepB = resolveRunStep(detailB, selection.stepB);

  const invalidateForDataset = useCallback(
    (targetDatasetId: string | undefined, runId?: string, includeAllDetails = false) => {
      if (targetDatasetId) qc.invalidateQueries({ queryKey: trainingRunsKey(targetDatasetId) });
      if (includeAllDetails) qc.invalidateQueries({ queryKey: ["training-run"] });
      else if (runId) qc.invalidateQueries({ queryKey: trainingRunDetailKey(runId) });
      qc.invalidateQueries({ queryKey: ["chat-preview"] });
    },
    [qc],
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
      invalidateForDataset(datasetId, undefined, true);
      if (p.status === "completed") toast.success("CLIP memorization check complete", { id: `clip-${jobId}` });
      else if (p.status === "failed") toast.error(p.message ? `CLIP check failed: ${p.message}` : "CLIP check failed", { id: `clip-${jobId}` });
    });
  }, [activeJobs, datasetId, invalidateForDataset]);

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

  const syncRunCaches = useCallback(
    (targetDatasetId: string | undefined, updated: TrainingRunDetail) => {
      qc.setQueryData(trainingRunDetailKey(updated.id), updated);
      if (targetDatasetId) {
        qc.setQueryData<TrainingRunSummary[]>(trainingRunsKey(targetDatasetId), (prev) =>
          patchRunSummaryInList(prev, updated),
        );
      }
      invalidateForDataset(targetDatasetId, updated.id);
    },
    [invalidateForDataset, qc],
  );

  const handleSaveNotes = useCallback(async (runId: string, notes: string): Promise<boolean> => {
    const startDatasetId = datasetId;
    try {
      const updated = await trainingApi.updateRun(runId, { notes });
      syncRunCaches(updated.dataset_id || startDatasetId, updated);
      toast.success("Run notes saved");
      return true;
    } catch (err) {
      toast.error(apiErrorDetail(err, "Failed to save run notes"));
      return false;
    }
  }, [datasetId, syncRunCaches]);

  const handleSaveCheckpointNotes = useCallback(
    async (runId: string, checkpointId: string, notes: string): Promise<boolean> => {
      try {
        const updated = await trainingApi.updateCheckpoint(runId, checkpointId, { notes });
        qc.setQueryData<TrainingRunDetail>(trainingRunDetailKey(runId), (prev) =>
          patchCheckpointNotesInDetail(prev, checkpointId, updated.notes),
        );
        qc.invalidateQueries({ queryKey: trainingRunDetailKey(runId) });
        qc.invalidateQueries({ queryKey: ["chat-preview"] });
        toast.success("Checkpoint notes saved");
        return true;
      } catch (err) {
        toast.error(apiErrorDetail(err, "Failed to save checkpoint notes"));
        return false;
      }
    },
    [qc],
  );

  const handleSyncRun = useCallback(async (runId: string) => {
    if (syncingRunId) return;
    const startDatasetId = datasetId;
    setSyncingRunId(runId);
    try {
      const res = await trainingApi.syncRun(runId);
      syncRunCaches(res.run.dataset_id || startDatasetId, res.run);
      const toastMsg = formatSyncToast(res.run.name, res.diff);
      if (res.diff.warnings.length > 0) toast(toastMsg, { icon: "⚠️" });
      else toast.success(toastMsg);
      if (prevDatasetId.current === startDatasetId) {
        setSyncNotice({ runId, runName: res.run.name, diff: res.diff });
      }
    } catch (err) {
      toast.error(apiErrorDetail(err, "Failed to sync training run"));
    } finally {
      if (prevDatasetId.current === startDatasetId) {
        setSyncingRunId(null);
      }
    }
  }, [datasetId, syncRunCaches, syncingRunId]);

  const deleteRun = activeModal?.kind === "delete" ? (runById.get(activeModal.runId) ?? null) : null;

  // PM-021-safe delete: unmount all <img> tags for the deleted run across two RAF
  // ticks so Windows releases file handles before DELETE unlinks sample images.
  const handleConfirmDelete = useCallback(async () => {
    if (!deleteRun || !datasetId || deleteBusy) return;
    const startDatasetId = datasetId;
    const target = deleteRun;
    setDeleteBusy(true);
    setDeletingRunId(target.id);
    try {
      await waitTwoFrames();
      await trainingApi.deleteRun(target.id);
      qc.setQueryData<TrainingRunSummary[]>(trainingRunsKey(startDatasetId), (prev) => prev?.filter((r) => r.id !== target.id));
      qc.removeQueries({ queryKey: ["training-run", target.id] });
      invalidateForDataset(startDatasetId, undefined, true);
      if (prevDatasetId.current === startDatasetId) {
        setSelection((s) => ({
          compareAId: s.compareAId === target.id ? null : s.compareAId,
          compareBId: s.compareBId === target.id ? null : s.compareBId,
          stepRunId: s.stepRunId === target.id ? null : s.stepRunId,
          stepA: s.compareAId === target.id ? null : s.stepA,
          stepB: s.compareBId === target.id ? null : s.stepB,
        }));
        setActiveModal(null);
        setSyncNotice((prev) => (prev?.runId === target.id ? null : prev));
        setImportWarnings((prev) => (prev?.runId === target.id ? null : prev));
      }
      toast.success(`Deleted "${target.name}"`);
    } catch (err) {
      toast.error(apiErrorDetail(err, "Failed to delete training run"));
    } finally {
      if (prevDatasetId.current === startDatasetId) {
        setDeletingRunId(null);
        setDeleteBusy(false);
      }
    }
  }, [datasetId, deleteBusy, deleteRun, invalidateForDataset, qc]);

  const handleImported = useCallback((run: TrainingRunDetail) => {
    const startDatasetId = run.dataset_id || datasetId;
    qc.setQueryData(trainingRunDetailKey(run.id), run);
    invalidateForDataset(startDatasetId);
    if (prevDatasetId.current === startDatasetId) {
      setSelection((s) =>
        runs.length === 0
          ? { ...s, compareAId: run.id, stepA: null, stepRunId: run.id }
          : { ...s, compareAId: s.compareAId ?? compareAId, compareBId: run.id, stepB: null, stepRunId: run.id },
      );
      setActiveModal(null);
      setImportWarnings(
        run.warnings.length > 0 ? { runId: run.id, runName: run.name, warnings: run.warnings } : null,
      );
    }
    if (run.warnings.length > 0) {
      toast(`Imported "${run.name}" (${run.warnings.length} ${run.warnings.length === 1 ? "warning" : "warnings"})`, { icon: "⚠️" });
    } else {
      toast.success(`Imported "${run.name}"`);
    }
  }, [compareAId, datasetId, invalidateForDataset, qc, runs.length]);

  const handleRunEdited = useCallback((updated: TrainingRunDetail) => {
    const startDatasetId = updated.dataset_id || datasetId;
    syncRunCaches(startDatasetId, updated);
    if (prevDatasetId.current === startDatasetId) setActiveModal(null);
    toast.success(`Updated "${updated.name}"`);
  }, [datasetId, syncRunCaches]);

  const handleClipCheckStarted = useCallback((jobId: string, runName: string) => {
    const startDatasetId = datasetId;
    if (prevDatasetId.current === startDatasetId) setActiveModal(null);
    if (startDatasetId) {
      useJobStore.getState().updateJob(jobId, {
        type: "progress", job_id: jobId, job_type: "training_memorization",
        dataset_id: startDatasetId, label: runName, status: "pending",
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
    importWarnings,
    dismissImportWarnings: () => setImportWarnings(null),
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
      runA, detailA, detailAState, stepA, onSelectRunA, onSelectStepA: (step: number) => setSelection((s) => ({ ...s, stepA: step })),
      runB, detailB, detailBState, stepB, onSelectRunB, onSelectStepB: (step: number) => setSelection((s) => ({ ...s, stepB: step })),
      onSwapRuns, stepRun, stepDetail, stepDetailState, onSelectStepRun: (id: string) => setSelection((s) => ({ ...s, stepRunId: id })),
      promptSearch: filters.promptSearch, onPromptSearchChange: (promptSearch: string) => setFilters((f) => ({ ...f, promptSearch })),
      flaggedOnly: filters.flaggedOnly, onFlaggedOnlyChange: setFlaggedOnly,
      deletingRunId, onSaveCheckpointNotes: handleSaveCheckpointNotes,
    },
  };
}
