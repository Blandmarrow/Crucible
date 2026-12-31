export interface Job {
  id: string;
  job_type: string;
  label: string | null;
  status: "pending" | "running" | "completed" | "failed" | "cancelled";
  dataset_id: string | null;
  total_items: number;
  done_items: number;
  error_msg: string | null;
  result_data: Record<string, unknown>;
  config: Record<string, unknown>;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  /** The server's call (`services/job_retry.is_retryable`): failed or cancelled, a type
   *  with a retry handler, and not owned by an automated run. */
  retryable: boolean;
}

export interface JobRetryResult {
  /** Null when the stopped job left nothing to do; `message` then says so. */
  job_id: string | null;
  total?: number;
  message?: string;
}

export interface JobProgress {
  type: string;
  job_id: string;
  job_type: string;
  label?: string | null;
  dataset_id?: string;
  status: "pending" | "running" | "completed" | "failed" | "cancelled";
  done: number;
  total: number;
  percent: number;
  current_item?: string;
  message?: string;
  image_id?: string;
  /** Monotonic counter bumped by vision/logprobs jobs after Step-0 auto-probing updates provider verdicts. */
  probe_seq?: number;
  /** comfy_prompts: the plan rows are being written into. Emitters pass extra keys
   *  through the raw dict; jobStore merges by job id, so these survive onto the
   *  worker's terminal event, which carries neither. */
  plan_id?: string;
  /** comfy_prompts: prompts asked for. `total` becomes the created count when the
   *  job completes, so the shortfall is only visible by comparing against this. */
  requested?: number;
  /** video_extract: which of a batch's N jobs this is. Exactly `plan_id`'s role —
   *  one job per video, one store holding every event. */
  video_id?: string;
  /** video_extract: "detecting" | "replacing" | "extracting". One monotone
   *  percent spans all three, so this is the only way to label the stage. */
  phase?: string;
  /** video_extract: shot counters, for a "shot 12 of 340" line the generic
   *  done/total (which counts frames) cannot give. */
  shot?: number;
  shots?: number;
  /** True only on the frontend's own cancel-button write, never on a server event
   *  (`useSSE` force-clears it). TopBar's terminal-status watcher skips optimistic
   *  entries so invalidation waits for the backend to actually finish cancelling. */
  optimistic?: boolean;
  throughput_ips?: number;
  vram_used_mb?: number;
  /** caption / caption_pipeline: images the run lost, carried on the `caption_summary`
   *  event only. Same pass-through as `plan_id` — the terminal event does not repeat it,
   *  and jobStore's spread merge keeps it. */
  failed_count?: number;
  /** caption / caption_pipeline: the specific reasons those images failed — one
   *  sentence each for provider timeouts, captions that came back empty, and captions
   *  post-processing removed entirely — or absent when the run has no diagnosis more
   *  specific than "the API returned an error". */
  failure_summary?: string;
  /** caption / caption_pipeline: images never sent because the daily billed token
   *  budget was reached mid-job. */
  not_sent?: number;
  /** caption / caption_pipeline: true when the job stopped early on the daily budget. */
  budget_stopped?: boolean;
}
