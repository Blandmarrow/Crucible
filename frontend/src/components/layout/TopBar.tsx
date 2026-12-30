import { useState, useEffect, useMemo } from "react";
import { useNavigate } from "react-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { runsApi, PAUSED_RUNS_KEY, type Run } from "../../api/runs";
import {
  ACTIVE_PLANS_KEY,
  ACTIVE_PLAN_STATUS_QUERY,
  plansApi,
  type AnalystPlan,
} from "../../api/plans";
import { PROVIDER_RUNTIME_KEY, providersApi } from "../../api/providers";
import { useJobStore } from "../../store/jobStore";
import { useUploadStore } from "../../store/uploadStore";
import { useChatStore } from "../../store/chatStore";
import { useAllJobsSSE } from "../../hooks/useSSE";
import { useTopBarJobEvents } from "../../hooks/useTopBarJobEvents";
import ConfirmDialog from "../common/ConfirmDialog";
import CrucibleMark from "../common/CrucibleMark";
import { usePaneStore } from "../../store/paneStore";
import { BookOpen, Columns2, Keyboard, RefreshCw } from "lucide-react";
import { handleToolbarArrowKeys } from "../../utils/keyboard";
import Breadcrumbs from "./Breadcrumbs";
import PausedPlansPill from "./PausedPlansPill";
import PausedRunsPill from "./PausedRunsPill";
import TopBarJobStatus from "./TopBarJobStatus";
import { PAUSED_PLAN_STATUSES, RESTART_SLOW_MS } from "./topBarConstants";

