import { useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { ScanEye } from "lucide-react";
import toast from "react-hot-toast";
import { captioningApi } from "../../api/captioning";
import { jobsApi } from "../../api/jobs";
import { missingChecksMessage, useCheckChoice } from "../../hooks/useCheckChoice";
import { usePaneNavigate } from "../../hooks/usePaneNavigate";
import { useJobSSE } from "../../hooks/useSSE";
import { useJobStore } from "../../store/jobStore";
import { apiErrorDetail } from "../../utils/apiError";
import { CAPTIONING_MODE_KEY } from "../../constants/storage";

interface Props {
  datasetId: string;
  imageId: string;
  /** The image has a saved caption; without one there is nothing to check. */
  hasCaption: boolean;
  /** The caption box holds text that is not saved yet. */
  dirty: boolean;
  /** The image already has a current (not stale) answer. */
  hasCurrentVerdict: boolean;
}

const isEnd = (s: string | undefined) => s === "completed" || s === "failed" || s === "cancelled";

/** "Check this caption" / "Check again" on the image detail page: asks the remembered
 *  vision model about this one image. With no ready model it opens the Captioning page
 *  to pick one. See docs/dev/analyst/caption-check-panel.md. */
export default function CaptionCheckButton({ datasetId, imageId, hasCaption, dirty, hasCurrentVerdict }: Props) {
  const choice = useCheckChoice();
  const { go } = usePaneNavigate();
  const qc = useQueryClient();
  const [job, setJob] = useState<{ imageId: string; jobId: string } | null>(null);
  const jobId = job?.imageId === imageId ? job.jobId : null;
  useJobSSE(jobId);
  const status = useJobStore((s) => (jobId ? s.activeJobs.get(jobId)?.status : undefined));
  const active = !!jobId && !isEnd(status);
  const [starting, setStarting] = useState(false);

  // At the job's end: refresh the verdict (TopBar's `caption_check` refresh does too; this
  // is the belt for a terminal event that arrives first), say why if it failed, and let the
  // job go. Clearing it matters: `jobStore` drops a finished job after five minutes, and a
  // kept id with no status would read as running again.
  useEffect(() => {
    if (!jobId || !isEnd(status)) return;
    const id = jobId;
    qc.invalidateQueries({ queryKey: ["image", imageId] });
    const row = status === "cancelled" ? Promise.resolve(null) : jobsApi.get(id).catch(() => null);
    row.then((r) => {
      setJob((j) => (j?.jobId === id ? null : j));
      if (!r) return;
      const result = (r.result_data ?? {}) as { checked?: number; failed?: { error?: string }[] };
      if (r.status === "failed") toast.error(r.error_msg || "The caption check failed.");
      else if (!result.checked && result.failed?.length) toast.error(result.failed[0].error || "The caption check failed.");
    });
  }, [jobId, status, imageId, qc]);

  if (!hasCaption) return null;

  const toCaptioning = (why: string) => {
    toast(why);
    // Open the page in Check mode, where the model is picked. Before the page mounts, so
    // its first render reads it; a pane has no URL to carry it in.
    try { localStorage.setItem(CAPTIONING_MODE_KEY, "check"); } catch { /* best effort */ }
    go(`/datasets/${datasetId}/captioning`, { page: "captioning", datasetId });
  };

  const run = async () => {
    const { provider, model, canRun, remembered, options } = choice;
    if (!options) return;
    if (!remembered || !canRun || !provider) {
      toCaptioning(
        remembered && provider
          ? missingChecksMessage(choice, "run")
          : "Pick a model for the caption check first",
      );
      return;
    }
    setStarting(true);
    try {
      const data = await captioningApi.startCheck({
        dataset_id: datasetId, provider_id: provider.id, model, image_ids: [imageId], recheck_all: true,
      });
      if (data.job_id === null) toast(data.message);
      else setJob({ imageId, jobId: data.job_id });
    } catch (err) {
      const status409 = (err as { response?: { status?: number } })?.response?.status === 409;
      if (status409) {
        toCaptioning(apiErrorDetail(err, missingChecksMessage(choice, "run")));
      } else {
        toast.error(apiErrorDetail(err, "The check could not start."));
      }
    } finally {
      setStarting(false);
    }
  };

  const stop = () => {
    if (!jobId) return;
    useJobStore.getState().updateJob(jobId, { status: "cancelled", optimistic: true });
    jobsApi.cancel(jobId).catch(() => {});
  };

  if (active) {
    return (
      <div className="flex items-center justify-center gap-2 text-xs w-full" style={{ color: "var(--fg-mute)" }} data-testid="caption-check-running">
        <span>Asking {choice.model || "the model"}…</span>
        <button type="button" className="btn-ghost btn-sm" onClick={stop}>Stop</button>
      </div>
    );
  }
  return (
    <button
      type="button"
      className="btn-ghost btn-sm w-full flex items-center justify-center gap-2"
      data-testid="caption-check-button"
      disabled={dirty || starting || !choice.options}
      title={dirty ? "Save the caption first"
        : choice.remembered && choice.canRun && choice.provider
          ? `Ask ${choice.provider.name} · ${choice.model} (${choice.provider.side} px) whether this caption describes the image`
          : choice.remembered && choice.provider
            ? missingChecksMessage(choice, "run")
            : "Pick a model for the caption check on the Captioning page"}
      onClick={run}
    >
      <ScanEye size={14} /> {hasCurrentVerdict ? "Check again" : "Check this caption"}
    </button>
  );
}
