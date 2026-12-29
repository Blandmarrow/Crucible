import { useEffect, useMemo, useRef, useState } from "react";
import { Link, NavLink, useMatch, useNavigate } from "react-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronDown, ChevronRight, PanelRight } from "lucide-react";
import { datasetsApi } from "../../api/datasets";
import { versioningApi } from "../../api/versioning";
import { runsApi, isLiveRun, PAUSED_RUNS_KEY } from "../../api/runs";
import { ACTIVE_PLANS_KEY, ACTIVE_PLAN_STATUS_QUERY, plansApi } from "../../api/plans";
import { useGpuStats } from "../../hooks/useGpuStats";
import { useCpuRamStats } from "../../hooks/useCpuRamStats";
import SidebarVersionPanel from "../versioning/SidebarVersionPanel";
import CrucibleMark from "../common/CrucibleMark";
import { releaseNotesUrl, useAppVersion } from "../../hooks/useAppVersion";
import { useErrorConsoleStore } from "../../store/errorConsoleStore";
import { useChatStore } from "../../store/chatStore";
import { useJobStore } from "../../store/jobStore";
import { useUiPrefsStore } from "../../store/uiPrefsStore";
import { useOpenChatBeside } from "../../hooks/useOpenChatBeside";
import { usePopover } from "../../hooks/usePopover";
import { isInOverlay, isTextEntryTarget } from "../../utils/keyboard";
import {
  RECENT_DATASETS_MAX,
  SIDEBAR_AUTOMATE_COLLAPSED_KEY,
  getRecentDatasetIds,
  getSidebarAutomateCollapsed,
  recordRecentDatasetId,
} from "../../constants/storage";
import type { Dataset } from "../../types";

