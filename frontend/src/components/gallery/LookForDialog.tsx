import { useEffect, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ScanSearch } from "lucide-react";
import toast from "react-hot-toast";
import { imagesApi, type ImageFilterParams } from "../../api/images";
import { jobsApi } from "../../api/jobs";
import {
  LOOK_FOR_PHRASE_MAX, LOOK_FOR_TRIAL, lookForApi, lookForKeys, type LookForRun, type LookForScope,
} from "../../api/lookFor";
import { invalidateLabelScope } from "../../constants/queryKeys";
import { useCheckChoice } from "../../hooks/useCheckChoice";
import { useLabels } from "../../hooks/useLabels";
import CopySwap from "../common/CopySwap";
import { useCopyMode } from "../../utils/copyReview";
import { usePaneNavigate } from "../../hooks/usePaneNavigate";
import { useJobSSE } from "../../hooks/useSSE";
import { useJobStore } from "../../store/jobStore";
import { apiErrorDetail } from "../../utils/apiError";
import { encodeFilterLink } from "../../utils/filterLink";
import CheckModelPicker from "../captioning/CheckModelPicker";
import ModalShell from "../common/ModalShell";

interface Props {
  datasetId: string;
  /** The selected ids in this dataset. Empty: the scope is the gallery's filters. */
  selectedIds: string[];
  /** The gallery's current filters, as `GET /images/` takes them. */
  filterParams: ImageFilterParams;
  /** The run to show first (a recent one reopened), else the form. */
  initialRunId?: string | null;
  overlayClassName?: string;
  onClose: () => void;
}

const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;
const isEnd = (s: string | undefined) => s === "completed" || s === "failed" || s === "cancelled";

function roughly(seconds: number): string {
  if (seconds < 90) return `about ${Math.max(1, Math.round(seconds))} s`;
  if (seconds < 90 * 60) return `about ${Math.round(seconds / 60)} min`;
  return `about ${(seconds / 3600).toFixed(1)} h`;
}

/** Whether the gallery shows the whole dataset: no filter set beyond the dataset. A
 *  `subfolder` of "" is the (root) folder, a real filter, so only its absence counts. */
function unfiltered(params: ImageFilterParams): boolean {
  return Object.entries(params).every(([k, v]) => {
    if (k === "dataset_id") return true;
    if (k === "subfolder") return v === undefined || v === null;
    return v === undefined || v === null || v === "" || (Array.isArray(v) && v.length === 0);
  });
}

/** One line, as the backend cleans it, so the button's state matches what it will accept. */
const clean = (s: string) => s.split(/\s+/).filter(Boolean).join(" ");

/** "Look for…" from the gallery (M12 batch G, G2b): a vision model asked "does this image
 *  show <phrase>?" about each image, a trial first (ruling 13). See
 *  docs/dev/analyst/look-for.md § The gallery dialog. */
