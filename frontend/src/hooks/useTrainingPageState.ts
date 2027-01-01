import { useCallback, useEffect, useMemo, useRef, useState, type RefObject } from "react";
import { useQueries, useQuery } from "@tanstack/react-query";
import toast from "react-hot-toast";
import { datasetsApi } from "../api/datasets";
import { jobsApi } from "../api/jobs";
import { trainingApi, trainingRunDetailKey, trainingRunsKey } from "../api/training";
import { TERMINAL_JOB_STATUSES } from "../constants/jobs";
import { useJobStore } from "../store/jobStore";
import type {
  JobProgress,
  TrainingRunDetail,
} from "../types";
import {
  computeMemorizationAlert, INITIAL_TRAINING_FILTERS, INITIAL_TRAINING_SELECTION,
  resolveRunStep, runModelLabel,
  type ImportRunInitialTab, type ImportWarningsNotice, type RunDetailFetchState,
  type SyncNotice, type TrainingCompareMode, type TrainingRunsViewMode, type TrainingStatusFilter,
} from "../utils/trainingSummary";
import { useTrainingAutoSync } from "./useTrainingAutoSync";
import { useTrainingMutations } from "./useTrainingMutations";

export type {
  ImportRunInitialTab, ImportWarningsNotice, MemorizationAlertSummary, RunDetailFetchState,
  SyncNotice, TrainingCompareMode, TrainingRunsViewMode, TrainingStatusFilter,
} from "../utils/trainingSummary";

type ActiveModal =
  | { kind: "import"; tab: ImportRunInitialTab }
  | { kind: "rawConfig" | "edit" | "clipCheck" | "delete"; runId: string }
  | null;

