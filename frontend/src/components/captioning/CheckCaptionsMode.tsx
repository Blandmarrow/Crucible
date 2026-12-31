import { useEffect, useState, type Dispatch, type SetStateAction } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import toast from "react-hot-toast";
import { captioningApi, type CaptionCheckScope } from "../../api/captioning";
import { jobsApi } from "../../api/jobs";
import { useJobSSE } from "../../hooks/useSSE";
import { usePaneNavigate } from "../../hooks/usePaneNavigate";
import { useJobStore } from "../../store/jobStore";
import { autoCheckNotice, missingChecksMessage, useCheckChoice } from "../../hooks/useCheckChoice";
import { useDebouncedValue } from "../../hooks/useDebouncedValue";
import { apiErrorDetail } from "../../utils/apiError";
import { encodeFilterLink } from "../../utils/filterLink";
import { scopeSummary } from "../../utils/captionScope";
import { CAPTION_CHECK_SCOPE_KEY } from "../../constants/storage";
import FoldSection from "../common/FoldSection";
import CheckModelPicker from "./CheckModelPicker";
import WhichImages, { type ScopeOption } from "./WhichImages";
import LastRun from "./LastRun";

const JOB_TYPE = "caption_check";

/** The Check mode's "Which images" options. Selected works as the gallery dialog does
 *  (the user's ruling of 2026-12-09): it skips captions with a current answer unless Ask
 *  again is ticked. "Answered no" asks only about a current "no". */
export type CheckScope = "needs" | "selected" | "no" | "all";
const CHECK_SCOPES: CheckScope[] = ["needs", "selected", "no", "all"];

function loadCheckScope(): CheckScope {
  try {
    const v = localStorage.getItem(CAPTION_CHECK_SCOPE_KEY) as CheckScope | null;
    return v && CHECK_SCOPES.includes(v) ? v : "needs";
  } catch { return "needs"; }
}

/** "about 4 min" from seconds; null below a minute's worth of nothing to say. */
function roughly(seconds: number): string {
  if (seconds < 90) return `about ${Math.max(1, Math.round(seconds))} s`;
  if (seconds < 90 * 60) return `about ${Math.round(seconds / 60)} min`;
  return `about ${(seconds / 3600).toFixed(1)} h`;
}

export interface SharedFilters {
  subfolders: { path: string; image_count: number }[];
  activeSubfolder: string | undefined;
  setActiveSubfolder: (v: string | undefined) => void;
  minAestheticScore: string;
  setMinAestheticScore: (v: string) => void;
  excludeFlags: Set<string>;
  setExcludeFlags: Dispatch<SetStateAction<Set<string>>>;
}

/** The Captioning page's Check mode (M12 5b-3, laid out by the review pass's step 4): ask
 *  a vision model whether each caption describes its image, through
 *  `POST /captioning/check`. Only providers with Send images on are offered
 *  (`GET /captioning/check/options`), and Start accepts unchecked models (auto-probing
 *  logprobs and vision at job start), blocking only a stored failure or cap. The "Which
 *  images" filters are the page's, shared with Write mode. See
 *  docs/dev/analyst/caption-check-panel.md § The panel. */
