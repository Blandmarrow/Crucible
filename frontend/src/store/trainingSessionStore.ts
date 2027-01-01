import { create } from "zustand";

interface TrainingSessionState {
  /** Per-dataset opt-in Auto-sync state (memory-only for the current browser tab). */
  autoSyncByDataset: Record<string, boolean>;
  /** Wall-clock ms (`Date.now()`) of the last Auto-sync tick per dataset. */
  lastTickAtByDataset: Record<string, number | null>;
  /** Active sequential Auto-sync tick lock per dataset (prevents duplicate ticks in Split View). */
  activeTickDatasets: Record<string, boolean>;
  /** In-flight `runId -> datasetId` sync map so "Syncing…" survives remounts and dataset switches. */
  inFlightSyncs: Record<string, string>;
  /** Last Sync warning messages observed per run so repeated warnings are not re-surfaced. */
  lastSyncWarningsByRun: Record<string, string[]>;
  toggleAutoSync: (datasetId: string) => void;
  setLastTickAt: (datasetId: string, ts: number | null) => void;
  tryBeginTick: (datasetId: string) => boolean;
  endTick: (datasetId: string) => void;
  tryBeginSync: (runId: string, datasetId: string) => boolean;
  endSync: (runId: string) => void;
  recordSyncWarnings: (runId: string, warnings: readonly string[]) => void;
  clearRunSession: (runId: string) => void;
}

/** Return the in-flight syncing `runId` for `datasetId`, or `null`. */
export function findInFlightSyncForDataset(
  inFlightSyncs: Record<string, string>,
  datasetId: string | undefined,
): string | null {
  if (!datasetId) return null;
  for (const [runId, dsId] of Object.entries(inFlightSyncs)) {
    if (dsId === datasetId) return runId;
  }
  return null;
}

export const useTrainingSessionStore = create<TrainingSessionState>((set, get) => ({
  autoSyncByDataset: {},
  lastTickAtByDataset: {},
  activeTickDatasets: {},
  inFlightSyncs: {},
  lastSyncWarningsByRun: {},

  toggleAutoSync: (datasetId) =>
    set((s) => {
      const next = !s.autoSyncByDataset[datasetId];
      return {
        autoSyncByDataset: { ...s.autoSyncByDataset, [datasetId]: next },
        lastTickAtByDataset: next
          ? s.lastTickAtByDataset
          : { ...s.lastTickAtByDataset, [datasetId]: null },
      };
    }),

  setLastTickAt: (datasetId, ts) =>
    set((s) => ({
      lastTickAtByDataset: { ...s.lastTickAtByDataset, [datasetId]: ts },
    })),

  tryBeginTick: (datasetId) => {
    if (get().activeTickDatasets[datasetId]) return false;
    set((s) => ({
      activeTickDatasets: { ...s.activeTickDatasets, [datasetId]: true },
    }));
    return true;
  },

  endTick: (datasetId) =>
    set((s) => {
      if (!s.activeTickDatasets[datasetId]) return s;
      const next = { ...s.activeTickDatasets };
      delete next[datasetId];
      return { activeTickDatasets: next };
    }),

  tryBeginSync: (runId, datasetId) => {
    const cur = get().inFlightSyncs;
    if (runId in cur || findInFlightSyncForDataset(cur, datasetId) !== null) {
      return false;
    }
    set((s) => ({
      inFlightSyncs: { ...s.inFlightSyncs, [runId]: datasetId },
    }));
    return true;
  },

  endSync: (runId) =>
    set((s) => {
      if (!(runId in s.inFlightSyncs)) return s;
      const next = { ...s.inFlightSyncs };
      delete next[runId];
      return { inFlightSyncs: next };
    }),

  recordSyncWarnings: (runId, warnings) =>
    set((s) => ({
      lastSyncWarningsByRun: {
        ...s.lastSyncWarningsByRun,
        [runId]: [...warnings],
      },
    })),

  clearRunSession: (runId) =>
    set((s) => {
      const nextSyncs = { ...s.inFlightSyncs };
      const nextWarnings = { ...s.lastSyncWarningsByRun };
      delete nextSyncs[runId];
      delete nextWarnings[runId];
      return {
        inFlightSyncs: nextSyncs,
        lastSyncWarningsByRun: nextWarnings,
      };
    }),
}));