export default function LookForDialog({ datasetId, selectedIds, filterParams, initialRunId, overlayClassName, onClose }: Props) {
  const [phrase, setPhrase] = useState("");
  const [exclude, setExclude] = useState("");
  const [runId, setRunId] = useState<string | null>(initialRunId ?? null);
  const [jobId, setJobId] = useState<string | null>(null);

  // The scope: the selection, else the whole dataset when nothing is filtered, else the
  // filters' ids. `filterParams` is a new object on every gallery render, so it is keyed
  // by its JSON.
  const filterKey = JSON.stringify(filterParams);
  const kind: "selection" | "dataset" | "filters" =
    selectedIds.length > 0 ? "selection" : unfiltered(filterParams) ? "dataset" : "filters";
  const filtered = useQuery({
    queryKey: ["look-for", datasetId, "scope", filterKey],
    queryFn: () => imagesApi.listIds({ ...filterParams, sort: "created_at", order: "desc" }),
    enabled: kind === "filters",
  });
  const scope = useMemo<LookForScope | null>(() => {
    if (kind === "selection") {
      return { dataset_id: datasetId, image_ids: selectedIds, description: `${plural(selectedIds.length, "selected image")}` };
    }
    if (kind === "dataset") return { dataset_id: datasetId, image_ids: null, description: "the whole dataset" };
    if (!filtered.data || filtered.data.truncated) return null;
    return { dataset_id: datasetId, image_ids: filtered.data.ids, description: "the gallery's filters" };
  }, [kind, datasetId, selectedIds, filtered.data]);

  const choice = useCheckChoice();
  const { options, providers, provider, model, ready } = choice;
  const [changing, setChanging] = useState(false);

  const preview = useQuery({
    queryKey: lookForKeys.preview(datasetId, scope),
    queryFn: () => lookForApi.preview(scope!),
    enabled: !!scope,
  });
  const images = preview.data?.images ?? 0;
  const noVector = images - (preview.data?.with_vector ?? 0);

  const qc = useQueryClient();
  const start = useMutation({
    mutationFn: (trial: number) => lookForApi.start({
      ...scope!, phrase: clean(phrase), exclude: clean(exclude) || null,
      provider_id: provider!.id, model, trial_size: trial,
    }),
    onSuccess: (data) => {
      if (!data.run_id) {
        toast(data.message ?? "Nothing to look at.");
        return;
      }
      setRunId(data.run_id);
      setJobId(data.job_id);
      qc.invalidateQueries({ queryKey: lookForKeys.runs(datasetId) });
    },
    onError: (err) => toast.error(apiErrorDetail(err, "The run could not start.")),
  });

  const noProvider = !!options && providers.length === 0;
  const phraseText = clean(phrase);
  const badPhrase = phraseText.includes('"') || clean(exclude).includes('"')
    ? "Leave out double quotes." : undefined;
  const canStart = ready && !!scope && images > 0 && phraseText.length > 0 && !badPhrase && !start.isPending;
  const trial = Math.min(LOOK_FOR_TRIAL, images);

  const label = runId ? "Look for: results" : "Look for";
  return (
    <ModalShell label={label} onClose={onClose} overlayClassName={overlayClassName}
      className="card p-5 w-full max-w-lg space-y-4 max-h-[85vh] overflow-y-auto">
      {runId ? (
        <RunView
          datasetId={datasetId} runId={runId} jobId={jobId} setJobId={setJobId}
          onReword={(run) => { setPhrase(run.phrase); setExclude(run.exclude ?? ""); setRunId(null); setJobId(null); }}
          onBack={() => { setRunId(null); setJobId(null); }}
          onClose={onClose}
        />
      ) : (
        <>
          <h4 className="font-medium flex items-center gap-2" style={{ margin: 0 }}>
            <ScanSearch size={16} /> Look for…
          </h4>
          <p className="text-sm text-fg-dim" style={{ margin: 0 }}>
            <CopySwap
              before={`Asks a vision model whether each image shows what you describe. A trial on ${LOOK_FOR_TRIAL} images comes first, the likeliest where CLIP can order them, so you can reword before the rest.`}
              after={`Ask a vision model whether each image matches your description. Runs a ${LOOK_FOR_TRIAL}-image trial first (prioritized with CLIP when available) so you can refine the wording before checking the rest.`}
            />
          </p>

          <label className="block text-sm space-y-1">
            <span>What to look for</span>
            <input className="input w-full" value={phrase} maxLength={LOOK_FOR_PHRASE_MAX} autoFocus
              placeholder="a red cape" onChange={(e) => setPhrase(e.target.value)} data-testid="look-for-phrase"
              aria-describedby={badPhrase ? "look-for-bad-phrase" : undefined} />
          </label>
          <label className="block text-sm space-y-1">
            <span>Not this <span className="text-fg-dim">(optional)</span></span>
            <input className="input w-full" value={exclude} maxLength={LOOK_FOR_PHRASE_MAX}
              placeholder="glare on glasses" onChange={(e) => setExclude(e.target.value)} data-testid="look-for-exclude"
              aria-describedby={badPhrase ? "look-for-bad-phrase" : undefined} />
          </label>
          {badPhrase && <p id="look-for-bad-phrase" className="text-xs" style={{ color: "var(--warn)", margin: 0 }}>{badPhrase}</p>}

          {noProvider ? (
            <p className="text-sm" style={{ color: "var(--warn)", margin: 0 }} data-testid="look-for-none">
              {options.images_off > 0
                ? "No provider is set to receive images. Turn on Send images for one in Settings → LLM Providers."
                : "Add an LLM provider with a vision model in Settings → LLM Providers first."}
            </p>
          ) : (
            <div className="space-y-2 text-sm">
              <div className="flex items-center justify-between gap-2">
                <span data-testid="look-for-model">{provider ? `${provider.name} · ${model || "no model"}` : "Loading…"}</span>
                <button type="button" className="btn-ghost btn-sm" onClick={() => setChanging((v) => !v)}>
                  {changing ? "Done" : "Change"}
                </button>
              </div>
              {provider && !ready && model && !changing && (
                <p style={{ margin: 0, color: "var(--warn)" }}>
                  This model has not passed the logprobs check. Press Change to run it.
                </p>
              )}
              {changing && (
                <div style={{ display: "flex", flexDirection: "column", gap: 10, fontSize: 12.5 }}>
                  <CheckModelPicker choice={choice} />
                </div>
              )}
              {provider?.is_billed && (
                <p style={{ margin: 0, color: "var(--warn)" }} data-testid="look-for-billed">
                  This provider bills per request: one per image{images > LOOK_FOR_TRIAL ? `, ${trial} for the trial` : ""}.
                </p>
              )}
            </div>
          )}

          <div className="text-sm space-y-1" data-testid="look-for-scope">
            {kind === "filters" && filtered.data?.truncated ? (
              <p style={{ margin: 0, color: "var(--warn)" }}>
                Over {filtered.data.ids.length.toLocaleString()} images match the filters. Narrow them, or select images.
              </p>
            ) : preview.data ? (
              <p style={{ margin: 0 }}>
                {plural(images, "image")} in {scope?.description}.
              </p>
            ) : (
              <p className="text-fg-dim" style={{ margin: 0 }}>Counting…</p>
            )}
            {preview.data && images > 0 && (!preview.data.clip_available ? (
              <p className="text-xs text-fg-dim" style={{ margin: 0 }} data-testid="look-for-no-clip">
                CLIP is not installed on this server, so images are asked in a fixed random order.
              </p>
            ) : noVector > 0 && (
              <p className="text-xs text-fg-dim" style={{ margin: 0 }} data-testid="look-for-no-vector">
                {noVector === images ? "None" : plural(noVector, "image")} of these {noVector === images ? "has" : (noVector === 1 ? "has" : "have")} a
                CLIP vector to order {noVector === 1 && noVector !== images ? "it" : "them"} by, so {noVector === 1 && noVector !== images ? "it is" : "they are"} asked
                after the rest, in a fixed random order. A Quality scoring run with CLIP embeddings fills them.
              </p>
            ))}
          </div>

          <div className="flex justify-end gap-2">
            <button className="btn-secondary" onClick={onClose}>Cancel</button>
            {images > LOOK_FOR_TRIAL && (
              <button className="btn-secondary" disabled={!canStart} onClick={() => start.mutate(0)} data-testid="look-for-all">
                Run on all {images}
              </button>
            )}
            <button className="btn-primary" disabled={!canStart} onClick={() => start.mutate(images > LOOK_FOR_TRIAL ? LOOK_FOR_TRIAL : 0)}
              data-testid="look-for-start" title={!ready && model ? "Run Check logprobs for this model first" : undefined}>
              {start.isPending ? "Starting…" : images > LOOK_FOR_TRIAL ? `Try on ${LOOK_FOR_TRIAL}` : `Look at ${plural(images, "image")}`}
            </button>
          </div>

          <RecentRuns datasetId={datasetId} onOpen={(run) => { setRunId(run.id); setJobId(run.running ? run.last_job_id : null); }} />
        </>
      )}
    </ModalShell>
  );
}

