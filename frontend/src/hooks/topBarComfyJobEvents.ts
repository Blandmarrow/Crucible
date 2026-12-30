import type { QueryClient } from "@tanstack/react-query";
import toast from "react-hot-toast";
import { jobsApi } from "../api/jobs";
import { TERMINAL_JOB_STATUSES } from "../constants/jobs";
import type { JobProgress } from "../types";

// Deliberately in neither job-type set in useTopBarJobEvents.ts: comfy_prompts writes queue rows, not images,
// so the image/dataset invalidations would all be pointless. It gets its own
// branch below because its whole point is surviving the modal that started it.
export const PROMPT_JOB_TYPE = "comfy_prompts";
export const OUTLINE_JOB_TYPE = "comfy_outline";
export const REWRITE_JOB_TYPE = "comfy_rewrite";

export interface ComfyQueueJobRefs {
  promptDone: Map<string, number>;
  promptTerminal: Set<string>;
  outlineTerminal: Set<string>;
  rewriteTerminal: Set<string>;
  rewriteDone: Map<string, number>;
}

export function createComfyQueueJobRefs(): ComfyQueueJobRefs {
  return {
    promptDone: new Map(),
    promptTerminal: new Set(),
    outlineTerminal: new Set(),
    rewriteTerminal: new Set(),
    rewriteDone: new Map(),
  };
}

export function handleComfyQueueJobEvent(
  jobId: string,
  progress: JobProgress,
  qc: QueryClient,
  refs: ComfyQueueJobRefs,
): void {
  // Prompt-generation jobs (ComfyUI "generate until N"): rows land per batch,
  // and the modal that started the job may be closed — so the refresh and the
  // outcome toast both have to live here, in a component that never unmounts.
  if (progress.job_type === PROMPT_JOB_TYPE) {
    const done = progress.done ?? 0;
    // Skip optimistic cancel writes here too, or the outcome toast fires at
    // click time and refs.promptTerminal dedups the real terminal event away.
    const terminal = TERMINAL_JOB_STATUSES.has(progress.status) && !progress.optimistic;
    const advanced = done > (refs.promptDone.get(jobId) ?? -1);
    if (progress.status === "running" && advanced) refs.promptDone.set(jobId, done);
    if ((progress.status === "running" && advanced) || terminal) {
      if (progress.plan_id) {
        qc.invalidateQueries({ queryKey: ["comfy", "rows", progress.plan_id] });
        // GeneratePromptsModal may still be open showing its "N in queue"
        // count off this key, and rows land per batch.
        qc.invalidateQueries({ queryKey: ["comfy", "prompts", progress.plan_id] });
      }
      if (progress.dataset_id) qc.invalidateQueries({ queryKey: ["comfy", "plans", progress.dataset_id] });
    }
    if (terminal && !refs.promptTerminal.has(jobId)) {
      refs.promptTerminal.add(jobId);
      refs.promptDone.delete(jobId);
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
    if (TERMINAL_JOB_STATUSES.has(progress.status) && !progress.optimistic && !refs.outlineTerminal.has(jobId)) {
      refs.outlineTerminal.add(jobId);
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
    if (progress.status === "running" && done > (refs.rewriteDone.get(jobId) ?? -1)) {
      refs.rewriteDone.set(jobId, done);
      if (progress.plan_id) {
        qc.invalidateQueries({ queryKey: ["comfy", "rows", progress.plan_id] });
        qc.invalidateQueries({ queryKey: ["comfy", "blueprint-rewrite", progress.plan_id] });
        qc.invalidateQueries({ queryKey: ["comfy", "blueprint-preview", progress.plan_id] });
      }
    }
    if (TERMINAL_JOB_STATUSES.has(progress.status) && !progress.optimistic && !refs.rewriteTerminal.has(jobId)) {
      refs.rewriteTerminal.add(jobId);
      refs.rewriteDone.delete(jobId);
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
}
