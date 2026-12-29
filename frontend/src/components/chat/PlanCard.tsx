import { useEffect, useId, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import toast from "react-hot-toast";
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  Download,
  Eye,
  ExternalLink,
  History,
  Pause,
  Play,
  RotateCcw,
  SkipForward,
  Sparkles,
  Tag,
  XCircle,
} from "lucide-react";

import { attributesApi } from "../../api/attributes";
import {
  chatKey,
  chatPreviewKey,
  chatsApi,
  chatsKey,
  type Action,
} from "../../api/chats";
import {
  ACTIVE_PLANS_KEY,
  datasetPlansKey,
  planKey,
  plansApi,
  type AnalystPlan,
  type AnalystPlanStep,
  type PlanApproveRequest,
  type PlanResumeRequest,
  type PlanStatus,
  type PlanStepKind,
  type PlanStepStatus,
} from "../../api/plans";
import { settingsApi } from "../../api/settings";
import type { ProviderOut } from "../../api/providers";
import { TERMINAL_JOB_STATUSES } from "../../constants/jobs";
import {
  invalidateAttributeScope,
  invalidateCaptionScope,
  invalidateDatasetContentScope,
  invalidateLabelScope,
} from "../../constants/queryKeys";
import { useOpenBeside } from "../../hooks/useOpenBeside";
import { useJobStore } from "../../store/jobStore";
import { apiErrorDetail } from "../../utils/apiError";
import { encodeFilterLink } from "../../utils/filterLink";
import JobProgressBar from "../common/JobProgressBar";
import CalibrationReviewModal from "../health/CalibrationReviewModal";
import { useChatRefs } from "./chatRefIndex";
import { FilterRefChip } from "./chatRefs";
import VisualAuditReviewModal from "./VisualAuditReviewModal";

const ACTIVE_STATUSES = new Set<PlanStatus>(["running", "waking"]);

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

const STEP_KIND_LABELS: Record<PlanStepKind, string> = {
  ensure_scores: "Score images",
  create_axes: "Create axes",
  tag_attributes: "Tag attributes",
  find_near_duplicates: "Near-duplicates",
  solve_quota: "Solve quota",
  visual_audit: "Visual audit",
  backfill_quota: "Backfill quota",
  make_set: "Build set",
  apply_action: "Dataset edit",
};

const STEP_STATUS_LABELS: Record<PlanStepStatus, string> = {
  pending: "pending",
  running: "running",
  awaiting_calibration: "calibration",
  done: "done",
  skipped: "skipped",
  failed: "failed",
  cancelled: "cancelled",
};

interface EmittedSetEntry {
  stepIndex: number;
  kind: PlanStepKind;
  title: string;
  setId: string;
  part: "keep" | "extra" | "runner_up" | null;
  filterRef: number | null;
  selectedCount: number | null;
  targetTotal: number | null;
}

function asRecord(v: unknown): Record<string, unknown> | null {
  return v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : null;
}

function asNumber(v: unknown): number | null {
  return typeof v === "number" && Number.isFinite(v) ? v : null;
}

function asString(v: unknown): string | null {
  return typeof v === "string" && v.length > 0 ? v : null;
}

type ActionInvalidationTarget = "labels" | "captions" | "subfolders" | "content_groups" | "thresholds" | null;

function inferActionInvalidation(action: string | null): ActionInvalidationTarget {
  if (!action) return null;
  if (action === "add_label" || action === "remove_label") return "labels";
  if (
    action === "replace_text" ||
    action === "add_trigger_word" ||
    action === "remove_trigger_word" ||
    action === "merge_tags"
  ) {
    return "captions";
  }
  if (action === "move_to_folder") return "subfolders";
  if (action === "set_threshold") return "thresholds";
  return null;
}

function isStepSettled(s: AnalystPlanStep): boolean {
  return s.status === "done" || (s.kind === "backfill_quota" && s.status === "skipped");
}

function invalidateForActionTarget(
  qc: ReturnType<typeof useQueryClient>,
  datasetId: string,
  target: ActionInvalidationTarget | undefined,
) {
  if (target === "labels") {
    invalidateLabelScope(qc);
  } else if (target === "captions") {
    invalidateCaptionScope(qc, datasetId);
  } else if (target === "subfolders") {
    invalidateDatasetContentScope(qc, datasetId);
    qc.invalidateQueries({ queryKey: ["image"] });
    qc.invalidateQueries({ queryKey: ["export-preview"] });
    qc.invalidateQueries({ queryKey: ["chat-preview"] });
  } else if (target === "thresholds") {
    qc.invalidateQueries({ queryKey: ["settings", "thresholds"] });
    qc.invalidateQueries({ queryKey: ["dataset-health"] });
    qc.invalidateQueries({ queryKey: ["chat-preview"] });
    qc.invalidateQueries({ queryKey: ["quality", "reflag-preview"] });
  }
  if (target) {
    qc.invalidateQueries({ queryKey: ["chat-action-preview"] });
  }
}

