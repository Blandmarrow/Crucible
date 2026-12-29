import type { JobProgress } from "../../types";
import { jobsApi } from "../../api/jobs";
import { useJobStore } from "../../store/jobStore";

/** The Write mode's live progress, in the Captioning page's run rail: the caption job the
 *  page follows (docs/dev/captioning/jobs.md § Which job the CaptioningPage panel shows),
 *  and the other caption jobs queued behind it. The page owns which job that is; this
 *  only draws it. */
export default function CaptionLiveProgress({
  jobProgress, queued, currentIsAlsoPending, onStop, stopping,
}: {
  jobProgress: JobProgress | undefined;
  queued: JobProgress[];
  currentIsAlsoPending: boolean;
  onStop: () => void;
  stopping: boolean;
}) {
  const isDone = jobProgress?.status === "completed";
  const isFailed = jobProgress?.status === "failed";
  const isCancelled = jobProgress?.status === "cancelled";
  const isRunning = !!jobProgress && !isDone && !isFailed && !isCancelled && jobProgress.status !== "pending";
  const stepIndex = (jobProgress as { step_index?: number } | undefined)?.step_index;
  const stepTotal = (jobProgress as { step_total?: number } | undefined)?.step_total;
  // Failed image count and the reason — populated by the caption_summary SSE event
  // merged into the job store. `failure_summary` is set only when the run has a
  // diagnosis worth stating (a provider timeout, an empty caption, or one
  // post-processing removed entirely), and composes a sentence per kind.
  const failedCount = jobProgress?.failed_count ?? 0;
  const notSent = jobProgress?.not_sent ?? 0;
  const budgetStopped = Boolean(jobProgress?.budget_stopped) || notSent > 0;
  const failureSummary = jobProgress?.failure_summary;
  const totalCount = jobProgress?.total ?? 0;
  const shownDone = budgetStopped && notSent > 0 && totalCount > 0
    ? Math.max(0, totalCount - notSent)
    : (jobProgress?.done ?? 0);
  const shownPercent = budgetStopped && notSent > 0 && totalCount > 0
    ? Math.round((shownDone / totalCount) * 100)
    : (jobProgress?.percent ?? 0);

  return (
    <div className="panel">
      <div className="panel-h" style={{ padding: "12px 16px" }}>
        <h3>Live progress</h3>
        <div style={{ flex: 1 }} />
        {queued.length > 0 && <span className="badge info">{queued.length} queued</span>}
      </div>
      <div className="panel-b" style={{ padding: 16 }}>
        {queued.length > 0 && (
          <div style={{ display: "flex", flexDirection: "column", gap: 4, marginBottom: 12 }}>
            {queued.map((qJob) => {
              const fallbackLabel = qJob.job_type === "caption_pipeline" ? "Pipeline" : "Caption";
              return (
                <div key={qJob.job_id} style={{
                  display: "flex", alignItems: "center", justifyContent: "space-between",
                  padding: "5px 10px",
                  background: "color-mix(in srgb, var(--accent) 8%, transparent)",
                  border: "1px solid color-mix(in srgb, var(--accent) 25%, transparent)",
                  borderRadius: "var(--r)",
                  fontSize: 12,
                }}>
                  <span style={{ display: "flex", alignItems: "center", gap: 6, color: "var(--fg-mute)" }}>
                    <svg width="11" height="11" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4">
                      <circle cx="8" cy="8" r="6"/>
                      <path d="M8 5v3l2 2"/>
                    </svg>
                    {qJob.label || fallbackLabel} — queued
                  </span>
                  <button
                    type="button"
                    onClick={() => {
                      useJobStore.getState().updateJob(qJob.job_id, { status: "cancelled", optimistic: true });
                      jobsApi.cancel(qJob.job_id);
                    }}
                    style={{ background: "none", border: "none", cursor: "pointer", color: "var(--fg-dim)", padding: 0, lineHeight: 1, fontSize: 14 }}
                    title="Cancel queued job"
                  >
                    ×
                  </button>
                </div>
              );
            })}
          </div>
        )}
        {(!jobProgress || jobProgress.status === "pending") ? (
          <div style={{ color: "var(--fg-dim)", fontSize: 12, padding: "6px 0", display: "flex", alignItems: "center", gap: 10 }}>
            {currentIsAlsoPending ? "Queued — waiting for current job to finish" : "Run captioning to see progress here"}
            {/* Only a job the store holds as pending: one it dropped (five minutes after it
                ended) also reads as pending here, and must not be offered a Stop. */}
            {jobProgress?.status === "pending" && (
              <button className="btn ghost sm" style={{ marginLeft: "auto" }} onClick={onStop} disabled={stopping}>
                {stopping ? "Stopping…" : "Stop"}
              </button>
            )}
          </div>
        ) : (
          <>
            {stepIndex != null && stepTotal != null && (
              <div style={{ marginBottom: 10, padding: "6px 10px", background: "var(--surface-2)", borderRadius: "var(--r)", fontSize: 12, color: "var(--fg-mute)" }}>
                Pipeline: Step {stepIndex}/{stepTotal}
              </div>
            )}
            {jobProgress.label && (
              <div style={{ fontSize: 12, color: "var(--fg-mute)", marginBottom: 8, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }} title={jobProgress.label}>
                {jobProgress.label}
              </div>
            )}
            <div style={{ display: "flex", alignItems: "flex-end", justifyContent: "space-between", gap: 10, marginBottom: 12 }}>
              <div>
                <div style={{ fontSize: 24, fontWeight: 600, letterSpacing: "-.02em", fontFamily: "Geist Mono, monospace" }}>
                  {shownDone}
                  <span style={{ color: "var(--fg-dim)", fontSize: 16 }}>/{totalCount}</span>
                </div>
                <div style={{ color: "var(--fg-mute)", fontSize: 12, marginTop: 2 }}>
                  {isDone ? (budgetStopped ? "Stopped at daily budget" : "Complete") : isFailed ? "Failed" : isCancelled ? "Stopped" : "Processing…"}
                </div>
              </div>
              <span className={`badge dot ${isDone ? (budgetStopped ? "warn" : "good") : isFailed || isCancelled ? "bad" : "info"}`}>
                {isDone ? (budgetStopped ? "Stopped" : "Done") : isFailed ? "Failed" : isCancelled ? "Stopped" : "Running"}
              </span>
            </div>

            <div style={{ height: 5, background: "var(--surface-3)", borderRadius: 3, overflow: "hidden" }}>
              <div style={{ height: "100%", width: `${shownPercent}%`, background: "linear-gradient(90deg, var(--accent-2), var(--accent))", transition: "width .4s" }} />
            </div>

            <div className="divider" />

            <div style={{ display: "flex", flexDirection: "column", gap: 6, fontSize: 12, marginBottom: 12 }}>
              {(jobProgress.throughput_ips ?? 0) > 0 && (
                <div style={{ display: "flex", justifyContent: "space-between" }}>
                  <span style={{ color: "var(--fg-mute)" }}>Throughput</span>
                  <span className="mono">{jobProgress.throughput_ips!.toFixed(2)} img/s</span>
                </div>
              )}
              {(jobProgress.vram_used_mb ?? 0) > 0 && (
                <div style={{ display: "flex", justifyContent: "space-between" }}>
                  <span style={{ color: "var(--fg-mute)" }}>VRAM</span>
                  <span className="mono">{Math.round(jobProgress.vram_used_mb! / 1024 * 10) / 10} GB used</span>
                </div>
              )}
              <div style={{ display: "flex", justifyContent: "space-between", gap: 8 }}>
                <span style={{ color: "var(--fg-mute)" }}>Last image</span>
                <span className="mono" style={{ color: "var(--fg-dim)", maxWidth: 180, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                  {jobProgress.current_item || "—"}
                </span>
              </div>
            </div>

            {jobProgress.message && !isDone && !isFailed && !isCancelled && (
              <div style={{ padding: "10px 12px", background: "var(--surface-2)", border: "1px solid var(--line)", borderRadius: "var(--r)", fontSize: 12, color: "var(--fg)", marginBottom: 12 }}>
                {jobProgress.message}
              </div>
            )}

            {isRunning && (
              <button className="btn danger" style={{ width: "100%" }} onClick={onStop} disabled={stopping}>
                <svg width="13" height="13" viewBox="0 0 16 16" fill="currentColor"><rect x="3" y="3" width="10" height="10" rx="1.5"/></svg>
                {stopping ? "Stopping…" : "Stop captioning"}
              </button>
            )}

            {isDone && failedCount === 0 && !budgetStopped && (
              <p style={{ color: "var(--good)", fontSize: 12, marginTop: 8 }}>✓ Captioning complete</p>
            )}
            {isDone && (failedCount > 0 || budgetStopped) && (
              <div style={{
                marginTop: 10,
                padding: "10px 12px",
                background: "color-mix(in srgb, var(--warn) 10%, transparent)",
                border: "1px solid color-mix(in srgb, var(--warn) 35%, transparent)",
                borderRadius: "var(--r)",
                fontSize: 12,
              }}>
                <div style={{ color: "var(--warn)", fontWeight: 600, marginBottom: 4 }}>
                  {budgetStopped && failedCount > 0
                    ? `⚠ Stopped at daily budget (${notSent} not sent, ${failedCount} failed)`
                    : budgetStopped
                      ? `⚠ Stopped at daily budget${notSent > 0 ? ` (${notSent} image${notSent !== 1 ? "s" : ""} not sent)` : ""}`
                      : `⚠ ${failedCount} image${failedCount !== 1 ? "s" : ""} failed`}
                </div>
                <div style={{ color: "var(--fg-mute)", lineHeight: 1.5 }}>
                  {failureSummary ?? (budgetStopped
                    ? "Daily billed token budget reached. Raise the budget in Settings → Analyst or wait until tomorrow."
                    : "The API returned an error (e.g. rate limiting or temporary outage).")}
                  {" "}Re-run with "Uncaptioned only" to retry skipped images.
                </div>
              </div>
            )}
            {isFailed && <p style={{ color: "var(--bad)", fontSize: 12, marginTop: 8 }}>✗ Captioning failed</p>}
            {isCancelled && <p style={{ color: "var(--warn)", fontSize: 12, marginTop: 8 }}>⏹ Captioning stopped</p>}
          </>
        )}
      </div>
    </div>
  );
}