export default function TopBar({
  onOpenDocs,
  onOpenShortcuts,
}: {
  onOpenDocs?: () => void;
  onOpenShortcuts?: () => void;
}) {
  useAllJobsSSE();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const jobs = useJobStore((s) => s.activeJobs);
  const runningJob = [...jobs.values()].find((j) => j.status === "running");
  const pendingJobs = [...jobs.values()].filter((j) => j.status === "pending");
  const uploadProgress = useUploadStore((s) => s.progress);
  const activeStreamCount = useChatStore((s) =>
    Object.values(s.streams).filter((st) => st.phase !== "ended").length,
  );

  // A paused automated run holds no job, so nothing else on screen shows it, and a
  // server restart pauses every running run. Slow poll, plus a refetch whenever a job
  // changes status (statuses only, so progress ticks do not refetch). RunsPage refreshes
  // this key when its own list changes.
  const { data: pausedRuns = [] } = useQuery({
    queryKey: PAUSED_RUNS_KEY,
    queryFn: () => runsApi.list(undefined, "paused"),
    refetchInterval: 30_000,
  });

  // Active & paused Analyst plans across datasets (mirrors PAUSED_RUNS_KEY).
  const { data: activePlans = [] } = useQuery({
    queryKey: ACTIVE_PLANS_KEY,
    queryFn: () => plansApi.listAll(ACTIVE_PLAN_STATUS_QUERY),
    refetchInterval: (q) =>
      (q.state.data ?? []).some((p) => p.status === "running" || p.status === "waking")
        ? 5_000
        : 30_000,
  });

  const pausedPlans = useMemo(
    () => activePlans.filter((p) => PAUSED_PLAN_STATUSES.has(p.status)),
    [activePlans],
  );
  const runningPlans = useMemo(
    () => activePlans.filter((p) => p.status === "running" || p.status === "waking"),
    [activePlans],
  );

  // Provider-agnostic local GPU contention / slot-wait status (hidden when idle or remote).
  // Skip idle polling completely when no local providers and handoff is off; provider or
  // threshold mutations invalidate PROVIDER_RUNTIME_KEY to wake it up immediately.
  const hasLiveWork = !!runningJob || pendingJobs.length > 0 || runningPlans.length > 0 || activeStreamCount > 0;
  const { data: runtimeStatus } = useQuery({
    queryKey: PROVIDER_RUNTIME_KEY,
    queryFn: providersApi.runtimeStatus,
    refetchInterval: (q) => {
      const d = q.state.data;
      if (d && !d.has_local_providers && !d.handoff_enabled && !d.urgent_status) return false;
      return hasLiveWork ? 3_000 : 15_000;
    },
    staleTime: 2_000,
    retry: false,
  });
  const urgentGpu = runtimeStatus?.urgent_status ?? null;

  const jobStatusKey = useJobStore((s) => {
    let key = "";
    for (const j of s.activeJobs.values()) key += `${j.job_id}:${j.status};`;
    return key;
  });
  useEffect(() => {
    if (jobStatusKey) {
      qc.invalidateQueries({ queryKey: PAUSED_RUNS_KEY });
      qc.invalidateQueries({ queryKey: ACTIVE_PLANS_KEY });
      qc.invalidateQueries({ queryKey: PROVIDER_RUNTIME_KEY });
    }
  }, [jobStatusKey, qc]);

  function openPlanInChat(plan: AnalystPlan) {
    useChatStore.getState().setOpenChat(plan.dataset_id, plan.chat_id);
    const paneStore = usePaneStore.getState();
    if (paneStore.enabled) {
      // Sync Pane 1 directly so switching chat threads works even when Pane 1 is already
      // on `/datasets/${dataset_id}/chat` (where pathname does not change).
      paneStore.syncFromRoute({ page: "chat", datasetId: plan.dataset_id, chatId: plan.chat_id });
    }
    navigate(`/datasets/${plan.dataset_id}/chat`);
  }

  function openRunInRunsPage(run: Run) {
    const paneStore = usePaneStore.getState();
    if (paneStore.enabled) {
      paneStore.syncFromRoute({ page: "runs", datasetId: run.dataset_id });
    }
    navigate(`/datasets/${run.dataset_id}/runs?tab=comfy`);
  }

  const [showConfirm, setShowConfirm] = useState(false);
  const [shuttingDown, setShuttingDown] = useState(false);
  const [showRestartConfirm, setShowRestartConfirm] = useState(false);
  const [restarting, setRestarting] = useState(false);
  const [restartSlow, setRestartSlow] = useState(false);
  const { enabled: paneEnabled, toggleEnabled: togglePane } = usePaneStore();

  useTopBarJobEvents(jobs);

  async function handleShutdown() {
    setShowConfirm(false);
    setShuttingDown(true);
    await fetch("/api/v1/shutdown", { method: "POST" }).catch(() => {});
  }

  async function handleRestart() {
    setShowRestartConfirm(false);
    setRestarting(true);
    setRestartSlow(false);
    let oldStartTime: number | null = null;
    // Set once a probe fails or the server is unreachable — proof the old
    // process has actually gone down. Only used when we never learned the old
    // start_time (the pre-restart probe below failed): without it, the first
    // 200 we see is most likely the *old* process still shutting down, and
    // reloading into that lands the page on a dying backend.
    let sawDown = false;
    try {
      const res = await fetch("/api/v1/health", { cache: "no-store" });
      if (res.ok) oldStartTime = (await res.json()).start_time ?? null;
    } catch { /* ignore */ }
    await fetch("/api/v1/restart", { method: "POST" }).catch(() => {});

    // Poll until the server reports a *different* start_time (a new process,
    // not the dying old one). Deliberately no deadline: a cold start importing
    // torch can take minutes, and a server not running under the manage-script
    // restart loop needs a manual relaunch. A fixed cutoff that stops polling
    // strands the page here permanently even once the server is back — so
    // instead we keep watching and surface a manual escape hatch below.
    const slowAt = Date.now() + RESTART_SLOW_MS;
    for (;;) {
      await new Promise<void>((r) => setTimeout(r, 1000));
      try {
        const res = await fetch("/api/v1/health", { cache: "no-store" });
        if (res.ok) {
          const data = await res.json();
          // Known old start_time → reload when it changes. Unknown → wait until
          // we've seen the server go down first, so we don't reload into the
          // old process before it exits.
          if (oldStartTime !== null ? data.start_time !== oldStartTime : sawDown) {
            window.location.reload();
            return;
          }
        } else {
          sawDown = true;
        }
      } catch { sawDown = true; /* not up yet */ }
      if (Date.now() > slowAt) setRestartSlow(true);
    }
  }

  return (
    <>
      <header
        onKeyDown={(e) => handleToolbarArrowKeys(e)}
        style={{
          height: 49, display: "flex", alignItems: "center", gap: 16,
          padding: "0 20px", borderBottom: "1px solid var(--line)",
          background: "var(--surface-1)", flexShrink: 0,
        }}
      >
        <Breadcrumbs />
        <div style={{ flex: 1 }} />

        <TopBarJobStatus
          uploadProgress={uploadProgress}
          runningJob={runningJob}
          pendingJobs={pendingJobs}
        />
        {urgentGpu && (
          <span
            className={`badge dot ${urgentGpu.kind === "gpu_busy" ? "warn" : "info"}`}
            data-testid="topbar-gpu-status"
            title={
              urgentGpu.kind === "gpu_busy"
                ? "Local LLM server is temporarily unloaded while GPU work runs"
                : "Local LLM request is waiting for an available concurrency slot"
            }
          >
            {urgentGpu.label}
          </span>
        )}
        {runningPlans.length > 0 && (
          <button
            type="button"
            className="badge dot info"
            data-testid="topbar-running-plan"
            onClick={() => openPlanInChat(runningPlans[0])}
            style={{ cursor: "pointer" }}
            title={`Running plan: ${runningPlans[0].title || "Analyst plan"}. Click to open in Analyst chat.`}
          >
            {(() => {
              const p = runningPlans[0];
              const total = p.steps.length;
              const stepNum = total > 0 ? Math.min(total, (p.current_step_index ?? 0) + 1) : 0;
              return total > 0 ? `Plan running · Step ${stepNum}/${total}` : "Plan running";
            })()}
          </button>
        )}
        {pausedPlans.length > 0 && (
          <PausedPlansPill pausedPlans={pausedPlans} onOpenPlan={openPlanInChat} />
        )}
        {pausedRuns.length > 0 && (
          <PausedRunsPill pausedRuns={pausedRuns} onOpenRun={openRunInRunsPage} />
        )}
        {!runningJob && !uploadProgress && pendingJobs.length === 0 && !urgentGpu && runningPlans.length === 0 && (
          <span style={{ fontSize: 12, color: "var(--fg-dim)" }}>
            {shuttingDown ? "Shutting down…" : restarting ? "Restarting…" : "Ready"}
          </span>
        )}

        {/* In-app documentation browser */}
        {onOpenDocs && (
          <button
            className="icon-btn"
            title="Documentation"
            aria-label="Documentation"
            data-testid="topbar-docs-btn"
            type="button"
            onClick={onOpenDocs}
          >
            <BookOpen size={15} />
          </button>
        )}

        {/* Keyboard shortcuts cheat sheet */}
        {onOpenShortcuts && (
          <button
            className="icon-btn"
            title="Keyboard shortcuts (?)"
            aria-label="Keyboard shortcuts"
            type="button"
            onClick={onOpenShortcuts}
          >
            <Keyboard size={15} />
          </button>
        )}

        {/* Split view toggle */}
        <button
          className="icon-btn"
          title={paneEnabled ? "Exit split view" : "Enter split view"}
          type="button"
          onClick={togglePane}
          style={{ color: paneEnabled ? "var(--accent)" : undefined }}
        >
          <Columns2 size={15} />
        </button>

        <button
          className="icon-btn"
          title="Restart server"
          disabled={shuttingDown || restarting}
          onClick={() => setShowRestartConfirm(true)}
          type="button"
          style={{ opacity: (shuttingDown || restarting) ? 0.4 : 1 }}
        >
          <RefreshCw size={15} />
        </button>

        <button
          className="icon-btn danger"
          title="Shut down server"
          disabled={shuttingDown || restarting}
          onClick={() => setShowConfirm(true)}
          type="button"
          style={{ opacity: (shuttingDown || restarting) ? 0.4 : 1 }}
        >
          <svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4">
            <path d="M8 2v6M4.5 4.5a5.5 5.5 0 107 0"/>
          </svg>
        </button>
      </header>

      {showConfirm && (
        <ConfirmDialog
          title="Shut down server?"
          message="This will stop the Dataset Manager server process. You will need to restart it from the terminal."
          confirmLabel="Shut down"
          danger
          onConfirm={handleShutdown}
          onCancel={() => setShowConfirm(false)}
        />
      )}
      {showRestartConfirm && (
        <ConfirmDialog
          title="Restart server?"
          message="The server will restart automatically. Any running jobs will be interrupted."
          confirmLabel="Restart"
          onConfirm={handleRestart}
          onCancel={() => setShowRestartConfirm(false)}
        />
      )}
      {restarting && (
        <div style={{
          position: "fixed", inset: 0, zIndex: 10000,
          background: "var(--bg)",
          display: "flex", flexDirection: "column",
          alignItems: "center", justifyContent: "center", gap: 28,
        }}>
          <CrucibleMark size={132} animated />
          <div style={{ textAlign: "center", maxWidth: 380 }}>
            <div style={{ fontSize: 15, fontWeight: 600, letterSpacing: "-0.01em" }}>
              Restarting…
            </div>
            <div style={{
              marginTop: 6, fontSize: 12, color: "var(--fg-dim)",
              fontFamily: "Geist Mono, monospace",
            }}>
              waiting for the server to come back
            </div>
            {restartSlow && (
              <div style={{ marginTop: 20 }}>
                <div style={{ fontSize: 12.5, color: "var(--fg-mute)", lineHeight: 1.5 }}>
                  This is taking longer than usual. Still watching for the server —
                  the page reloads by itself the moment it answers. If it never does,
                  check the terminal: the server only comes back on its own when it
                  was started with <span className="mono">manage</span>.
                </div>
                <button
                  type="button"
                  className="btn sm"
                  style={{ marginTop: 12 }}
                  onClick={() => window.location.reload()}
                >
                  Reload now
                </button>
              </div>
            )}
          </div>
        </div>
      )}
    </>
  );
}
