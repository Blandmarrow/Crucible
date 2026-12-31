import client from "./client";

export interface ProviderOut {
  id: string;
  name: string;
  base_url: string;
  api_key_masked: string;
  default_model: string;
  max_image_px: number;
  max_tokens: number;
  timeout_s: number;
  /** Caption requests sent at once (1-16). */
  max_concurrent: number;
  is_remote: boolean;
  /** The explicit setting; null = follow the URL. */
  billed: boolean | null;
  /** The effective value: billed, else is_remote. */
  is_billed: boolean;
  /** What the analyst may send this provider: the stored override (null = follow
   *  `billed`), and the result laid over the defaults. */
  analyst_privacy: Partial<Record<string, boolean>> | null;
  analyst_privacy_effective: Record<string, boolean>;
  /** The tool-call check's verdict per model (docs/dev/analyst/tools.md); a model
   *  missing here was never checked, and the analyst offers it no tools. */
  tools_probe: Record<string, ToolProbe>;
  /** Whether the caption check may send this provider images: the stored switch
   *  (null = follow the URL) and what is in force either way. */
  send_images: boolean | null;
  sends_images: boolean;
  /** The logprobs check's verdict per model (docs/dev/analyst/tools.md). */
  logprobs_probe: Record<string, LogprobsProbe>;
  /** The vision check's verdict per model; a model missing here was never checked, and a
   *  chat on it sends no images. */
  vision_probe: Record<string, VisionProbe>;
  /** The typed context size in tokens; null = detect it from the server. */
  context_tokens: number | null;
  created_at: string;
}

/** What the server says about a model's context size (`GET /providers/{id}/context-window`). */
export interface ContextWindow {
  model: string;
  tokens: number | null;
  source: "typed" | "server" | "not_loaded" | "unknown";
  detail: string;
}

export interface ToolProbe {
  ok: boolean;
  /** ISO time, UTC. */
  checked_at: string;
  detail: string;
}

export type LogprobsProbe = ToolProbe & { thinking: "off" | "on" | null };

/** Whether a model could name the colour and shape of a drawn image it was shown, plus
 *  the two-point input tokens per image and derived batching regime (M13 Phase 3). */
export type VisionProbe = ToolProbe & {
  image_tokens?: number | null;
  image_tokens_512?: number | null;
  max_image_px?: number | null;
  vision_regime?: string | null;
  recommended_batch_mode?: string | null;
  probe_px?: number | null;
  capped_by_probe?: boolean;
  failed_px?: number | null;
};

export type ProbeKind = "tools" | "vision" | "logprobs";
export type ProbeOutcomeStatus = "passed" | "failed" | "cached" | "inconclusive" | "skipped";

export interface ProbeOutcome {
  status: ProbeOutcomeStatus;
  verdict?: ToolProbe | VisionProbe | LogprobsProbe | null;
  error?: string | null;
}

export interface ProbeAllOut {
  model: string;
  tools?: ProbeOutcome | null;
  vision?: ProbeOutcome | null;
  logprobs?: ProbeOutcome | null;
  provider: ProviderOut;
}

export interface ProviderCreate {
  name: string;
  base_url: string;
  api_key?: string;
  default_model?: string;
  max_image_px?: number;
  max_tokens?: number;
  timeout_s?: number;
  max_concurrent?: number;
  billed?: boolean;
  send_images?: boolean;
  /** 0 or absent = detect it from the server. */
  context_tokens?: number;
}

export interface ProviderUpdate {
  name?: string;
  base_url?: string;
  api_key?: string;
  default_model?: string;
  max_image_px?: number;
  max_tokens?: number;
  timeout_s?: number;
  max_concurrent?: number;
  billed?: boolean;
  /** A new base_url resets it to follow the URL unless sent with it. */
  send_images?: boolean;
  analyst_privacy?: Partial<Record<string, boolean>>;
  /** Back to NULL: follow `billed` again. */
  analyst_privacy_reset?: boolean;
  /** 0 = detect it from the server again. A new base_url clears it unless sent with it. */
  context_tokens?: number;
}

export interface LocalServerRuntime {
  label: string;
  base_url: string;
  mode: "full" | "shrunk" | "unloading" | "unloaded";
  reserve_mib: number | null;
  unloading_reason: string;
}

export interface LocalSlotWait {
  waiting_interactive: number;
  waiting_background: number;
  held: number;
  draining: boolean;
  in_grace: boolean;
}

export interface UrgentGpuStatus {
  kind: "gpu_busy" | "slot_wait";
  label: string;
}

export interface ProviderRuntimeStatus {
  handoff_enabled: boolean;
  has_local_providers: boolean;
  exclusive_holds: string[];
  gpu_claims: string[];
  servers: LocalServerRuntime[];
  local_slot_wait: LocalSlotWait;
  urgent_status: UrgentGpuStatus | null;
}

export const PROVIDER_RUNTIME_KEY = ["providers", "runtime-status"] as const;

export const providersApi = {
  list: () => client.get<ProviderOut[]>("/providers/").then((r) => r.data),
  create: (body: ProviderCreate) =>
    client.post<ProviderOut>("/providers/", body).then((r) => r.data),
  update: (id: string, body: ProviderUpdate) =>
    client.patch<ProviderOut>(`/providers/${id}`, body).then((r) => r.data),
  delete: (id: string) => client.delete(`/providers/${id}`),
  /** Two real calls to the model, so it can take a while; a 502 is "no verdict". */
  probeTools: (id: string, model?: string) =>
    client.post<ToolProbe & { model: string }>(`/providers/${id}/probe-tools`, model ? { model } : {}, { timeout: 3_630_000 })
      .then((r) => r.data),
  /** One image question, asked again with room to think if the model needs it; a 502 is
   *  "no verdict", a 409 says why it could not run (images off, already running, budget). */
  probeLogprobs: (id: string, model?: string) =>
    client.post<LogprobsProbe & { model: string }>(`/providers/${id}/probe-logprobs`, model ? { model } : {}, { timeout: 3_630_000 })
      .then((r) => r.data),
  /** One image question (a random coloured shape); a 502 is "no verdict", a 409 says why it could not
   *  run (images off for the provider, already running, budget). */
  probeVision: (id: string, model?: string) =>
    client.post<VisionProbe & { model: string }>(`/providers/${id}/probe-vision`, model ? { model } : {}, { timeout: 3_630_000 })
      .then((r) => r.data),
  /** Run all applicable missing capability checks (or force re-check all) in one call. */
  probeAll: (id: string, body?: { model?: string; force?: boolean; kinds?: ProbeKind[] }) =>
    client.post<ProbeAllOut>(`/providers/${id}/probe-all`, body ?? {}, { timeout: 3_630_000 })
      .then((r) => r.data),
  /** Metadata only: never loads the model. */
  contextWindow: (id: string, model?: string) =>
    client.get<ContextWindow>(`/providers/${id}/context-window`, { params: model ? { model } : {} })
      .then((r) => r.data),
  fetchModels: (id: string) =>
    client.get<{ models: string[] }>(`/providers/${id}/models`).then((r) => r.data.models),
  runtimeStatus: () =>
    client.get<ProviderRuntimeStatus>("/providers/runtime-status").then((r) => r.data),
};
