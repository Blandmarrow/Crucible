import { jobsApi } from "../../api/jobs";
import { useJobStore } from "../../store/jobStore";
import type { UploadProgress } from "../../store/uploadStore";
import type { JobProgress } from "../../types";

export default function TopBarJobStatus({
  uploadProgress,
  runningJob,
  pendingJobs,
}: {
  uploadProgress: UploadProgress | null;
  runningJob: JobProgress | undefined;
  pendingJobs: JobProgress[];
}) {
  return (
    <>
      {uploadProgress && (
        <div className="progress-pill">
          <span className="pp-dot" />
          <span className="pp-label">Uploading files</span>
          <div className="pp-bar">
            <div className="pp-fill" style={{ width: `${Math.round((uploadProgress.done / uploadProgress.total) * 100)}%`, background: uploadProgress.errors > 0 ? "var(--warn)" : undefined }} />
          </div>
          <span className="pp-num mono">{uploadProgress.done} / {uploadProgress.total} files</span>
        </div>
      )}
      {runningJob && (
        <div className="progress-pill">
          <span className="pp-dot" />
          <span className="pp-label">{runningJob.label || runningJob.message || runningJob.job_type}</span>
          <div className="pp-bar">
            {(runningJob.percent ?? 0) < 0
              ? <div className="pp-fill-indeterminate" />
              : <div className="pp-fill" style={{ width: `${runningJob.percent ?? 0}%` }} />
            }
          </div>
          {/* `total > 0` and not merely `percent >= 0`: a job whose phase
              counts nothing reports a real percent beside a meaningless
              `0 / 0`. Two cases today — `video_extract`'s detection phase,
              which pins both counters to zero because it writes nothing, and
              `ml/download_progress.py`'s `emit_sync`, which hardcodes
              `done: 0, total: 0` while supplying a real percent. Safe for
              everything else: the only jobs created with `total_items=0`
              (import, rescan, duplicate, the three exports, video_extract)
              all set a real total in their own first worker emit. */}
          {(runningJob.percent ?? 0) >= 0 && (runningJob.total ?? 0) > 0 && (
            <span className="pp-num mono">{runningJob.done ?? 0} / {runningJob.total ?? 0}</span>
          )}
          <button
            type="button"
            onClick={() => {
              useJobStore.getState().updateJob(runningJob.job_id, { status: "cancelled", optimistic: true });
              jobsApi.cancel(runningJob.job_id);
            }}
            style={{
              background: "none", border: "none", cursor: "pointer",
              color: "var(--fg-dim)", padding: 0, lineHeight: 1, fontSize: 13,
            }}
            title="Cancel the running job"
          >
            ×
          </button>
        </div>
      )}
      {pendingJobs.length > 0 && (
        <div style={{ display: "flex", alignItems: "center", gap: 4 }}>
          <span className="badge dot" style={{ color: "var(--fg-dim)" }}>
            {pendingJobs.length} queued
          </span>
          {pendingJobs.slice(0, 3).map((j) => (
            <span
              key={j.job_id}
              style={{
                display: "flex", alignItems: "center", gap: 4,
                fontSize: 11, color: "var(--fg-dim)",
                background: "var(--surface-2)", borderRadius: 4,
                padding: "2px 6px",
              }}
            >
              <span>{j.label || j.job_type}</span>
              <button
                type="button"
                onClick={() => {
                  useJobStore.getState().updateJob(j.job_id, { status: "cancelled", optimistic: true });
                  jobsApi.cancel(j.job_id);
                }}
                style={{
                  background: "none", border: "none", cursor: "pointer",
                  color: "var(--fg-dim)", padding: 0, lineHeight: 1,
                  fontSize: 13,
                }}
                title="Cancel queued job"
              >
                ×
              </button>
            </span>
          ))}
          {pendingJobs.length > 3 && (
            <span
              style={{ fontSize: 11, color: "var(--fg-dim)", padding: "2px 4px", cursor: "default" }}
              title={pendingJobs.slice(3).map((j) => j.label || j.job_type).join("\n")}
            >
              +{pendingJobs.length - 3} more
            </span>
          )}
          <button
            type="button"
            className="btn ghost sm"
            style={{ fontSize: 11, padding: "1px 8px" }}
            title="Cancel every queued job and the currently running one"
            onClick={() => {
              for (const j of pendingJobs) {
                useJobStore.getState().updateJob(j.job_id, { status: "cancelled", optimistic: true });
                jobsApi.cancel(j.job_id);
              }
              if (runningJob) {
                useJobStore.getState().updateJob(runningJob.job_id, { status: "cancelled", optimistic: true });
                jobsApi.cancel(runningJob.job_id);
              }
            }}
          >
            Cancel all
          </button>
        </div>
      )}
    </>
  );
}
