import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type Dispatch,
  type RefObject,
  type SetStateAction,
} from "react";
import { useQueryClient } from "@tanstack/react-query";
import toast from "react-hot-toast";
import { trainingApi, trainingRunDetailKey, trainingRunsKey } from "../api/training";
import { useJobStore } from "../store/jobStore";
import {
  findInFlightSyncForDataset,
  useTrainingSessionStore,
} from "../store/trainingSessionStore";
import type {
  CheckpointVerdict,
  TrainingRunDetail,
  TrainingRunSummary,
  TrainingSyncResponse,
} from "../types";
import { apiErrorDetail } from "../utils/apiError";
import {
  formatSyncToast,
  INITIAL_TRAINING_SELECTION,
  patchCheckpointNotesInDetail,
  patchRunSummaryInList,
  type ImportWarningsNotice,
  type SyncNotice,
} from "../utils/trainingSummary";
import {
  patchCheckpointVerdictInDetail,
  patchRunSweetSpotInList,
  type SweetSpotSummary,
} from "../utils/trainingVerdicts";

export type TrainingSelectionState = typeof INITIAL_TRAINING_SELECTION;

export interface UseTrainingMutationsOptions {
  datasetId: string | undefined;
  activeDatasetIdRef: RefObject<string | undefined>;
  deleteRun: TrainingRunSummary | null;
  runsCount: number;
  compareAId: string | null;
  setSelection: Dispatch<SetStateAction<TrainingSelectionState>>;
  setSyncNotice: Dispatch<SetStateAction<SyncNotice | null>>;
  setImportWarnings: Dispatch<SetStateAction<ImportWarningsNotice | null>>;
  closeModal: () => void;
}

const waitTwoFrames = () =>
  new Promise<void>((r) => requestAnimationFrame(() => requestAnimationFrame(() => r())));

