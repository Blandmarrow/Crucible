import { useState, useEffect, useMemo, useRef, type KeyboardEvent as ReactKeyboardEvent } from "react";
import { Link, useMatch, useNavigate } from "react-router";
import { useQuery, useQueryClient, type QueryKey } from "@tanstack/react-query";
import toast from "react-hot-toast";
import { datasetsApi } from "../../api/datasets";
import { jobsApi } from "../../api/jobs";
import { runsApi, PAUSED_RUNS_KEY, type Run } from "../../api/runs";
import {
  ACTIVE_PLANS_KEY,
  ACTIVE_PLAN_STATUS_QUERY,
  plansApi,
  type AnalystPlan,
} from "../../api/plans";
import { PROVIDER_RUNTIME_KEY, providersApi } from "../../api/providers";
import { datasetExportsKey } from "../../api/export";
import { useJobStore } from "../../store/jobStore";
import { useUploadStore } from "../../store/uploadStore";
import { useChatStore } from "../../store/chatStore";
import { useAllJobsSSE } from "../../hooks/useSSE";
import ConfirmDialog from "../common/ConfirmDialog";
import CrucibleMark from "../common/CrucibleMark";
import { usePaneStore } from "../../store/paneStore";
import { TERMINAL_JOB_STATUSES } from "../../constants/jobs";
import { invalidateDetectionQueries } from "../../utils/detectionQueries";
import { showImportSummaryToast } from "../../utils/importToast";
import { formatReflagSuccessMessage } from "../../utils/reflagToast";
import { invalidateAttributeScope, invalidateDatasetContentScope } from "../../constants/queryKeys";
import { createThrottledInvalidator } from "../../utils/throttledInvalidate";
import { BookOpen, ChevronDown, Columns2, Keyboard, RefreshCw } from "lucide-react";
import { usePopover } from "../../hooks/usePopover";
import { handleToolbarArrowKeys } from "../../utils/keyboard";

// Jobs that import/produce images incrementally — refresh the gallery each time
// the done-count advances, not only on completion (#39, ComfyUI queue).
// How long a restart may take before the overlay offers a manual way out. The
// server is still polled after this — it only changes what the overlay says.
const RESTART_SLOW_MS = 25_000;

const LIVE_IMAGE_JOB_TYPES = new Set(["caption", "caption_pipeline", "comfy_generate", "video_extract", "video_reextract"]);
// `run_gate`: an automated run's gate flags images and moves them to `rejects/`.
const IMAGE_MODIFYING_JOB_TYPES = new Set(["batch_upscale", "batch_lut", "crop_upscale", "crop_to_detection", "batch_inpaint", "quality_score", "quality_reflag", "caption", "caption_pipeline", "comfy_generate", "video_extract", "video_reextract", "run_gate", "analyst_action"]);
const DATASET_MODIFYING_JOB_TYPES = new Set(["duplicate", "import"]);
// Deliberately in neither set above: comfy_prompts writes queue rows, not images,
// so the image/dataset invalidations would all be pointless. It gets its own
// branch below because its whole point is surviving the modal that started it.
const PROMPT_JOB_TYPE = "comfy_prompts";
const OUTLINE_JOB_TYPE = "comfy_outline";
const REWRITE_JOB_TYPE = "comfy_rewrite";
// The eight jobs that re-cut an image thumbnail as a best-effort post-commit
// epilogue. Each reports a `thumbnails_stale` count; the branch below is the one
// place that turns it into something the user sees. It lives here rather than in
// the forms that start these jobs (LutForm, UpscaleForm, InpaintForm,
// BulkEditPage, SelectionToolbar, ImageDetailPage's three handlers,
// ReextractFramesForm, RestoreConfirmModal, BranchSelector) because TopBar is
// always mounted — and a 400-frame re-extraction is exactly the job you walk
// away from. Restore and checkout regenerate thumbnails in Pass 3b.
const THUMBNAIL_EPILOGUE_JOB_TYPES = new Set([
  "batch_lut", "batch_upscale", "crop_upscale", "crop_to_detection", "batch_inpaint",
  "video_reextract", "restore_snapshot", "checkout_branch",
]);

const PAGE_LABELS: Record<string, string> = {
  gallery: "Gallery",
  captioning: "Captioning",
  quality: "Score images",
  stats: "Stats",
  health: "Health",
  export: "Export",
  image: "Image detail",
  video: "Video",
  comfy: "ComfyUI",
  chat: "Analyst",
  "bulk-edit": "Bulk Edit",
  consolidate: "Consolidate Tags",
  versions: "Versions",
  runs: "Runs",
};

const PAUSED_PLAN_STATUSES = new Set([
  "paused",
  "awaiting_calibration",
  "paused_budget",
  "paused_error",
]);

function planPauseReasonShort(plan: AnalystPlan): string {
  if (plan.status === "awaiting_calibration") return "calibration";
  if (plan.status === "paused_budget") return "budget";
  if (plan.status === "paused_error") return "error";
  const reason = (plan.pause_reason ?? "").toLowerCase();
  if (reason.includes("audit")) return "audit";
  if (reason.includes("calibration")) return "calibration";
  if (reason.includes("budget")) return "budget";
  const curStep = plan.steps[plan.current_step_index];
  if (curStep?.kind === "visual_audit") return "audit";
  return "paused";
}

function handlePopoverArrowKeys(e: ReactKeyboardEvent<HTMLElement>) {
  if (e.key !== "ArrowDown" && e.key !== "ArrowUp" && e.key !== "Home" && e.key !== "End") return;
  const items = Array.from(
    e.currentTarget.querySelectorAll<HTMLElement>(".sidebar-switcher-item"),
  );
  if (items.length === 0) return;
  const active = document.activeElement as HTMLElement | null;
  const idx = active ? items.indexOf(active) : -1;
  e.preventDefault();
  e.stopPropagation();
  let next = 0;
  if (e.key === "ArrowDown") next = idx >= 0 ? (idx + 1) % items.length : 0;
  else if (e.key === "ArrowUp") next = idx >= 0 ? (idx - 1 + items.length) % items.length : items.length - 1;
  else if (e.key === "End") next = items.length - 1;
  items[next]?.focus();
}

