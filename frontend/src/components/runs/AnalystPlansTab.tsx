import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import toast from "react-hot-toast";
import { ExternalLink, MessageSquare, Pause, XCircle } from "lucide-react";
import {
  ACTIVE_PLANS_KEY,
  datasetPlansKey,
  plansApi,
  type AnalystPlan,
  type PlanStatus,
} from "../../api/plans";
import { usePaneNavigate } from "../../hooks/usePaneNavigate";
import { useChatStore } from "../../store/chatStore";
import { encodeFilterLink } from "../../utils/filterLink";
import { apiErrorDetail } from "../../utils/apiError";

const ACTIVE_STATUSES = new Set<PlanStatus>(["running", "waking"]);
const PAUSED_STATUSES = new Set<PlanStatus>([
  "paused",
  "awaiting_calibration",
  "paused_budget",
  "paused_error",
]);

const STATUS_META: Record<PlanStatus, { label: string; cls: string }> = {
  draft: { label: "Draft", cls: "info" },
  rejected: { label: "Rejected", cls: "" },
  running: { label: "Running", cls: "info" },
  awaiting_calibration: { label: "Calibration ready", cls: "warn" },
  waking: { label: "Summarizing…", cls: "info" },
  paused: { label: "Paused", cls: "warn" },
  paused_budget: { label: "Budget cap reached", cls: "warn" },
  paused_error: { label: "Paused on error", cls: "bad" },
  completed: { label: "Completed", cls: "good" },
  cancelled: { label: "Cancelled", cls: "" },
  failed: { label: "Failed", cls: "bad" },
};

interface EmittedSetChip {
  setId: string;
  part: "keep" | "extra" | "runner_up" | null;
  label: string;
}

function collectEmittedSets(plan: AnalystPlan): EmittedSetChip[] {
  const chips: EmittedSetChip[] = [];
  const seen = new Set<string>();
  for (const step of plan.steps) {
    const res = step.result_json;
    if (!res || typeof res !== "object") continue;
    const setId = typeof res.set_id === "string" && res.set_id ? res.set_id : null;
    if (!setId) continue;
    const rawPart = typeof res.part === "string" ? res.part : null;
    const part =
      rawPart === "keep" || rawPart === "extra" || rawPart === "runner_up"
        ? rawPart
        : step.kind === "find_near_duplicates"
          ? "extra"
          : step.kind === "solve_quota" || step.kind === "backfill_quota"
            ? "keep"
            : null;
    const key = `${setId}:${part ?? ""}`;
    if (seen.has(key)) continue;
    seen.add(key);
    const count =
      part === "extra" && typeof res.extras_count === "number"
        ? res.extras_count
        : typeof res.selected_count === "number"
          ? res.selected_count
          : typeof res.member_count === "number"
            ? res.member_count
            : typeof res.extras_count === "number"
              ? res.extras_count
              : null;
    const partText = part === "keep" ? "Keep" : part === "runner_up" ? "Runner-ups" : part === "extra" ? "Extra copies" : null;
    const base = step.title || (step.kind === "solve_quota" || step.kind === "backfill_quota" ? "Quota Set" : "Image Set");
    const label = `${base}${partText ? ` · ${partText}` : ""}${count != null ? ` (${count})` : ""}`;
    chips.push({ setId, part, label });
  }
  return chips;
}