interface RunViewProps {
  datasetId: string;
  runId: string;
  jobId: string | null;
  setJobId: (id: string | null) => void;
  onReword: (run: LookForRun) => void;
  onBack: () => void;
  onClose: () => void;
}

/** One run: its progress while a job runs, then its counts, the yeses and what to do next. */
function RunView({ datasetId, runId, jobId, setJobId, onReword, onBack, onClose }: RunViewProps) {
  const qc = useQueryClient();
  const { go } = usePaneNavigate();
  const runQuery = useQuery({ queryKey: lookForKeys.run(datasetId, runId), queryFn: () => lookForApi.get(runId) });
  const run = runQuery.data;
  const effectiveJobId = jobId ?? (run?.running ? run.last_job_id : null);

  useJobSSE(effectiveJobId);
  const progress = useJobStore((s) => (effectiveJobId ? s.activeJobs.get(effectiveJobId) : undefined));
  const { data: row } = useQuery({
    queryKey: ["job", effectiveJobId, "row", progress?.status ?? "none", !!progress?.optimistic],
    queryFn: () => jobsApi.get(effectiveJobId!),
    enabled: !!effectiveJobId && !progress?.optimistic && (!progress || isEnd(progress.status)),
  });
  const status = progress?.status ?? row?.status ?? (effectiveJobId ? "pending" : undefined);
  const active = !!effectiveJobId && !isEnd(status);
  // A Stop marks the job cancelled at once, but the server finishes the image in hand
  // first, and refuses another job or a delete until then: the run's own `running`, which
  // TopBar refetches on the job's real end, keeps the buttons off meanwhile.
  const busy = active || !!run?.running;
  const optimistic = !!progress?.optimistic;
  useEffect(() => {
    if (effectiveJobId && isEnd(status)) qc.invalidateQueries({ queryKey: lookForKeys.all(datasetId) });
  }, [effectiveJobId, status, optimistic, datasetId, qc]);

  // Time left from the job's own rate, once a few images have gone by.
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
        setTimeLeft((prev) => (prev?.id === effectiveJobId && prev.text === text ? prev : { id: effectiveJobId, text }));
      }
    });
  }, [effectiveJobId]);
  const timeLeftText = progress?.status === "running" && timeLeft?.id === effectiveJobId ? timeLeft.text : null;

  const rest = useMutation({
    mutationFn: () => lookForApi.rest(runId),
    onSuccess: (data) => {
      if (!data.job_id) { toast(data.message ?? "Every image has an answer."); return; }
      setJobId(data.job_id);
      qc.invalidateQueries({ queryKey: lookForKeys.all(datasetId) });
    },
    onError: (err) => toast.error(apiErrorDetail(err, "Could not start the remaining images.")),
  });
  const remove = useMutation({
    mutationFn: () => lookForApi.remove(runId),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: lookForKeys.all(datasetId) });
      // A gallery still filtered by this run now matches nothing.
      qc.invalidateQueries({ queryKey: ["images", datasetId] });
      onBack();
    },
    onError: (err) => toast.error(apiErrorDetail(err, "The run could not be deleted.")),
  });
  const stop = () => {
    if (!effectiveJobId) return;
    useJobStore.getState().updateJob(effectiveJobId, { status: "cancelled", optimistic: true });
    jobsApi.cancel(effectiveJobId);
  };

  const open = (answer: "yes" | "no") => {
    if (!run) return;
    const words = answer === "yes" ? `Found "${run.phrase}"` : `Not "${run.phrase}"`;
    const filter = encodeFilterLink({ label: words, spec: { look_for_run: run.id, look_for_answer: answer } });
    onClose();
    go(`/datasets/${datasetId}/gallery?filter=${filter}`, { page: "gallery", datasetId, filter });
  };

  if (!run) {
    return runQuery.isError
      ? <p className="text-sm" style={{ color: "var(--bad)", margin: 0 }}>This run could not be loaded. <button className="btn-ghost btn-sm" onClick={onBack}>Back</button></p>
      : <p className="text-sm text-fg-dim" style={{ margin: 0 }}>Loading…</p>;
  }
  const asked = run.yes + run.no;
  return (
    <div className="space-y-4" data-testid="look-for-run">
      <div>
        <h4 className="font-medium flex items-center gap-2" style={{ margin: 0 }}>
          <ScanSearch size={16} /> Looking for "{run.phrase}"
        </h4>
        <p className="text-xs text-fg-dim" style={{ margin: "4px 0 0" }}>
          {run.exclude ? `Not counting ${run.exclude} · ` : ""}{run.model}{run.scope_description ? ` · ${run.scope_description}` : ""}
          {run.ordered ? " · ordered by CLIP" : ""}
        </p>
      </div>

      {effectiveJobId && (
        <div className="panel" style={{ padding: 12, display: "flex", flexDirection: "column", gap: 6, fontSize: 12.5 }}
          data-testid="look-for-progress">
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <strong style={{ fontSize: 13, fontWeight: 600 }}>{active ? "Looking" : "Last job"}</strong>
            <span className={`badge dot ${status === "completed" ? "good" : status === "failed" || status === "cancelled" ? "bad" : "info"}`}>
              {status === "completed" ? "Done" : status === "failed" ? "Failed" : status === "cancelled" ? "Stopped" : status === "pending" ? "Queued" : "Running"}
            </span>
          </div>
          {active && (
            <>
              <span className="mono">{progress?.done ?? 0}/{progress?.total ?? 0}{timeLeftText ? ` · ${timeLeftText} left` : ""}</span>
              <div role="progressbar" aria-label="Looking" aria-valuemin={0} aria-valuemax={progress?.total ?? 0}
                aria-valuenow={progress?.done ?? 0}
                style={{ height: 5, background: "var(--surface-3)", borderRadius: 3, overflow: "hidden" }}>
                <div style={{ height: "100%", width: `${progress?.total ? Math.round(100 * (progress.done ?? 0) / progress.total) : 0}%`, background: "linear-gradient(90deg, var(--accent-2), var(--accent))", transition: "width .4s" }} />
              </div>
              <button className="btn danger sm" style={{ alignSelf: "flex-start" }} onClick={stop}>Stop</button>
            </>
          )}
          {status === "failed" && (progress?.message || row?.error_msg) && (
            <span style={{ color: "var(--bad)" }}>{progress?.message || row?.error_msg}</span>
          )}
          {typeof row?.result_data?.failure_summary === "string" && (
            <span style={{ color: "var(--warn)" }}>{row.result_data.failure_summary}</span>
          )}
        </div>
      )}

      <p className="text-sm" style={{ margin: 0 }} data-testid="look-for-counts" aria-live="polite">
        {run.yes} yes · {run.no} no
        {run.unasked > 0 ? ` · ${run.unasked} not asked yet` : ""}
        <span className="text-fg-dim"> of {plural(run.total, "image")}</span>
      </p>

      {run.sample_yes_ids.length > 0 ? (
        <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }} data-testid="look-for-yeses">
          {run.sample_yes_ids.map((id) => (
            <img key={id} src={imagesApi.thumbnailUrl(id)} alt="" loading="lazy"
              style={{ width: 64, height: 64, objectFit: "cover", borderRadius: "var(--r-sm)", background: "var(--surface-2)" }} />
          ))}
        </div>
      ) : asked > 0 && !busy ? (
        <p className="text-sm text-fg-dim" style={{ margin: 0 }}>No image answered yes{run.unasked > 0 ? " so far" : ""}.</p>
      ) : null}

      <div className="flex flex-wrap justify-end gap-2">
        <button className="btn-ghost btn-sm" onClick={onBack}>All runs</button>
        <button className="btn-secondary" onClick={() => onReword(run)} disabled={busy} data-testid="look-for-reword">Reword</button>
        {run.no > 0 && !busy && (
          <button className="btn-secondary" onClick={() => open("no")}>
            <CopySwap before="Open the noes" after="Open non-matches" />
          </button>
        )}
        {run.yes > 0 && (
          <button className="btn-secondary" onClick={() => open("yes")} data-testid="look-for-open">Open in gallery</button>
        )}
        {run.unasked > 0 && !busy && (
          <button className="btn-primary" onClick={() => rest.mutate()} disabled={rest.isPending} data-testid="look-for-rest">
            {rest.isPending ? "Starting…" : `Run the rest (${run.unasked})`}
          </button>
        )}
      </div>

      {run.yes > 0 && !busy && <AddLabel datasetId={datasetId} run={run} />}

      <div className="flex justify-end">
        <button className="btn-ghost btn-sm" style={{ color: "var(--bad)" }} disabled={busy || remove.isPending}
          onClick={() => { if (window.confirm(`Delete this run and its ${asked} answers? The images are not touched.`)) remove.mutate(); }}
          data-testid="look-for-delete">
          Delete run
        </button>
      </div>
    </div>
  );
}