export function useTrainingMutations({
  datasetId,
  activeDatasetIdRef,
  deleteRun,
  runsCount,
  compareAId,
  setSelection,
  setSyncNotice,
  setImportWarnings,
  closeModal,
}: UseTrainingMutationsOptions) {
  const qc = useQueryClient();
  const syncingRunId = useTrainingSessionStore((s) =>
    findInFlightSyncForDataset(s.inFlightSyncs, datasetId),
  );
  const [deletingRunId, setDeletingRunId] = useState<string | null>(null);
  const [deleteBusy, setDeleteBusy] = useState(false);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const resetMutationState = useCallback(() => {
    setDeletingRunId(null);
    setDeleteBusy(false);
  }, []);

  const invalidateForDataset = useCallback(
    (targetDatasetId: string | undefined, runId?: string, includeAllDetails = false) => {
      if (targetDatasetId) qc.invalidateQueries({ queryKey: trainingRunsKey(targetDatasetId) });
      if (includeAllDetails) qc.invalidateQueries({ queryKey: ["training-run"] });
      else if (runId) qc.invalidateQueries({ queryKey: trainingRunDetailKey(runId) });
      qc.invalidateQueries({ queryKey: ["chat-preview"] });
    },
    [qc],
  );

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

  const handleUpdateCheckpointVerdict = useCallback(
    async (
      runId: string,
      checkpointId: string,
      verdict: CheckpointVerdict | null,
    ): Promise<boolean> => {
      const startDatasetId = datasetId;
      try {
        const updated = await trainingApi.updateCheckpoint(runId, checkpointId, { verdict });
        let nextSummary: SweetSpotSummary | null = null;
        let resolvedDatasetId = startDatasetId;
        qc.setQueryData<TrainingRunDetail>(trainingRunDetailKey(runId), (prev) => {
          const next = patchCheckpointVerdictInDetail(prev, checkpointId, updated.verdict);
          if (next) {
            resolvedDatasetId = next.dataset_id || resolvedDatasetId;
            nextSummary = {
              sweet_spot_steps: next.sweet_spot_steps,
              best_checkpoint_step: next.best_checkpoint_step,
            };
          }
          return next;
        });
        if (resolvedDatasetId && nextSummary) {
          qc.setQueryData<TrainingRunSummary[]>(trainingRunsKey(resolvedDatasetId), (prev) =>
            patchRunSweetSpotInList(prev, runId, nextSummary!),
          );
        }
        invalidateForDataset(resolvedDatasetId, runId);
        return true;
      } catch (err) {
        toast.error(apiErrorDetail(err, "Failed to update checkpoint verdict"));
        return false;
      }
    },
    [datasetId, invalidateForDataset, qc],
  );

  const handleSyncRun = useCallback(
    async (
      runId: string,
      opts?: { silent?: boolean },
    ): Promise<TrainingSyncResponse | null> => {
      const startDatasetId = datasetId;
      if (!startDatasetId) return null;
      const store = useTrainingSessionStore.getState();
      if (!store.tryBeginSync(runId, startDatasetId)) {
        return null;
      }
      try {
        const res = await trainingApi.syncRun(runId);
        syncRunCaches(res.run.dataset_id || startDatasetId, res.run);
        const prevWarnings =
          useTrainingSessionStore.getState().lastSyncWarningsByRun[runId] ?? [];
        const prevWarnSet = new Set(prevWarnings);
        const newWarnings = res.diff.warnings.filter((w) => !prevWarnSet.has(w));
        useTrainingSessionStore.getState().recordSyncWarnings(runId, res.diff.warnings);

        if (!opts?.silent) {
          const toastMsg = formatSyncToast(res.run.name, res.diff);
          if (res.diff.warnings.length > 0) toast(toastMsg, { icon: "⚠️" });
          else toast.success(toastMsg);
          if (mountedRef.current && activeDatasetIdRef.current === startDatasetId) {
            setSyncNotice({ runId, runName: res.run.name, diff: res.diff });
          }
        } else {
          const hasBannerChange =
            res.diff.checkpoints_added > 0 ||
            res.diff.samples_added > 0 ||
            res.diff.samples_updated > 0 ||
            newWarnings.length > 0;
          if (
            hasBannerChange &&
            mountedRef.current &&
            activeDatasetIdRef.current === startDatasetId
          ) {
            setSyncNotice((prev) => {
              if (
                prev?.diff.new_samples_need_clip_check &&
                !res.diff.new_samples_need_clip_check
              ) {
                return prev;
              }
              return { runId, runName: res.run.name, diff: res.diff };
            });
          }
        }
        return res;
      } catch (err) {
        toast.error(
          apiErrorDetail(err, "Failed to sync training run"),
          opts?.silent ? { id: `training-sync-err-${runId}` } : undefined,
        );
        return null;
      } finally {
        useTrainingSessionStore.getState().endSync(runId);
      }
    },
    [activeDatasetIdRef, datasetId, setSyncNotice, syncRunCaches],
  );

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
      useTrainingSessionStore.getState().clearRunSession(target.id);
      qc.setQueryData<TrainingRunSummary[]>(trainingRunsKey(startDatasetId), (prev) => prev?.filter((r) => r.id !== target.id));
      qc.removeQueries({ queryKey: ["training-run", target.id] });
      invalidateForDataset(startDatasetId, undefined, true);
      if (activeDatasetIdRef.current === startDatasetId) {
        setSelection((s) => ({
          compareAId: s.compareAId === target.id ? null : s.compareAId,
          compareBId: s.compareBId === target.id ? null : s.compareBId,
          stepRunId: s.stepRunId === target.id ? null : s.stepRunId,
          stepA: s.compareAId === target.id ? null : s.stepA,
          stepB: s.compareBId === target.id ? null : s.stepB,
        }));
        closeModal();
        setSyncNotice((prev) => (prev?.runId === target.id ? null : prev));
        setImportWarnings((prev) => (prev?.runId === target.id ? null : prev));
      }
      toast.success(`Deleted "${target.name}"`);
    } catch (err) {
      toast.error(apiErrorDetail(err, "Failed to delete training run"));
    } finally {
      if (activeDatasetIdRef.current === startDatasetId) {
        setDeletingRunId(null);
        setDeleteBusy(false);
      }
    }
  }, [activeDatasetIdRef, closeModal, datasetId, deleteBusy, deleteRun, invalidateForDataset, qc, setImportWarnings, setSelection, setSyncNotice]);

  const handleImported = useCallback((run: TrainingRunDetail) => {
    const startDatasetId = run.dataset_id || datasetId;
    qc.setQueryData(trainingRunDetailKey(run.id), run);
    if (startDatasetId) {
      qc.setQueryData<TrainingRunSummary[]>(trainingRunsKey(startDatasetId), (prev) =>
        patchRunSummaryInList(prev, run, true),
      );
    }
    invalidateForDataset(startDatasetId);
    if (activeDatasetIdRef.current === startDatasetId) {
      setSelection((s) =>
        runsCount === 0
          ? { ...s, compareAId: run.id, stepA: null, stepRunId: run.id }
          : { ...s, compareAId: s.compareAId ?? compareAId, compareBId: run.id, stepB: null, stepRunId: run.id },
      );
      closeModal();
      setImportWarnings(
        run.warnings.length > 0 ? { runId: run.id, runName: run.name, warnings: run.warnings } : null,
      );
    }
    if (run.warnings.length > 0) {
      toast(`Imported "${run.name}" (${run.warnings.length} ${run.warnings.length === 1 ? "warning" : "warnings"})`, { icon: "⚠️" });
    } else {
      toast.success(`Imported "${run.name}"`);
    }
  }, [activeDatasetIdRef, closeModal, compareAId, datasetId, invalidateForDataset, qc, runsCount, setImportWarnings, setSelection]);

  const handleRunEdited = useCallback((updated: TrainingRunDetail) => {
    const startDatasetId = updated.dataset_id || datasetId;
    syncRunCaches(startDatasetId, updated);
    if (activeDatasetIdRef.current === startDatasetId) closeModal();
    toast.success(`Updated "${updated.name}"`);
  }, [activeDatasetIdRef, closeModal, datasetId, syncRunCaches]);

  const handleClipCheckStarted = useCallback((jobId: string, runName: string) => {
    const startDatasetId = datasetId;
    if (activeDatasetIdRef.current === startDatasetId) closeModal();
    if (startDatasetId) {
      useJobStore.getState().updateJob(jobId, {
        type: "progress", job_id: jobId, job_type: "training_memorization",
        dataset_id: startDatasetId, label: runName, status: "pending",
        done: 0, total: 0, percent: 0, message: `Starting CLIP memorization check for ${runName}…`,
      });
    }
    toast.success(`Started CLIP check for "${runName}"`);
  }, [activeDatasetIdRef, closeModal, datasetId]);

  return {
    syncingRunId,
    deletingRunId,
    deleteBusy,
    resetMutationState,
    invalidateForDataset,
    syncRunCaches,
    handleSaveNotes,
    handleSaveCheckpointNotes,
    handleUpdateCheckpointVerdict,
    handleSyncRun,
    handleConfirmDelete,
    handleImported,
    handleRunEdited,
    handleClipCheckStarted,
  };
}
