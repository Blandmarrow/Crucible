import { useEffect, useMemo, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { datasetsApi } from "../api/datasets";
import { versioningApi } from "../api/versioning";
import { runsApi, isLiveRun, PAUSED_RUNS_KEY } from "../api/runs";
import { ACTIVE_PLANS_KEY, ACTIVE_PLAN_STATUS_QUERY, plansApi } from "../api/plans";
import { trainingApi, trainingRunsKey } from "../api/training";
import { useChatStore } from "../store/chatStore";
import { useJobStore } from "../store/jobStore";
import {
  RECENT_DATASETS_MAX,
  SIDEBAR_AUTOMATE_COLLAPSED_KEY,
  getRecentDatasetIds,
  getSidebarAutomateCollapsed,
  recordRecentDatasetId,
} from "../constants/storage";
import type { Branch, Dataset } from "../types";

export interface SidebarData {
  datasets: Dataset[] | undefined;
  datasetsFetched: boolean;
  dataset: Dataset | undefined;
  branches: Branch[];
  recentDatasets: Dataset[];
  automateCollapsed: boolean;
  toggleAutomate: () => void;
  activeBranch: Branch | undefined;
  imgCount: number | undefined;
  healthOpenCount: number;
  healthTailColor: string;
  runsActiveOrPausedCount: number;
  runsHasPaused: boolean;
  runsHasRunning: boolean;
  analystActive: boolean;
  trainingRunCount: number;
}

export function useSidebarData(datasetId: string | undefined): SidebarData {
  const qc = useQueryClient();

  const [automateCollapsed, setAutomateCollapsed] = useState<boolean>(getSidebarAutomateCollapsed);
  const [recentIds, setRecentIds] = useState<string[]>(getRecentDatasetIds);

  useEffect(() => {
    if (!datasetId) return;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- syncs MRU list persisted in localStorage on dataset navigation
    setRecentIds(recordRecentDatasetId(datasetId));
  }, [datasetId]);

  function toggleAutomate() {
    setAutomateCollapsed((prev) => {
      const next = !prev;
      try {
        localStorage.setItem(SIDEBAR_AUTOMATE_COLLAPSED_KEY, String(next));
      } catch { /* ignore */ }
      return next;
    });
  }

  // Shared ["datasets"] cache: powers the Datasets count badge, Global RECENT DATASETS,
  // and the Dataset switcher popover without redundant fetches.
  const { data: datasets, isFetched: datasetsFetched } = useQuery({
    queryKey: ["datasets"],
    queryFn: datasetsApi.list,
    staleTime: 30_000,
  });

  const { data: dataset } = useQuery({
    queryKey: ["dataset", datasetId],
    queryFn: () => datasetsApi.get(datasetId!),
    enabled: !!datasetId,
    staleTime: 30_000,
  });

  const { data: branches = [] } = useQuery({
    queryKey: ["branches", datasetId],
    queryFn: () => versioningApi.listBranches(datasetId!),
    enabled: !!datasetId,
    staleTime: 30_000,
  });

  // Shared caches with TopBar / RunsPage for live status indicators.
  const { data: activePlans = [] } = useQuery({
    queryKey: ACTIVE_PLANS_KEY,
    queryFn: () => plansApi.listAll(ACTIVE_PLAN_STATUS_QUERY),
    staleTime: 10_000,
  });
  const { data: pausedRuns = [] } = useQuery({
    queryKey: PAUSED_RUNS_KEY,
    queryFn: () => runsApi.list(undefined, "paused"),
    staleTime: 10_000,
  });
  const { data: datasetRuns = [] } = useQuery({
    queryKey: ["runs", datasetId],
    queryFn: () => runsApi.list(datasetId!),
    enabled: !!datasetId,
    staleTime: 30_000,
    refetchInterval: (q) => ((q.state.data ?? []).some((r) => r.status === "running") ? 2_000 : false),
  });
  const { data: trainingRuns = [] } = useQuery({
    queryKey: trainingRunsKey(datasetId ?? ""),
    queryFn: () => trainingApi.listRuns(datasetId!),
    enabled: !!datasetId,
    staleTime: 30_000,
  });

  // Mirror RunsPage: refetch this dataset's runs whenever one of its jobs starts, ends,
  // or changes status (statuses only, so progress ticks do not refetch).
  const datasetJobsKey = useJobStore((s) => {
    if (!datasetId) return "";
    let key = "";
    for (const j of s.activeJobs.values()) {
      if (j.dataset_id === datasetId) key += `${j.job_id}:${j.status};`;
    }
    return key;
  });
  useEffect(() => {
    if (datasetId && datasetJobsKey) {
      qc.invalidateQueries({ queryKey: ["runs", datasetId] });
    }
  }, [datasetJobsKey, datasetId, qc]);

  // Mirror RunsPage: when a run pauses, resumes, or cancels while RunsPage is unmounted,
  // refresh TopBar's paused-runs pill without waiting for PAUSED_RUNS_KEY's staleTime.
  const pausedDatasetRunsKey = datasetRuns
    .filter((r) => r.status === "paused")
    .map((r) => r.id)
    .join(",");
  const prevPausedRunsKeyRef = useRef<string | null>(null);
  useEffect(() => {
    if (prevPausedRunsKeyRef.current !== null && prevPausedRunsKeyRef.current !== pausedDatasetRunsKey) {
      qc.invalidateQueries({ queryKey: PAUSED_RUNS_KEY });
    }
    prevPausedRunsKeyRef.current = pausedDatasetRunsKey;
  }, [pausedDatasetRunsKey, qc]);

  const hasActiveStreamForDataset = useChatStore((s) =>
    !!datasetId && Object.values(s.streams).some((st) => st.datasetId === datasetId && st.phase !== "ended"),
  );

  const activeBranch = branches.find((b) => b.id === dataset?.current_branch_id) ?? branches[0];
  const imgCount = dataset?.image_count;
  const healthSummary = dataset?.health_summary ?? null;
  const healthOpenCount = healthSummary ? (healthSummary.error + healthSummary.warn) : 0;
  const healthTailColor = healthSummary && healthSummary.error > 0 ? "var(--bad)" : "var(--warn)";

  // Plans & ComfyUI runs active/paused for the active dataset.
  const dsPlans = useMemo(
    () => (datasetId ? activePlans.filter((p) => p.dataset_id === datasetId) : []),
    [activePlans, datasetId],
  );
  const dsRunningPlan = dsPlans.some((p) => p.status === "running" || p.status === "waking");
  const dsPausedPlans = dsPlans.filter(
    (p) => p.status === "paused" || p.status === "awaiting_calibration" || p.status === "paused_budget" || p.status === "paused_error",
  );
  const dsLiveRuns = useMemo(() => {
    if (!datasetId) return [];
    const byId = new Map<string, { status: string }>();
    for (const r of datasetRuns) if (isLiveRun(r)) byId.set(r.id, r);
    for (const r of pausedRuns) if (r.dataset_id === datasetId) byId.set(r.id, r);
    return [...byId.values()];
  }, [datasetId, datasetRuns, pausedRuns]);

  const runsActiveOrPausedCount = dsLiveRuns.length + dsPlans.length;
  const runsHasPaused = dsPausedPlans.length > 0 || dsLiveRuns.some((r) => r.status === "paused");
  const runsHasRunning = dsRunningPlan || dsLiveRuns.some((r) => r.status === "running");
  const analystActive = hasActiveStreamForDataset || dsRunningPlan;

  // Global view RECENT DATASETS: MRU-opened IDs intersected with live datasets, filled
  // up to 6 with most recently updated live datasets.
  const recentDatasets = useMemo(() => {
    const list = datasets ?? [];
    if (list.length === 0) return [];
    const byId = new Map(list.map((d) => [d.id, d]));
    const picked: Dataset[] = [];
    const seen = new Set<string>();
    for (const id of recentIds) {
      const ds = byId.get(id);
      if (ds && !seen.has(ds.id)) {
        picked.push(ds);
        seen.add(ds.id);
      }
      if (picked.length >= RECENT_DATASETS_MAX) return picked;
    }
    const restByUpdated = [...list]
      .filter((d) => !seen.has(d.id))
      .sort((a, b) => new Date(b.updated_at).getTime() - new Date(a.updated_at).getTime());
    for (const ds of restByUpdated) {
      picked.push(ds);
      if (picked.length >= RECENT_DATASETS_MAX) break;
    }
    return picked;
  }, [datasets, recentIds]);

  return {
    datasets,
    datasetsFetched,
    dataset,
    branches,
    recentDatasets,
    automateCollapsed,
    toggleAutomate,
    activeBranch,
    imgCount,
    healthOpenCount,
    healthTailColor,
    runsActiveOrPausedCount,
    runsHasPaused,
    runsHasRunning,
    analystActive,
    trainingRunCount: trainingRuns.length,
  };
}