export default function CheckCaptionsMode({ datasetId, selectedIds, filters, fold }: {
  datasetId: string;
  /** The gallery selection, already narrowed to this dataset. */
  selectedIds: string[];
  filters: SharedFilters;
  fold: { isOpen: (k: "checkModel" | "checkScope") => boolean; toggle: (k: "checkModel" | "checkScope") => void };
}) {
  const { go } = usePaneNavigate();
  const checkChoice = useCheckChoice();
  const { options, providers, provider, model, canRun } = checkChoice;
  const [scope, setScopeState] = useState<CheckScope>(loadCheckScope);
  const setScope = (s: CheckScope) => {
    setScopeState(s);
    try { localStorage.setItem(CAPTION_CHECK_SCOPE_KEY, s); } catch { /* best effort */ }
  };
  const [jobLabel, setJobLabel] = useState("");
  // Selected's "Ask again" box, as in the gallery dialog: off by default, not remembered.
  const [askAgain, setAskAgain] = useState(false);

  // The filters both modes share, as the check's scope fields. The subfolder is not read
  // for Selected, where the selection names the images.
  const minScore = filters.minAestheticScore !== "" ? parseFloat(filters.minAestheticScore) : null;
  const base: CaptionCheckScope = {
    dataset_id: datasetId,
    subfolder: filters.activeSubfolder ?? null,
    exclude_flags: filters.excludeFlags.size > 0 ? [...filters.excludeFlags] : undefined,
    min_aesthetic_score: minScore !== null && !Number.isNaN(minScore) ? minScore : null,
  };
  const debounced = useDebouncedValue(JSON.stringify(base), 250);
  const selectedKey = selectedIds.join(",");

  // Keyed under "caption-counts", not ["images", datasetId]: a running caption job
  // invalidates that on every image, and these are full COUNT scans. A check's end, and a
  // caption job's (CaptioningPage), recount them; a remount refetches them too.
  const { data: counts } = useQuery({
    queryKey: ["caption-counts", datasetId, "check", debounced],
    queryFn: () => captioningApi.checkPreview(JSON.parse(debounced) as CaptionCheckScope),
    placeholderData: (prev) => prev,
  });
  const { data: selCounts } = useQuery({
    queryKey: ["caption-counts", datasetId, "check-selected", debounced, selectedKey],
    queryFn: () => captioningApi.checkPreview({ ...(JSON.parse(debounced) as CaptionCheckScope), subfolder: null, image_ids: selectedIds }),
    enabled: selectedIds.length > 0,
    placeholderData: (prev) => prev,
  });

  const countFor = (s: CheckScope): number | null => {
    if (s === "selected") {
      if (selectedIds.length === 0) return 0;
      if (!selCounts) return null;
      return askAgain ? selCounts.captioned : selCounts.needs_check;
    }
    if (!counts) return null;
    return s === "needs" ? counts.needs_check : s === "no" ? counts.answered_no : counts.captioned;
  };
  const inScope = countFor(scope);
  const scopeOptions: ScopeOption<CheckScope>[] = [
    { key: "needs", label: "Unchecked or changed", count: countFor("needs") },
    { key: "selected", label: "Selected", count: countFor("selected"), warn: selectedIds.length === 0 },
    { key: "no", label: "Answered “no”", count: countFor("no") },
    { key: "all", label: "Re-check all", count: countFor("all") },
  ];
  const scopeBlocked = scope === "selected" && selectedIds.length === 0
    ? "Nothing selected in this dataset. Select images in the gallery, or pick another option."
    : undefined;

  // The job: the one started here, else a check of this dataset already running (the
  // mode survives navigation that way, as the caption panel does).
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
  const qc = useQueryClient();
  useEffect(() => {
    if (terminal) qc.invalidateQueries({ queryKey: ["caption-counts", datasetId] });
  }, [terminal, datasetId, qc]);

  // Time left from the job's own rate, measured from the first running event this mode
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
    mutationFn: () => {
      const scopeFields: CaptionCheckScope = scope === "selected"
        ? { ...base, subfolder: null, image_ids: selectedIds }
        : base;
      return captioningApi.startCheck({
        ...scopeFields,
        provider_id: provider!.id,
        model,
        recheck_all: scope === "all" || (scope === "selected" && askAgain),
        answered_no: scope === "no",
        label: jobLabel.trim() || undefined,
      });
    },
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

  const noProvider = !!options && providers.length === 0;
  const startBlocked = noProvider ? "No provider can receive images."
    : !model ? "Pick a model first."
    : !canRun ? missingChecksMessage(checkChoice, "run")
    : scopeBlocked;
  const autoNotice = !startBlocked ? autoCheckNotice(checkChoice) : null;
  const scopeLabel = scopeOptions.find((o) => o.key === scope)!.label;

  return (
    <div className="cap-cols">
      <div className="cap-settings">
        <FoldSection
          title="Model"
          open={fold.isOpen("checkModel")}
          onToggle={() => fold.toggle("checkModel")}
          summary={provider ? `${provider.name} · ${model || "no model"}` : "No provider"}
        >
          <div style={{ display: "flex", flexDirection: "column", gap: 10, padding: "14px 0 8px", fontSize: 12.5 }}>
            <p style={{ margin: 0, color: "var(--fg-mute)" }}>
              Asks a vision model whether each caption describes its image, and marks the ones it
              answers "no". The answers show on each image and in the dataset's health report.
            </p>
            {noProvider ? (
              <p style={{ margin: 0, color: "var(--warn)" }} data-testid="check-captions-none">
                {(options?.images_off ?? 0) > 0
                  ? "No provider is set to receive images. Turn on Send images for one in Settings → LLM Providers."
                  : "Add an LLM provider with a vision model in Settings → LLM Providers first."}
              </p>
            ) : (
              <CheckModelPicker choice={checkChoice} />
            )}
          </div>
        </FoldSection>

        <FoldSection
          title="Which images"
          open={fold.isOpen("checkScope")}
          onToggle={() => fold.toggle("checkScope")}
          summary={scopeSummary(scopeLabel, filters.activeSubfolder, scope === "selected", filters.minAestheticScore, filters.excludeFlags.size)}
        >
          <WhichImages
            name="check-scope"
            options={scopeOptions}
            value={scope}
            onChange={setScope}
            subfolders={filters.subfolders}
            activeSubfolder={filters.activeSubfolder}
            setActiveSubfolder={filters.setActiveSubfolder}
            minAestheticScore={filters.minAestheticScore}
            setMinAestheticScore={filters.setMinAestheticScore}
            excludeFlags={filters.excludeFlags}
            setExcludeFlags={filters.setExcludeFlags}
            subfolderIgnored={scope === "selected"}
            blockedReason={scopeBlocked}
            blockedTestId="check-scope-blocked-note"
          />
          {scope === "selected" && selCounts && selCounts.captioned > selCounts.needs_check && (() => {
            const already = selCounts.captioned - selCounts.needs_check;
            return (
              <div style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 12.5, padding: "0 0 10px" }}>
                <label style={{ display: "flex", alignItems: "center", gap: 6, cursor: "pointer" }}>
                  <input type="checkbox" checked={askAgain} onChange={(e) => setAskAgain(e.target.checked)} data-testid="check-mode-again" />
                  Ask again about the {already} that already {already === 1 ? "has" : "have"} a current answer
                </label>
                <span style={{ color: "var(--fg-dim)", fontSize: 12 }}>
                  {askAgain
                    ? `On: all ${selCounts.captioned} are asked.`
                    : `Off: those ${already} are skipped, ${selCounts.needs_check} ${selCounts.needs_check === 1 ? "is" : "are"} asked.`}
                </span>
              </div>
            );
          })()}
        </FoldSection>

        {provider && (
          <div className="panel" style={{ padding: "12px 18px", fontSize: 12.5, color: "var(--fg-mute)", lineHeight: 1.5 }} data-testid="check-what-sent">
            <strong style={{ color: "var(--fg)", fontWeight: 600 }}>What gets sent</strong>
            {" · "}each image, shrunk to {provider.side} px on its long side, and its caption text, to{" "}
            <span style={{ color: "var(--fg)" }}>{provider.name}</span>{provider.is_remote ? " (off this machine)" : ""}.
            The model answers yes or no; nothing is rewritten.
          </div>
        )}
      </div>

      <aside className="cap-rail" aria-label="Run the check">
        <div className="panel" style={{ padding: 16, display: "flex", flexDirection: "column", gap: 10 }}>
          <div data-testid="check-captions-count" style={{ fontSize: 13, color: "var(--fg-mute)" }}>
            {inScope === null ? "Counting…" : inScope === 0
              ? (scope === "needs" ? "Every caption has a current answer."
                : scope === "no" ? "No caption is answered “no”."
                : scope === "selected" ? (selectedIds.length === 0 ? "Nothing selected."
                  : (selCounts?.captioned ?? 0) === 0 ? "No selected image has a caption."
                  : "Every selected caption has a current answer.")
                : "No captioned images.")
              : <><span className="rail-count" style={{ color: "var(--fg)" }}>{inScope.toLocaleString()}</span> caption{inScope === 1 ? "" : "s"} to check.</>}
          </div>
          <input
            className="input"
            type="text"
            placeholder="Job label (optional)"
            aria-label="Check job label"
            maxLength={200}
            value={jobLabel}
            onChange={(e) => setJobLabel(e.target.value)}
            title="Optional name shown in the job queue"
          />
          <button className="btn primary" style={{ justifyContent: "center" }}
            disabled={!!startBlocked || active || start.isPending || inScope === 0}
            onClick={() => start.mutate()}
            title={startBlocked}>
            {start.isPending ? "Starting…" : "Check captions"}
          </button>
          {/* Why Start is off, in words, not only in a tooltip. A blocked scope says so in
              its own section. */}
          {startBlocked && startBlocked !== scopeBlocked && (
            <span style={{ fontSize: 12, color: "var(--fg-mute)" }} data-testid="check-start-blocked">{startBlocked}</span>
          )}
          {autoNotice && (
            <span style={{ fontSize: 12, color: "var(--fg-dim)" }} data-testid="check-auto-probe-note">{autoNotice}</span>
          )}
        </div>

        {effectiveJobId && (
          <div className="panel" style={{ padding: 16, display: "flex", flexDirection: "column", gap: 6, fontSize: 12.5 }}
            data-testid="check-captions-progress">
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <strong style={{ fontSize: 13, fontWeight: 600 }}>Checking captions</strong>
              <span className={`badge dot ${status === "completed" ? "good" : status === "failed" || status === "cancelled" ? "bad" : "info"}`}>
                {status === "completed" ? "Done" : status === "failed" ? "Failed" : status === "cancelled" ? "Stopped" : status === "pending" ? "Queued" : "Running"}
              </span>
            </div>
            <span className="mono">{progress?.done ?? 0}/{progress?.total ?? 0}{timeLeftText ? ` · ${timeLeftText} left` : ""}</span>
            {active && (progress?.done ?? 0) === 0 && progress?.message && (
              <span style={{ fontSize: 12, color: "var(--fg-dim)" }}>{progress.message}</span>
            )}
            <div style={{ height: 5, background: "var(--surface-3)", borderRadius: 3, overflow: "hidden" }}>
              {/* From the counts: the terminal event does not repeat `percent`. */}
              <div style={{ height: "100%", width: `${progress?.total ? Math.round(100 * (progress.done ?? 0) / progress.total) : 0}%`, background: "linear-gradient(90deg, var(--accent-2), var(--accent))", transition: "width .4s" }} />
            </div>
            {active && <button className="btn danger sm" style={{ alignSelf: "flex-start" }} onClick={stop}>Stop</button>}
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

        <LastRun
          datasetId={datasetId}
          jobTypes={[JOB_TYPE]}
          refreshKey={`${effectiveJobId ?? ""}:${status ?? ""}`}
          testId="check-last-run"
          describe={(job) => {
            const r = job.result_data as Record<string, unknown>;
            return "checked" in r
              ? `${Number(r.checked ?? 0)} checked: ${Number(r.yes ?? 0)} yes, ${Number(r.no ?? 0)} no`
              : `${job.done_items}/${job.total_items} checked`;
          }}
        />
      </aside>
    </div>
  );
}
