import client from "./client";

export type PlanStatus =
  | "draft"
  | "rejected"
  | "running"
  | "awaiting_calibration"
  | "waking"
  | "paused"
  | "paused_budget"
  | "paused_error"
  | "completed"
  | "cancelled"
  | "failed";

export type PlanStepKind =
  | "ensure_scores"
  | "create_axes"
  | "tag_attributes"
  | "find_near_duplicates"
  | "solve_quota"
  | "visual_audit"
  | "backfill_quota"
  | "make_set"
  | "apply_action";

export type PlanStepStatus =
  | "pending"
  | "running"
  | "awaiting_calibration"
  | "done"
  | "skipped"
  | "failed"
  | "cancelled";

export type VisualAuditVerdict = "keep" | "drop" | "flag_retag";

export interface AnalystPlanStep {
  id: string;
  plan_id: string;
  step_index: number;
  kind: PlanStepKind;
  tier: number;
  title: string;
  details?: string[];
  status: PlanStepStatus;
  params_json: Record<string, unknown>;
  result_json: Record<string, unknown> | null;
  job_id: string | null;
  chat_action_id: number | null;
  error_msg: string | null;
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface AnalystPlan {
  id: string;
  chat_id: string;
  message_id: number | null;
  dataset_id: string;
  title: string;
  goal: string;
  status: PlanStatus;
  provider_id: string | null;
  model: string;
  allow_tier1: boolean;
  pre_plan_version_id: string | null;
  max_tokens_budget: number | null;
  estimated_tokens: number;
  current_step_index: number;
  pause_reason: string | null;
  error_msg: string | null;
  summary_json: Record<string, unknown> | null;
  tokens_used: number;
  has_tier1_steps: boolean;
  tier1_setting_enabled: boolean | null;
  drift_warnings: string[];
  wakeup_pending?: boolean;
  chat_title?: string | null;
  provider_name?: string | null;
  dataset_name?: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  updated_at: string;
  steps: AnalystPlanStep[];
}

export interface PlanApproveRequest {
  allow_tier1?: boolean;
  max_tokens_budget?: number | null;
  provider_id?: string | null;
  model?: string | null;
  visual_audit_lossless_images?: boolean;
}

export interface PlanResumeRequest {
  max_tokens_budget?: number | null;
  clear_tokens_budget?: boolean;
  skip_failed_step?: boolean;
  promote_calibration?: boolean;
  visual_audit_lossless_images?: boolean;
}

export interface VisualAuditResult {
  image_id: string;
  status: string;
  verdict: string | null;
  human_override: string | null;
  effective_verdict: string | null;
  reason: string | null;
  used_fallback: boolean;
  error: string | null;
}

export interface VisualAuditRun {
  id: string;
  dataset_id: string;
  plan_id: string | null;
  source_set_id: string | null;
  source_set_part: string | null;
  provider_id: string | null;
  model: string;
  audit_goal: string;
  batch_mode: string;
  image_px?: number | null;
  sent_image_px?: number | null;
  lossless_images?: boolean | null;
  jpeg_fallback_count?: number;
  status: string;
  max_tokens_budget: number | null;
  last_job_id: string | null;
  total_images: number;
  audited_images: number;
  keep_count: number;
  drop_count: number;
  flag_retag_count: number;
  failed_images: number;
  skipped_images: number;
  fallback_cells: number;
  tokens_in: number;
  tokens_out: number;
  tokens_cached: number;
  pause_reason: string | null;
  error_msg: string | null;
  overrides_locked?: boolean;
  overrides_locked_reason?: string | null;
  created_at: string;
  finished_at: string | null;
  updated_at: string;
  results: VisualAuditResult[];
}

export const plansKey = (chatId: string) => ["plan", chatId] as const;
export const planKey = (chatId: string, planId: string) => ["plan", chatId, planId] as const;
export const datasetPlansKey = (datasetId: string) => ["plans", "dataset", datasetId] as const;
export const ACTIVE_PLANS_KEY = ["plans", "active"] as const;
export const ACTIVE_PLAN_STATUS_QUERY = "running,waking,paused,awaiting_calibration,paused_budget,paused_error";
export const visualAuditKey = (datasetId: string, auditRunId: string) =>
  ["visual-audit", datasetId, auditRunId] as const;

export const plansApi = {
  listAll: (status?: string, datasetId?: string, limit?: number) =>
    client
      .get<AnalystPlan[]>("/plans", {
        params: {
          ...(status ? { status } : {}),
          ...(datasetId ? { dataset_id: datasetId } : {}),
          ...(limit != null ? { limit } : {}),
        },
      })
      .then((r) => r.data),
  listForDataset: (datasetId: string, status?: string, limit?: number) =>
    client
      .get<AnalystPlan[]>(`/datasets/${datasetId}/plans`, {
        params: {
          ...(status ? { status } : {}),
          ...(limit != null ? { limit } : {}),
        },
      })
      .then((r) => r.data),
  list: (chatId: string) =>
    client.get<AnalystPlan[]>(`/chats/${chatId}/plans`).then((r) => r.data),
  get: (chatId: string, planId: string) =>
    client.get<AnalystPlan>(`/chats/${chatId}/plans/${planId}`).then((r) => r.data),
  approve: (chatId: string, planId: string, body: PlanApproveRequest = {}) =>
    client.post<AnalystPlan>(`/chats/${chatId}/plans/${planId}/approve`, body).then((r) => r.data),
  reject: (chatId: string, planId: string) =>
    client.post<AnalystPlan>(`/chats/${chatId}/plans/${planId}/reject`).then((r) => r.data),
  pause: (chatId: string, planId: string) =>
    client.post<AnalystPlan>(`/chats/${chatId}/plans/${planId}/pause`).then((r) => r.data),
  resume: (chatId: string, planId: string, body: PlanResumeRequest = {}) =>
    client.post<AnalystPlan>(`/chats/${chatId}/plans/${planId}/resume`, body).then((r) => r.data),
  cancel: (chatId: string, planId: string) =>
    client.post<AnalystPlan>(`/chats/${chatId}/plans/${planId}/cancel`).then((r) => r.data),
  getAudit: (datasetId: string, auditRunId: string, verdict?: VisualAuditVerdict) =>
    client
      .get<VisualAuditRun>(`/datasets/${datasetId}/visual-audits/${auditRunId}`, {
        params: verdict ? { verdict } : undefined,
      })
      .then((r) => r.data),
  overrideAudit: (
    datasetId: string,
    auditRunId: string,
    body: { image_id: string; verdict: VisualAuditVerdict | null },
  ) =>
    client
      .post<VisualAuditRun>(`/datasets/${datasetId}/visual-audits/${auditRunId}/override`, body)
      .then((r) => r.data),
};
