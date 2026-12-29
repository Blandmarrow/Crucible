import { useState, useEffect, useRef } from "react";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { Palette } from "lucide-react";
import toast from "react-hot-toast";
import { lutApi } from "../../api/lut";
import { jobsApi } from "../../api/jobs";
import { useJobStore } from "../../store/jobStore";
import { invalidateDatasetContentScope } from "../../constants/queryKeys";

interface Props {
  datasetId: string;
  imageIds?: string[];
  /** Every dataset `imageIds` belong to, when they come from a gallery selection
   *  that can span split-view panes. This job's backend takes any dataset's ids,
   *  and TopBar refreshes only the job's own `dataset_id`, so the others are
   *  refreshed here on completion, from the list as it stood at submit (GPT-028). */
  selectionDatasetIds?: string[];
  subfolder?: string;
  qualityFlags?: string[];
  disabled?: boolean;
  onSuccess?: () => void;
  onCancel?: () => void;
  /** Told whenever a started job begins or stops running — the same moment Cancel
   *  is disabled and re-enabled. A host dialog uses it to refuse Escape while the
   *  job runs, since closing unmounts the watcher that reports the result. */
  onRunningChange?: (running: boolean) => void;
}

// Deliberately silent about `thumbnails_stale`: TopBar owns that warning, for
// every one of these four job types and every screen that starts them, so
// repeating it here would double-toast whoever happened to stay on this form.
function resultToast(result: Record<string, unknown>) {
  const done = Number(result.processed ?? 0);
  const skipped = Number(result.skipped ?? 0);
  const failed = Number(result.failed ?? 0);
  const parts = [`Graded ${done} image${done !== 1 ? "s" : ""}`];
  if (skipped > 0) parts.push(`${skipped} skipped`);
  if (failed > 0) parts.push(`${failed} failed`);
  const msg = parts.join(", ");
  const summary = typeof result.failure_summary === "string" ? result.failure_summary : null;
  if (failed > 0) toast(summary ? `${msg}. ${summary}` : msg, { icon: "⚠️", duration: 10000 });
  else toast.success(msg);
}

export default function LutForm({ datasetId, imageIds, selectionDatasetIds, subfolder, qualityFlags, disabled, onSuccess, onCancel, onRunningChange }: Props) {
  const qc = useQueryClient();

  const [lutPath, setLutPath] = useState("");
  const [intensity, setIntensity] = useState(100);
  const [replace, setReplace] = useState(false);
  const [jobLabel, setJobLabel] = useState("");
  const [jobId, setJobId] = useState<string | null>(null);
  const submittedDatasetIds = useRef<string[]>([]);

  const jobProgress = useJobStore((s) => s.activeJobs.get(jobId ?? ""));

  const { data: models = [], isLoading: modelsLoading } = useQuery({
    queryKey: ["lut-models"],
    queryFn: lutApi.models,
    staleTime: Infinity,
  });

  useEffect(() => {
    if (!jobId || !jobProgress) return;
    if (jobProgress.status === "completed") {
      qc.invalidateQueries({ queryKey: ["images", datasetId] });
      for (const dsId of submittedDatasetIds.current) invalidateDatasetContentScope(qc, dsId);
      const finishedId = jobId;
      setJobId(null);
      jobsApi
        .get(finishedId)
        .then((job) => resultToast(job.result_data ?? {}))
        .catch(() => toast.success("LUT applied"));
      onSuccess?.();
    } else if (jobProgress.status === "failed") {
      setJobId(null);
      toast.error("LUT grading failed");
    }
  }, [jobProgress?.status, jobId, datasetId, qc, onSuccess]);

  const runMutation = useMutation({
    mutationFn: () =>
      lutApi.run({
        dataset_id: datasetId,
        image_ids: imageIds,
        subfolder,
        quality_flags: qualityFlags,
        lut_path: lutPath,
        intensity: intensity / 100,
        replace,
        label: jobLabel.trim() || undefined,
      }),
    onMutate: () => { submittedDatasetIds.current = selectionDatasetIds ?? []; },
    onSuccess: (data) => {
      if (data.total === 0) {
        toast("No images to process");
        return;
      }
      setJobId(data.job_id);
      toast.success(`Applying LUT to ${data.total} image${data.total !== 1 ? "s" : ""}…`);
    },
    onError: () => toast.error("Failed to start LUT grading"),
  });

  const running = !!jobId && jobProgress?.status === "running";
  useEffect(() => {
    onRunningChange?.(running);
    return () => onRunningChange?.(false);
  }, [running, onRunningChange]);

  return (
    <div className="space-y-4">
      {/* LUT picker */}
      <div>
        <label className="label">LUT File</label>
        {modelsLoading ? (
          <p className="text-sm" style={{ color: "var(--fg-mute)" }}>Loading LUTs…</p>
        ) : models.length === 0 ? (
          <p className="text-sm" style={{ color: "var(--fg-mute)" }}>
            No LUTs found. Add <code>.cube</code> or <code>.3dl</code> files to <code>models/lut/</code>.
          </p>
        ) : (
          <select
            className="select w-full"
            value={lutPath}
            onChange={(e) => setLutPath(e.target.value)}
          >
            <option value="">— select a LUT —</option>
            {models.map((m) => (
              <option key={m.path} value={m.path}>
                {m.name} <span style={{ color: "var(--fg-mute)" }}>({m.format})</span>
              </option>
            ))}
          </select>
        )}
      </div>

      {/* Intensity */}
      <div>
        <label className="label">
          Intensity
          <span style={{ color: "var(--fg-mute)", fontWeight: 400, marginLeft: 8 }}>
            {intensity}%
          </span>
        </label>
        <input
          type="range"
          min={0}
          max={100}
          value={intensity}
          onChange={(e) => setIntensity(Number(e.target.value))}
          style={{ width: "100%" }}
        />
      </div>

      {/* Output mode */}
      <div>
        <label className="label">Output</label>
        <div className="flex gap-3">
          <label className="flex items-center gap-2 cursor-pointer text-sm">
            <input
              type="radio"
              name="lut-output"
              checked={!replace}
              onChange={() => setReplace(false)}
            />
            New file
          </label>
          <label className="flex items-center gap-2 cursor-pointer text-sm">
            <input
              type="radio"
              name="lut-output"
              checked={replace}
              onChange={() => setReplace(true)}
            />
            Replace original
          </label>
        </div>
      </div>

      {/* Progress */}
      {running && jobProgress && (
        <div className="progress-pill">
          <span className="pp-dot" />
          <span className="pp-label">
            {jobProgress.current_item ?? "Applying LUT…"}
          </span>
          <div className="pp-bar">
            <div className="pp-fill" style={{ width: `${jobProgress.percent ?? 0}%` }} />
          </div>
          <span className="pp-num">{jobProgress.done}/{jobProgress.total}</span>
        </div>
      )}

      {/* Actions */}
      <div className="flex gap-2 justify-end items-center">
        <input
          className="input"
          type="text"
          placeholder="Job label (optional)"
          value={jobLabel}
          onChange={(e) => setJobLabel(e.target.value)}
          style={{ flex: 1, fontSize: 12 }}
          title="Optional name shown in the job queue"
        />
        {onCancel && (
          <button className="btn-ghost" onClick={onCancel} disabled={running}>
            Cancel
          </button>
        )}
        <button
          className="btn-primary flex items-center gap-2"
          onClick={() => runMutation.mutate()}
          disabled={disabled || !lutPath || running || runMutation.isPending}
        >
          <Palette size={14} /> {running ? "Applying…" : "Apply LUT"}
        </button>
      </div>
    </div>
  );
}