export function useTrainingPageState(
  datasetId: string | undefined,
  pageRef: RefObject<HTMLDivElement | null>,
) {
  const activeJobs = useJobStore((s) => s.activeJobs);

  const [runsOpen, setRunsOpen] = useState(true);
  const [lossOpen, setLossOpen] = useState(true);
  const [viewMode, setViewMode] = useState<TrainingRunsViewMode>("cards");
  const [compareMode, setCompareMode] = useState<TrainingCompareMode>("compare");
  const [filters, setFilters] = useState(INITIAL_TRAINING_FILTERS);
  const [selection, setSelection] = useState(INITIAL_TRAINING_SELECTION);
  const [syncNotice, setSyncNotice] = useState<SyncNotice | null>(null);
  const [importWarnings, setImportWarnings] = useState<ImportWarningsNotice | null>(null);
  const [activeModal, setActiveModal] = useState<ActiveModal>(null);

  const closeModal = useCallback(() => setActiveModal(null), []);
  const prevDatasetId = useRef(datasetId);

  const datasetQuery = useQuery({
    queryKey: ["dataset", datasetId], queryFn: () => datasetsApi.get(datasetId!),
    enabled: !!datasetId, staleTime: 30_000,
  });

  const runsQuery = useQuery({
    queryKey: trainingRunsKey(datasetId ?? ""), queryFn: () => trainingApi.listRuns(datasetId!),
    enabled: !!datasetId, staleTime: 15_000,
  });

  const runs = useMemo(() => runsQuery.data ?? [], [runsQuery.data]);
  if (
    runsQuery.data !== undefined &&
    filters.modelFilter !== "all" &&
    !runs.some((r) => runModelLabel(r) === filters.modelFilter)
  ) {
    setFilters((f) => ({ ...f, modelFilter: "all" }));
  }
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
  const deleteRun = activeModal?.kind === "delete" ? (runById.get(activeModal.runId) ?? null) : null;

  const {
    syncingRunId,
    deletingRunId,
    deleteBusy,
    resetMutationState,
    invalidateForDataset,
    handleSaveNotes,
    handleSaveCheckpointNotes,
    handleUpdateCheckpointVerdict,
    handleSyncRun,
    handleConfirmDelete,
    handleImported,
    handleRunEdited,
    handleClipCheckStarted,
  } = useTrainingMutations({
    datasetId,
    activeDatasetIdRef: prevDatasetId,
    deleteRun,
    runsCount: runs.length,
    compareAId,
    setSelection,
    setSyncNotice,
    setImportWarnings,
    closeModal,
  });

  // TrainingPage is unkeyed across dataset switches (pane header & sidebar switcher);
  // reset dataset-scoped filters, selections, banners, and open modals in place.
  useEffect(() => {
    if (datasetId === prevDatasetId.current) return;
    prevDatasetId.current = datasetId;
    setFilters(INITIAL_TRAINING_FILTERS);
    setSelection(INITIAL_TRAINING_SELECTION);
    resetMutationState();
    setSyncNotice(null);
    setImportWarnings(null);
    setActiveModal(null);
  }, [datasetId, resetMutationState]);

  // Pin resolved A, B, and step-progression run IDs into selection once runs load so
  // background Auto-sync updates adding samples to another run never shift active views.
  useEffect(() => {
    if (!runsQuery.data || runs.length === 0 || datasetId !== prevDatasetId.current) return;
    const needsA = !selection.compareAId || !runById.has(selection.compareAId);
    const needsB = !selection.compareBId || !runById.has(selection.compareBId);
    const needsStep = !selection.stepRunId || !runById.has(selection.stepRunId);
    if (!needsA && !needsB && !needsStep) return;
    setSelection((s) => {
      const nextA = s.compareAId && runById.has(s.compareAId) ? s.compareAId : defaultAId;
      const nextB = s.compareBId && runById.has(s.compareBId) ? s.compareBId : defaultBId;
      const nextStep =
        s.stepRunId && runById.has(s.stepRunId) ? s.stepRunId : (nextB ?? nextA);
      return { ...s, compareAId: nextA, compareBId: nextB, stepRunId: nextStep };
    });
  }, [
    datasetId,
    runsQuery.data,
    runs.length,
    runById,
    selection.compareAId,
    selection.compareBId,
    selection.stepRunId,
    defaultAId,
    defaultBId,
  ]);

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
      if (p.status === "completed") {
        const toastId = `clip-${jobId}`;
        jobsApi
          .get(jobId)
          .then((job) => {
            const r = (job.result_data ?? {}) as {
              failed_count?: number;
              failure_summary?: string | null;
            };
            const failed = Number(r.failed_count ?? 0);
            if (failed > 0) {
              const summary = r.failure_summary || `${failed} sample(s) could not be scored`;
              toast(`CLIP check finished with problems: ${summary} (see Logs)`, {
                id: toastId,
                icon: "⚠️",
                duration: 10000,
              });
            } else {
              toast.success("CLIP memorization check complete", { id: toastId });
            }
          })
          .catch(() => toast.success("CLIP memorization check complete", { id: toastId }));
      } else if (p.status === "failed") {
        toast.error(p.message ? `CLIP check failed: ${p.message}` : "CLIP check failed", { id: `clip-${jobId}` });
      }
    });
  }, [activeJobs, datasetId, invalidateForDataset]);

  const memorizationAlert = useMemo(() => computeMemorizationAlert(runs, detailById), [runs, detailById]);

  const { autoSyncEnabled, canAutoSync, toggleAutoSync } = useTrainingAutoSync({
    datasetId,
    runs,
    syncingRunId,
    deletingRunId,
    hasActiveModal: activeModal !== null,
    hasActiveClipJob: activeClipJob !== null,
    onSyncRun: handleSyncRun,
  });

  const onSelectRunA = useCallback((id: string) => setSelection((s) => ({ ...s, compareAId: id, stepA: null })), []);
  const onSelectRunB = useCallback((id: string) => setSelection((s) => ({ ...s, compareBId: id, stepB: null })), []);
  const onSelectCompare = useCallback(
    (slot: "A" | "B", runId: string) => (slot === "A" ? onSelectRunA(runId) : onSelectRunB(runId)),
    [onSelectRunA, onSelectRunB],
  );
  const onSelectCheckpointStep = useCallback((slot: "A" | "B", step: number) => {
    setSelection((s) => (slot === "A" ? { ...s, stepA: step } : { ...s, stepB: step }));
    setCompareMode("compare");
  }, []);
  const onJumpToCheckpoint = useCallback(
    (runId: string, step: number) => {
      setSelection((s) => {
        const curA = s.compareAId && runById.has(s.compareAId) ? s.compareAId : defaultAId;
        const curB = s.compareBId && runById.has(s.compareBId) ? s.compareBId : defaultBId;
        if (runId === curA && runId === curB) {
          return { ...s, compareAId: runId, compareBId: runId, stepA: step, stepB: step, stepRunId: runId };
        }
        if (runId === curA) return { ...s, compareAId: runId, stepA: step, stepRunId: runId };
        if (runId === curB) return { ...s, compareBId: runId, stepB: step, stepRunId: runId };
        return { ...s, compareAId: runId, stepA: step, stepRunId: runId };
      });
      setCompareMode("compare");
      const target = pageRef.current?.querySelector('[data-testid="training-sample-comparison"]');
      if (target && typeof target.scrollIntoView === "function") {
        target.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }
    },
    [defaultAId, defaultBId, pageRef, runById],
  );
  const onSwapRuns = useCallback(() => {
    setSelection((s) => ({ ...s, compareAId: compareBId, compareBId: compareAId, stepA: stepB, stepB: stepA }));
  }, [compareAId, compareBId, stepA, stepB]);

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
    closeModal,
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
      syncingRunId, autoSyncEnabled, canAutoSync, onToggleAutoSync: toggleAutoSync,
      onSelectCompare, onJumpToCheckpoint, onSaveNotes: handleSaveNotes, onSyncRun: handleSyncRun,
      onOpenRawConfig: openModal("rawConfig"), onOpenClipCheck: openClipCheck,
      onOpenEdit: openModal("edit"), onOpenDelete: openModal("delete"),
    },
    lossChartProps: {
      datasetId,
      runA, runB, detailA, detailB, stepA, stepB, onSelectCheckpointStep,
      open: lossOpen, onToggleOpen: () => setLossOpen((v) => !v),
    },
    sampleCompareProps: {
      runs, compareMode, onCompareModeChange: setCompareMode,
      runA, detailA, detailAState, stepA, onSelectRunA, onSelectStepA: (step: number) => setSelection((s) => ({ ...s, stepA: step })),
      runB, detailB, detailBState, stepB, onSelectRunB, onSelectStepB: (step: number) => setSelection((s) => ({ ...s, stepB: step })),
      onSwapRuns, stepRun, stepDetail, stepDetailState, onSelectStepRun: (id: string) => setSelection((s) => ({ ...s, stepRunId: id })),
      promptSearch: filters.promptSearch, onPromptSearchChange: (promptSearch: string) => setFilters((f) => ({ ...f, promptSearch })),
      flaggedOnly: filters.flaggedOnly, onFlaggedOnlyChange: setFlaggedOnly,
      deletingRunId, onSaveCheckpointNotes: handleSaveCheckpointNotes,
      onUpdateCheckpointVerdict: handleUpdateCheckpointVerdict,
    },
  };
}