function formatTokens(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}k`;
  return n.toLocaleString();
}

export default function AnalystPlansTab({ datasetId }: { datasetId: string }) {
  const qc = useQueryClient();
  const { go } = usePaneNavigate();

  const { data: plans = [], isLoading } = useQuery({
    queryKey: datasetPlansKey(datasetId),
    queryFn: () => plansApi.listForDataset(datasetId),
    enabled: !!datasetId,
    refetchInterval: (q) =>
      (q.state.data ?? []).some((p) => ACTIVE_STATUSES.has(p.status)) ? 3_000 : false,
  });

  const pauseMut = useMutation({
    mutationFn: (p: AnalystPlan) => plansApi.pause(p.chat_id, p.id),
    onSuccess: () => {
      toast("Plan pause requested");
      qc.invalidateQueries({ queryKey: datasetPlansKey(datasetId) });
      qc.invalidateQueries({ queryKey: ACTIVE_PLANS_KEY });
      qc.invalidateQueries({ queryKey: ["plan"] });
    },
    onError: (err) => toast.error(apiErrorDetail(err, "Could not pause plan")),
  });

  const cancelMut = useMutation({
    mutationFn: (p: AnalystPlan) => plansApi.cancel(p.chat_id, p.id),
    onSuccess: () => {
      toast("Plan cancelled");
      qc.invalidateQueries({ queryKey: datasetPlansKey(datasetId) });
      qc.invalidateQueries({ queryKey: ACTIVE_PLANS_KEY });
      qc.invalidateQueries({ queryKey: ["plan"] });
    },
    onError: (err) => toast.error(apiErrorDetail(err, "Could not cancel plan")),
  });

  function openPlanChat(plan: AnalystPlan) {
    useChatStore.getState().setOpenChat(datasetId, plan.chat_id);
    go(`/datasets/${datasetId}/chat`, { page: "chat", datasetId, chatId: plan.chat_id });
  }

  function openSetInGallery(chip: EmittedSetChip) {
    const encoded = encodeFilterLink({
      label: chip.label,
      spec: {
        image_set: chip.setId,
        ...(chip.part ? { image_set_part: chip.part } : {}),
      },
    });
    go(`/datasets/${datasetId}/gallery?filter=${encoded}`, {
      page: "gallery",
      datasetId,
      filter: encoded,
    });
  }

  if (isLoading) {
    return (
      <div className="panel">
        <div className="panel-b" style={{ color: "var(--fg-mute)", fontSize: 13 }}>
          Loading Analyst plans…
        </div>
      </div>
    );
  }

  if (plans.length === 0) {
    return (
      <div className="panel" data-testid="analyst-plans-empty">
        <div className="panel-b" style={{ display: "flex", flexDirection: "column", alignItems: "flex-start", gap: 10 }}>
          <div style={{ fontWeight: 600, fontSize: 13.5 }}>No Analyst plans yet</div>
          <p style={{ margin: 0, fontSize: 12.5, color: "var(--fg-mute)", maxWidth: "60ch" }}>
            Ask the Analyst to curate, tag attributes, solve a training quota, or run a visual audit.
            Approved multi-step plans across all chats for this dataset appear here.
          </p>
          <button
            type="button"
            className="btn sm primary"
            onClick={() => go(`/datasets/${datasetId}/chat`, { page: "chat", datasetId })}
          >
            <MessageSquare size={13} /> Open Analyst
          </button>
        </div>
      </div>
    );
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 12 }} data-testid="analyst-plans-list">
      {plans.map((plan) => {
        const meta = STATUS_META[plan.status] ?? { label: plan.status, cls: "" };
        const totalSteps = plan.steps.length;
        const doneSteps = plan.steps.filter((s) => s.status === "done" || s.status === "skipped").length;
        const currentStep = plan.steps[plan.current_step_index];
        const isActive = ACTIVE_STATUSES.has(plan.status);
        const isPaused = PAUSED_STATUSES.has(plan.status);
        const emittedSets = collectEmittedSets(plan);
        const providerLabel = [plan.provider_name, plan.model].filter(Boolean).join(" · ");

        return (
          <div key={plan.id} className="panel" data-testid={`analyst-plan-row-${plan.id}`}>
            <div className="panel-h" style={{ flexWrap: "wrap", gap: 8 }}>
              <span className={`badge dot ${meta.cls}`}>{meta.label}</span>
              <h3 style={{ flex: 1, minWidth: 160 }}>{plan.title || "Untitled plan"}</h3>
              <span className="mono" style={{ fontSize: 11.5, color: "var(--fg-dim)" }}>
                {doneSteps} / {totalSteps} step{totalSteps === 1 ? "" : "s"}
              </span>
              <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                {isActive && (
                  <button
                    type="button"
                    className="btn sm ghost"
                    disabled={pauseMut.isPending}
                    onClick={() => pauseMut.mutate(plan)}
                    title="Pause after the current batch"
                  >
                    <Pause size={12} /> Pause
                  </button>
                )}
                {(isActive || isPaused) && (
                  <button
                    type="button"
                    className="btn sm danger"
                    disabled={cancelMut.isPending}
                    onClick={() => cancelMut.mutate(plan)}
                    title="Cancel this plan"
                  >
                    <XCircle size={12} /> Cancel
                  </button>
                )}
                <button
                  type="button"
                  className={`btn sm${isPaused ? " primary" : ""}`}
                  onClick={() => openPlanChat(plan)}
                  data-testid={`analyst-plan-open-${plan.id}`}
                >
                  <ExternalLink size={12} />
                  {isPaused ? "Resume / Review" : "Open in Chat"}
                </button>
              </div>
            </div>

            <div className="panel-b" style={{ padding: "12px 18px", display: "flex", flexDirection: "column", gap: 8 }}>
              <div style={{ display: "flex", flexWrap: "wrap", gap: "6px 16px", fontSize: 12, color: "var(--fg-mute)" }}>
                {plan.chat_title && (
                  <span>
                    Chat: <strong style={{ color: "var(--fg)", fontWeight: 500 }}>{plan.chat_title}</strong>
                  </span>
                )}
                {providerLabel && (
                  <span className="mono" style={{ fontSize: 11.5 }}>{providerLabel}</span>
                )}
                <span className="mono" style={{ fontSize: 11.5 }}>
                  Tokens: {formatTokens(plan.tokens_used)}
                  {plan.max_tokens_budget != null ? ` / ${formatTokens(plan.max_tokens_budget)}` : ""}
                </span>
                <span style={{ color: "var(--fg-dim)" }}>
                  {new Date(plan.created_at).toLocaleString()}
                </span>
              </div>

              {(isActive || isPaused) && currentStep && (
                <div style={{ fontSize: 12, color: "var(--fg-mute)" }}>
                  Current step {currentStep.step_index + 1}:{" "}
                  <span style={{ color: "var(--fg)" }}>{currentStep.title}</span>
                </div>
              )}

              {(plan.pause_reason || plan.error_msg) && (
                <div style={{ fontSize: 12, color: plan.status === "paused_error" || plan.status === "failed" ? "var(--bad)" : "var(--warn)" }}>
                  {plan.error_msg || plan.pause_reason}
                </div>
              )}

              {emittedSets.length > 0 && (
                <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginTop: 2 }}>
                  {emittedSets.map((chip) => (
                    <button
                      key={`${chip.setId}:${chip.part ?? ""}`}
                      type="button"
                      className="chip on"
                      onClick={() => openSetInGallery(chip)}
                      title="Open this fixed Image Set in Gallery"
                      style={{ fontSize: 11.5, padding: "2px 9px" }}
                    >
                      {chip.label}
                    </button>
                  ))}
                </div>
              )}
            </div>
          </div>
        );
      })}
    </div>
  );
}
