import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTrainingSessionStore } from "../store/trainingSessionStore";
import type { TrainingRunSummary, TrainingSyncResponse } from "../types/training";

export const TRAINING_AUTO_SYNC_INTERVAL_MS = 60_000;

function isDocumentHidden(): boolean {
  return typeof document !== "undefined" && document.visibilityState === "hidden";
}

function hasBlockingModal(): boolean {
  if (typeof document === "undefined") return false;
  const dialogs = document.querySelectorAll('[role="dialog"][aria-modal="true"]');
  for (const el of dialogs) {
    if (el.getAttribute("data-allow-training-autosync") !== "true") return true;
  }
  return false;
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
}

export interface UseTrainingAutoSyncResult {
  autoSyncEnabled: boolean;
  canAutoSync: boolean;
  toggleAutoSync: () => void;
}

/**
 * Opt-in 60s sequential auto-sync for active `running` training runs with a
 * linked `source_dir`. Default OFF per dataset, stored in tab memory so Ask
 * Analyst, Split View, and page navigation keep the choice. Runs immediately on
 * enable and on tab return when >= 60s have elapsed since the last tick, pauses
 * while hidden or when a modal/CLIP job/delete is active, and stops cleanly on
 * unmount or if a run is deleted mid-pass.
 */
export function useTrainingAutoSync({
  datasetId,
  runs,
  syncingRunId,
  deletingRunId,
  hasActiveModal,
  hasActiveClipJob,
  onSyncRun,
}: UseTrainingAutoSyncOptions): UseTrainingAutoSyncResult {
  const autoSyncEnabled = useTrainingSessionStore((s) =>
    Boolean(datasetId && s.autoSyncByDataset[datasetId]),
  );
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

  useEffect(() => {
    if (typeof document === "undefined") return;
    const onVisibilityChange = () => {
      setIsVisible(document.visibilityState !== "hidden");
    };
    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => document.removeEventListener("visibilitychange", onVisibilityChange);
  }, []);

  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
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

  useEffect(() => {
    if (!autoSyncEnabled || !isVisible || !canAutoSync || !datasetId) return;
    let cancelled = false;

    const runTick = async () => {
      if (cancelled || !mountedRef.current) return;
      const cur = latestRef.current;
      if (
        !cur.autoSyncEnabled ||
        !cur.datasetId ||
        isDocumentHidden() ||
        cur.syncingRunId !== null ||
        cur.deletingRunId !== null ||
        cur.hasActiveModal ||
        cur.hasActiveClipJob ||
        hasBlockingModal()
      ) {
        return;
      }
      const snapshotIds = [...cur.eligibleRunIds];
      const tickDatasetId = cur.datasetId;
      if (snapshotIds.length === 0) return;

      const store = useTrainingSessionStore.getState();
      if (!store.tryBeginTick(tickDatasetId)) return;
      store.setLastTickAt(tickDatasetId, Date.now());

      try {
        for (const runId of snapshotIds) {
          const live = latestRef.current;
          if (
            cancelled ||
            !mountedRef.current ||
            !live.autoSyncEnabled ||
            live.datasetId !== tickDatasetId ||
            isDocumentHidden() ||
            live.deletingRunId !== null ||
            live.hasActiveModal ||
            live.hasActiveClipJob ||
            hasBlockingModal()
          ) {
            break;
          }
          if (!live.eligibleRunIds.includes(runId)) continue;
          await live.onSyncRun(runId, { silent: true });
        }
      } finally {
        useTrainingSessionStore.getState().endTick(tickDatasetId);
      }
    };

    const lastTickAt = useTrainingSessionStore.getState().lastTickAtByDataset[datasetId] ?? null;
    const elapsed = lastTickAt != null ? Date.now() - lastTickAt : Infinity;

    let timeoutId: number | null = null;
    let intervalId: number | null = null;

    if (elapsed >= TRAINING_AUTO_SYNC_INTERVAL_MS) {
      void runTick();
      intervalId = window.setInterval(() => {
        void runTick();
      }, TRAINING_AUTO_SYNC_INTERVAL_MS);
    } else {
      const remaining = Math.max(0, TRAINING_AUTO_SYNC_INTERVAL_MS - elapsed);
      timeoutId = window.setTimeout(() => {
        void runTick();
        intervalId = window.setInterval(() => {
          void runTick();
        }, TRAINING_AUTO_SYNC_INTERVAL_MS);
      }, remaining);
    }

    return () => {
      cancelled = true;
      if (timeoutId !== null) window.clearTimeout(timeoutId);
      if (intervalId !== null) window.clearInterval(intervalId);
    };
  }, [autoSyncEnabled, canAutoSync, datasetId, isVisible]);

  const toggleAutoSync = useCallback(() => {
    if (!datasetId) return;
    useTrainingSessionStore.getState().toggleAutoSync(datasetId);
  }, [datasetId]);

  return {
    autoSyncEnabled,
    canAutoSync,
    toggleAutoSync,
  };
}