function PausedPlansPill({
  pausedPlans,
  onOpenPlan,
}: {
  pausedPlans: AnalystPlan[];
  onOpenPlan: (plan: AnalystPlan) => void;
}) {
  const { open, setOpen, anchorRef, triggerRef } = usePopover<HTMLDivElement>();
  const distinctDatasetCount = useMemo(
    () => new Set(pausedPlans.map((p) => p.dataset_id)).size,
    [pausedPlans],
  );
  const isMultiDataset = pausedPlans.length > 1 && distinctDatasetCount > 1;

  useEffect(() => {
    if (!isMultiDataset && open) setOpen(false);
  }, [isMultiDataset, open, setOpen]);

  if (pausedPlans.length === 0) return null;

  if (pausedPlans.length === 1) {
    const plan = pausedPlans[0];
    return (
      <button
        type="button"
        className="badge dot warn"
        data-testid="topbar-paused-plans"
        onClick={() => onOpenPlan(plan)}
        style={{ cursor: "pointer" }}
        title={`Paused plan: ${plan.title || "Analyst plan"}. Click to review or resume in Analyst chat.`}
      >
        Plan paused · {planPauseReasonShort(plan)}
      </button>
    );
  }

  if (!isMultiDataset) {
    const dsId = pausedPlans[0].dataset_id;
    const dsName = pausedPlans.find((p) => p.dataset_name)?.dataset_name || dsId.slice(0, 8);
    return (
      <Link
        to={`/datasets/${dsId}/runs?tab=plans`}
        className="badge dot warn"
        data-testid="topbar-paused-plans"
        style={{ textDecoration: "none" }}
        title={`Paused plans in ${dsName}: ${pausedPlans.map((p) => p.title || "Analyst plan").join(", ")}. Open Runs → Analyst Plans.`}
      >
        {pausedPlans.length} plans paused
      </Link>
    );
  }

  return (
    <div ref={anchorRef} style={{ position: "relative" }}>
      <button
        ref={triggerRef}
        type="button"
        className="badge dot warn"
        data-testid="topbar-paused-plans"
        aria-expanded={open}
        aria-haspopup="dialog"
        style={{ cursor: "pointer" }}
        title={`Paused plans across ${distinctDatasetCount} datasets. Click to choose one to review or resume.`}
        onClick={() => setOpen((v) => !v)}
        onKeyDown={(e) => {
          if (open && e.key === "ArrowDown") {
            e.preventDefault();
            e.stopPropagation();
            anchorRef.current?.querySelector<HTMLElement>(".sidebar-switcher-item")?.focus();
          }
        }}
      >
        {pausedPlans.length} plans paused
        <ChevronDown
          size={11}
          aria-hidden="true"
          style={{
            flexShrink: 0,
            transform: open ? "rotate(180deg)" : "none",
            transition: "transform .15s",
          }}
        />
      </button>

      {open && (
        <div
          role="dialog"
          aria-label="Paused analyst plans"
          className="sidebar-switcher-popover"
          data-testid="topbar-paused-plans-popover"
          style={{
            position: "absolute",
            left: "auto",
            right: 0,
            top: "calc(100% + 4px)",
            zIndex: 60,
            minWidth: 260,
            maxWidth: 340,
          }}
          onKeyDown={handlePopoverArrowKeys}
        >
          <div
            style={{
              padding: "4px 8px 6px",
              fontSize: 10.5,
              fontWeight: 600,
              letterSpacing: ".04em",
              textTransform: "uppercase",
              color: "var(--fg-dim)",
              borderBottom: "1px solid var(--line)",
              marginBottom: 2,
            }}
          >
            Paused plans ({pausedPlans.length})
          </div>
          {pausedPlans.map((plan) => (
            <button
              key={plan.id}
              type="button"
              className="sidebar-switcher-item"
              style={{ flexDirection: "column", alignItems: "stretch", gap: 2, padding: "7px 9px" }}
              onClick={() => {
                setOpen(false);
                onOpenPlan(plan);
              }}
            >
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                <span
                  style={{
                    fontSize: 11,
                    fontWeight: 600,
                    color: "var(--fg)",
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                    whiteSpace: "nowrap",
                    minWidth: 0,
                  }}
                >
                  {plan.dataset_name || plan.dataset_id.slice(0, 8)}
                </span>
                <span className="badge warn" style={{ fontSize: 10, padding: "1px 6px", flexShrink: 0 }}>
                  {planPauseReasonShort(plan)}
                </span>
              </div>
              <span
                style={{
                  fontSize: 11.5,
                  color: "var(--fg-mute)",
                  overflow: "hidden",
                  textOverflow: "ellipsis",
                  whiteSpace: "nowrap",
                }}
              >
                {plan.title || "Analyst plan"}
              </span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

function PausedRunsPill({
  pausedRuns,
  onOpenRun,
}: {
  pausedRuns: Run[];
  onOpenRun: (run: Run) => void;
}) {
  const { open, setOpen, anchorRef, triggerRef } = usePopover<HTMLDivElement>();
  const distinctDatasetCount = useMemo(
    () => new Set(pausedRuns.map((r) => r.dataset_id)).size,
    [pausedRuns],
  );
  const isMultiDataset = pausedRuns.length > 1 && distinctDatasetCount > 1;

  const { data: datasets = [] } = useQuery({
    queryKey: ["datasets"],
    queryFn: datasetsApi.list,
    staleTime: 30_000,
    enabled: isMultiDataset,
  });

  const datasetNameById = useMemo(
    () => new Map(datasets.map((ds) => [ds.id, ds.name])),
    [datasets],
  );

  useEffect(() => {
    if (!isMultiDataset && open) setOpen(false);
  }, [isMultiDataset, open, setOpen]);

  if (pausedRuns.length === 0) return null;

  if (!isMultiDataset) {
    return (
      <Link
        to={`/datasets/${pausedRuns[0].dataset_id}/runs?tab=comfy`}
        className="badge dot warn"
        data-testid="topbar-paused-runs"
        style={{ textDecoration: "none" }}
        title={`Paused: ${pausedRuns.map((r) => r.name).join(", ")}. Open the Runs page to resume or cancel.`}
      >
        {pausedRuns.length === 1 ? "Run paused" : `${pausedRuns.length} runs paused`}
      </Link>
    );
  }

  return (
    <div ref={anchorRef} style={{ position: "relative" }}>
      <button
        ref={triggerRef}
        type="button"
        className="badge dot warn"
        data-testid="topbar-paused-runs"
        aria-expanded={open}
        aria-haspopup="dialog"
        style={{ cursor: "pointer" }}
        title={`Paused runs across ${distinctDatasetCount} datasets. Click to choose one to open.`}
        onClick={() => setOpen((v) => !v)}
        onKeyDown={(e) => {
          if (open && e.key === "ArrowDown") {
            e.preventDefault();
            e.stopPropagation();
            anchorRef.current?.querySelector<HTMLElement>(".sidebar-switcher-item")?.focus();
          }
        }}
      >
        {pausedRuns.length} runs paused
        <ChevronDown
          size={11}
          aria-hidden="true"
          style={{
            flexShrink: 0,
            transform: open ? "rotate(180deg)" : "none",
            transition: "transform .15s",
          }}
        />
      </button>

      {open && (
        <div
          role="dialog"
          aria-label="Paused runs"
          className="sidebar-switcher-popover"
          data-testid="topbar-paused-runs-popover"
          style={{
            position: "absolute",
            left: "auto",
            right: 0,
            top: "calc(100% + 4px)",
            zIndex: 60,
            minWidth: 260,
            maxWidth: 340,
          }}
          onKeyDown={handlePopoverArrowKeys}
        >
          <div
            style={{
              padding: "4px 8px 6px",
              fontSize: 10.5,
              fontWeight: 600,
              letterSpacing: ".04em",
              textTransform: "uppercase",
              color: "var(--fg-dim)",
              borderBottom: "1px solid var(--line)",
              marginBottom: 2,
            }}
          >
            Paused runs ({pausedRuns.length})
          </div>
          {pausedRuns.map((run) => {
            const dsName = datasetNameById.get(run.dataset_id) || run.dataset_id.slice(0, 8);
            return (
              <button
                key={run.id}
                type="button"
                className="sidebar-switcher-item"
                style={{ flexDirection: "column", alignItems: "stretch", gap: 2, padding: "7px 9px" }}
                onClick={() => {
                  setOpen(false);
                  onOpenRun(run);
                }}
              >
                <span
                  style={{
                    fontSize: 11,
                    fontWeight: 600,
                    color: "var(--fg)",
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                    whiteSpace: "nowrap",
                  }}
                >
                  {dsName}
                </span>
                <span
                  style={{
                    fontSize: 11.5,
                    color: "var(--fg-mute)",
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                    whiteSpace: "nowrap",
                  }}
                >
                  {run.name || "Automated run"}
                </span>
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}

function Breadcrumbs() {
  const dsMatch = useMatch("/datasets/:datasetId/*");
  const datasetId = dsMatch?.params?.datasetId;
  const rest = dsMatch?.params?.["*"] ?? "";
  const segment = rest.split("/")[0];
  const pageLabel = PAGE_LABELS[segment] ?? segment;
  const isBooruMatch = useMatch("/booru");
  const isDatasetsMatch = useMatch("/datasets");
  const isFileBrowserMatch = useMatch("/file-browser");
  const isSettingsMatch = useMatch("/settings");
  const isLogsMatch = useMatch("/logs");
  const isCompareMatch = useMatch("/compare");

  const { data: dataset } = useQuery({
    queryKey: ["dataset", datasetId],
    queryFn: () => datasetsApi.get(datasetId!),
    enabled: !!datasetId,
    staleTime: 30_000,
  });

  if (isBooruMatch) {
    return (
      <div className="crumbs">
        <Link to="/datasets">Datasets</Link>
        <span className="sep">/</span>
        <span className="here">Booru Browser</span>
      </div>
    );
  }
  if (isFileBrowserMatch) {
    return <div className="crumbs"><span className="here">File Browser</span></div>;
  }
  if (isSettingsMatch) {
    return <div className="crumbs"><span className="here">Settings</span></div>;
  }
  if (isLogsMatch) {
    return <div className="crumbs"><span className="here">Logs</span></div>;
  }
  if (isCompareMatch) {
    return <div className="crumbs"><span className="here">Compare</span></div>;
  }
  if (isDatasetsMatch) {
    return <div className="crumbs"><span className="here">Datasets</span></div>;
  }
  if (datasetId) {
    return (
      <div className="crumbs" style={{ minWidth: 0, overflow: "hidden" }}>
        <Link to="/datasets">Datasets</Link>
        <span className="sep">/</span>
        <Link to={`/datasets/${datasetId}/gallery`} style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", maxWidth: 160 }}>
          {dataset?.name ?? "…"}
        </Link>
        {pageLabel && (
          <>
            <span className="sep">/</span>
            <span className="here">{pageLabel}</span>
          </>
        )}
      </div>
    );
  }
  return <div className="crumbs"><span className="here">Crucible</span></div>;
}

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

  // Page-level job watchers (e.g. in ImageDetailPage) stop when the component
  // unmounts, so jobs that finish after navigation never invalidate the gallery.
  // TopBar is always mounted, making it the right place for this side effect.
  const processedJobsRef = useRef<Set<string>>(new Set());
  const captionDoneRef = useRef<Map<string, number>>(new Map());
  const promptDoneRef = useRef<Map<string, number>>(new Map());
  const promptTerminalRef = useRef<Set<string>>(new Set());
  const outlineTerminalRef = useRef<Set<string>>(new Set());
  const rewriteTerminalRef = useRef<Set<string>>(new Set());
  const rewriteDoneRef = useRef<Map<string, number>>(new Map());
  // The live branch's per-dataset refetches, at most one per 2 s (M9 stage 11).
  const liveRefetch = useMemo(() => createThrottledInvalidator(qc), [qc]);
  useEffect(() => () => liveRefetch.cancelAll(), [liveRefetch]);
  useEffect(() => {
    jobs.forEach((progress, jobId) => {
      // Prompt-generation jobs (ComfyUI "generate until N"): rows land per batch,
      // and the modal that started the job may be closed — so the refresh and the
      // outcome toast both have to live here, in a component that never unmounts.
      if (progress.job_type === PROMPT_JOB_TYPE) {
        const done = progress.done ?? 0;
        // Skip optimistic cancel writes here too, or the outcome toast fires at
        // click time and promptTerminalRef dedups the real terminal event away.
        const terminal = TERMINAL_JOB_STATUSES.has(progress.status) && !progress.optimistic;
        const advanced = done > (promptDoneRef.current.get(jobId) ?? -1);
        if (progress.status === "running" && advanced) promptDoneRef.current.set(jobId, done);
        if ((progress.status === "running" && advanced) || terminal) {
          if (progress.plan_id) {
            qc.invalidateQueries({ queryKey: ["comfy", "rows", progress.plan_id] });
            // GeneratePromptsModal may still be open showing its "N in queue"
            // count off this key, and rows land per batch.
            qc.invalidateQueries({ queryKey: ["comfy", "prompts", progress.plan_id] });
          }
          if (progress.dataset_id) qc.invalidateQueries({ queryKey: ["comfy", "plans", progress.dataset_id] });
        }
        if (terminal && !promptTerminalRef.current.has(jobId)) {
          promptTerminalRef.current.add(jobId);
          promptDoneRef.current.delete(jobId);
          const requested = progress.requested;
          if (progress.status === "completed") {
            if (requested !== undefined && done < requested) {
              // Rows genuinely exist, so this is not a failure — check the job row so a
              // daily-budget stop is distinguished from a model stopping early.
              jobsApi.get(jobId).then((job) => {
                const r = job.result_data ?? {};
                if (r.stop_reason === "daily_budget") {
                  const detail = typeof r.error === "string" && r.error ? r.error : "the daily billed token budget was reached";
                  toast(`Added ${done} of ${requested} prompts — stopped: ${detail}`,
                    { icon: "⚠️", duration: 9000 });
                } else {
                  toast(`Added ${done} of ${requested} prompts — the model stopped producing new ones`,
                    { icon: "⚠️", duration: 6000 });
                }
              }).catch(() => {
                toast(`Added ${done} of ${requested} prompts — the model stopped producing new ones`,
                  { icon: "⚠️", duration: 6000 });
              });
            } else {
              toast.success(`Added ${done} generated prompt${done !== 1 ? "s" : ""} to the queue`);
            }
          } else if (progress.status === "failed") {
            toast.error(progress.message || "Prompt generation failed");
          } else {
            toast(`Prompt generation stopped — ${done} prompt${done !== 1 ? "s" : ""} kept`);
          }
        }
      }
      // Blueprint outline (ComfyUI "Draft from a description"): the job saves a draft on
      // the blueprint, so the Blueprint tab's banner needs a refetch and the user a toast.
      if (progress.job_type === OUTLINE_JOB_TYPE) {
        if (TERMINAL_JOB_STATUSES.has(progress.status) && !progress.optimistic && !outlineTerminalRef.current.has(jobId)) {
          outlineTerminalRef.current.add(jobId);
          if (progress.plan_id) {
            qc.invalidateQueries({ queryKey: ["comfy", "blueprint", progress.plan_id] });
            qc.invalidateQueries({ queryKey: ["comfy", "blueprint-draft", progress.plan_id] });
          }
          if (progress.status === "completed") {
            toast.success("Blueprint draft ready — review it on the Blueprint tab");
          } else if (progress.status === "failed") {
            toast.error(progress.message || "Blueprint draft failed");
          } else {
            toast("Blueprint draft stopped");
          }
        }
      }
      // Prompt rewrite (ComfyUI blueprint "Rewrite"): rows change in place and the modal
      // that started it may be closed, so the refresh and the toast live here. Its own
      // type, never read as comfy_prompts: it writes `rewritten`, not `created`.
      if (progress.job_type === REWRITE_JOB_TYPE) {
        // Rows change per batch: refresh the table as each lands, as the comfy_prompts
        // branch does, so it never shows template text the pass has already replaced.
        // The Rewrite button's count and the preview's "N to rewrite" read the same rows,
        // so they refresh per batch too, or they sit on the starting count until the end.
        const done = progress.done ?? 0;
        if (progress.status === "running" && done > (rewriteDoneRef.current.get(jobId) ?? -1)) {
          rewriteDoneRef.current.set(jobId, done);
          if (progress.plan_id) {
            qc.invalidateQueries({ queryKey: ["comfy", "rows", progress.plan_id] });
            qc.invalidateQueries({ queryKey: ["comfy", "blueprint-rewrite", progress.plan_id] });
            qc.invalidateQueries({ queryKey: ["comfy", "blueprint-preview", progress.plan_id] });
          }
        }
        if (TERMINAL_JOB_STATUSES.has(progress.status) && !progress.optimistic && !rewriteTerminalRef.current.has(jobId)) {
          rewriteTerminalRef.current.add(jobId);
          const planId = progress.plan_id;
          if (planId) {
            qc.invalidateQueries({ queryKey: ["comfy", "rows", planId] });
            qc.invalidateQueries({ queryKey: ["comfy", "blueprint-preview", planId] });
            qc.invalidateQueries({ queryKey: ["comfy", "blueprint-rewrite", planId] });
            qc.invalidateQueries({ queryKey: ["comfy", "prompts", planId] });
          }
          const status = progress.status;
          const plural = (n: number, w: string) => `${n} ${w}${n !== 1 ? "s" : ""}`;
          jobsApi.get(jobId).then((job) => {
            const r = job.result_data ?? {};
            const rewritten = Number(r.rewritten ?? 0);
            if (status === "completed") {
              const kept = Number(r.leaves_failed ?? 0);
              const leaves = Number(r.leaves_done ?? 0);
              const left = Number(r.requested ?? rewritten) - rewritten;
              const msg = `Rewrote ${plural(rewritten, "prompt")} in ${plural(leaves, "folder")}`
                + (kept > 0 ? `; ${plural(kept, "folder")} kept their templates` : "");
              // A run that stopped early, or left prompts behind, is not a plain success:
              // Top up refuses while those prompts wait, so say why and how many.
              const why: Record<string, string> = {
                call_budget: "the LLM call budget ran out",
                daily_budget: String(r.error || "the daily billed token budget was reached"),
                provider_error: String(r.error || "the provider refused"),
                too_many_failures: "too many folders failed",
                write_error: String(r.error || "saving a batch failed"),
              };
              const reason = why[String(r.stop_reason)];
              if (reason || left > 0) {
                toast(`${msg}. Stopped: ${reason || "some prompts could not be rewritten"} — `
                  + `${plural(left, "prompt")} still wait${left === 1 ? "s" : ""}; press Rewrite to try again`,
                  { icon: "⚠️", duration: 9000 });
              } else {
                toast.success(msg);
              }
            } else if (status === "failed") {
              toast.error(job.error_msg || progress.message || "Prompt rewrite failed");
            } else {
              toast(`Rewrite stopped — ${plural(rewritten, "prompt")} rewritten`);
            }
          }).catch(() => {
            if (status === "failed") toast.error(progress.message || "Prompt rewrite failed");
            else toast(status === "completed" ? "Prompt rewrite finished" : "Rewrite stopped");
          });
        }
      }
      // Every terminal status, not just "completed": these jobs commit per item, so
      // a cancelled or failed run has still changed real images (a ComfyUI run
      // cancelled after 3 of 10 rows imported 3 images). Only invalidating on
      // success left those changes invisible until the next full-page load.
      // But never on the cancel buttons' own optimistic status write — a row can
      // still land between the click and the cooperative cancel, and reacting at
      // click time would consume this job's one invalidation before it does. The
      // backend always emits a terminal SSE event (even for pending jobs, reaped
      // at dequeue), and useSSE clears the flag, so the real event gets through;
      // one lost to an SSE gap is synthesized by `utils/jobReconcile.ts`.
      if (
        TERMINAL_JOB_STATUSES.has(progress.status) &&
        !progress.optimistic &&
        !processedJobsRef.current.has(jobId)
      ) {
        processedJobsRef.current.add(jobId);
        captionDoneRef.current.delete(jobId);
        rewriteDoneRef.current.delete(jobId);
        // A stale thumbnail is the one outcome of these four jobs that leaves no
        // trace in the UI: the image is correct and committed, but the gallery
        // keeps drawing the old tile. Read after the `processedJobsRef` add, so
        // crop_upscale's two terminal events (its own, then job_queue's) toast
        // once. Transport is a fetch, not the SSE payload: a terminal status can
        // also be synthesized by `utils/jobReconcile.ts` after an SSE gap, and a
        // count piggybacked on the live event would be missing from that one.
        //
        // `cancelled` is included — every one of these workers commits its
        // counts above `raise_if_cancelled`. `failed` is not: `job_queue` fails a
        // raising job from a *separate* session and never persists the worker's
        // dict, so there is nothing to read.
        if (
          THUMBNAIL_EPILOGUE_JOB_TYPES.has(progress.job_type) &&
          progress.status !== "failed"
        ) {
          jobsApi.get(jobId).then((job) => {
            const stale = Number(job.result_data?.thumbnails_stale ?? 0);
            if (stale <= 0) return;
            toast(
              `${stale} preview${stale !== 1 ? "s are" : " is"} out of date — the image${stale !== 1 ? "s were" : " was"} ` +
              "written correctly, but the thumbnail could not be rebuilt. " +
              "Bulk Edit → Thumbnails repairs them.",
              { icon: "⚠️", duration: 10000 },
            );
          }).catch(() => { /* the outcome of the job itself is reported elsewhere */ });
        }
        // Deliberately not in IMAGE_MODIFYING_JOB_TYPES: the repair rewrites
        // thumbnails and bumps `updated_at`, so the rows carrying the `?v=`
        // cache-buster must refetch — but no count, size or score changed, and
        // the four stats queries would all come back identical.
        if (progress.job_type === "regenerate_thumbnails") {
          if (progress.dataset_id) {
            qc.invalidateQueries({ queryKey: ["images", progress.dataset_id] });
          }
          qc.invalidateQueries({ queryKey: ["image"] });
        }
        // Not in IMAGE_MODIFYING_JOB_TYPES either: a caption check writes only the
        // verdict columns (and `updated_at`), so the gallery's rows and the health
        // report refetch, and no count, tag or score query changes.
        if (progress.job_type === "caption_check" && progress.dataset_id) {
          qc.invalidateQueries({ queryKey: ["images", progress.dataset_id] });
          qc.invalidateQueries({ queryKey: ["image"] });
          qc.invalidateQueries({ queryKey: ["dataset-health", progress.dataset_id] });
        }
        // A look-for run writes only its own answers, no image column: the gallery
        // refetches in case it shows the run's filter, and so do the run's own views.
        if (progress.job_type === "look_for" && progress.dataset_id) {
          qc.invalidateQueries({ queryKey: ["images", progress.dataset_id] });
          qc.invalidateQueries({ queryKey: ["look-for", progress.dataset_id] });
        }
        if (progress.job_type === "attribute_tag" && progress.dataset_id) {
          invalidateAttributeScope(qc, progress.dataset_id);
          qc.invalidateQueries({ queryKey: ["plan"] });
          qc.invalidateQueries({ queryKey: ["plans"] });
          qc.invalidateQueries({ queryKey: ["chat"] });
          qc.invalidateQueries({ queryKey: ["chat-preview"] });
        }
        if (progress.job_type === "visual_audit") {
          if (progress.dataset_id) {
            qc.invalidateQueries({ queryKey: ["visual-audit", progress.dataset_id] });
          }
          qc.invalidateQueries({ queryKey: ["plan"] });
          qc.invalidateQueries({ queryKey: ["plans"] });
          qc.invalidateQueries({ queryKey: ["chat"] });
          qc.invalidateQueries({ queryKey: ["chat-preview"] });
        }
        if (progress.job_type === "export" && progress.dataset_id) {
          qc.invalidateQueries({ queryKey: datasetExportsKey(progress.dataset_id) });
        }
        if (progress.dataset_id && IMAGE_MODIFYING_JOB_TYPES.has(progress.job_type)) {
          // A live job's throttled refetch may still be waiting. The two keys
          // below cover its `images` and `dataset`; anything else it held (a
          // run's new subfolder) goes out now rather than after the final refetch.
          for (const key of liveRefetch.takePending(progress.dataset_id)) {
            if (key[0] !== "images" && key[0] !== "dataset") qc.invalidateQueries({ queryKey: key });
          }
          qc.invalidateQueries({ queryKey: ["images", progress.dataset_id] });
          // Dataset summary counts (image_count / captioned_count) live on the
          // singular ["dataset", id] query; refresh it whenever images change so
          // the sidebar and gallery "All" counter stay live (e.g. comfy_generate
          // adds images, caption jobs change captioned_count).
          qc.invalidateQueries({ queryKey: ["dataset", progress.dataset_id] });
          qc.invalidateQueries({ queryKey: ["dataset-stats", progress.dataset_id] });
          qc.invalidateQueries({ queryKey: ["tag-stats", progress.dataset_id] });
          qc.invalidateQueries({ queryKey: ["score-values", progress.dataset_id] });
          qc.invalidateQueries({ queryKey: ["tag-cooccurrence", progress.dataset_id] });
          // The health report counts these rows. The card badge follows when the
          // report is next built (HealthPage refreshes the list itself then).
          qc.invalidateQueries({ queryKey: ["dataset-health", progress.dataset_id] });
          qc.invalidateQueries({ queryKey: ["attributes", progress.dataset_id] });
          if (progress.job_type === "quality_score") {
            qc.invalidateQueries({ queryKey: ["duplicates", progress.dataset_id] });
            qc.invalidateQueries({ queryKey: ["plan"] });
            qc.invalidateQueries({ queryKey: ["plans"] });
            qc.invalidateQueries({ queryKey: ["chat"] });
          }
        }
        // An analyst action's card reads its outcome from the chat's own row, and its
        // snapshot is new on the Versions page. Every chat, since the event does not say
        // which one: a chat's detail is one cheap query, and few are open. Branches too:
        // the snapshot moves the branch head, and a never-branched dataset's first
        // snapshot creates main, which the sidebar's cached list would otherwise hide.
        // A pending action card's preview lists what would refuse a confirm now ("busy")
        // and the checks a score runs, and any job ending can change either: a snapshot,
        // restore or prune releases `busy`, a score job adds the scores that pick the
        // checks. Only mounted pending cards hold one, so this costs a request per card.
        qc.invalidateQueries({ queryKey: ["chat-action-preview"] });
        if (progress.job_type === "analyst_action") {
          qc.invalidateQueries({ queryKey: ["chat"] });
          qc.invalidateQueries({ queryKey: ["plan"] });
          qc.invalidateQueries({ queryKey: ["plans"] });
          if (progress.dataset_id) {
            qc.invalidateQueries({ queryKey: ["versions", progress.dataset_id] });
            qc.invalidateQueries({ queryKey: ["branches", progress.dataset_id] });
            // The event does not say which action ran, so every one gets what the two
            // that change rows themselves need: `move_to_rejects` files images under a
            // `rejects/` folder that may be new, as the gate does (`run_gate` below),
            // and `delete_duplicate_copies` removes rows and regroups the rest, as the
            // Quality page's own resolve does. Actions are rare, so the extra keys cost
            // little for the five that only queue a job.
            invalidateDatasetContentScope(qc, progress.dataset_id);
            qc.invalidateQueries({ queryKey: ["duplicates", progress.dataset_id] });
          }
        }
        // Background re-flag (`quality_reflag`): ReflagModal closes after submit, so
        // TopBar is the one place that refreshes Versions/Branches and reports outcome.
        if (progress.job_type === "quality_reflag") {
          if (progress.dataset_id) {
            qc.invalidateQueries({ queryKey: ["versions", progress.dataset_id] });
            qc.invalidateQueries({ queryKey: ["branches", progress.dataset_id] });
          }
          qc.invalidateQueries({ queryKey: ["export-preview"] });
          qc.invalidateQueries({ queryKey: ["image"] });
          const toastId = `reflag-${jobId}`;
          const status = progress.status;
          if (status === "completed") {
            jobsApi.get(jobId).then((job) => {
              const r = job.result_data ?? {};
              toast.success(
                formatReflagSuccessMessage(
                  Number(r.updated_images ?? 0),
                  Number(r.changed_images ?? 0),
                ),
                { id: toastId },
              );
            }).catch(() => {
              toast.success("Re-flag complete", { id: toastId });
            });
          } else if (status === "failed") {
            jobsApi.get(jobId).then((job) => {
              const msg = job.error_msg || progress.message;
              toast.error(msg ? `Re-flag failed: ${msg}` : "Re-flag failed — see Logs", {
                id: toastId,
                duration: 8000,
              });
            }).catch(() => {
              toast.error(
                progress.message ? `Re-flag failed: ${progress.message}` : "Re-flag failed — see Logs",
                { id: toastId, duration: 8000 },
              );
            });
          } else {
            toast("Re-flag cancelled — already-updated images were kept", { id: toastId });
          }
        }
        if (DATASET_MODIFYING_JOB_TYPES.has(progress.job_type)) {
          qc.invalidateQueries({ queryKey: ["datasets"] });
        }
        // Folder import: the one place its outcome is handled, for all three entry
        // points (the gallery's and DatasetsPage's ImportFolderModal, File
        // Browser's ImportModal). All of them close on submit and adopt the job, so
        // no page-local watcher exists to double the toast — and the user who
        // walked away from the page that started it still hears how it ended
        // (GPT-030). Every terminal status, since an import commits as it goes.
        if (progress.job_type === "import") {
          if (progress.dataset_id) {
            // Rows were added: the shared content scope (counts, subfolders,
            // stats, style meter, the detail view's boundary prefetch), plus the
            // Video rows `include_videos` creates and the `other:` licenses a
            // scraper sidecar brings in, unpickable until this refetches.
            invalidateDatasetContentScope(qc, progress.dataset_id);
            qc.invalidateQueries({ queryKey: ["videos", progress.dataset_id] });
            qc.invalidateQueries({ queryKey: ["licenses-in-use", progress.dataset_id] });
          }
          const toastId = `import-${jobId}`;
          if (progress.status === "completed") {
            showImportSummaryToast(jobId, { id: toastId });
          } else if (progress.status === "failed") {
            toast.error(
              progress.message ? `Import failed: ${progress.message}` : "Import failed — see Logs",
              { id: toastId, duration: 8000 },
            );
          } else {
            toast("Import cancelled — images already imported were kept", { id: toastId });
          }
        }
        // Detection jobs (run / manual box+SAM / mask refine) change per-image
        // detections and the dataset label/model/stats rollups, but not the
        // gallery — deliberately NOT in IMAGE_MODIFYING_JOB_TYPES. Detail pages go
        // stale otherwise (bulk detect run finishing after navigation).
        // crop_to_detection is included too: replace-mode crops now remap (and can
        // drop) detection geometry, so those rollups must refresh as well — and so
        // is batch_inpaint, which *deletes* the detections it painted over. So are
        // restore_snapshot and checkout_branch: a snapshot records each image's
        // detections and a restore writes them back (GPT-026), replacing the
        // per-image rows and every dataset rollup over them.
        if (
          progress.job_type === "detection" ||
          progress.job_type === "crop_to_detection" ||
          progress.job_type === "batch_inpaint" ||
          progress.job_type === "restore_snapshot" ||
          progress.job_type === "checkout_branch"
        ) {
          qc.invalidateQueries({ queryKey: ["image"] });
          invalidateDetectionQueries(qc, progress.dataset_id);
        }
        // The gate moves rejected images into `rejects/`, a subfolder that may be new.
        if (progress.job_type === "run_gate" && progress.dataset_id) {
          qc.invalidateQueries({ queryKey: ["subfolders", progress.dataset_id] });
        }
        // video_extract writes three things the generic image invalidations above
        // do not cover: a subfolder (all three modes can create one), the Video
        // row itself (the endpoint commits the confirmed crop/deinterlace/trims),
        // and this video's extraction history.
        if (progress.job_type === "video_extract") {
          if (progress.dataset_id) {
            qc.invalidateQueries({ queryKey: ["subfolders", progress.dataset_id] });
            qc.invalidateQueries({ queryKey: ["videos", progress.dataset_id] });
          }
          // `video_id` arrives on the worker's own emits, and a reconciled row
          // carries it from `config`; an entry with neither (only the queue's
          // events seen) falls back to every video, rather than to none.
          if (progress.video_id) {
            qc.invalidateQueries({ queryKey: ["video", progress.video_id] });
            qc.invalidateQueries({ queryKey: ["video-frames", progress.video_id] });
          } else {
            qc.invalidateQueries({ queryKey: ["video"] });
            qc.invalidateQueries({ queryKey: ["video-frames"] });
          }
        }
        // Pass 2 rewrites frames in place, changing width/height/phash and the
        // file itself. The singular ["image"] key is otherwise only invalidated
        // for detection, so an open detail pane would keep showing the triage
        // dimensions and thumbnail. No subfolder/video invalidation: it creates
        // no subfolder and touches no Video row — but the frames that row *lists*
        // are exactly what changed, and the re-extract dialog can be closed
        // mid-run, so nothing else would refresh the extraction-history panel.
        if (progress.job_type === "video_reextract") {
          qc.invalidateQueries({ queryKey: ["image"] });
          if (progress.dataset_id) {
            qc.invalidateQueries({ queryKey: ["duplicates", progress.dataset_id] });
          }
          if (progress.video_id) {
            qc.invalidateQueries({ queryKey: ["video-frames", progress.video_id] });
          } else {
            qc.invalidateQueries({ queryKey: ["video-frames"] });
          }
        }
      }
      // Live gallery updates while a captioning or ComfyUI-generate job runs — the
      // gallery would otherwise not refresh until the job completes (#39).
      if (
        progress.status === "running" &&
        LIVE_IMAGE_JOB_TYPES.has(progress.job_type) &&
        progress.dataset_id
      ) {
        const prevDone = captionDoneRef.current.get(jobId) ?? -1;
        const currentDone = progress.done ?? 0;
        if (currentDone > prevDone) {
          captionDoneRef.current.set(jobId, currentDone);
          // Throttled per dataset: one refetch now, then at most one per 2 s.
          // Every advance used to refetch the open page, so a caption job over N
          // images refetched it up to N times (M9 stage 11). The terminal branch
          // above takes whatever is still pending.
          const keys: QueryKey[] = [["images", progress.dataset_id]];
          // Frames land in a subfolder that may not exist yet, so the sidebar
          // needs it as the run fills. Deliberately NOT ["dataset", id]: that
          // live invalidation is scoped to workers refreshing Dataset.image_count
          // per row, and video_extract's refresh_stats is terminal-only — it
          // would be one refetch per shot returning an unchanged number.
          if (progress.job_type === "video_extract") {
            keys.push(["subfolders", progress.dataset_id]);
          }
          if (progress.job_type === "comfy_generate") {
            keys.push(["subfolders", progress.dataset_id]);
            // Sidebar/gallery image counters, so they climb with the run instead of
            // jumping at the end. Scoped to comfy_generate: its worker refreshes the
            // stored Dataset.image_count per row, so there is something new to read.
            // Caption jobs are in LIVE_IMAGE_JOB_TYPES too but refresh only at the
            // end, so this would be one refetch per image returning the same number.
            keys.push(["dataset", progress.dataset_id]);
          }
          liveRefetch.invalidate(progress.dataset_id, keys);
          // Not throttled: one image's caption, a cheap and specific key.
          if (progress.image_id) {
            qc.invalidateQueries({ queryKey: ["caption", progress.image_id] });
          }
        }
      }
    });
  }, [jobs, qc, liveRefetch]);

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

        {uploadProgress && (
          <div className="progress-pill">
            <span className="pp-dot" />
            <span className="pp-label">Uploading files</span>
            <div className="pp-bar">
              <div className="pp-fill" style={{ width: `${Math.round((uploadProgress.done / uploadProgress.total) * 100)}%`, background: uploadProgress.errors > 0 ? "var(--warn)" : undefined }} />
            </div>
            <span className="pp-num mono">{uploadProgress.done} / {uploadProgress.total} files</span>
          </div>
        )}
        {runningJob && (
          <div className="progress-pill">
            <span className="pp-dot" />
            <span className="pp-label">{runningJob.label || runningJob.message || runningJob.job_type}</span>
            <div className="pp-bar">
              {(runningJob.percent ?? 0) < 0
                ? <div className="pp-fill-indeterminate" />
                : <div className="pp-fill" style={{ width: `${runningJob.percent ?? 0}%` }} />
              }
            </div>
            {/* `total > 0` and not merely `percent >= 0`: a job whose phase
                counts nothing reports a real percent beside a meaningless
                `0 / 0`. Two cases today — `video_extract`'s detection phase,
                which pins both counters to zero because it writes nothing, and
                `ml/download_progress.py`'s `emit_sync`, which hardcodes
                `done: 0, total: 0` while supplying a real percent. Safe for
                everything else: the only jobs created with `total_items=0`
                (import, rescan, duplicate, the three exports, video_extract)
                all set a real total in their own first worker emit. */}
            {(runningJob.percent ?? 0) >= 0 && (runningJob.total ?? 0) > 0 && (
              <span className="pp-num mono">{runningJob.done ?? 0} / {runningJob.total ?? 0}</span>
            )}
            <button
              type="button"
              onClick={() => {
                useJobStore.getState().updateJob(runningJob.job_id, { status: "cancelled", optimistic: true });
                jobsApi.cancel(runningJob.job_id);
              }}
              style={{
                background: "none", border: "none", cursor: "pointer",
                color: "var(--fg-dim)", padding: 0, lineHeight: 1, fontSize: 13,
              }}
              title="Cancel the running job"
            >
              ×
            </button>
          </div>
        )}
        {pendingJobs.length > 0 && (
          <div style={{ display: "flex", alignItems: "center", gap: 4 }}>
            <span className="badge dot" style={{ color: "var(--fg-dim)" }}>
              {pendingJobs.length} queued
            </span>
            {pendingJobs.slice(0, 3).map((j) => (
              <span
                key={j.job_id}
                style={{
                  display: "flex", alignItems: "center", gap: 4,
                  fontSize: 11, color: "var(--fg-dim)",
                  background: "var(--surface-2)", borderRadius: 4,
                  padding: "2px 6px",
                }}
              >
                <span>{j.label || j.job_type}</span>
                <button
                  type="button"
                  onClick={() => {
                    useJobStore.getState().updateJob(j.job_id, { status: "cancelled", optimistic: true });
                    jobsApi.cancel(j.job_id);
                  }}
                  style={{
                    background: "none", border: "none", cursor: "pointer",
                    color: "var(--fg-dim)", padding: 0, lineHeight: 1,
                    fontSize: 13,
                  }}
                  title="Cancel queued job"
                >
                  ×
                </button>
              </span>
            ))}
            {pendingJobs.length > 3 && (
              <span
                style={{ fontSize: 11, color: "var(--fg-dim)", padding: "2px 4px", cursor: "default" }}
                title={pendingJobs.slice(3).map((j) => j.label || j.job_type).join("\n")}
              >
                +{pendingJobs.length - 3} more
              </span>
            )}
            <button
              type="button"
              className="btn ghost sm"
              style={{ fontSize: 11, padding: "1px 8px" }}
              title="Cancel every queued job and the currently running one"
              onClick={() => {
                for (const j of pendingJobs) {
                  useJobStore.getState().updateJob(j.job_id, { status: "cancelled", optimistic: true });
                  jobsApi.cancel(j.job_id);
                }
                if (runningJob) {
                  useJobStore.getState().updateJob(runningJob.job_id, { status: "cancelled", optimistic: true });
                  jobsApi.cancel(runningJob.job_id);
                }
              }}
            >
              Cancel all
            </button>
          </div>
        )}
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

        {/* Notification bell — UI only */}
        <button className="icon-btn" title="Notifications" type="button">
          <svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4">
            <path d="M3.5 6.5a4.5 4.5 0 119 0v2l1.5 2H2l1.5-2v-2zM6 13a2 2 0 004 0"/>
          </svg>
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
