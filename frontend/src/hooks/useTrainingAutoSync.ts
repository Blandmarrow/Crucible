import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { TrainingRunSummary, TrainingSyncResponse } from "../types/training";
import { hasOpenModal } from "../utils/keyboard";

export const TRAINING_AUTO_SYNC_INTERVAL_MS = 60_000;

function isDocumentHidden(): boolean {
  return typeof document !== "undefined" && document.visibilityState === "hidden";
}

export interface UseTrainingAutoSyncOptions {
  datasetId: string | undefined;
  runs: TrainingRunSummary[];
  syncingRunId: string | null;
  deletingRunId: string | null;
  hasActiveModal: boolean;
  hasActiveClipJob: boolean;
  onSyncRun: (
    runId: string,
    opts?: { silent?: boolean },
  ) => Promise<TrainingSyncResponse | null>;
  intervalMs?: number;
}

export interface UseTrainingAutoSyncResult {
  autoSyncEnabled: boolean;
  canAutoSync: boolean;
  eligibleRunningCount: number;
  toggleAutoSync: () => void;
  setAutoSyncEnabled: (next: boolean) => void;
}

/**
 * Opt-in 60s sequential auto-sync for active `running` training runs that have a
 * linked `source_dir`. Default OFF, resets on dataset switch, pauses while the
 * tab is hidden, and skips ticks while syncing, deleting, a modal/lightbox/guide
 * is open, or a CLIP job is running.
 */
export function useTrainingAutoSync({
  datasetId,
  runs,
  syncingRunId,
  deletingRunId,
  hasActiveModal,
  hasActiveClipJob,
  onSyncRun,
  intervalMs = TRAINING_AUTO_SYNC_INTERVAL_MS,
}: UseTrainingAutoSyncOptions): UseTrainingAutoSyncResult {
  const [autoSyncEnabled, setAutoSyncEnabled] = useState(false);
  const [isVisible, setIsVisible] = useState(
    () => typeof document === "undefined" || document.visibilityState !== "hidden",
  );

  const eligibleRunIds = useMemo(
    () =>
      runs
        .filter((r) => r.status === "running" && Boolean(r.source_dir))
        .map((r) => r.id),
    [runs],
  );
  const canAutoSync = eligibleRunIds.length > 0;

  // Reset opt-in toggle whenever the active dataset changes.
  const [prevDatasetId, setPrevDatasetId] = useState(datasetId);
  if (datasetId !== prevDatasetId) {
    setPrevDatasetId(datasetId);
    setAutoSyncEnabled(false);
  }

  useEffect(() => {
    if (typeof document === "undefined") return;
    const onVisibilityChange = () => {
      setIsVisible(document.visibilityState !== "hidden");
    };
    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => document.removeEventListener("visibilitychange", onVisibilityChange);
  }, []);

  const latestRef = useRef({
    datasetId,
    autoSyncEnabled,
    eligibleRunIds,
    syncingRunId,
    deletingRunId,
    hasActiveModal,
    hasActiveClipJob,
    onSyncRun,
  });
  useEffect(() => {
    latestRef.current = {
      datasetId,
      autoSyncEnabled,
      eligibleRunIds,
      syncingRunId,
      deletingRunId,
      hasActiveModal,
      hasActiveClipJob,
      onSyncRun,
    };
  });

  const tickRunningRef = useRef(false);

  useEffect(() => {
    if (!autoSyncEnabled || !isVisible || !canAutoSync || !datasetId) return;

    const runTick = async () => {
      if (tickRunningRef.current) return;
      const cur = latestRef.current;
      if (
        !cur.autoSyncEnabled ||
        !cur.datasetId ||
        isDocumentHidden() ||
        cur.syncingRunId !== null ||
        cur.deletingRunId !== null ||
        cur.hasActiveModal ||
        cur.hasActiveClipJob ||
        hasOpenModal()
      ) {
        return;
      }
      const snapshotIds = [...cur.eligibleRunIds];
      const tickDatasetId = cur.datasetId;
      if (snapshotIds.length === 0) return;

      tickRunningRef.current = true;
      try {
        for (const runId of snapshotIds) {
          const live = latestRef.current;
          if (
            !live.autoSyncEnabled ||
            live.datasetId !== tickDatasetId ||
            isDocumentHidden() ||
            live.deletingRunId !== null ||
            live.hasActiveModal ||
            live.hasActiveClipJob ||
            hasOpenModal()
          ) {
            break;
          }
          await live.onSyncRun(runId, { silent: true });
        }
      } finally {
        tickRunningRef.current = false;
      }
    };

    const timerId = window.setInterval(() => {
      void runTick();
    }, intervalMs);

    return () => {
      window.clearInterval(timerId);
    };
  }, [autoSyncEnabled, canAutoSync, datasetId, intervalMs, isVisible]);

  const toggleAutoSync = useCallback(() => {
    setAutoSyncEnabled((v) => !v);
  }, []);

  return {
    autoSyncEnabled,
    canAutoSync,
    eligibleRunningCount: eligibleRunIds.length,
    toggleAutoSync,
    setAutoSyncEnabled,
  };
}