/* ── SVG icons matching the design spec ── */
const IcoDatasets = () => (
  <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4">
    <ellipse cx="8" cy="3.5" rx="5.5" ry="2"/>
    <path d="M2.5 3.5v4c0 1.1 2.5 2 5.5 2s5.5-.9 5.5-2v-4"/>
    <path d="M2.5 7.5v4c0 1.1 2.5 2 5.5 2s5.5-.9 5.5-2v-4"/>
  </svg>
);
const IcoBooru = () => (
  <svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4">
    <path d="M2.5 4.5l5.5-2 5.5 2v7l-5.5 2-5.5-2v-7z"/>
    <path d="M2.5 4.5L8 6.5l5.5-2"/>
    <path d="M8 6.5v7"/>
  </svg>
);
const IcoGallery = () => (
  <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4">
    <rect x="2" y="2.5" width="5.5" height="5.5" rx="1"/>
    <rect x="8.5" y="2.5" width="5.5" height="5.5" rx="1"/>
    <rect x="2" y="9" width="5.5" height="5" rx="1"/>
    <rect x="8.5" y="9" width="5.5" height="5" rx="1"/>
  </svg>
);
const IcoCaptioning = () => (
  <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4">
    <path d="M3 5l1.4 1.4L3 7.8M3 9.5h4M9 3.5l1 2.5 2.5 1-2.5 1L9 10.5 8 8l-2.5-1L8 6l1-2.5z"/>
  </svg>
);
const IcoQuality = () => (
  <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinejoin="round">
    <path d="M8 1.5l1.9 4 4.1.6-3 2.9.7 4.1L8 11.2l-3.7 1.9.7-4.1-3-2.9 4.1-.6L8 1.5z"/>
  </svg>
);
const IcoStats = () => (
  <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4">
    <path d="M2.5 13.5h11M4.5 13V8M7.5 13V4M10.5 13V9.5M13.5 13V6.5"/>
  </svg>
);
const IcoHealth = () => (
  <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinejoin="round" strokeLinecap="round">
    <path d="M1.5 8.5h3l1.5-3 2.5 6 1.5-3h4.5"/>
  </svg>
);
const IcoChat = () => (
  <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinejoin="round">
    <path d="M2.5 3.5h11v7h-6l-3 2.5v-2.5h-2z"/>
  </svg>
);
const IcoExport = () => (
  <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4">
    <path d="M8 2v8M5 7l3 3 3-3M2.5 13.5h11"/>
  </svg>
);
const IcoBulkEdit = () => (
  <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4">
    <path d="M3 8h7M3 5h10M3 11h5"/>
    <path d="M11.5 10l1.5-1.5 1.5 1.5-3 3-1.5.5.5-1.5z"/>
  </svg>
);
const IcoConsolidate = () => (
  <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4">
    <path d="M3 3v3a3 3 0 0 0 3 3h4a3 3 0 0 1 3 3v1"/>
    <path d="M11 7l2-2-2-2"/>
  </svg>
);
const IcoVersions = () => (
  <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4">
    <circle cx="8" cy="3" r="1.5"/>
    <circle cx="3" cy="13" r="1.5"/>
    <circle cx="13" cy="13" r="1.5"/>
    <path d="M8 4.5v4M8 8.5L3 11.5M8 8.5L13 11.5"/>
  </svg>
);
const IcoComfy = () => (
  <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4">
    <rect x="2" y="3" width="5" height="4" rx="1"/>
    <rect x="9" y="9" width="5" height="4" rx="1"/>
    <path d="M7 5h3.5A1.5 1.5 0 0 1 12 6.5V9M9 11H5.5A1.5 1.5 0 0 1 4 9.5V7"/>
  </svg>
);
const IcoRuns = () => (
  <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4">
    <circle cx="3.5" cy="8" r="1.5"/>
    <circle cx="12.5" cy="8" r="1.5"/>
    <path d="M5 8h3.5M7 6l2 2-2 2"/>
  </svg>
);
const IcoFileBrowser = () => (
  <svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4">
    <path d="M2.5 4.5h4l1.5 1.5h5.5v8h-11v-9.5z"/>
    <path d="M2.5 7h11"/>
  </svg>
);
const IcoSettings = () => (
  <svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4">
    <circle cx="8" cy="8" r="2.2"/>
    <path d="M8 1.5v1.3M8 13.2v1.3M1.5 8h1.3M13.2 8h1.3M3.4 3.4l.9.9M11.7 11.7l.9.9M3.4 12.6l.9-.9M11.7 4.3l.9-.9"/>
  </svg>
);
const IcoLogs = () => (
  <svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4">
    <rect x="2.5" y="2.5" width="11" height="11" rx="1.5"/>
    <path d="M5 5.5h6M5 8h6M5 10.5h4"/>
  </svg>
);
const IcoCpu = () => (
  <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4">
    <rect x="4" y="4" width="8" height="8" rx="1"/>
    <path d="M6 4V2M8 4V2M10 4V2M6 14v-2M8 14v-2M10 14v-2M4 6H2M4 8H2M4 10H2M14 6h-2M14 8h-2M14 10h-2"/>
  </svg>
);
const IcoRam = () => (
  <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4">
    <rect x="1.5" y="5" width="13" height="6" rx="1"/>
    <path d="M4.5 5V3.5M7 5V3.5M9.5 5V3.5M12 5V3.5M4.5 11v1.5M7 11v1.5M9.5 11v1.5M12 11v1.5"/>
  </svg>
);
const IcoGpu = () => (
  <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4">
    <rect x="2.5" y="3.5" width="11" height="9" rx="1"/>
    <path d="M5 6.5h6M5 9h4"/>
  </svg>
);

const SWITCHABLE_SUBPAGES = new Set([
  "gallery", "quality", "stats", "health", "chat",
  "captioning", "bulk-edit", "consolidate",
  "comfy", "runs", "versions", "export",
]);

/* ── Hardware meter row ── */
function MeterRow({ icon, label, value, pct }: {
  icon: React.ReactNode;
  label: string;
  value: string | null;
  pct: number | null;
}) {
  return (
    <div style={{ display: "flex", alignItems: "center", gap: 10, minHeight: 23 }}>
      {icon}
      <div style={{ flex: 1, minWidth: 0 }}>
        {value != null ? (
          <>
            <div style={{ display: "flex", justifyContent: "space-between", gap: 8, fontSize: 11 }}>
              <span
                title={label}
                style={{ color: "var(--fg-mute)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", minWidth: 0 }}
              >
                {label}
              </span>
              <span className="mono" style={{ color: "var(--fg-dim)", flexShrink: 0 }}>{value}</span>
            </div>
            <div style={{ height: 3, background: "var(--surface-3)", borderRadius: 2, overflow: "hidden", marginTop: 4 }}>
              <div style={{
                height: "100%", background: "var(--accent)",
                width: `${pct}%`, borderRadius: 2,
              }} />
            </div>
          </>
        ) : (
          <span style={{ color: "var(--fg-soft)", fontSize: 11 }}>No {label} data</span>
        )}
      </div>
    </div>
  );
}

