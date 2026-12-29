import client from "./client";

export interface Thresholds {
  blur_threshold: number;
  noise_threshold: number;
  uniformity_threshold: number;
  duplicate_threshold: number;
  watermark_threshold: number;
  nsfw_threshold: number;
  gdino_threshold: number;
  sam3_threshold: number;
  versioning_mode: "off" | "manual" | "auto";
  auto_rescan_on_open: boolean;
  auto_unload_after_scoring: boolean;
  comfyui_url: string;
  comfy_workflow_dir: string;
  /** Unload a local Strata LLM server before ComfyUI generates (M6 §9). */
  llm_gpu_handoff: boolean;
  /** Caption requests a job sends Ollama at once (1-16). */
  ollama_max_concurrent: number;
  /** Max long-edge image size (px, min 128) sent to Ollama (falls back to .env OLLAMA_IMAGE_MAX_PX). */
  ollama_image_max_px: number;
  /** Per-request timeout (seconds, 10–3600) for Ollama caption requests. */
  ollama_timeout_s: number;
  /** The analyst's token budgets for billed providers (min 1,000): per chat and per day. */
  analyst_chat_budget_tokens: number;
  analyst_daily_budget_tokens: number;
  /** The notes limits in characters (500-100,000): one dataset's notes, and "About me". */
  analyst_dataset_notes_chars: number;
  analyst_app_notes_chars: number;
  /** The most history, and tool results in one turn, sent to a billed provider and to a
   *  free one whose context window is known (the window can hold it lower), in characters
   *  (6,000-4,000,000). Settings shows them in tokens, characters ÷ 4. */
  analyst_billed_history_chars: number;
  analyst_local_history_chars: number;
  /** Tool-loop limits per reply (1–10,000), separate for local/free and billed providers. */
  analyst_local_max_tool_rounds: number;
  analyst_local_max_calls_per_round: number;
  analyst_local_max_images_per_reply: number;
  analyst_billed_max_tool_rounds: number;
  analyst_billed_max_calls_per_round: number;
  analyst_billed_max_images_per_reply: number;
  /** Whether an analyst action takes a snapshot before it runs. Deleting duplicates
   *  always takes one. */
  analyst_snapshot_before_action: boolean;
  /** Allow approved Analyst plans to auto-run reversible Tier 1 edits (double opt-in). */
  analyst_plan_allow_tier1: boolean;
  /** Default per-plan token budget for billed providers (10,000–2,147,483,647). */
  analyst_plan_budget_tokens: number;
  /** Opt-in CPU CLIP text encoding (0 VRAM, ~0.6 GB extra RAM peak / ~0.2 GB kept on open_clip 3+; ~3–4 GB / ~1.5–2 GB on 2.x). */
  clip_text_on_cpu: boolean;
}

/** One secret as the server reports it: never the plaintext, only a mask and its origin. */
export interface Secret {
  masked: string;
  /** "db" = saved in Settings, "env" = inherited from .env, "unset" = no value anywhere. */
  source: "db" | "env" | "unset";
}

export interface Secrets {
  hf_token: Secret;
  gelbooru_api_key: Secret;
  gelbooru_user_id: Secret;
}

/**
 * Deliberately NOT Partial<Secrets> — an update carries plaintext strings, a read carries
 * {masked, source} objects. The asymmetry makes `updateSecrets(secrets)` a compile error, so
 * the mask-echo mistake is caught by `npm run build` as well as by the server's 422.
 * Omit a field to leave it unchanged; send "" to clear the override and fall back to .env.
 */
export interface SecretsUpdate {
  hf_token?: string;
  gelbooru_api_key?: string;
  gelbooru_user_id?: string;
}

export type SecretKey = keyof Secrets;

export interface StartupWarning {
  code: string;
  title: string;
  message: string;
  hint?: string;
}

/** `GET /api/v1/health`: the server is up, when this process started, and the app version. */
export interface Health {
  status: string;
  start_time: number;
  /** Three plain numbers, from `backend/version.py`; the GitHub tag is `v` + this. */
  version: string;
  startup_warnings?: StartupWarning[];
}

export const settingsApi = {
  getHealth: () => client.get<Health>("/health").then((r) => r.data),
  getThresholds: () =>
    client.get<Thresholds>("/settings/thresholds").then((r) => r.data),
  updateThresholds: (data: Partial<Thresholds>) =>
    client.patch<Thresholds>("/settings/thresholds", data).then((r) => r.data),
  getSecrets: () => client.get<Secrets>("/settings/secrets").then((r) => r.data),
  updateSecrets: (data: SecretsUpdate) =>
    client.patch<Secrets>("/settings/secrets", data).then((r) => r.data),
};