/** Plan-and-Run Auto Mode card rendered below an assistant reply (Decision 27). */
export default function PlanCard({
  chatId,
  datasetId,
  plan: initialPlan,
  actionsById,
  chatProvider,
  providers,
}: {
  chatId: string;
  datasetId: string;
  plan: AnalystPlan;
  actionsById?: Map<number, Action>;
  chatProvider?: ProviderOut | null;
  providers?: ProviderOut[];
}) {
  const qc = useQueryClient();
  const uid = useId();
  const navigate = useNavigate();
  const openBeside = useOpenBeside();
  const refs = useChatRefs();

  // Always fetch enriched runtime telemetry (`tokens_used`, `tier1_setting_enabled`,
  // `drift_warnings`, `wakeup_pending`) and poll at 1.5 s while the plan is active,
  // a step is still finishing (e.g. pausing after current step), or a wakeup summary
  // is still being written in the background.
  const { data: plan } = useQuery({
    queryKey: planKey(chatId, initialPlan.id),
    queryFn: () => plansApi.get(chatId, initialPlan.id),
    initialData: initialPlan,
    initialDataUpdatedAt: 0,
    refetchInterval: (q) => {
      const d = q.state.data;
      const st = d?.status;
      if (
        (st && ACTIVE_STATUSES.has(st)) ||
        Boolean(d?.wakeup_pending) ||
        Boolean(d?.steps.some((s) => s.status === "running"))
      ) {
        return 1500;
      }
      return false;
    },
  });

  const candidateHandoffStepId = useMemo(() => {
    let seenEnsureScores = false;
    for (const s of plan.steps) {
      if (s.kind === "ensure_scores") {
        seenEnsureScores = true;
      } else if (seenEnsureScores && (s.kind === "tag_attributes" || s.kind === "visual_audit")) {
        return s.id;
      }
    }
    return null;
  }, [plan.steps]);

  const { data: thresholds } = useQuery({
    queryKey: ["settings", "thresholds"],
    queryFn: settingsApi.getThresholds,
    staleTime: 60_000,
    enabled: plan.status === "draft" || candidateHandoffStepId !== null,
  });

  // Track active step job via SSE store so progress bar is live and terminal job
  // events immediately refresh the Plan Card and parent chat.
  const activeStep = plan.steps.find((s) => s.status === "running" && s.job_id);
  const activeJobId = activeStep?.job_id ?? null;
  const activeJob = useJobStore((s) => (activeJobId ? s.activeJobs.get(activeJobId) : undefined));
  const activeJobStatus = activeJob?.status;

  useEffect(() => {
    if (activeJobStatus && TERMINAL_JOB_STATUSES.has(activeJobStatus)) {
      qc.invalidateQueries({ queryKey: planKey(chatId, plan.id) });
      qc.invalidateQueries({ queryKey: chatKey(chatId) });
    }
  }, [activeJobStatus, chatId, plan.id, qc]);

  const hasRunningStep = plan.steps.some((s) => s.status === "running");
  const wakeupPending = Boolean(plan.wakeup_pending);
  const isPausing = plan.status === "paused" && hasRunningStep;
  const capReached = plan.max_tokens_budget != null && plan.tokens_used >= plan.max_tokens_budget;

  // Whenever plan status transitions, a step finishes, or a background wakeup summary
  // completes (`wakeup_pending`: true -> false), refresh the chat and invalidate the
  // exact dataset caches touched by each newly completed step (regardless of plan status).
  const prevStatusRef = useRef<PlanStatus>(plan.status);
  const prevDoneCountRef = useRef<number>(
    plan.steps.filter((s) => s.status === "done" || s.status === "skipped").length,
  );
  const prevWakeupPendingRef = useRef<boolean>(wakeupPending);
  const settledStepsRef = useRef<Set<string>>(
    new Set(plan.steps.filter(isStepSettled).map((s) => s.id)),
  );
  const seenPreVersionRef = useRef<boolean>(Boolean(plan.pre_plan_version_id));

  useEffect(() => {
    const doneCount = plan.steps.filter((s) => s.status === "done" || s.status === "skipped").length;
    const statusChanged = prevStatusRef.current !== plan.status;
    const stepProgressed = doneCount !== prevDoneCountRef.current;
    const wakeupFinished = prevWakeupPendingRef.current && !wakeupPending;
    prevStatusRef.current = plan.status;
    prevDoneCountRef.current = doneCount;
    prevWakeupPendingRef.current = wakeupPending;

    if (statusChanged || stepProgressed || wakeupFinished) {
      qc.invalidateQueries({ queryKey: chatKey(chatId) });
      qc.invalidateQueries({ queryKey: chatsKey(datasetId) });
      qc.invalidateQueries({ queryKey: chatPreviewKey(chatId) });
      qc.invalidateQueries({ queryKey: ACTIVE_PLANS_KEY });
      qc.invalidateQueries({ queryKey: datasetPlansKey(datasetId) });
    }

    for (const s of plan.steps) {
      if (!isStepSettled(s) || settledStepsRef.current.has(s.id)) continue;
      settledStepsRef.current.add(s.id);
      if (s.kind === "create_axes" || s.kind === "tag_attributes") {
        invalidateAttributeScope(qc, datasetId);
      } else if (s.kind === "ensure_scores") {
        invalidateDatasetContentScope(qc, datasetId);
      } else if (s.kind === "visual_audit" || s.kind === "backfill_quota") {
        qc.invalidateQueries({ queryKey: ["visual-audit", datasetId] });
      } else if (s.kind === "apply_action") {
        const linked = s.chat_action_id != null ? actionsById?.get(s.chat_action_id) : undefined;
        const target =
          linked?.invalidates ?? inferActionInvalidation(asString(asRecord(s.params_json)?.action));
        invalidateForActionTarget(qc, datasetId, target);
      }
    }

    if (plan.pre_plan_version_id && !seenPreVersionRef.current) {
      seenPreVersionRef.current = true;
      qc.invalidateQueries({ queryKey: ["versions", datasetId] });
      qc.invalidateQueries({ queryKey: ["branches", datasetId] });
    }
  }, [plan.status, plan.steps, plan.pre_plan_version_id, wakeupPending, actionsById, chatId, datasetId, qc]);

  // Draft controls
  const [tier1Checked, setTier1Checked] = useState(false);
  const [draftCapInput, setDraftCapInput] = useState<string>(
    plan.max_tokens_budget ? String(plan.max_tokens_budget) : "",
  );
  const visualAuditSteps = plan.steps.filter((s) => s.kind === "visual_audit");
  const hasVisualAudit = visualAuditSteps.length > 0;
  const [auditLossless, setAuditLossless] = useState<boolean>(() => {
    const first = visualAuditSteps[0];
    const val = asRecord(first?.params_json)?.lossless_images;
    return typeof val === "boolean" ? val : true;
  });
  // Budget-pause extension input
  const suggestedBump = Math.max(
    (plan.tokens_used || 0) + 100_000,
    plan.max_tokens_budget ? plan.max_tokens_budget * 2 : 500_000,
  );
  const [extendCapInput, setExtendCapInput] = useState<string>("");
  // Modals
  const [calibrationRunId, setCalibrationRunId] = useState<string | null>(null);
  const [auditRunId, setAuditRunId] = useState<string | null>(null);
  // Inline Save-as-Label state for emitted sets
  const [savingSetId, setSavingSetId] = useState<string | null>(null);
  const [labelName, setLabelName] = useState("");

  const hasTier1 = plan.has_tier1_steps || plan.steps.some((s) => s.tier === 1);
  const tier1SettingEnabled =
    plan.tier1_setting_enabled ?? thresholds?.analyst_plan_allow_tier1 ?? false;

  const refreshPlanAndChat = () =>
    Promise.all([
      qc.invalidateQueries({ queryKey: planKey(chatId, plan.id) }),
      qc.invalidateQueries({ queryKey: chatKey(chatId) }),
      qc.invalidateQueries({ queryKey: chatPreviewKey(chatId) }),
      qc.invalidateQueries({ queryKey: ACTIVE_PLANS_KEY }),
      qc.invalidateQueries({ queryKey: datasetPlansKey(datasetId) }),
    ]);

  const approve = useMutation({
    mutationFn: (body: PlanApproveRequest) => plansApi.approve(chatId, plan.id, body),
    onSuccess: (updated) => {
      qc.setQueryData(planKey(chatId, plan.id), updated);
      void refreshPlanAndChat();
    },
    onError: (err) => toast.error(apiErrorDetail(err, "Could not start the plan")),
  });

  const reject = useMutation({
    mutationFn: () => plansApi.reject(chatId, plan.id),
    onSuccess: (updated) => {
      qc.setQueryData(planKey(chatId, plan.id), updated);
      void refreshPlanAndChat();
    },
    onError: (err) => toast.error(apiErrorDetail(err, "Could not reject the plan")),
  });

  const pause = useMutation({
    mutationFn: () => plansApi.pause(chatId, plan.id),
    onSuccess: (updated) => {
      qc.setQueryData(planKey(chatId, plan.id), updated);
      void refreshPlanAndChat();
    },
    onError: (err) => toast.error(apiErrorDetail(err, "Could not pause the plan")),
  });

  const resume = useMutation({
    mutationFn: (body: PlanResumeRequest) => plansApi.resume(chatId, plan.id, body),
    onSuccess: (updated) => {
      qc.setQueryData(planKey(chatId, plan.id), updated);
      setExtendCapInput("");
      void refreshPlanAndChat();
    },
    onError: (err) => toast.error(apiErrorDetail(err, "Could not resume the plan")),
  });

  const cancel = useMutation({
    mutationFn: () => plansApi.cancel(chatId, plan.id),
    onSuccess: (updated) => {
      qc.setQueryData(planKey(chatId, plan.id), updated);
      void refreshPlanAndChat();
    },
    onError: (err) => toast.error(apiErrorDetail(err, "Could not cancel the plan")),
  });

  const undoAction = useMutation({
    mutationFn: (actionId: number) => chatsApi.actOnAction(chatId, actionId, "undo"),
    onSuccess: (out) => {
      invalidateForActionTarget(qc, datasetId, out.invalidates);
      void refreshPlanAndChat();
      const undoSummary =
        typeof out.result?.undo_summary === "string" && out.result.undo_summary
          ? out.result.undo_summary
          : null;
      toast.success(undoSummary || "Step undone");
    },
    onError: (err) => toast.error(apiErrorDetail(err, "Could not undo this step")),
  });

  const saveLabel = useMutation({
    mutationFn: ({ setId, part, name }: { setId: string; part: "keep" | "extra" | "runner_up" | null; name: string }) =>
      attributesApi.saveImageSetAsLabel(datasetId, setId, { name, part }),
    onSuccess: (out) => {
      invalidateLabelScope(qc);
      setSavingSetId(null);
      setLabelName("");
      toast.success(`Saved label "${out.label_name}" on ${out.assigned_count} image${out.assigned_count === 1 ? "" : "s"}`);
    },
    onError: (err) => toast.error(apiErrorDetail(err, "Could not save set as label")),
  });

  const busy =
    approve.isPending ||
    reject.isPending ||
    pause.isPending ||
    resume.isPending ||
    cancel.isPending;

  const draftWarnings = useMemo(() => {
    const raw = asRecord(plan.summary_json)?.draft_warnings;
    return Array.isArray(raw) ? raw.filter((w): w is string => typeof w === "string") : [];
  }, [plan.summary_json]);

  // Calibration step (when awaiting_calibration)
  const calStep = plan.steps.find((s) => s.status === "awaiting_calibration");
  const calRes = asRecord(calStep?.result_json);
  const calTagRunId = asString(calRes?.tag_run_id);
  const calExtrap = asRecord(calRes?.calibration_extrapolation);
  const calWarnings = Array.isArray(calExtrap?.warnings)
    ? calExtrap.warnings.filter((w): w is string => typeof w === "string")
    : [];

  // Visual audit runs produced by this plan
  const auditSteps = plan.steps.filter((s) => {
    const r = asRecord(s.result_json);
    return s.kind === "visual_audit" && !!asString(r?.audit_run_id);
  });
  const doneAuditSteps = auditSteps.filter((s) => s.status === "done");

  // Paused specifically for visual audit review before backfill (Decision C)
  const summaryRec = asRecord(plan.summary_json);
  const auditReviewRunId =
    plan.status === "paused" && !isPausing ? asString(summaryRec?.audit_review_run_id) : null;
  const auditReviewStepIndex = asNumber(summaryRec?.audit_review_step_index);
  const auditReviewStep =
    auditReviewStepIndex != null
      ? plan.steps.find((s) => s.step_index === auditReviewStepIndex)
      : doneAuditSteps[doneAuditSteps.length - 1];
  const auditReviewRes = asRecord(auditReviewStep?.result_json);
  const tier1Steps = plan.steps.filter((s) => s.tier === 1);

  // Emitted sets (deduped by setId, keeping the latest step reference)
  const emittedSets = useMemo<EmittedSetEntry[]>(() => {
    const byId = new Map<string, EmittedSetEntry>();
    for (const s of plan.steps) {
      const r = asRecord(s.result_json);
      const setId = asString(r?.set_id);
      if (!setId) continue;
      const part: EmittedSetEntry["part"] =
        s.kind === "find_near_duplicates"
          ? "extra"
          : s.kind === "solve_quota" || s.kind === "backfill_quota"
            ? "keep"
            : null;
      byId.set(setId, {
        stepIndex: s.step_index,
        kind: s.kind,
        title: s.title,
        setId,
        part,
        filterRef: asNumber(r?.filter_ref),
        selectedCount: asNumber(r?.selected_count),
        targetTotal: asNumber(r?.target_total),
      });
    }
    return Array.from(byId.values());
  }, [plan.steps]);

  const effectiveProvider = plan.provider_id
    ? (providers?.find((p) => p.id === plan.provider_id) ?? null)
    : (chatProvider ?? null);
  const isLocalPlanProvider = effectiveProvider != null && !effectiveProvider.is_remote;
  const gpuHandoffStepId =
    candidateHandoffStepId !== null &&
    isLocalPlanProvider &&
    Boolean(thresholds?.llm_gpu_handoff)
      ? candidateHandoffStepId
      : null;

  const statusMeta = STATUS_META[plan.status] ?? { label: plan.status, cls: "" };
  const muted = plan.status === "rejected" || plan.status === "cancelled";

  const handleApprove = () => {
    const parsed = draftCapInput.trim() ? Number(draftCapInput.trim()) : null;
    const cap = parsed !== null && Number.isFinite(parsed) && parsed >= 1 ? Math.round(parsed) : undefined;
    approve.mutate({
      allow_tier1: hasTier1 ? tier1Checked : false,
      ...(cap !== undefined ? { max_tokens_budget: cap } : {}),
      ...(hasVisualAudit ? { visual_audit_lossless_images: auditLossless } : {}),
    });
  };

  const openSetInGallery = (entry: EmittedSetEntry) => {
    const spec: Record<string, unknown> = { image_set: entry.setId };
    if (entry.part) spec.image_set_part = entry.part;
    const label = entry.title || `Plan set (${entry.selectedCount ?? 0})`;
    const encoded = encodeFilterLink({ label, spec });
    openBeside(
      `/datasets/${datasetId}/gallery?filter=${encodeURIComponent(encoded)}`,
      { page: "gallery", datasetId, filter: encoded },
      { split: true },
    );
  };

  const exportSet = (entry: EmittedSetEntry) => {
    const params = new URLSearchParams({ image_set: entry.setId });
    if (entry.part) params.set("image_set_part", entry.part);
    openBeside(
      `/datasets/${datasetId}/export?${params.toString()}`,
      {
        page: "export",
        datasetId,
        exportSetId: entry.setId,
        ...(entry.part ? { exportSetPart: entry.part } : {}),
      },
      { split: true },
    );
  };

  const parseExtendCap = () => {
    const raw = extendCapInput.trim() ? Number(extendCapInput.trim()) : suggestedBump;
    return Number.isFinite(raw) && raw >= 1 ? Math.round(raw) : suggestedBump;
  };

  const renderExtendCapInput = (idSuffix: string) => (
    <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
      <label htmlFor={`${uid}-extend-cap-${idSuffix}`} style={{ fontSize: 12, color: "var(--fg-mute)" }}>
        Extend cap (tokens):
      </label>
      <input
        id={`${uid}-extend-cap-${idSuffix}`}
        type="number"
        className="input"
        min={(plan.tokens_used || 0) + 1}
        step={50_000}
        placeholder={String(suggestedBump)}
        value={extendCapInput}
        onChange={(e) => setExtendCapInput(e.target.value)}
        style={{ flex: "1 1 140px", minWidth: 120, maxWidth: 210, height: 28, fontSize: 12 }}
        data-testid="plan-extend-budget-input"
      />
    </div>
  );

  const approveDisabled = busy || (hasTier1 && (!tier1SettingEnabled || !tier1Checked));

  return (
    <>
      <section
        className="card"
        data-testid="plan-card"
        data-plan-id={plan.id}
        data-status={plan.status}
        aria-labelledby={`${uid}-title`}
        style={{
          marginTop: 10,
          padding: "12px 14px",
          display: "flex",
          flexDirection: "column",
          gap: 10,
          fontSize: 12.5,
          opacity: muted ? 0.72 : 1,
          borderColor: ACTIVE_STATUSES.has(plan.status) || isPausing ? "var(--accent)" : undefined,
        }}
      >
        {/* Header */}
        <div style={{ display: "flex", alignItems: "flex-start", gap: 8, flexWrap: "wrap" }}>
          <Sparkles size={15} style={{ marginTop: 2, color: "var(--accent-text)", flexShrink: 0 }} />
          <div style={{ flex: 1, minWidth: 0 }}>
            <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <strong id={`${uid}-title`} style={{ fontSize: 13.5, overflowWrap: "anywhere" }}>
                {plan.title}
              </strong>
              <span
                className={`badge ${isPausing ? "warn" : statusMeta.cls}`}
                data-testid="plan-status-badge"
              >
                {isPausing ? "Pausing…" : statusMeta.label}
              </span>
              {wakeupPending && plan.status !== "waking" && (
                <span className="badge info" data-testid="plan-wakeup-pending">
                  Writing summary…
                </span>
              )}
              {hasTier1 && (
                <span className="badge warn" title="Includes reversible Tier 1 dataset edit step(s)">
                  Tier 1 edits
                </span>
              )}
            </div>
            {plan.goal && (
              <div style={{ fontSize: 12, color: "var(--fg-mute)", marginTop: 2, overflowWrap: "anywhere" }}>
                {plan.goal}
              </div>
            )}
          </div>
          <div
            style={{ fontSize: 11.5, color: "var(--fg-dim)", textAlign: "right", whiteSpace: "nowrap" }}
            data-testid="plan-token-counter"
          >
            {plan.status === "draft" ? (
              plan.estimated_tokens > 0
                ? `Est. ~${plan.estimated_tokens.toLocaleString()} tokens`
                : `${plan.steps.length} step${plan.steps.length === 1 ? "" : "s"}`
            ) : (
              <>
                {plan.tokens_used.toLocaleString()}
                {plan.max_tokens_budget ? ` / ${plan.max_tokens_budget.toLocaleString()}` : ""} tokens
              </>
            )}
          </div>
        </div>

        {/* Draft warnings */}
        {plan.status === "draft" && draftWarnings.length > 0 && (
          <div
            style={{
              padding: "6px 10px",
              borderRadius: 6,
              background: "var(--surface-2)",
              color: "var(--warn)",
              fontSize: 12,
              display: "flex",
              flexDirection: "column",
              gap: 3,
            }}
            data-testid="plan-draft-warnings"
          >
            {draftWarnings.map((w, i) => (
              <div key={i} style={{ display: "flex", gap: 6, alignItems: "flex-start" }}>
                <AlertTriangle size={13} style={{ marginTop: 2, flexShrink: 0 }} />
                <span>{w}</span>
              </div>
            ))}
          </div>
        )}

        {/* Ordered steps */}
        <ol
          style={{
            listStyle: "none",
            margin: 0,
            padding: 0,
            display: "flex",
            flexDirection: "column",
            gap: 6,
          }}
          data-testid="plan-steps"
        >
          {plan.steps.map((step) => (
            <PlanStepRow
              key={step.id}
              step={step}
              datasetId={datasetId}
              refs={refs}
              activeJob={step.job_id && step.status === "running" ? activeJob : undefined}
              linkedAction={step.chat_action_id ? actionsById?.get(step.chat_action_id) : undefined}
              onUndoAction={(aid) => undoAction.mutate(aid)}
              undoBusy={undoAction.isPending}
              onReviewAudit={(id) => setAuditRunId(id)}
              showPhaseDivider={step.id === gpuHandoffStepId}
            />
          ))}
        </ol>

        {/* Draft options: per-plan token cap + Tier 1 double opt-in */}
        {plan.status === "draft" && (
          <div
            style={{
              display: "flex",
              flexDirection: "column",
              gap: 8,
              padding: "8px 10px",
              background: "var(--surface-2)",
              borderRadius: 6,
            }}
          >
            <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
              <label
                htmlFor={`${uid}-cap`}
                style={{ fontSize: 12, color: "var(--fg-mute)", whiteSpace: "nowrap" }}
              >
                Per-plan token cap (optional):
              </label>
              <input
                id={`${uid}-cap`}
                type="number"
                className="input"
                min={1}
                step={10_000}
                placeholder={
                  thresholds?.analyst_plan_budget_tokens
                    ? `Default (${thresholds.analyst_plan_budget_tokens.toLocaleString()} on billed)`
                    : "Default"
                }
                value={draftCapInput}
                onChange={(e) => setDraftCapInput(e.target.value)}
                style={{ flex: "1 1 140px", minWidth: 120, maxWidth: 210, height: 28, fontSize: 12 }}
                data-testid="plan-draft-budget-input"
              />
            </div>

            {hasVisualAudit && (
              <label
                htmlFor={`${uid}-audit-lossless`}
                style={{
                  display: "flex",
                  gap: 6,
                  alignItems: "flex-start",
                  fontSize: 12,
                  cursor: "pointer",
                }}
                data-testid="plan-audit-lossless-toggle"
              >
                <input
                  id={`${uid}-audit-lossless`}
                  type="checkbox"
                  style={{ marginTop: 2 }}
                  checked={auditLossless}
                  disabled={busy}
                  onChange={(e) => setAuditLossless(e.target.checked)}
                  data-testid="plan-audit-lossless-checkbox"
                />
                <span>
                  <strong>Visual audit: lossless PNG</strong> — sends lossless PNG by default so
                  compression-artifact checks see real pixels; uncheck to use lower-quality JPEG
                  (q=90).
                </span>
              </label>
            )}

            {hasTier1 && (
              <div data-testid="plan-tier1-optin">
                <label
                  htmlFor={`${uid}-tier1`}
                  style={{
                    display: "flex",
                    gap: 6,
                    alignItems: "flex-start",
                    fontSize: 12,
                    cursor: tier1SettingEnabled ? "pointer" : "not-allowed",
                    opacity: tier1SettingEnabled ? 1 : 0.7,
                  }}
                >
                  <input
                    id={`${uid}-tier1`}
                    type="checkbox"
                    style={{ marginTop: 2 }}
                    checked={tier1SettingEnabled && tier1Checked}
                    disabled={!tier1SettingEnabled || busy}
                    onChange={(e) => setTier1Checked(e.target.checked)}
                    data-testid="plan-tier1-checkbox"
                  />
                  <span>
                    Allow this plan to auto-run reversible Tier 1 edits (keeps per-step Undo and takes one
                    pre-plan snapshot before the first image edit when Versioning and &ldquo;Take a snapshot
                    before each action&rdquo; are on).
                  </span>
                </label>
                {tier1Steps.length > 0 && (
                  <ul
                    data-testid="plan-tier1-steps-summary"
                    style={{
                      margin: "4px 0 0",
                      paddingLeft: 24,
                      fontSize: 11.5,
                      color: "var(--fg-dim)",
                      display: "flex",
                      flexDirection: "column",
                      gap: 2,
                    }}
                  >
                    {tier1Steps.map((s) => (
                      <li key={s.id} style={{ overflowWrap: "anywhere" }}>
                        <strong>Step {s.step_index + 1}:</strong>{" "}
                        {s.details && s.details.length > 0 ? s.details.join(" · ") : s.title}
                      </li>
                    ))}
                  </ul>
                )}
                {!tier1SettingEnabled && (
                  <div
                    style={{ fontSize: 11.5, color: "var(--warn)", marginTop: 4 }}
                    data-testid="plan-tier1-disabled-hint"
                  >
                    Tier 1 plan edits are turned off in{" "}
                    <button
                      type="button"
                      className="btn sm ghost"
                      style={{ padding: "0 4px", height: "auto", fontSize: 11.5, textDecoration: "underline" }}
                      onClick={() => navigate("/settings?tab=analyst")}
                    >
                      Settings → Analyst
                    </button>
                    . Enable the setting there first to approve Tier 1 plans.
                  </div>
                )}
              </div>
            )}
          </div>
        )}

        {/* Calibration pause panel */}
        {plan.status === "awaiting_calibration" && (
          <div
            style={{
              padding: "8px 10px",
              borderRadius: 6,
              background: "var(--warn-bg)",
              borderLeft: "3px solid var(--warn)",
              display: "flex",
              flexDirection: "column",
              gap: 6,
            }}
            data-testid="plan-calibration-panel"
          >
            <div style={{ fontSize: 12, color: "var(--warn)", fontWeight: 500 }}>
              {plan.pause_reason || "Calibration sample ready for review before full tagging."}
            </div>
            {calExtrap && (
              <div style={{ fontSize: 12, color: "var(--fg-mute)" }}>
                Sampled {asNumber(calExtrap.sample_size) ?? 0} of {asNumber(calExtrap.pool_size) ?? 0} images.
              </div>
            )}
            {calWarnings.length > 0 && (
              <ul style={{ margin: 0, paddingLeft: 18, fontSize: 12, color: "var(--warn)" }}>
                {calWarnings.map((w, i) => (
                  <li key={i}>{w}</li>
                ))}
              </ul>
            )}
            {capReached && (
              <div style={{ display: "flex", flexDirection: "column", gap: 6, marginTop: 2 }}>
                <div style={{ fontSize: 12, color: "var(--warn)" }}>
                  Plan token cap reached ({plan.tokens_used.toLocaleString()} /{" "}
                  {plan.max_tokens_budget?.toLocaleString()} tokens). Raise or clear the cap to run full
                  tagging.
                </div>
                {renderExtendCapInput("cal")}
              </div>
            )}
            <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginTop: 2 }}>
              {calTagRunId && (
                <button
                  type="button"
                  className="btn sm"
                  onClick={() => setCalibrationRunId(calTagRunId)}
                  data-testid="plan-review-calibration-btn"
                >
                  <Eye size={12} /> Review Calibration ({asNumber(calExtrap?.sample_size) ?? 30} images)
                </button>
              )}
              {capReached ? (
                <>
                  <button
                    type="button"
                    className="btn sm primary"
                    disabled={busy}
                    onClick={() =>
                      resume.mutate({
                        promote_calibration: true,
                        max_tokens_budget: parseExtendCap(),
                      })
                    }
                    data-testid="plan-promote-calibration-btn"
                  >
                    <Play size={12} /> Raise cap &amp; Run Full
                  </button>
                  <button
                    type="button"
                    className="btn sm ghost"
                    disabled={busy}
                    onClick={() =>
                      resume.mutate({
                        promote_calibration: true,
                        clear_tokens_budget: true,
                      })
                    }
                    data-testid="plan-promote-clear-cap-btn"
                  >
                    Run Full without cap
                  </button>
                </>
              ) : (
                <button
                  type="button"
                  className="btn sm primary"
                  disabled={busy}
                  onClick={() => resume.mutate({ promote_calibration: true })}
                  data-testid="plan-promote-calibration-btn"
                >
                  <Play size={12} /> Approve &amp; Run Full
                </button>
              )}
            </div>
          </div>
        )}

        {/* Dedicated visual audit review pause panel (Decision C) */}
        {auditReviewRunId && (
          <div
            style={{
              padding: "8px 10px",
              borderRadius: 6,
              background: "var(--warn-bg)",
              borderLeft: "3px solid var(--warn)",
              display: "flex",
              flexDirection: "column",
              gap: 6,
            }}
            data-testid="plan-audit-review-panel"
          >
            <div style={{ fontSize: 12, color: "var(--warn)", fontWeight: 500 }} data-testid="plan-pause-reason">
              {plan.pause_reason || "Visual audit found items to review before running backfill."}
            </div>
            {auditReviewRes && (
              <div style={{ fontSize: 12, color: "var(--fg-mute)" }} data-testid="plan-audit-review-counts">
                Audited {asNumber(auditReviewRes.audited_images) ?? 0}:{" "}
                <span style={{ color: "var(--good)" }}>{asNumber(auditReviewRes.keep_count) ?? 0} keep</span> ·{" "}
                <span style={{ color: "var(--bad)" }}>{asNumber(auditReviewRes.drop_count) ?? 0} drop</span> ·{" "}
                <span style={{ color: "var(--warn)" }}>{asNumber(auditReviewRes.flag_retag_count) ?? 0} flag</span>
                {(asNumber(auditReviewRes.failed_images) ?? 0) > 0 && (
                  <>
                    {" "}·{" "}
                    <span style={{ color: "var(--bad)" }}>
                      {asNumber(auditReviewRes.failed_images)} failed
                    </span>
                  </>
                )}
              </div>
            )}
            {plan.drift_warnings.length > 0 && (
              <ul
                style={{ margin: 0, paddingLeft: 18, fontSize: 12, color: "var(--warn)" }}
                data-testid="plan-drift-warnings"
              >
                {plan.drift_warnings.map((w, i) => (
                  <li key={i}>{w}</li>
                ))}
              </ul>
            )}
            {capReached && (
              <div style={{ display: "flex", flexDirection: "column", gap: 6, marginTop: 2 }}>
                <div style={{ fontSize: 12, color: "var(--warn)" }}>
                  Plan token cap reached ({plan.tokens_used.toLocaleString()} /{" "}
                  {plan.max_tokens_budget?.toLocaleString()} tokens). Raise or clear the cap to continue.
                </div>
                {renderExtendCapInput("audit")}
              </div>
            )}
            <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginTop: 2 }}>
              <button
                type="button"
                className="btn sm"
                onClick={() => setAuditRunId(auditReviewRunId)}
                data-testid="plan-review-audit-btn"
              >
                <Eye size={12} /> Review Audit
              </button>
              {capReached ? (
                <>
                  <button
                    type="button"
                    className="btn sm primary"
                    disabled={busy}
                    onClick={() => resume.mutate({ max_tokens_budget: parseExtendCap() })}
                    data-testid="plan-resume-extend-btn"
                  >
                    <Play size={12} /> Raise cap &amp; Continue to Backfill
                  </button>
                  <button
                    type="button"
                    className="btn sm ghost"
                    disabled={busy}
                    onClick={() => resume.mutate({ clear_tokens_budget: true })}
                    data-testid="plan-resume-clear-cap-btn"
                  >
                    Continue without cap
                  </button>
                </>
              ) : (
                <button
                  type="button"
                  className="btn sm primary"
                  disabled={busy}
                  onClick={() => resume.mutate({})}
                  data-testid="plan-resume-btn"
                >
                  <Play size={12} /> Continue to Backfill
                </button>
              )}
            </div>
          </div>
        )}

        {/* Pause / Budget / Error notice + drift warnings */}
        {((plan.status === "paused" && !auditReviewRunId) ||
          plan.status === "paused_budget" ||
          plan.status === "paused_error" ||
          plan.status === "failed") && (
          <div
            style={{
              padding: "8px 10px",
              borderRadius: 6,
              background:
                plan.status === "paused_error" || plan.status === "failed"
                  ? "var(--bad-bg)"
                  : "var(--warn-bg)",
              borderLeft:
                plan.status === "paused_error" || plan.status === "failed"
                  ? "3px solid var(--bad)"
                  : "3px solid var(--warn)",
              display: "flex",
              flexDirection: "column",
              gap: 6,
            }}
            data-testid="plan-pause-panel"
          >
            <div
              style={{
                fontSize: 12,
                color: plan.status === "paused_error" || plan.status === "failed" ? "var(--bad)" : "var(--warn)",
              }}
              data-testid="plan-pause-reason"
            >
              {isPausing
                ? "Pausing… finishing the current batch. Click Cancel to abort the plan."
                : plan.pause_reason || plan.error_msg || "Plan paused."}
            </div>

            {plan.drift_warnings.length > 0 && (
              <ul
                style={{ margin: 0, paddingLeft: 18, fontSize: 12, color: "var(--warn)" }}
                data-testid="plan-drift-warnings"
              >
                {plan.drift_warnings.map((w, i) => (
                  <li key={i}>{w}</li>
                ))}
              </ul>
            )}

            {plan.status === "paused_budget" && !capReached && (
              <div style={{ fontSize: 12, color: "var(--fg-mute)" }} data-testid="plan-daily-budget-note">
                Daily billed token budget reached while under this plan&apos;s own cap. Raise the daily
                limit in{" "}
                <button
                  type="button"
                  className="btn sm ghost"
                  style={{ padding: "0 4px", height: "auto", fontSize: 12, textDecoration: "underline" }}
                  onClick={() => navigate("/settings?tab=analyst")}
                >
                  Settings → Analyst
                </button>{" "}
                and then click Resume.
              </div>
            )}

            {(plan.status === "paused_budget" || plan.status === "paused") && capReached && (
              <div style={{ display: "flex", flexDirection: "column", gap: 6, marginTop: 2 }}>
                {plan.status === "paused" && (
                  <div style={{ fontSize: 12, color: "var(--warn)" }}>
                    Plan token cap reached ({plan.tokens_used.toLocaleString()} /{" "}
                    {plan.max_tokens_budget?.toLocaleString()} tokens). Raise or clear the cap to resume.
                  </div>
                )}
                <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
                  {renderExtendCapInput("pause")}
                  <button
                    type="button"
                    className="btn sm primary"
                    disabled={busy}
                    onClick={() => resume.mutate({ max_tokens_budget: parseExtendCap() })}
                    data-testid="plan-resume-extend-btn"
                  >
                    <Play size={12} /> {isPausing ? "Raise cap & Continue" : "Raise cap & Resume"}
                  </button>
                  <button
                    type="button"
                    className="btn sm ghost"
                    disabled={busy}
                    onClick={() => resume.mutate({ clear_tokens_budget: true })}
                    data-testid="plan-resume-clear-cap-btn"
                  >
                    {isPausing ? "Continue without cap" : "Resume without cap"}
                  </button>
                </div>
              </div>
            )}

            {plan.status === "paused_error" && capReached && (
              <div style={{ display: "flex", flexDirection: "column", gap: 6, marginTop: 2 }}>
                <div style={{ fontSize: 12, color: "var(--warn)" }}>
                  Plan token cap reached ({plan.tokens_used.toLocaleString()} /{" "}
                  {plan.max_tokens_budget?.toLocaleString()} tokens). Raise or clear the cap to retry or
                  skip.
                </div>
                {renderExtendCapInput("error")}
                <div style={{ display: "flex", gap: 6, alignItems: "center", flexWrap: "wrap" }}>
                  <button
                    type="button"
                    className="btn sm primary"
                    disabled={busy}
                    onClick={() => resume.mutate({ max_tokens_budget: parseExtendCap() })}
                    data-testid="plan-resume-btn"
                  >
                    <Play size={12} /> Raise cap &amp; Retry step
                  </button>
                  <button
                    type="button"
                    className="btn sm"
                    disabled={busy}
                    onClick={() =>
                      resume.mutate({
                        skip_failed_step: true,
                        max_tokens_budget: parseExtendCap(),
                      })
                    }
                    data-testid="plan-skip-step-btn"
                  >
                    <SkipForward size={12} /> Raise cap &amp; Skip failed step
                  </button>
                  <button
                    type="button"
                    className="btn sm ghost"
                    disabled={busy}
                    onClick={() => resume.mutate({ clear_tokens_budget: true })}
                    data-testid="plan-resume-clear-cap-btn"
                  >
                    Retry without cap
                  </button>
                  <button
                    type="button"
                    className="btn sm ghost"
                    disabled={busy}
                    onClick={() =>
                      resume.mutate({
                        skip_failed_step: true,
                        clear_tokens_budget: true,
                      })
                    }
                    data-testid="plan-skip-clear-cap-btn"
                  >
                    Skip without cap
                  </button>
                </div>
              </div>
            )}
          </div>
        )}

        {/* Emitted sets summary + actions (Open in Gallery, Save as Label, Export this Set) */}
        {emittedSets.length > 0 && (plan.status === "completed" || plan.status === "paused" || plan.status === "paused_budget" || plan.status === "paused_error") && (
          <div
            style={{
              padding: "8px 10px",
              borderRadius: 6,
              background: "var(--surface-2)",
              display: "flex",
              flexDirection: "column",
              gap: 6,
            }}
            data-testid="plan-emitted-sets"
          >
            <div style={{ fontSize: 11.5, fontWeight: 600, color: "var(--fg-mute)" }}>
              Emitted image set{emittedSets.length === 1 ? "" : "s"}
            </div>
            {emittedSets.map((entry) => {
              const filterRef = entry.filterRef ? refs?.filters.get(entry.filterRef) : undefined;
              const isSaving = savingSetId === entry.setId;
              return (
                <div
                  key={entry.setId}
                  style={{ display: "flex", flexDirection: "column", gap: 4 }}
                  data-testid={`plan-set-${entry.stepIndex}`}
                >
                  <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                    {filterRef ? (
                      <FilterRefChip filter={filterRef} datasetId={datasetId} />
                    ) : (
                      <span className="badge info">
                        {entry.title}
                        {entry.selectedCount != null
                          ? ` (${entry.selectedCount}${entry.targetTotal != null ? `/${entry.targetTotal}` : ""})`
                          : ""}
                      </span>
                    )}
                    <button
                      type="button"
                      className="btn sm ghost"
                      onClick={() => openSetInGallery(entry)}
                      data-testid={`plan-open-gallery-${entry.stepIndex}`}
                    >
                      <ExternalLink size={11} /> Open in Gallery
                    </button>
                    <button
                      type="button"
                      className="btn sm ghost"
                      onClick={() => {
                        setSavingSetId(isSaving ? null : entry.setId);
                        setLabelName("");
                      }}
                      data-testid={`plan-save-label-toggle-${entry.stepIndex}`}
                    >
                      <Tag size={11} /> Save as Label
                    </button>
                    <button
                      type="button"
                      className="btn sm ghost"
                      onClick={() => exportSet(entry)}
                      data-testid={`plan-export-set-${entry.stepIndex}`}
                    >
                      <Download size={11} /> Export this Set
                    </button>
                  </div>
                  {isSaving && (
                    <div style={{ display: "flex", gap: 6, alignItems: "center", flexWrap: "wrap", marginTop: 2 }}>
                      <input
                        type="text"
                        className="input"
                        placeholder="Label name"
                        value={labelName}
                        onChange={(e) => setLabelName(e.target.value)}
                        style={{ flex: "1 1 140px", minWidth: 120, maxWidth: 210, height: 26, fontSize: 12 }}
                        data-testid="plan-save-label-input"
                      />
                      <button
                        type="button"
                        className="btn sm primary"
                        disabled={!labelName.trim() || saveLabel.isPending}
                        onClick={() =>
                          saveLabel.mutate({
                            setId: entry.setId,
                            part: entry.part,
                            name: labelName.trim(),
                          })
                        }
                        data-testid="plan-save-label-confirm"
                      >
                        Save
                      </button>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}

        {/* Pre-plan snapshot link */}
        {plan.pre_plan_version_id && (
          <div
            style={{
              display: "flex",
              alignItems: "center",
              gap: 8,
              fontSize: 12,
              color: "var(--fg-mute)",
            }}
            data-testid="plan-pre-snapshot"
          >
            <History size={13} />
            <span>Pre-plan snapshot taken before Tier 1 edits.</span>
            <button
              type="button"
              className="btn sm ghost"
              onClick={() =>
                openBeside(
                  `/datasets/${datasetId}/versions`,
                  { page: "versions", datasetId },
                  { split: true },
                )
              }
              data-testid="plan-open-versions-btn"
            >
              Versions
            </button>
          </div>
        )}

        {/* Footer action bar */}
        <div
          style={{
            display: "flex",
            gap: 6,
            alignItems: "center",
            justifyContent: "flex-end",
            flexWrap: "wrap",
          }}
        >
          {doneAuditSteps.length > 0 &&
            !auditReviewRunId &&
            (plan.status === "completed" || plan.status === "paused") && (
              <button
                type="button"
                className="btn sm"
                style={{ marginRight: "auto" }}
                onClick={() => {
                  const last = doneAuditSteps[doneAuditSteps.length - 1];
                  const id = asString(asRecord(last.result_json)?.audit_run_id);
                  if (id) setAuditRunId(id);
                }}
                data-testid="plan-review-audit-btn"
              >
                <Eye size={12} /> Review Audit
              </button>
            )}

          {plan.status === "draft" && (
            <>
              <button
                type="button"
                className="btn sm ghost"
                disabled={busy}
                onClick={() => reject.mutate()}
                data-testid="plan-reject-btn"
              >
                Reject
              </button>
              <button
                type="button"
                className="btn sm primary"
                disabled={approveDisabled}
                onClick={handleApprove}
                data-testid="plan-approve-btn"
              >
                <Play size={12} /> Approve &amp; Run
              </button>
            </>
          )}

          {ACTIVE_STATUSES.has(plan.status) && (
            <>
              <button
                type="button"
                className="btn sm"
                disabled={busy}
                title={
                  hasRunningStep
                    ? "Pause after the current batch"
                    : "Pause plan"
                }
                onClick={() => pause.mutate()}
                data-testid="plan-pause-btn"
              >
                <Pause size={12} /> Pause
              </button>
              <button
                type="button"
                className="btn sm ghost"
                disabled={busy}
                onClick={() => cancel.mutate()}
                data-testid="plan-cancel-btn"
              >
                <XCircle size={12} /> Cancel
              </button>
            </>
          )}

          {plan.status === "awaiting_calibration" && (
            <button
              type="button"
              className="btn sm ghost"
              disabled={busy}
              onClick={() => cancel.mutate()}
              data-testid="plan-cancel-btn"
            >
              <XCircle size={12} /> Cancel
            </button>
          )}

          {plan.status === "paused" && (
            <>
              <button
                type="button"
                className="btn sm ghost"
                disabled={busy}
                onClick={() => cancel.mutate()}
                data-testid="plan-cancel-btn"
              >
                Cancel
              </button>
              {!auditReviewRunId && !capReached && (
                <button
                  type="button"
                  className="btn sm primary"
                  disabled={busy || isPausing}
                  onClick={() => resume.mutate({})}
                  data-testid="plan-resume-btn"
                >
                  <Play size={12} /> {isPausing ? "Pausing…" : "Resume"}
                </button>
              )}
            </>
          )}

          {plan.status === "paused_budget" && (
            <>
              <button
                type="button"
                className="btn sm ghost"
                disabled={busy}
                onClick={() => cancel.mutate()}
                data-testid="plan-cancel-btn"
              >
                Cancel
              </button>
              {!capReached && (
                <button
                  type="button"
                  className="btn sm primary"
                  disabled={busy}
                  onClick={() => resume.mutate({})}
                  data-testid="plan-resume-btn"
                >
                  <Play size={12} /> Resume
                </button>
              )}
            </>
          )}

          {plan.status === "paused_error" && (
            <>
              <button
                type="button"
                className="btn sm ghost"
                disabled={busy}
                onClick={() => cancel.mutate()}
                data-testid="plan-cancel-btn"
              >
                Cancel
              </button>
              {!capReached && (
                <>
                  <button
                    type="button"
                    className="btn sm"
                    disabled={busy}
                    onClick={() => resume.mutate({ skip_failed_step: true })}
                    data-testid="plan-skip-step-btn"
                  >
                    <SkipForward size={12} /> Skip failed step
                  </button>
                  <button
                    type="button"
                    className="btn sm primary"
                    disabled={busy}
                    onClick={() => resume.mutate({})}
                    data-testid="plan-resume-btn"
                  >
                    <Play size={12} /> Retry step
                  </button>
                </>
              )}
            </>
          )}
        </div>
      </section>

      {calibrationRunId && (
        <CalibrationReviewModal
          datasetId={datasetId}
          runId={calibrationRunId}
          onClose={() => setCalibrationRunId(null)}
          promoteBlockedReason={
            capReached
              ? "Plan token cap reached — close this window and raise or clear the cap on the Plan Card to run full tagging."
              : null
          }
          onPromote={() => {
            setCalibrationRunId(null);
            resume.mutate({ promote_calibration: true });
          }}
        />
      )}

      {auditRunId && (
        <VisualAuditReviewModal
          datasetId={datasetId}
          auditRunId={auditRunId}
          onClose={() => setAuditRunId(null)}
        />
      )}
    </>
  );
}

function PlanStepRow({
  step,
  datasetId,
  refs,
  activeJob,
  linkedAction,
  onUndoAction,
  undoBusy,
  onReviewAudit,
  showPhaseDivider,
}: {
  step: AnalystPlanStep;
  datasetId: string;
  refs: ReturnType<typeof useChatRefs>;
  activeJob: { message?: string; percent?: number; done?: number; total?: number } | undefined;
  linkedAction: Action | undefined;
  onUndoAction: (actionId: number) => void;
  undoBusy: boolean;
  onReviewAudit: (auditRunId: string) => void;
  showPhaseDivider: boolean;
}) {
  const res = asRecord(step.result_json);
  const est = asRecord(res?.estimate);
  const filterRefNum = asNumber(res?.filter_ref);
  const filterRef = filterRefNum ? refs?.filters.get(filterRefNum) : undefined;
  const auditRunId = asString(res?.audit_run_id);

  const summary = formatStepSummary(step, res, est);
  const icon =
    step.status === "done" ? (
      <CheckCircle2 size={14} style={{ color: "var(--good)", flexShrink: 0 }} />
    ) : step.status === "failed" ? (
      <XCircle size={14} style={{ color: "var(--bad)", flexShrink: 0 }} />
    ) : step.status === "running" || step.status === "awaiting_calibration" ? (
      <Clock size={14} style={{ color: "var(--accent-text)", flexShrink: 0 }} />
    ) : (
      <span
        style={{
          width: 14,
          height: 14,
          display: "inline-flex",
          alignItems: "center",
          justifyContent: "center",
          fontSize: 11,
          color: "var(--fg-dim)",
          flexShrink: 0,
        }}
      >
        {step.step_index + 1}
      </span>
    );

  const showUndo =
    step.kind === "apply_action" &&
    step.chat_action_id != null &&
    (linkedAction ? linkedAction.undoable : step.status === "done");
  const isUndone = linkedAction?.status === "undone";
  const undoSummary =
    isUndone && typeof linkedAction?.result?.undo_summary === "string" && linkedAction.result.undo_summary
      ? linkedAction.result.undo_summary
      : null;

  return (
    <li
      data-testid={`plan-step-${step.step_index}`}
      data-kind={step.kind}
      data-status={step.status}
      style={{ display: "flex", flexDirection: "column" }}
    >
      {showPhaseDivider && (
        <div className="plan-phase-divider" role="separator" data-testid="plan-phase-divider">
          <span
            className="plan-phase-divider-label"
            style={{ whiteSpace: "normal", textAlign: "center" }}
          >
            Automatic GPU handoff · Release ML models before Vision LLM
          </span>
        </div>
      )}
      <div
        style={{
          padding: "6px 8px",
          borderRadius: 6,
          background: "var(--surface-2)",
          display: "flex",
          flexDirection: "column",
          gap: 4,
        }}
      >
      <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
        {icon}
        <span style={{ fontWeight: 500, overflowWrap: "anywhere" }}>{step.title}</span>
        <span className="badge" style={{ fontSize: 10.5 }}>
          {STEP_KIND_LABELS[step.kind] ?? step.kind}
        </span>
        <span
          className={`badge ${step.tier === 1 ? "warn" : ""}`}
          style={{ fontSize: 10.5 }}
          title={
            step.tier === 1
              ? "Tier 1: reversible dataset edit (Undo + pre-plan snapshot)"
              : "Tier 0: read-only scan or derived artifact"
          }
        >
          {step.tier === 0 ? "Tier 0 · Auto" : step.tier === 1 ? "Tier 1 · Reversible" : `Tier ${step.tier}`}
        </span>
        <span style={{ marginLeft: "auto", fontSize: 11, color: "var(--fg-dim)" }}>
          {STEP_STATUS_LABELS[step.status] ?? step.status}
        </span>
      </div>

      {step.details && step.details.length > 0 && (
        <ul
          data-testid={`plan-step-details-${step.step_index}`}
          style={{
            margin: 0,
            paddingLeft: 36,
            fontSize: 11.5,
            color: "var(--fg-mute)",
            display: "flex",
            flexDirection: "column",
            gap: 1,
          }}
        >
          {step.details.map((line, i) => (
            <li key={i} style={{ overflowWrap: "anywhere" }}>
              {line}
            </li>
          ))}
        </ul>
      )}

      {summary && (
        <div style={{ fontSize: 11.5, color: "var(--fg-mute)", paddingLeft: 20 }}>
          {summary}
        </div>
      )}

      {undoSummary && (
        <div
          role="status"
          style={{ fontSize: 11.5, color: "var(--fg-mute)", paddingLeft: 20 }}
          data-testid={`plan-step-undo-summary-${step.step_index}`}
        >
          {undoSummary}
        </div>
      )}

      {step.error_msg && (
        <div style={{ fontSize: 11.5, color: "var(--bad)", paddingLeft: 20 }}>
          {step.error_msg}
        </div>
      )}

      {step.status === "running" && activeJob && (
        <div style={{ paddingLeft: 20, marginTop: 2 }}>
          <JobProgressBar
            message={
              activeJob.message ||
              (activeJob.total
                ? `${activeJob.done ?? 0} / ${activeJob.total}`
                : "Running…")
            }
            percent={Math.max(0, Math.min(100, activeJob.percent ?? 0))}
          />
        </div>
      )}

      {(filterRef || (auditRunId && step.status === "done") || showUndo || isUndone) && (
        <div style={{ display: "flex", gap: 6, alignItems: "center", flexWrap: "wrap", paddingLeft: 20, marginTop: 2 }}>
          {filterRef && <FilterRefChip filter={filterRef} datasetId={datasetId} />}
          {auditRunId && step.status === "done" && (
            <button
              type="button"
              className="btn sm ghost"
              style={{ fontSize: 11, padding: "1px 6px", height: "auto" }}
              onClick={() => onReviewAudit(auditRunId)}
              data-testid={`plan-step-audit-${step.step_index}`}
            >
              <Eye size={11} /> Review Audit
            </button>
          )}
          {isUndone && (
            <span className="badge" style={{ fontSize: 10.5 }} data-testid={`plan-step-undone-${step.step_index}`}>
              Undone
            </span>
          )}
          {showUndo && step.chat_action_id != null && (
            <button
              type="button"
              className="btn sm ghost"
              style={{ fontSize: 11, padding: "1px 6px", height: "auto" }}
              disabled={undoBusy}
              onClick={() => onUndoAction(step.chat_action_id!)}
              data-testid={`plan-step-undo-${step.step_index}`}
            >
              <RotateCcw size={11} /> Undo
            </button>
          )}
        </div>
      )}
      </div>
    </li>
  );
}

function formatStepSummary(
  step: AnalystPlanStep,
  res: Record<string, unknown> | null,
  est: Record<string, unknown> | null,
): string | null {
  if (!res) return null;
  if (step.status === "pending" && est) {
    const imgs = asNumber(est.images);
    const toks = asNumber(est.tokens);
    const parts: string[] = [];
    if (imgs != null) parts.push(`~${imgs.toLocaleString()} image${imgs === 1 ? "" : "s"}`);
    if (toks != null && toks > 0) parts.push(`~${toks.toLocaleString()} tokens`);
    return parts.length ? parts.join(" · ") : null;
  }
  const reason = asString(res.reason);
  if (step.status === "skipped" && reason) return reason;
  if (step.kind === "solve_quota" || step.kind === "backfill_quota") {
    const sel = asNumber(res.selected_count);
    const target = asNumber(res.target_total);
    const dropped = asNumber(res.dropped_count);
    const shortfall = asNumber(res.shortfall_count);
    const parts: string[] = [];
    if (sel != null) parts.push(target != null ? `${sel}/${target} selected` : `${sel} selected`);
    if (dropped != null && dropped > 0) parts.push(`replaced ${dropped} dropped`);
    if (shortfall != null && shortfall > 0) parts.push(`shortfall ${shortfall}`);
    return parts.length ? parts.join(" · ") : null;
  }
  if (step.kind === "visual_audit") {
    const audited = asNumber(res.audited_images);
    if (audited != null) {
      const failed = asNumber(res.failed_images) ?? 0;
      const base = `Audited ${audited}: ${asNumber(res.keep_count) ?? 0} keep, ${asNumber(res.drop_count) ?? 0} drop, ${asNumber(res.flag_retag_count) ?? 0} flag`;
      return failed > 0 ? `${base}, ${failed} failed` : base;
    }
  }
  if (step.kind === "tag_attributes") {
    const tagged = asNumber(res.tagged_images);
    if (tagged != null) {
      return `Tagged ${tagged} image${tagged === 1 ? "" : "s"}`;
    }
  }
  if (step.kind === "create_axes") {
    const created = Array.isArray(res.created) ? (res.created as string[]) : [];
    const reused = Array.isArray(res.reused) ? (res.reused as string[]) : [];
    const parts: string[] = [];
    if (created.length) parts.push(`Created: ${created.join(", ")}`);
    if (reused.length) parts.push(`Reused: ${reused.join(", ")}`);
    return parts.length ? parts.join(" · ") : null;
  }
  if (step.kind === "apply_action") {
    return asString(res.summary);
  }
  if (step.kind === "make_set") {
    const sel = asNumber(res.selected_count);
    if (sel != null) return `${sel} image${sel === 1 ? "" : "s"} in set`;
  }
  return null;
}