/* ── Nav item ── */
function NavItem({
  to,
  icon,
  label,
  tail,
  tailColor,
  pulseDot,
  rightPad,
  testId,
}: {
  to: string;
  icon: React.ReactNode;
  label: string;
  tail?: React.ReactNode;
  tailColor?: string;
  pulseDot?: boolean;
  rightPad?: number;
  testId?: string;
}) {
  return (
    <NavLink
      to={to}
      data-testid={testId}
      style={({ isActive }) => ({
        display: "flex",
        alignItems: "center",
        gap: 10,
        padding: rightPad ? `7px ${rightPad}px 7px 10px` : "7px 10px",
        borderRadius: "var(--r)",
        color: isActive ? "var(--fg)" : "var(--fg-mute)",
        background: isActive ? "var(--surface-3)" : "transparent",
        fontSize: 13,
        cursor: "pointer",
        userSelect: "none" as const,
        transition: "background .12s, color .12s",
        textDecoration: "none",
        position: "relative" as const,
        borderLeft: isActive ? "2px solid var(--accent)" : "2px solid transparent",
        marginLeft: -2,
      })}
      onMouseEnter={(e) => {
        const el = e.currentTarget as HTMLElement;
        if (!el.style.background.includes("surface-3")) {
          el.style.background = "var(--surface-2)";
          el.style.color = "var(--fg)";
        }
      }}
      onMouseLeave={(e) => {
        const el = e.currentTarget as HTMLElement;
        if (!el.classList.contains("active")) {
          el.style.background = "";
          el.style.color = "";
        }
      }}
    >
      <span style={{ opacity: 0.85, flexShrink: 0 }}>{icon}</span>
      <span style={{ flex: 1, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{label}</span>
      {pulseDot && (
        <span
          className="sidebar-pulse-dot"
          data-testid="sidebar-analyst-active-dot"
          aria-label="Active"
          title="Analyst stream or plan running"
        />
      )}
      {tail !== undefined && (
        <span
          aria-hidden="true"
          style={{
            fontSize: 11, color: tailColor ?? "var(--fg-dim)",
            background: "var(--surface-2)", padding: "1px 6px",
            borderRadius: 3, border: "1px solid var(--line)",
            fontFamily: "Geist Mono, monospace", flexShrink: 0,
          }}
        >
          {tail}
        </span>
      )}
    </NavLink>
  );
}

/* ── Dataset switcher row (Row 1 of Dataset + Version card) ── */
function DatasetSwitcherRow({
  datasetId,
  activeName,
  datasets,
  currentSegment,
}: {
  datasetId: string;
  activeName: string;
  datasets: Dataset[];
  currentSegment: string;
}) {
  const navigate = useNavigate();
  const { open, setOpen, anchorRef, triggerRef } = usePopover<HTMLDivElement>();
  const targetSubpage = SWITCHABLE_SUBPAGES.has(currentSegment) ? currentSegment : "gallery";

  function handleSelect(nextId: string) {
    setOpen(false);
    if (nextId !== datasetId) {
      navigate(`/datasets/${nextId}/${targetSubpage}`);
    }
  }

  return (
    <div ref={anchorRef} style={{ position: "relative" }}>
      <button
        ref={triggerRef}
        type="button"
        className="sidebar-switcher-btn"
        aria-label="Switch dataset"
        aria-expanded={open}
        aria-haspopup="dialog"
        data-testid="sidebar-dataset-switcher"
        title={`Switch dataset (${activeName})`}
        onClick={() => setOpen((v) => !v)}
        onKeyDown={(e) => {
          if (open && e.key === "ArrowDown") {
            e.preventDefault();
            e.stopPropagation();
            anchorRef.current?.querySelector<HTMLElement>(".sidebar-switcher-item")?.focus();
          }
        }}
      >
        <span style={{ flex: 1, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
          {activeName}
        </span>
        <ChevronDown
          size={13}
          style={{
            flexShrink: 0, color: "var(--fg-dim)",
            transform: open ? "rotate(180deg)" : "none",
            transition: "transform .15s",
          }}
        />
      </button>

      {open && (
        <div
          role="dialog"
          aria-label="Switch dataset"
          className="sidebar-switcher-popover"
          data-testid="sidebar-dataset-switcher-popover"
          onKeyDown={(e) => {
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
          }}
        >
          {datasets.map((ds) => {
            const isCurrent = ds.id === datasetId;
            return (
              <button
                key={ds.id}
                type="button"
                className={`sidebar-switcher-item${isCurrent ? " active" : ""}`}
                aria-current={isCurrent ? "true" : undefined}
                onClick={() => handleSelect(ds.id)}
              >
                <span style={{ flex: 1, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                  {ds.name}
                </span>
                <span className="mono" style={{ fontSize: 10.5, color: "var(--fg-dim)", flexShrink: 0 }}>
                  {ds.image_count.toLocaleString()}
                </span>
              </button>
            );
          })}
          <div style={{ borderTop: "1px solid var(--line)", marginTop: 2, paddingTop: 2 }}>
            <NavLink
              to="/datasets"
              className="sidebar-switcher-item"
              style={{ color: "var(--accent-text)", justifyContent: "space-between" }}
              onClick={() => setOpen(false)}
            >
              <span>All datasets</span>
              <span aria-hidden="true">→</span>
            </NavLink>
          </div>
        </div>
      )}
    </div>
  );
}

export default function Sidebar() {
  const match = useMatch("/datasets/:datasetId/*");
  const datasetId = match?.params?.datasetId;
  const rest = match?.params?.["*"] ?? "";
  const currentSegment = rest.split("/")[0] || "gallery";

  const qc = useQueryClient();
  const gpu = useGpuStats();
  const cpuRam = useCpuRamStats();
  const errorCount = useErrorConsoleStore((s) => s.errors.length);
  const appVersion = useAppVersion();
  const openChatBeside = useOpenChatBeside();
  const showBooruInSidebar = useUiPrefsStore((s) => s.showBooruInSidebar);

  const [automateCollapsed, setAutomateCollapsed] = useState<boolean>(getSidebarAutomateCollapsed);
  const [recentIds, setRecentIds] = useState<string[]>(getRecentDatasetIds);

  useEffect(() => {
    if (!datasetId) return;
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

  return (
    <aside style={{
      background: "var(--surface-1)",
      borderRight: "1px solid var(--line)",
      display: "flex", flexDirection: "column",
      height: "100%", minWidth: 0, minHeight: 0, overflow: "hidden",
    }}>
      {/* Brand (49px, exact 5x5 CrucibleMark + stacked Crucible / v{appVersion}) */}
      <div style={{
        padding: "0 16px",
        display: "grid",
        gridTemplateColumns: "auto 1fr",
        gridTemplateRows: "auto auto",
        columnGap: 10,
        alignContent: "center",
        borderBottom: "1px solid var(--line)",
        height: 49,
        flexShrink: 0,
      }}>
        <Link
          to="/datasets"
          tabIndex={-1}
          aria-hidden="true"
          style={{
            gridColumn: 1,
            gridRow: "1 / span 2",
            alignSelf: "center",
            display: "flex",
            textDecoration: "none",
          }}
        >
          <CrucibleMark size={22} />
        </Link>
        <Link
          to="/datasets"
          data-testid="sidebar-brand-link"
          style={{
            gridColumn: 2,
            gridRow: 1,
            justifySelf: "start",
            fontWeight: 600,
            letterSpacing: "-0.01em",
            fontSize: 14,
            lineHeight: 1.2,
            color: "var(--fg)",
            textDecoration: "none",
          }}
        >
          Crucible
        </Link>
        <div style={{
          gridColumn: 2,
          gridRow: 2,
          color: "var(--fg-dim)",
          fontSize: 11,
          marginTop: 1,
          letterSpacing: ".02em",
          fontFamily: "Geist Mono, monospace",
          minHeight: 14,
          lineHeight: 1.25,
        }}>
          {appVersion && (
            <a
              href={releaseNotesUrl(appVersion)}
              target="_blank"
              rel="noreferrer"
              title={`Crucible ${appVersion}: open the release notes on GitHub`}
              data-testid="sidebar-version"
              style={{ color: "inherit", textDecoration: "none" }}
              onMouseEnter={(e) => { e.currentTarget.style.textDecoration = "underline"; }}
              onMouseLeave={(e) => { e.currentTarget.style.textDecoration = "none"; }}
            >
              v{appVersion}
            </a>
          )}
        </div>
      </div>

      {/* Primary navigation: fixed top Datasets landmark + scrollable middle + pinned bottom Utility Dock */}
      <nav
        aria-label="Primary navigation"
        onKeyDown={(e) => {
          if (e.ctrlKey || e.metaKey || e.altKey || isTextEntryTarget(e) || isInOverlay(e)) return;
          if (e.key === "ArrowRight") {
            const pane = document.querySelector<HTMLElement>('[data-testid="pane-leaf"][data-active="true"]');
            const root = pane ?? document.querySelector<HTMLElement>("main");
            if (!root) return;
            const isVisible = (el: HTMLElement | null): el is HTMLElement =>
              !!el && !el.closest("[inert], [aria-hidden='true']") && el.getClientRects().length > 0;
            const preferred = [
              '[data-testid="gallery-tile"][tabindex="0"]',
              '[data-testid="fs-row"][tabindex="0"]',
              "[data-dataset-id]",
            ];
            let target: HTMLElement | null = null;
            for (const sel of preferred) {
              const candidate = root.querySelector<HTMLElement>(sel);
              if (isVisible(candidate)) {
                target = candidate;
                break;
              }
            }
            if (!target) {
              const fallback = Array.from(
                root.querySelectorAll<HTMLElement>(
                  'a[href], button:not(:disabled), input:not(:disabled), select:not(:disabled), [tabindex="0"]',
                ),
              );
              target = fallback.find(isVisible) ?? null;
            }
            if (target) {
              e.preventDefault();
              target.focus();
              target.scrollIntoView({ block: "nearest" });
            }
            return;
          }
          if (e.key !== "ArrowDown" && e.key !== "ArrowUp" && e.key !== "Home" && e.key !== "End") return;
          const items = Array.from(
            e.currentTarget.querySelectorAll<HTMLElement>(
              'a[href], button:not(:disabled):not([data-sidebar-roving="skip"])',
            ),
          ).filter((el) => !el.closest('[role="dialog"], [role="menu"]') && el.getClientRects().length > 0);
          if (items.length === 0) return;
          const active = document.activeElement as HTMLElement | null;
          const idx = active ? items.indexOf(active) : -1;
          if (idx === -1) return;
          e.preventDefault();
          let nextIdx = idx;
          if (e.key === "ArrowDown") nextIdx = (idx + 1) % items.length;
          else if (e.key === "ArrowUp") nextIdx = (idx - 1 + items.length) % items.length;
          else if (e.key === "Home") nextIdx = 0;
          else if (e.key === "End") nextIdx = items.length - 1;
          items[nextIdx]?.focus();
          items[nextIdx]?.scrollIntoView({ block: "nearest" });
        }}
        style={{ display: "flex", flexDirection: "column", flex: 1, minHeight: 0 }}
      >
        {/* Top landmark (identical Y across Global and Dataset views) */}
        <div style={{ padding: "8px 8px 4px 10px", flexShrink: 0 }}>
          <NavItem
            to="/datasets"
            icon={<IcoDatasets />}
            label="Datasets"
            tail={datasetsFetched && datasets ? datasets.length.toLocaleString() : undefined}
            testId="sidebar-datasets-link"
          />
        </div>

        {/* Scrollable body: Global RECENT DATASETS vs Dataset Switcher + 4 lifecycle groups */}
        <div style={{ padding: "0 8px 10px 10px", display: "flex", flexDirection: "column", gap: 1, flex: 1, overflowY: "auto", minHeight: 0 }}>
          {!datasetId ? (
            recentDatasets.length > 0 && (
              <div data-testid="sidebar-recent-datasets">
                <div className="sidebar-group-h" style={{ marginTop: 6 }}>
                  Recent datasets
                </div>
                <div style={{ display: "flex", flexDirection: "column", gap: 1 }}>
                  {recentDatasets.map((ds) => (
                    <NavItem
                      key={ds.id}
                      to={`/datasets/${ds.id}/gallery`}
                      icon={<IcoGallery />}
                      label={ds.name}
                      tail={ds.image_count.toLocaleString()}
                      testId={`sidebar-recent-${ds.id}`}
                    />
                  ))}
                </div>
              </div>
            )
          ) : (
            <>
              {/* Compact Dataset + Version switcher card */}
              <div className="sidebar-card" data-testid="sidebar-dataset-card">
                <DatasetSwitcherRow
                  datasetId={datasetId}
                  activeName={dataset?.name ?? "…"}
                  datasets={datasets ?? []}
                  currentSegment={currentSegment}
                />
                {activeBranch && (
                  <SidebarVersionPanel
                    key={datasetId}
                    datasetId={datasetId}
                    branches={branches}
                    activeBranch={activeBranch}
                    currentBranchId={dataset?.current_branch_id ?? undefined}
                    embedded
                  />
                )}
              </div>

              {/* Group 1: CURATE */}
              <div className="sidebar-group-h" data-testid="sidebar-group-curate">Curate</div>
              <NavItem
                to={`/datasets/${datasetId}/gallery`}
                icon={<IcoGallery />}
                label="Gallery"
                tail={imgCount != null ? imgCount.toLocaleString() : undefined}
              />
              <NavItem to={`/datasets/${datasetId}/quality`} icon={<IcoQuality />} label="Score images" />
              <NavItem to={`/datasets/${datasetId}/stats`} icon={<IcoStats />} label="Stats" />
              <NavItem
                to={`/datasets/${datasetId}/health`}
                icon={<IcoHealth />}
                label="Health"
                tail={healthOpenCount > 0 ? healthOpenCount.toLocaleString() : undefined}
                tailColor={healthOpenCount > 0 ? healthTailColor : undefined}
                testId="sidebar-health-link"
              />
              <div style={{ position: "relative" }}>
                <NavItem
                  to={`/datasets/${datasetId}/chat`}
                  icon={<IcoChat />}
                  label="Analyst"
                  pulseDot={analystActive}
                  rightPad={34}
                />
                <button
                  type="button"
                  className="icon-btn"
                  aria-label="Open the analyst beside this page"
                  title="Open the analyst beside this page"
                  data-sidebar-roving="skip"
                  onClick={() => openChatBeside(datasetId)}
                  style={{ position: "absolute", right: 4, top: "50%", transform: "translateY(-50%)", width: 26, height: 26 }}
                >
                  <PanelRight size={14} />
                </button>
              </div>

              {/* Group 2: REFINE */}
              <div className="sidebar-group-h" data-testid="sidebar-group-refine">Refine</div>
              <NavItem to={`/datasets/${datasetId}/captioning`} icon={<IcoCaptioning />} label="Captioning" />
              <NavItem to={`/datasets/${datasetId}/bulk-edit`} icon={<IcoBulkEdit />} label="Bulk Edit" />
              <NavItem to={`/datasets/${datasetId}/consolidate`} icon={<IcoConsolidate />} label="Consolidate Tags" />

              {/* Group 3: AUTOMATE (collapsible, persisted in localStorage) */}
              <button
                type="button"
                className="sidebar-group-h sidebar-group-btn"
                aria-expanded={!automateCollapsed}
                data-testid="sidebar-group-automate"
                onClick={toggleAutomate}
              >
                <span style={{ flex: 1 }}>Automate</span>
                {automateCollapsed && (runsHasRunning || runsHasPaused) && (
                  <span
                    className={runsHasPaused ? "sidebar-warn-dot" : "sidebar-pulse-dot"}
                    data-testid="sidebar-automate-collapsed-dot"
                    title={runsHasPaused ? "Active or paused runs/plans" : "Runs or plans running"}
                  />
                )}
                {automateCollapsed ? <ChevronRight size={12} /> : <ChevronDown size={12} />}
              </button>
              {!automateCollapsed && (
                <>
                  <NavItem to={`/datasets/${datasetId}/comfy`} icon={<IcoComfy />} label="ComfyUI" />
                  <NavItem
                    to={`/datasets/${datasetId}/runs`}
                    icon={<IcoRuns />}
                    label="Runs"
                    tail={runsActiveOrPausedCount > 0 ? runsActiveOrPausedCount.toLocaleString() : undefined}
                    tailColor={runsHasPaused ? "var(--warn)" : runsHasRunning ? "var(--accent-text)" : undefined}
                    testId="sidebar-runs-link"
                  />
                </>
              )}

              {/* Group 4: SHIP & ITERATE (Training lands below Export in M14) */}
              <div className="sidebar-group-h" data-testid="sidebar-group-ship">Ship &amp; Iterate</div>
              <NavItem to={`/datasets/${datasetId}/versions`} icon={<IcoVersions />} label="Versions" />
              <NavItem to={`/datasets/${datasetId}/export`} icon={<IcoExport />} label="Export" />
            </>
          )}
        </div>

        {/* Consistent pinned bottom Utility Dock (identical on Global and Dataset views) */}
        <div
          className={showBooruInSidebar ? "sidebar-dock cols-4" : "sidebar-dock cols-3"}
          data-testid="sidebar-utility-dock"
        >
          {showBooruInSidebar && (
            <NavLink
              to="/booru"
              aria-label="Booru Browser"
              title="Booru Browser"
              className={({ isActive }) => `sidebar-dock-item${isActive ? " active" : ""}`}
              data-testid="dock-booru"
            >
              <IcoBooru />
              <span>Booru</span>
            </NavLink>
          )}
          <NavLink
            to="/file-browser"
            aria-label="File Browser"
            title="File Browser"
            className={({ isActive }) => `sidebar-dock-item${isActive ? " active" : ""}`}
            data-testid="dock-files"
          >
            <IcoFileBrowser />
            <span>Files</span>
          </NavLink>
          <NavLink
            to="/logs"
            aria-label={errorCount > 0 ? `Logs (${errorCount} errors)` : "Logs"}
            title={errorCount > 0 ? `Logs (${errorCount} error${errorCount === 1 ? "" : "s"})` : "Logs"}
            className={({ isActive }) => `sidebar-dock-item${isActive ? " active" : ""}`}
            data-testid="dock-logs"
          >
            <IcoLogs />
            <span>Logs</span>
            {errorCount > 0 && <span className="sidebar-dock-dot" data-testid="sidebar-logs-error-dot" />}
          </NavLink>
          <NavLink
            to="/settings"
            aria-label="Settings"
            title="Settings"
            className={({ isActive }) => `sidebar-dock-item${isActive ? " active" : ""}`}
            data-testid="dock-settings"
          >
            <IcoSettings />
            <span>Settings</span>
          </NavLink>
        </div>
      </nav>

      {/* Hardware stats footer */}
      <div style={{
        borderTop: "1px solid var(--line)", padding: "10px 12px",
        display: "flex", flexDirection: "column", gap: 8,
        color: "var(--fg-mute)", fontSize: 12, flexShrink: 0,
      }}>
        <MeterRow
          icon={<IcoCpu />}
          label="CPU"
          value={cpuRam ? `${cpuRam.cpu_pct.toFixed(1)}%` : null}
          pct={cpuRam ? Math.min(100, cpuRam.cpu_pct) : null}
        />
        <MeterRow
          icon={<IcoRam />}
          label="RAM"
          value={cpuRam ? `${(cpuRam.ram_used_mb / 1024).toFixed(1)} / ${(cpuRam.ram_total_mb / 1024).toFixed(1)} GB` : null}
          pct={cpuRam ? Math.min(100, (cpuRam.ram_used_mb / cpuRam.ram_total_mb) * 100) : null}
        />
        <MeterRow
          icon={<IcoGpu />}
          label={gpu?.name || "GPU"}
          value={gpu ? `${(gpu.used_mb / 1024).toFixed(1)} / ${(gpu.total_mb / 1024).toFixed(1)} GB` : null}
          pct={gpu ? Math.min(100, (gpu.used_mb / gpu.total_mb) * 100) : null}
        />
      </div>
    </aside>
  );
}
