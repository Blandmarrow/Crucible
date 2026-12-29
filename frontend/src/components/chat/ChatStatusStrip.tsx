import { useEffect, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { X } from "lucide-react";

import { planKey, plansApi, type AnalystPlan, type PlanStatus } from "../../api/plans";
import { PROVIDER_RUNTIME_KEY, providersApi, type ProviderOut } from "../../api/providers";
import { useChatStore } from "../../store/chatStore";

const PLAN_METER_STATUSES = new Set<PlanStatus>([
  "running",
  "waking",
  "paused",
  "awaiting_calibration",
  "paused_budget",
  "paused_error",
]);

function asRecord(v: unknown): Record<string, unknown> | null {
  return v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : null;
}

function formatGpuBusyNotice(raw: string): string {
  const cleaned = raw.trim().replace(/\s+/g, " ");
  if (!cleaned) return "GPU busy";
  if (/^gpu\s+busy\b/i.test(cleaned)) {
    return cleaned.length > 96 ? `${cleaned.slice(0, 95)}…` : cleaned;
  }
  const prefixed = `GPU busy · ${cleaned}`;
  return prefixed.length > 96 ? `${prefixed.slice(0, 95)}…` : prefixed;
}

function planStatusMeta(plan: AnalystPlan): { label: string; cls: "info" | "warn" | "bad" } {
  if (plan.status === "waking" || (Boolean(plan.wakeup_pending) && plan.status !== "running")) {
    return { label: "Writing summary…", cls: "info" };
  }
  if (plan.status === "running") {
    return { label: "Plan running", cls: "info" };
  }
  if (plan.status === "awaiting_calibration") {
    return { label: "Plan paused · calibration", cls: "warn" };
  }
  if (plan.status === "paused_budget") {
    return { label: "Plan paused · budget", cls: "warn" };
  }
  if (plan.status === "paused_error") {
    return { label: "Plan paused · error", cls: "bad" };
  }
  const summary = asRecord(plan.summary_json);
  const reason = (plan.pause_reason ?? "").toLowerCase();
  if (summary?.audit_review_run_id || reason.includes("audit")) {
    return { label: "Plan paused · audit", cls: "warn" };
  }
  if (reason.includes("calibration")) {
    return { label: "Plan paused · calibration", cls: "warn" };
  }
  if (reason.includes("budget")) {
    return { label: "Plan paused · budget", cls: "warn" };
  }
  return { label: "Plan paused", cls: "warn" };
}

export interface ChatStatusStripProps {
  provider?: ProviderOut | null;
  chatId: string;
  activePlan: AnalystPlan | null;
  waitingReason?: string | null;
}

/** Zero-noise status bar rendered below the chat header only when local GPU
 *  contention / degraded handoff state or an active/paused plan meter needs attention. */
export default function ChatStatusStrip({
  provider,
  chatId,
  activePlan,
  waitingReason,
}: ChatStatusStripProps) {
  const gpuBusyNotice = useChatStore((s) => s.gpuBusyNotice[chatId]);
  const clearGpuBusyNotice = useChatStore((s) => s.clearGpuBusyNotice);

  const isLocalProvider = provider != null && !provider.is_remote;
  const shouldTrackPlan =
    activePlan != null &&
    (PLAN_METER_STATUSES.has(activePlan.status) || Boolean(activePlan.wakeup_pending));
  const trackedPlanId = shouldTrackPlan ? activePlan.id : "";

  const { data: livePlan } = useQuery({
    queryKey: planKey(chatId, trackedPlanId),
    queryFn: () => plansApi.get(chatId, trackedPlanId),
    enabled: shouldTrackPlan,
    initialData: shouldTrackPlan ? activePlan : undefined,
    initialDataUpdatedAt: 0,
    refetchInterval: (q) => {
      const d = q.state.data;
      const st = d?.status;
      if (
        st === "running" ||
        st === "waking" ||
        Boolean(d?.wakeup_pending) ||
        Boolean(d?.steps.some((s) => s.status === "running"))
      ) {
        return 1500;
      }
      return false;
    },
  });

  const displayPlan = shouldTrackPlan ? (livePlan ?? activePlan) : null;
  const showPlanMeter =
    displayPlan != null &&
    (PLAN_METER_STATUSES.has(displayPlan.status) || Boolean(displayPlan.wakeup_pending));
  const planIsActive =
    displayPlan != null &&
    (displayPlan.status === "running" ||
      displayPlan.status === "waking" ||
      Boolean(displayPlan.wakeup_pending));
  const fastPoll = planIsActive || Boolean(waitingReason) || Boolean(gpuBusyNotice);

  const {
    data: runtimeStatus,
    isFetching: runtimeFetching,
    dataUpdatedAt: runtimeUpdatedAt,
    refetch: refetchRuntime,
  } = useQuery({
    queryKey: PROVIDER_RUNTIME_KEY,
    queryFn: providersApi.runtimeStatus,
    enabled: isLocalProvider,
    staleTime: 2_000,
    retry: false,
    refetchInterval: (q) => {
      if (fastPoll) return 3_000;
      const d = q.state.data;
      if (!d) return 15_000;
      return d.has_local_providers || d.handoff_enabled ? 15_000 : false;
    },
  });

  const gpuBusyAt = gpuBusyNotice?.at;
  useEffect(() => {
    if (isLocalProvider && gpuBusyAt != null) {
      void refetchRuntime();
    }
  }, [isLocalProvider, gpuBusyAt, refetchRuntime]);

  useEffect(() => {
    if (!gpuBusyNotice || !isLocalProvider) return;
    if (runtimeFetching || !runtimeStatus || runtimeUpdatedAt <= gpuBusyNotice.at) return;
    const noHoldRemains =
      !runtimeStatus.handoff_enabled ||
      (runtimeStatus.exclusive_holds.length === 0 &&
        runtimeStatus.urgent_status?.kind !== "gpu_busy" &&
        !runtimeStatus.servers.some((s) => s.mode === "unloading"));
    if (noHoldRemains) {
      clearGpuBusyNotice(chatId);
    }
  }, [
    gpuBusyNotice,
    isLocalProvider,
    runtimeFetching,
    runtimeStatus,
    runtimeUpdatedAt,
    clearGpuBusyNotice,
    chatId,
  ]);

  let localGpuPill: ReactNode = null;
  if (isLocalProvider) {
    if (gpuBusyNotice) {
      localGpuPill = (
        <span
          className="badge dot warn"
          data-testid="chat-status-gpu"
          title={gpuBusyNotice.message}
          style={{ maxWidth: "100%" }}
        >
          <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
            {formatGpuBusyNotice(gpuBusyNotice.message)}
          </span>
          <button
            type="button"
            className="chip-x"
            aria-label="Dismiss GPU busy notice"
            onClick={() => clearGpuBusyNotice(chatId)}
            style={{ display: "inline-flex", alignItems: "center", marginLeft: 2, flexShrink: 0 }}
          >
            <X size={11} />
          </button>
        </span>
      );
    } else if (runtimeStatus?.urgent_status) {
      const urgent = runtimeStatus.urgent_status;
      localGpuPill = (
        <span
          className={`badge dot ${urgent.kind === "gpu_busy" ? "warn" : "info"}`}
          data-testid="chat-status-gpu"
          title={urgent.label}
        >
          {urgent.label}
        </span>
      );
    } else if (waitingReason) {
      localGpuPill = (
        <span
          className="badge dot info"
          data-testid="chat-status-gpu"
          title={waitingReason}
        >
          Waiting for LLM slot
        </span>
      );
    } else {
      const degradedServers = (runtimeStatus?.servers ?? []).filter((s) => s.mode !== "full");
      if (degradedServers.length > 0) {
        localGpuPill = (
          <span
            data-testid="chat-status-gpu"
            style={{ display: "inline-flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}
          >
            {degradedServers.map((srv) => (
              <span
                key={`${srv.label}:${srv.base_url}`}
                className={`badge dot ${srv.mode === "shrunk" ? "info" : "warn"}`}
                title={srv.unloading_reason || `${srv.label} is ${srv.mode}`}
              >
                {srv.label}: {srv.mode.toUpperCase()}
              </span>
            ))}
          </span>
        );
      }
    }
  }

  let planMeter: ReactNode = null;
  if (showPlanMeter && displayPlan != null) {
    const meta = planStatusMeta(displayPlan);
    const used = displayPlan.tokens_used ?? 0;
    const cap = displayPlan.max_tokens_budget;
    const hasCap = cap != null && cap > 0;
    const pct = hasCap ? Math.min(100, Math.max(0, (used / cap) * 100)) : 0;
    const fillColor = pct >= 100 ? "var(--bad)" : pct >= 80 ? "var(--warn)" : "var(--accent)";

    planMeter = (
      <span
        data-testid="chat-status-plan"
        style={{
          display: "inline-flex",
          alignItems: "center",
          gap: 8,
          flexWrap: "wrap",
          marginLeft: localGpuPill ? "auto" : undefined,
        }}
      >
        <span className={`badge dot ${meta.cls}`}>{meta.label}</span>
        <span
          style={{
            fontFamily: '"Geist Mono", ui-monospace, monospace',
            fontSize: 11,
            color: "var(--fg-mute)",
            whiteSpace: "nowrap",
          }}
        >
          {hasCap
            ? `${used.toLocaleString()} / ${cap.toLocaleString()} tok`
            : `${used.toLocaleString()} tok`}
        </span>
        {hasCap && (
          <span
            aria-hidden="true"
            style={{
              width: 60,
              height: 4,
              borderRadius: 999,
              background: "var(--surface-3)",
              overflow: "hidden",
              display: "inline-block",
              flexShrink: 0,
            }}
          >
            <span
              style={{
                display: "block",
                height: "100%",
                width: `${pct}%`,
                background: fillColor,
                transition: "width .25s",
              }}
            />
          </span>
        )}
      </span>
    );
  }

  if (!localGpuPill && !planMeter) return null;

  return (
    <div className="chat-status-strip" data-testid="chat-status-strip" role="status">
      {localGpuPill}
      {planMeter}
    </div>
  );
}