/** "Add as label" (ruling 15): a name, new or existing, put on the run's yeses. */
function AddLabel({ datasetId, run }: { datasetId: string; run: LookForRun }) {
  const copyMode = useCopyMode();
  const qc = useQueryClient();
  const { labels } = useLabels();
  const [name, setName] = useState(run.phrase.slice(0, 64));
  const label = useMutation({
    mutationFn: () => lookForApi.label(run.id, name.trim()),
    onSuccess: (data) => {
      toast.success(
        copyMode === "before"
          ? `${data.created ? "Made the label" : "Labelled"} "${data.name}": ${plural(data.added, "image")} newly labelled`
          : data.created
            ? `Created label "${data.name}" and applied to ${plural(data.added, "image")}`
            : `Applied label "${data.name}" to ${plural(data.added, "image")}`,
      );
      invalidateLabelScope(qc);
      qc.invalidateQueries({ queryKey: ["images", datasetId] });
    },
    onError: (err) => toast.error(apiErrorDetail(err, "Could not apply the label.")),
  });
  const listId = `look-for-labels-${run.id}`;
  return (
    <div className="flex items-center gap-2 text-sm" data-testid="look-for-label">
      <span className="shrink-0">Add as label</span>
      <input className="input flex-1" value={name} maxLength={64} list={listId}
        onChange={(e) => setName(e.target.value)} aria-label="Label name" data-testid="look-for-label-name" />
      <datalist id={listId}>{labels.map((l) => <option key={l.id} value={l.name} />)}</datalist>
      <button className="btn-secondary btn-sm" disabled={!name.trim() || label.isPending} onClick={() => label.mutate()}
        data-testid="look-for-label-add">
        {label.isPending ? "Adding…" : `Label ${plural(run.yes, "image")}`}
      </button>
    </div>
  );
}

/** The dataset's recent runs, newest first; one opens in the run view. */
function RecentRuns({ datasetId, onOpen }: { datasetId: string; onOpen: (run: LookForRun) => void }) {
  const { data: runs } = useQuery({ queryKey: lookForKeys.runs(datasetId), queryFn: () => lookForApi.list(datasetId) });
  if (!runs || runs.length === 0) return null;
  return (
    <div className="space-y-1" data-testid="look-for-recent">
      <div className="text-xs text-fg-dim uppercase tracking-wide">Recent runs</div>
      {runs.map((run) => (
        <button key={run.id} type="button" className="w-full text-left text-sm btn-ghost"
          style={{ display: "flex", justifyContent: "space-between", gap: 8, padding: "4px 6px" }}
          onClick={() => onOpen(run)}>
          <span className="truncate">"{run.phrase}"{run.exclude ? <span className="text-fg-dim"> not {run.exclude}</span> : null}</span>
          <span className="text-fg-dim shrink-0">
            {run.running ? "looking…" : `${run.yes} of ${run.yes + run.no} yes${run.unasked > 0 ? `, ${run.unasked} left` : ""}`}
          </span>
        </button>
      ))}
    </div>
  );
}
