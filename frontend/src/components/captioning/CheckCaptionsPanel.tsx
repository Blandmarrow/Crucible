import { useEffect, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import toast from "react-hot-toast";
import { captioningApi } from "../../api/captioning";
import { jobsApi } from "../../api/jobs";
import { useJobSSE } from "../../hooks/useSSE";
import { usePaneNavigate } from "../../hooks/usePaneNavigate";
import { useJobStore } from "../../store/jobStore";
import { useCheckChoice } from "../../hooks/useCheckChoice";
import { apiErrorDetail } from "../../utils/apiError";
import { encodeFilterLink } from "../../utils/filterLink";
import CheckModelPicker from "./CheckModelPicker";

const JOB_TYPE = "caption_check";

/** "about 4 min" from seconds; null below a minute's worth of nothing to say. */
function roughly(seconds: number): string {
  if (seconds < 90) return `about ${Math.max(1, Math.round(seconds))} s`;
  if (seconds < 90 * 60) return `about ${Math.round(seconds / 60)} min`;
  return `about ${(seconds / 3600).toFixed(1)} h`;
}

/** The Captioning page's "Check captions" panel (M12 5b-3): ask a vision model whether
 *  each caption describes its image, through `POST /captioning/check`. Only providers with
 *  Send images on are offered (`GET /captioning/check/options`), and a model must pass the
 *  logprobs check, run here or in Settings, before Start is enabled. See
 *  docs/dev/analyst/caption-check.md § The panel. */
export default function CheckCaptionsPanel({ datasetId }: { datasetId: string }) {
  const { go } = usePaneNavigate();
  const checkChoice = useCheckChoice();
  const { options, providers, provider, model, ready } = checkChoice;
  const [recheckAll, setRecheckAll] = useState(false);

  // Under ["images", datasetId] so the refetch a finished check or a caption edit
  // triggers covers these counts too.
  const { data: counts } = useQuery({
    queryKey: ["images", datasetId, "caption-check-counts"],
    queryFn: async () => {
      const p = await captioningApi.checkPreview({ dataset_id: datasetId });
      return { needsCheck: p.needs_check, captioned: p.captioned };
    },
  });
  const inScope = counts ? (recheckAll ? counts.captioned : counts.needsCheck) : null;

  // The job: the one started here, else a check of this dataset already running (the
  // panel survives navigation that way, as the caption panel does).
  const [jobId, setJobId] = useState<string | null>(null);
  const runningElsewhere = useJobStore((s) => Array.from(s.activeJobs.values()).find(
    (j) => j.job_type === JOB_TYPE && j.dataset_id === datasetId && (j.status === "running" || j.status === "pending"),
  )?.job_id ?? null);
  const effectiveJobId = jobId ?? runningElsewhere;
  useJobSSE(effectiveJobId);
  const progress = useJobStore((s) => (effectiveJobId ? s.activeJobs.get(effectiveJobId) : undefined));
  const isEnd = (s: string | undefined) => s === "completed" || s === "failed" || s === "cancelled";

  // The job row: its result_data holds the tallies, which SSE does not carry, and its
  // status stands in once the store has dropped a finished job (five minutes on), which
  // would otherwise read as queued again. Fetched when the server's own terminal event
  // lands, not the Stop button's optimistic one (the row still says running then), and
  // again whenever the store's status for the job changes.
  const { data: row } = useQuery({
    queryKey: ["job", effectiveJobId, "row", progress?.status ?? "none", !!progress?.optimistic],
    queryFn: () => jobsApi.get(effectiveJobId!),
    enabled: !!effectiveJobId && !progress?.optimistic && (!progress || isEnd(progress.status)),
  });
  const status = progress?.status ?? row?.status ?? (effectiveJobId ? "pending" : undefined);
  const terminal = isEnd(status);
  const active = !!effectiveJobId && !terminal;

  // Time left from the job's own rate, measured from the first running event this panel
  // saw, once a few images have gone by. Read in the store's callback, not in render.
  const [timeLeft, setTimeLeft] = useState<{ id: string; text: string } | null>(null);
  useEffect(() => {
    if (!effectiveJobId) return;
    let from: { t: number; done: number } | null = null;
    return useJobStore.subscribe((s) => {
      const j = s.activeJobs.get(effectiveJobId);
      if (!j || j.status !== "running") return;
      const now = Date.now(), done = j.done ?? 0;
      if (!from) { from = { t: now, done }; return; }
      const went = done - from.done, secs = (now - from.t) / 1000;
      if (went >= 3 && secs > 0) {
        const text = roughly(((j.total ?? 0) - done) / (went / secs));
        // Same text, same object: every store event (other jobs' too) lands here.
        setTimeLeft((prev) => (prev?.id === effectiveJobId && prev.text === text ? prev : { id: effectiveJobId, text }));
      }
    });
  }, [effectiveJobId]);
  const timeLeftText = progress?.status === "running" && timeLeft?.id === effectiveJobId ? timeLeft.text : null;

  // A job that failed before it asked anything (its provider deleted or switched off while
  // it waited) has no tallies: show none rather than "0 yes · 0 no".
  const result = row && isEnd(row.status) && "checked" in row.result_data
    ? (row.result_data as Record<string, number | string | undefined>) : undefined;

  const start = useMutation({
    mutationFn: () => captioningApi.startCheck({
      dataset_id: datasetId, provider_id: provider!.id, model, recheck_all: recheckAll,
    }),
    onSuccess: (data) => {
      if (data.job_id === null) {
        toast(data.message);
        return;
      }
      setJobId(data.job_id);
      toast.success(`${data.total} caption${data.total === 1 ? "" : "s"} queued for checking`);
    },
    onError: (err) => toast.error(apiErrorDetail(err, "The check could not start.")),
  });

  const stop = () => {
    if (!effectiveJobId) return;
    useJobStore.getState().updateJob(effectiveJobId, { status: "cancelled", optimistic: true });
    jobsApi.cancel(effectiveJobId);
  };

  const openNo = () => {
    const filter = encodeFilterLink({ label: "Captions that may not match their images", spec: { caption_match: "no" } });
    go(`/datasets/${datasetId}/gallery?filter=${filter}`, { page: "gallery", datasetId, filter });
  };

  return (
    <div className="panel" data-testid="check-captions">
      <div className="panel-h"><h3>Check captions</h3></div>
      <div className="panel-b" style={{ display: "flex", flexDirection: "column", gap: 10, fontSize: 12.5 }}>
        <p style={{ margin: 0, color: "var(--fg-mute)" }}>
          Asks a vision model whether each caption describes its image, and marks the ones it
          answers "no". The answers show on each image and in the dataset's health report.
        </p>

        {options && providers.length === 0 ? (
          <p style={{ margin: 0, color: "var(--warn)" }} data-testid="check-captions-none">
            {options.images_off > 0
              ? "No provider is set to receive images. Turn on Send images for one in Settings → LLM Providers."
              : "Add an LLM provider with a vision model in Settings → LLM Providers first."}
          </p>
        ) : (
          <>
            <CheckModelPicker choice={checkChoice} />

            <label style={{ display: "flex", gap: 6, alignItems: "center" }}>
              <input type="checkbox" checked={recheckAll} onChange={(e) => setRecheckAll(e.target.checked)} />
              Re-check all, not only unchecked and changed captions
            </label>
            <div style={{ color: "var(--fg-mute)" }} data-testid="check-captions-count">
              {inScope === null ? "Counting…" : inScope === 0
                ? (recheckAll ? "No captioned images." : "Every caption has a current answer.")
                : `${inScope} caption${inScope === 1 ? "" : "s"} to check.`}
            </div>
            <button className="btn primary" disabled={!ready || active || start.isPending || inScope === 0}
              onClick={() => start.mutate()}
              title={!ready && model ? "Run Check logprobs for this model first" : undefined}>
              {start.isPending ? "Starting…" : "Check captions"}
            </button>
          </>
        )}

        {effectiveJobId && (
          <div style={{ borderTop: "1px solid var(--line)", paddingTop: 10, display: "flex", flexDirection: "column", gap: 6 }}
            data-testid="check-captions-progress">
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <span className="mono">{progress?.done ?? 0}/{progress?.total ?? 0}</span>
              <span className={`badge dot ${status === "completed" ? "good" : status === "failed" || status === "cancelled" ? "bad" : "info"}`}>
                {status === "completed" ? "Done" : status === "failed" ? "Failed" : status === "cancelled" ? "Stopped" : status === "pending" ? "Queued" : "Running"}
              </span>
            </div>
            <div style={{ height: 5, background: "var(--surface-3)", borderRadius: 3, overflow: "hidden" }}>
              {/* From the counts: the terminal event does not repeat `percent`. */}
              <div style={{ height: "100%", width: `${progress?.total ? Math.round(100 * (progress.done ?? 0) / progress.total) : 0}%`, background: "linear-gradient(90deg, var(--accent-2), var(--accent))", transition: "width .4s" }} />
            </div>
            {timeLeftText && <span style={{ color: "var(--fg-mute)" }}>{timeLeftText} left</span>}
            {active && <button className="btn danger sm" onClick={stop}>Stop</button>}
            {status === "failed" && (progress?.message || row?.error_msg) && <span style={{ color: "var(--bad)" }}>{progress?.message || row?.error_msg}</span>}
            {result && (
              <div data-testid="check-captions-result" style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                <span>
                  {Number(result.yes ?? 0)} yes · {Number(result.no ?? 0)} no
                  {Number(result.changed ?? 0) > 0 && ` · ${result.changed} changed during the check`}
                  {Number(result.failed_count ?? 0) > 0 && ` · ${result.failed_count} failed`}
                </span>
                {result.failure_summary && <span style={{ color: "var(--warn)" }}>{String(result.failure_summary)}</span>}
                {Number(result.no ?? 0) > 0 && (
                  <button type="button" className="btn sm" style={{ alignSelf: "flex-start" }} onClick={openNo}>
                    Show the "no" captions
                  </button>
                )}
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
