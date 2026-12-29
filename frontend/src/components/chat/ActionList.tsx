import { useEffect, useId, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import toast from "react-hot-toast";
import {
  actionContinuePreviewKey,
  actionPreviewKey,
  chatKey,
  chatsApi,
  type Action,
  type ActionChoice,
  type ActionPreview,
} from "../../api/chats";
import { contentGroupKeys } from "../../api/contentGroups";
import type { FilterSpec } from "../../api/health";
import { imagesApi } from "../../api/images";
import { jobsApi } from "../../api/jobs";
import { lookForApi, lookForKeys } from "../../api/lookFor";
import type { ReflagCheckKey } from "../../api/quality";
import { versioningApi } from "../../api/versioning";
import { TERMINAL_JOB_STATUSES } from "../../constants/jobs";
import {
  invalidateCaptionScope,
  invalidateContentGroupChatQueries,
  invalidateDatasetContentScope,
  invalidateLabelScope,
} from "../../constants/queryKeys";
import { useOpenBeside } from "../../hooks/useOpenBeside";
import { useJobStore } from "../../store/jobStore";
import { apiErrorDetail } from "../../utils/apiError";
import { encodeFilterLink } from "../../utils/filterLink";

/** What a finished card says, by status. */
const ENDED: Partial<Record<Action["status"], string>> = {
  partial: "Partially completed.",
  failed: "Failed.",
  stale: "Out of date: nothing was done.",
  undone: "Undone.",
};

const REFLAG_CHECK_KEYS = new Set<ReflagCheckKey>(["blur", "noise", "uniformity", "watermark", "nsfw"]);

/** A reply's proposed actions, each a card that runs nothing until the user confirms,
 *  and says first whether it takes a snapshot. See docs/dev/analyst/action-card.md § The card. */
export default function ActionList({ chatId, datasetId, actions, onShowImages, onEditContentGroups, onReflagCheck }: {
  chatId: string;
  datasetId: string;
  actions: Action[];
  onShowImages: (title: string, spec: FilterSpec) => void;
  onEditContentGroups?: () => void;
  onReflagCheck?: (check: ReflagCheckKey) => void;
}) {
  if (!actions.length) return null;
  return (
    <section aria-label="Suggested actions" style={{ marginTop: 10 }}>
      <div style={{ fontSize: 12, color: "var(--fg-mute)", marginBottom: 6 }}>
        Suggested actions. Nothing runs until you confirm.
      </div>
      <ul style={{ listStyle: "none", margin: 0, padding: 0, display: "flex", flexDirection: "column", gap: 6 }}>
        {actions.map((a) => (
          <ActionCard
            key={a.id}
            chatId={chatId}
            datasetId={datasetId}
            action={a}
            onShowImages={onShowImages}
            onEditContentGroups={onEditContentGroups}
            onReflagCheck={onReflagCheck}
          />
        ))}
      </ul>
    </section>
  );
}

function ActionCard({ chatId, datasetId, action: a, onShowImages, onEditContentGroups, onReflagCheck }: {
  chatId: string;
  datasetId: string;
  action: Action;
  onShowImages: (title: string, spec: FilterSpec) => void;
  onEditContentGroups?: () => void;
  onReflagCheck?: (check: ReflagCheckKey) => void;
}) {
  const qc = useQueryClient();
  const pending = a.status === "pending";
  // Only a pending card asks what confirming would do now; the others say what happened.
  // TopBar refreshes it whenever a job on any dataset ends, since a job ending can lift a
  // refusal ("busy") or change the checks.
  const { data: preview, error: previewError } = useQuery({
    queryKey: actionPreviewKey(chatId, a.id),
    queryFn: () => chatsApi.actionPreview(chatId, a.id),
    enabled: pending,
    retry: false,
  });
  const [picked, setPicked] = useState<Record<string, string>>({});
  // Several cards repeat the same buttons: each names its own action to a screen reader.
  const titleId = useId();

  const refresh = () => Promise.all([
    qc.invalidateQueries({ queryKey: chatKey(chatId) }),
    qc.invalidateQueries({ queryKey: actionPreviewKey(chatId, a.id) }),
  ]);
  // A label action or a caption edit runs with no job, so TopBar's job-end refresh never
  // fires for it: the card refreshes what it changed itself (`a.invalidates`), and every
  // other pending card's preview (a `remove_label` card for the same label, a caption edit
  // on the same captions, counts again).
  const inlineChanged = () => {
    if (a.invalidates === "labels") invalidateLabelScope(qc);
    if (a.invalidates === "captions") invalidateCaptionScope(qc, datasetId);
    if (a.invalidates === "subfolders") {
      invalidateDatasetContentScope(qc, datasetId);
      qc.invalidateQueries({ queryKey: ["image"] });
      qc.invalidateQueries({ queryKey: ["export-preview"] });
      qc.invalidateQueries({ queryKey: ["chat-preview"] });
    }
    if (a.invalidates === "content_groups") {
      qc.invalidateQueries({ queryKey: contentGroupKeys.summary(datasetId) });
      qc.invalidateQueries({ queryKey: ["images", datasetId] });
      invalidateContentGroupChatQueries(qc, { groupingChanged: true });
      return;
    }
    if (a.invalidates === "thresholds") {
      qc.invalidateQueries({ queryKey: ["settings", "thresholds"] });
      qc.invalidateQueries({ queryKey: ["dataset-health"] });
      qc.invalidateQueries({ queryKey: ["chat-preview"] });
      qc.invalidateQueries({ queryKey: ["quality", "reflag-preview"] });
    }
    void qc.invalidateQueries({ queryKey: ["chat-action-preview"] });
  };
  const confirm = useMutation({
    mutationFn: ({ p, snapshot }: { p: ActionPreview; snapshot: boolean }) =>
      // The detail and the snapshot plan too: the server refuses either if it changed
      // since the card showed it, and where the card asks, the button is the plan.
      chatsApi.confirmAction(chatId, a.id, {
        expected_count: p.count, choice: resolveChoice(p.choices, picked), detail: p.detail, snapshot,
      }),
    onSettled: refresh,
    onSuccess: (_out, { p }) => { if (p.undo) inlineChanged(); },
    // A count that changed since is refused: the refreshed preview shows the new one.
    onError: (err) => toast.error(apiErrorDetail(err, "Could not run the action")),
  });
  const act = useMutation({
    mutationFn: (verb: "reject" | "undo") => chatsApi.actOnAction(chatId, a.id, verb),
    onSettled: refresh,
    onSuccess: (out) => { if (out.status === "undone") inlineChanged(); },
    onError: (err) => toast.error(apiErrorDetail(err, "Could not change the suggestion")),
  });
  const busy = confirm.isPending || act.isPending;

  const stale = a.status === "stale" || (pending && !!preview?.stale);
  const title = pending && preview && !preview.stale ? preview.title : a.title;
  const muted = a.status === "rejected" || a.status === "undone" || stale;

  return (
    <li
      className="card"
      data-testid="action-card"
      data-status={stale ? "stale" : a.status}
      style={{ padding: "8px 12px", display: "flex", flexDirection: "column", gap: 6, fontSize: 12.5, opacity: muted ? 0.7 : 1 }}
    >
      <div style={{ display: "flex", gap: 10, alignItems: "flex-start" }}>
        <strong id={titleId} style={{ flex: 1, minWidth: 0, overflowWrap: "anywhere" }}>{title}</strong>
        {pending && preview?.filter_spec && !preview.stale && (
          <button className="btn sm ghost" aria-describedby={titleId} onClick={() => onShowImages(preview.title, preview.filter_spec!)}>
            Show images
          </button>
        )}
      </div>

      {pending && (
        previewError ? (
          <div role="status" style={{ color: "var(--bad)" }}>{apiErrorDetail(previewError, "Could not check this action")}</div>
        ) : !preview ? (
          <div style={{ color: "var(--fg-mute)" }}>Checking…</div>
        ) : preview.stale ? (
          <div style={{ color: "var(--warn)" }}>Out of date: {preview.refusals[0] ?? "the finding is gone since this reply."}</div>
        ) : (
          <PendingBody
            preview={preview}
            picked={picked}
            onPick={(key, value) => setPicked((p) => ({ ...p, [key]: value }))}
          />
        )
      )}

      {a.status === "running" && <RunningLine chatId={chatId} jobId={a.job_id} snapshot={a.snapshot !== false} />}
      {(a.status === "done" || a.status === "partial" || a.status === "failed" || a.status === "stale" || a.status === "undone") && (
        <Outcome chatId={chatId} datasetId={datasetId} action={a} />
      )}

      <div style={{ display: "flex", gap: 6, alignItems: "center", justifyContent: "flex-end", flexWrap: "wrap" }}>
        {pending && !stale && (() => {
          const plans = preview ? snapshotPlans(preview, picked) : [true];
          const off = busy || !preview || preview.refusals.length > 0 || !choiceComplete(preview.choices, picked)
            || plans.length === 0;
          const verb = preview && typeof preview.detail.verb === "string" ? preview.detail.verb : "run";
          const replacing = Boolean(preview?.snapshot_asks_always)
            || (!!preview?.snapshot_key && pickedValue(preview, picked) === preview.snapshot_asks);
          // Two plans: the card asks, with no default (decision 21's batch D amendment, ruling 7).
          return plans.length === 2 ? (
            <>
              <button className="btn sm primary" aria-describedby={titleId} disabled={off}
                onClick={() => preview && confirm.mutate({ p: preview, snapshot: true })}>
                Snapshot, then {verb}
              </button>
              <button className="btn sm primary" aria-describedby={titleId} disabled={off}
                onClick={() => preview && confirm.mutate({ p: preview, snapshot: false })}>
                {capitalize(verb)} without a snapshot
              </button>
            </>
          ) : (
            <button className="btn sm primary" aria-describedby={titleId} disabled={off}
              onClick={() => preview && confirm.mutate({ p: preview, snapshot: plans[0] })}>
              {plans[0] === false && replacing ? `${capitalize(verb)} without a snapshot` : "Confirm"}
            </button>
          );
        })()}
        {pending && (
          <button className="btn sm ghost" aria-describedby={titleId} disabled={busy} onClick={() => act.mutate("reject")}>Reject</button>
        )}
        {a.status === "rejected" && (
          <>
            <span style={{ fontSize: 12, color: "var(--fg-dim)" }}>Rejected</span>
            <button className="btn sm ghost" aria-describedby={titleId} disabled={busy} onClick={() => act.mutate("undo")}>Undo</button>
          </>
        )}
        {/* A label, caption, subfolder, content-groups, or threshold action takes no snapshot: its own Undo reverses what it did. */}
        {a.undoable && (
          <button className="btn sm ghost" aria-describedby={titleId} disabled={busy} onClick={() => act.mutate("undo")}>Undo</button>
        )}
        {a.action === "set_threshold" && a.status === "done" && onReflagCheck
          && typeof a.result?.check === "string" && REFLAG_CHECK_KEYS.has(a.result.check as ReflagCheckKey)
          && (typeof a.result?.eligible_count !== "number" || a.result.eligible_count > 0) && (
          <button
            className="btn sm ghost"
            aria-describedby={titleId}
            data-testid="action-reflag-threshold"
            disabled={busy}
            onClick={() => onReflagCheck(a.result!.check as ReflagCheckKey)}
          >
            Re-flag this dataset…
          </button>
        )}
        {a.action === "update_content_groups" && onEditContentGroups
          && (a.status === "pending" || a.status === "done" || a.status === "partial" || a.status === "undone") && (
          <button
            className="btn sm ghost"
            aria-describedby={titleId}
            data-testid="action-edit-content-groups"
            disabled={busy}
            onClick={onEditContentGroups}
          >
            Edit groups…
          </button>
        )}
      </div>
    </li>
  );
}

/** A pending card's facts: the checks, the choices, the snapshot, and why Confirm is
 *  off when it is. */
function PendingBody({ preview: p, picked, onPick }: {
  preview: ActionPreview;
  picked: Record<string, string>;
  onPick: (key: string, value: string) => void;
}) {
  const fixedChecks = Array.isArray(p.detail.checks) ? (p.detail.checks as string[]) : [];
  const checksChoice = p.choices.find((c) => c.key === "checks" && c.multiple);
  const checks = fixedChecks.length > 0 ? fixedChecks : (checksChoice ? multiValues(checksChoice, picked) : []);
  // What the action does, in the server's words (where a reject goes, that files are
  // deleted, frames of one video): shown as they are, so the card needs no case per action.
  const notes = Array.isArray(p.detail.notes) ? (p.detail.notes as unknown[]).filter((n): n is string => typeof n === "string") : [];
  const recaptionPrompt = typeof p.detail.prompt === "string" && p.detail.prompt.trim() ? p.detail.prompt : null;
  return (
    <>
      <Thumbnails preview={p} />
      {checks.length > 0 && (
        <div style={{ color: "var(--fg-mute)" }} data-testid="action-checks">
          Runs the {joinWords(checks.map(checkWord))} check{checks.length === 1 ? "" : "s"}; each loads a model.
          {checks.includes("technical") && " A technical score also re-checks duplicates across the whole dataset."}
        </div>
      )}
      {recaptionPrompt && (
        <div style={{ display: "flex", flexDirection: "column", gap: 3 }}>
          <span style={{ color: "var(--fg-mute)" }}>Prompt</span>
          <pre
            data-testid="action-recaption-prompt"
            style={{
              margin: 0,
              padding: "6px 8px",
              fontSize: 12,
              fontFamily: "inherit",
              whiteSpace: "pre-wrap",
              wordBreak: "break-word",
              background: "var(--surface-2)",
              border: "1px solid var(--line)",
              borderRadius: "var(--r-sm)",
              maxHeight: 160,
              overflowY: "auto",
            }}
          >
            {recaptionPrompt}
          </pre>
        </div>
      )}
      {notes.map((n, i) => (
        <div key={`${i}-${n}`} style={{ color: "var(--fg-mute)" }} data-testid="action-note">{n}</div>
      ))}
      <Examples detail={p.detail} />
      {p.choices.map((c) => {
        if (!isChoiceActive(c, p.choices, picked)) return null;
        if (c.multiple) {
          const selected = multiValues(c, picked);
          const toggle = (optValue: string, checked: boolean) => {
            const set = new Set(selected);
            if (checked) set.add(optValue); else set.delete(optValue);
            const ordered = c.options.map((o) => o.value).filter((v) => set.has(v));
            onPick(c.key, ordered.join(","));
          };
          return (
            <fieldset key={c.key} style={{ border: "none", margin: 0, padding: 0, display: "flex", flexDirection: "column", gap: 4 }}>
              <legend style={{ color: "var(--fg-mute)", padding: 0, marginBottom: 2 }}>{c.label}</legend>
              <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(170px, 1fr))", gap: 4 }}>
                {c.options.map((o) => {
                  const isChecked = selected.includes(o.value);
                  return (
                    <label
                      key={o.value}
                      style={{ display: "flex", alignItems: "flex-start", gap: 6, cursor: "pointer", padding: "3px 6px", borderRadius: "var(--r-sm)", background: isChecked ? "var(--surface-2)" : "transparent" }}
                    >
                      <input
                        type="checkbox"
                        className="checkbox"
                        checked={isChecked}
                        data-testid={`action-choice-${c.key}-${o.value}`}
                        onChange={(e) => toggle(o.value, e.target.checked)}
                        style={{ marginTop: 2 }}
                      />
                      <span style={{ display: "flex", flexDirection: "column", gap: 1, minWidth: 0 }}>
                        <span>{o.label}</span>
                        {o.note && <span style={{ fontSize: 11, color: "var(--fg-mute)" }}>{o.note}</span>}
                      </span>
                    </label>
                  );
                })}
              </div>
              {c.note && <span style={{ fontSize: 11.5, color: "var(--fg-mute)" }}>{c.note}</span>}
            </fieldset>
          );
        }
        const value = choiceValue(c, picked);
        const option = c.options.find((o) => o.value === value);
        return (
          <label key={c.key} style={{ display: "flex", flexDirection: "column", gap: 3 }}>
            <span style={{ color: "var(--fg-mute)" }}>{c.label}</span>
            <select
              className="select"
              value={value ?? ""}
              onChange={(e) => onPick(c.key, e.target.value)}
              style={{ maxWidth: 320 }}
            >
              {value === null && <option value="" disabled>Pick one</option>}
              {c.options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
            </select>
            {c.note && <span style={{ fontSize: 11.5, color: "var(--fg-mute)" }}>{c.note}</span>}
            {/* What the picked option means: a captioning model's style, and whether it
                sends the images off the machine or bills each call. */}
            {option?.note && (
              <span style={{ fontSize: 11.5, color: "var(--fg-mute)" }} data-testid="action-option-note">{option.note}</span>
            )}
            {option?.warning && (
              <span style={{ fontSize: 11.5, color: "var(--warn)" }} data-testid="action-option-warning">{option.warning}</span>
            )}
          </label>
        );
      })}
      <SnapshotPlan preview={p} picked={picked} />
      {p.refusals.map((r) => (
        <div key={r} style={{ color: "var(--warn)" }} data-testid="action-refusal">{r}</div>
      ))}
    </>
  );
}

interface Example { before: string; after: string }

function examplesOf(detail: Record<string, unknown>): Example[] {
  const raw = Array.isArray(detail.examples) ? (detail.examples as unknown[]) : [];
  return raw.filter((e): e is Example =>
    !!e && typeof (e as Example).before === "string" && typeof (e as Example).after === "string");
}

/** Where two texts differ: the common start and end, and the middle each has. By code
 *  point, so an emoji is never split in half. */
function splitChange(beforeText: string, afterText: string): [string, string, string, string] {
  const before = Array.from(beforeText);
  const after = Array.from(afterText);
  let p = 0;
  while (p < before.length && p < after.length && before[p] === after[p]) p++;
  let q = 0;
  while (q < before.length - p && q < after.length - p
         && before[before.length - 1 - q] === after[after.length - 1 - q]) q++;
  const join = (xs: string[]) => xs.join("");
  return [join(before.slice(0, p)), join(before.slice(p, before.length - q)),
          join(after.slice(p, after.length - q)), join(before.slice(before.length - q))];
}

/** A caption edit's examples, before and after with the changed middle marked: what
 *  Confirm writes, in Crucible's words (batch E). Shown to the user, never sent on. */
function Examples({ detail }: { detail: Record<string, unknown> }) {
  const examples = examplesOf(detail);
  if (!examples.length) return null;
  return (
    <div data-testid="action-examples" style={{ display: "flex", flexDirection: "column", gap: 4 }}>
      <span style={{ color: "var(--fg-mute)" }}>For example:</span>
      {examples.map((e, i) => {
        const [head, gone, added, tail] = splitChange(e.before, e.after);
        return (
          <div key={i} data-testid="action-example"
               style={{ fontSize: 12, borderLeft: "2px solid var(--line)", paddingLeft: 8, wordBreak: "break-word" }}>
            <div style={{ color: "var(--fg-mute)" }}>
              {head}<s data-testid="action-example-gone" style={{ color: "var(--warn)" }}>{gone}</s>{tail}
            </div>
            <div>
              {head}<strong data-testid="action-example-added" style={{ color: "var(--accent-text)" }}>{added}</strong>{tail}
              {!e.after && <em style={{ color: "var(--fg-mute)" }}>(no caption)</em>}
            </div>
          </div>
        );
      })}
    </div>
  );
}

/** The snapshot plans Confirm may send for the choice picked now: one, or two when the
 *  card asks; none when the one plan is a snapshot and versioning is off. */
function snapshotPlans(p: ActionPreview, picked: Record<string, string>): boolean[] {
  if (p.snapshot_options && p.snapshot_options.length > 0) {
    return p.snapshot_options.length === 1 && p.snapshot_options[0] && p.snapshot_refusal ? [] : p.snapshot_options;
  }
  if (!p.snapshot_key || !p.snapshot_plans) return [p.snapshot];
  const value = pickedValue(p, picked);
  const plans = (value && p.snapshot_plans[value]) || [p.snapshot];
  return plans.length === 1 && plans[0] && p.snapshot_refusal ? [] : plans;
}

function pickedValue(p: ActionPreview, picked: Record<string, string>): string | null {
  const c = p.choices.find((x) => x.key === p.snapshot_key);
  return c ? choiceValue(c, picked) : null;
}

const capitalize = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);

/** What the card says about the snapshot, for the choice picked now. */
function SnapshotPlan({ preview: p, picked }: { preview: ActionPreview; picked: Record<string, string> }) {
  const plans = snapshotPlans(p, picked);
  const replacing = Boolean(p.snapshot_asks_always)
    || (!!p.snapshot_key && pickedValue(p, picked) === p.snapshot_asks);
  let words: string;
  let warn = false;
  if (plans.length === 0) {
    words = p.snapshot_refusal ?? "Versioning is off.";
    warn = true;
  } else if (plans.length === 2) {
    words = "Take a snapshot first? Without one, this action cannot be undone from the Versions page.";
  } else if (plans[0]) {
    words = `A snapshot is taken first, so you can restore what it changes.${
      p.versioning_mode === "manual" ? " It reads every file first, so a large dataset waits on it." : ""}`;
  } else if (!p.changes_images && p.undo) {
    words = "No snapshot needed (does not modify images). You can undo this action from this card after it runs.";
  } else if (!p.changes_images) {
    words = "No snapshot needed (does not modify images).";
  } else if (p.undo) {
    words = "No snapshot needed. You can undo this action from this card after it runs.";
  } else if (replacing && p.versioning_mode === "off") {
    words = "No snapshot can be taken with versioning off, so the originals cannot be recovered.";
    warn = true;
  } else {
    words = "No snapshot will be taken (disabled in Settings → Analyst).";
  }
  return (
    <div style={{ fontSize: 11.5, color: warn ? "var(--warn)" : "var(--fg-mute)" }} data-testid="action-snapshot-plan">
      {words}
    </div>
  );
}

/** The images a pending card would act on: the first few, and for an image scope (which
 *  "Show images" cannot open, having no filter) every one behind "Show all". */
function Thumbnails({ preview: p }: { preview: ActionPreview }) {
  const [all, setAll] = useState(false);
  if (!p.sample_ids.length) return null;
  const shown = all ? p.sample_ids : p.sample_ids.slice(0, 12);
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
      {p.scope_words && <div style={{ color: "var(--fg-mute)" }} data-testid="action-scope">{p.scope_words}</div>}
      <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }} data-testid="action-thumbnails">
        {shown.map((id) => (
          <img key={id} src={imagesApi.thumbnailUrl(id)} alt="" loading="lazy"
            style={{ width: 48, height: 48, objectFit: "cover", borderRadius: "var(--r-sm)", background: "var(--surface-2)" }} />
        ))}
      </div>
      {!p.filter_spec && p.sample_ids.length > 12 && (
        <button className="btn sm ghost" style={{ alignSelf: "flex-start" }} onClick={() => setAll((v) => !v)}>
          {all ? "Show fewer" : `Show all ${p.sample_ids.length}`}
        </button>
      )}
    </div>
  );
}

/** The action's own job: the snapshot (when it takes one), then handing the work on. */
function RunningLine({ chatId, jobId, snapshot }: { chatId: string; jobId: string | null; snapshot: boolean }) {
  const qc = useQueryClient();
  const live = useJobStore((s) => (jobId ? s.activeJobs.get(jobId) : undefined));
  const ended = !!live && TERMINAL_JOB_STATUSES.has(live.status);
  // The job has ended but the row still reads running: a queued job the user cancelled
  // (the cancel route settles the row, while the job's real terminal event waits for the
  // worker), or an outcome settled just after the event TopBar refetched on. Read the
  // row again.
  useEffect(() => {
    if (!ended) return;
    const timers = [1000, 4000].map((ms) =>
      setTimeout(() => void qc.invalidateQueries({ queryKey: chatKey(chatId) }), ms));
    return () => timers.forEach(clearTimeout);
  }, [ended, qc, chatId]);
  // Inline actions that commit `running` with no `job_id` (such as `update_content_groups`)
  // emit no job SSE events; if the page reloads or another tab opens mid-flight, poll the
  // chat until the row settles out of `running`.
  useEffect(() => {
    if (jobId) return;
    const id = setInterval(() => void qc.invalidateQueries({ queryKey: chatKey(chatId) }), 2000);
    return () => clearInterval(id);
  }, [jobId, qc, chatId]);
  const percent = live?.status === "running" && live.total > 0 ? ` ${Math.round(live.percent)}%` : "";
  return (
    <div style={{ color: "var(--fg-mute)" }} data-testid="action-running">
      {ended ? "Finishing…" : live?.status === "pending" ? "Waiting for the job queue…" : snapshot ? `Taking a snapshot…${percent}` : "Running…"}
    </div>
  );
}

/** How a confirmed action ended: its snapshot, then what it handed on, or why it failed. */
function Outcome({ chatId, datasetId, action: a }: { chatId: string; datasetId: string; action: Action }) {
  const scoreJobId = typeof a.result?.score_job_id === "string" ? a.result.score_job_id : null;
  const captionJobId = typeof a.result?.caption_job_id === "string" ? a.result.caption_job_id : null;
  const restJobId = typeof a.result?.rest_job_id === "string" ? a.result.rest_job_id : null;
  const trialVersionId = typeof a.result?.trial_version_id === "string" ? a.result.trial_version_id : null;
  const trialSnapshot = typeof a.result?.trial_snapshot === "boolean" ? a.result.trial_snapshot : null;
  const restError = typeof a.result?.rest_error === "string" && a.result.rest_error ? a.result.rest_error : null;
  const isRecaptionTrial = a.action === "recaption" && a.result?.trial === true;
  const hasRest = isRecaptionTrial && !!restJobId;
  const checkJobId = typeof a.result?.check_job_id === "string" ? a.result.check_job_id : null;
  const upscaleJobId = typeof a.result?.upscale_job_id === "string" ? a.result.upscale_job_id : null;
  const lookForRunId = typeof a.result?.look_for_run_id === "string" ? a.result.look_for_run_id : null;
  const lookForJobId = typeof a.result?.look_for_job_id === "string" ? a.result.look_for_job_id : null;
  // What a file action did ("Moved 12 images to rejects/…"), in the server's words.
  const summary = typeof a.result?.summary === "string" ? a.result.summary : null;
  return (
    <>
      {hasRest ? (
        <>
          {trialVersionId && (
            <SnapshotLine
              datasetId={datasetId}
              versionId={trialVersionId}
              prefix="Trial snapshot taken"
              suffix="Restore it to undo the trial and the rest."
            />
          )}
          {a.version_id && a.version_id !== trialVersionId && (
            <SnapshotLine
              datasetId={datasetId}
              versionId={a.version_id}
              prefix="Snapshot before the rest"
              suffix={
                trialSnapshot === false
                  ? "Restore it to undo only the remaining images (not the trial)."
                  : "Restore it to undo only the remaining images."
              }
            />
          )}
          {trialSnapshot === false && a.snapshot === false && !trialVersionId && !a.version_id ? (
            <div style={{ color: "var(--fg-mute)" }} data-testid="action-no-snapshot">
              No snapshot was taken for the trial or the remaining images.
            </div>
          ) : trialSnapshot === false && !trialVersionId ? (
            <div style={{ color: "var(--fg-mute)" }} data-testid="action-no-snapshot">
              No snapshot was taken before the trial.
            </div>
          ) : a.snapshot === false && !a.version_id ? (
            <div style={{ color: "var(--fg-mute)" }} data-testid="action-no-snapshot">
              No separate snapshot was taken before the remaining images.
            </div>
          ) : null}
        </>
      ) : (
        <>
          {trialVersionId && trialVersionId !== a.version_id && (
            <SnapshotLine datasetId={datasetId} versionId={trialVersionId} prefix="Trial snapshot taken" />
          )}
          {a.version_id && <SnapshotLine datasetId={datasetId} versionId={a.version_id} />}
          {a.snapshot === false && a.changes_images && a.status !== "stale" && !a.undoable && a.status !== "undone" && (
            <div style={{ color: "var(--fg-mute)" }} data-testid="action-no-snapshot">
              {isRecaptionTrial
                ? "No snapshot was taken before the trial."
                : "No snapshot was taken (turned off in Settings → Analyst)."}
            </div>
          )}
        </>
      )}
      {a.status === "undone" && typeof a.result?.undo_summary === "string" && (
        <div role="status" style={{ color: "var(--fg-mute)" }} data-testid="action-undone">{a.result.undo_summary}</div>
      )}
      {a.status === "done" && scoreJobId && <HandedOnJobLine jobId={scoreJobId} words={SCORING} />}
      {!isRecaptionTrial && a.status === "done" && captionJobId && (
        <HandedOnJobLine jobId={captionJobId} words={CAPTIONING} />
      )}
      {isRecaptionTrial && (a.status === "done" || a.status === "failed") && captionJobId && (
        <HandedOnJobLine jobId={captionJobId} words={TRIAL_CAPTIONING} />
      )}
      {isRecaptionTrial && a.status === "done" && restJobId && (
        <HandedOnJobLine jobId={restJobId} words={REST_CAPTIONING} />
      )}
      {isRecaptionTrial && a.status === "done" && !restJobId && restError && (
        <div role="status" style={{ color: "var(--bad)" }} data-testid="recaption-rest-error">
          {restError}
        </div>
      )}
      {isRecaptionTrial && a.status === "done" && !restJobId && captionJobId && (
        <RecaptionTrialFollowup chatId={chatId} actionId={a.id} trialJobId={captionJobId} />
      )}
      {a.status === "done" && checkJobId && <HandedOnJobLine jobId={checkJobId} words={CHECKING} />}
      {a.status === "done" && upscaleJobId && <HandedOnJobLine jobId={upscaleJobId} words={UPSCALING} />}
      {a.status === "done" && lookForRunId && (
        <LookForRunLine datasetId={datasetId} runId={lookForRunId} firstJobId={lookForJobId} />
      )}
      {(a.status === "done" || a.status === "undone") && summary && (
        <div role="status" style={{ color: "var(--good)" }} data-testid="action-summary">{summary}</div>
      )}
      {a.status !== "done" && a.status !== "undone" && (
        <div role="status" style={{ color: a.status === "failed" ? "var(--bad)" : "var(--warn)" }} data-testid="action-outcome">
          {a.error || ENDED[a.status]}
        </div>
      )}
    </>
  );
}

/** The snapshot the action took first, with the way to it: a restore is the undo. */
function SnapshotLine({ datasetId, versionId, prefix = "Snapshot taken", suffix = "Restore it to undo." }: {
  datasetId: string;
  versionId: string;
  prefix?: string;
  suffix?: string;
}) {
  // Beside the chat, never over it: see `useFindingActions`.
  const openBeside = useOpenBeside();
  const { data: version, error } = useQuery({
    queryKey: ["version", datasetId, versionId],
    queryFn: () => versioningApi.getVersion(datasetId, versionId),
    retry: false,
  });
  // Only a 404 means the snapshot is gone; any other error says nothing about it.
  const deleted = httpStatus(error) === 404;
  return (
    <div style={{ display: "flex", gap: 8, alignItems: "center", color: "var(--fg-mute)" }} data-testid="action-snapshot">
      <span style={{ flex: 1, minWidth: 0 }}>
        {deleted
          ? "Its snapshot was deleted."
          : `${prefix}${version ? `: ${version.name || new Date(version.created_at).toLocaleString()}` : ""}. ${suffix}`}
      </span>
      {!deleted && (
        <button className="btn sm ghost" onClick={() => openBeside(`/datasets/${datasetId}/versions`, { page: "versions", datasetId }, { split: true })}>
          Versions
        </button>
      )}
    </div>
  );
}

/** How the card speaks of the job an action handed on. */
interface JobWords {
  noun: string; // "scoring job"
  doing: string; // "Scoring"
  finished: string;
  stopped: string;
  testId: string;
  /** What the finished job found, from its row's `result_data`, said after it, and whether
   *  it is worth a look (warning colour); null for nothing. */
  found?: (data: Record<string, unknown>) => { text: string; warn: boolean } | null;
}

const SCORING: JobWords = {
  noun: "scoring job", doing: "Scoring", finished: "Scoring finished.",
  stopped: "Scoring was stopped. Scores already written are kept.", testId: "action-score-job",
};

const UPSCALING: JobWords = {
  noun: "upscale job", doing: "Upscaling", finished: "Upscaling finished.",
  stopped: "Upscaling was stopped. Images already upscaled are kept.", testId: "action-upscale-job",
};

const CAPTIONING: JobWords = {
  noun: "captioning job", doing: "Captioning", finished: "Captioning finished.",
  stopped: "Captioning was stopped. Captions already written are kept.", testId: "action-caption-job",
};

const TRIAL_CAPTIONING: JobWords = {
  noun: "trial captioning job", doing: "Trial captioning", finished: "Trial captioning finished.",
  stopped: "Trial captioning was stopped. Captions already written are kept.", testId: "action-caption-job",
};

const REST_CAPTIONING: JobWords = {
  noun: "remaining captioning job", doing: "Captioning the rest", finished: "Remaining captions finished.",
  stopped: "Remaining captioning was stopped. Captions already written are kept.", testId: "action-recaption-rest-job",
};

const CHECKING: JobWords = {
  noun: "caption check", doing: "Checking captions", finished: "Check finished.",
  stopped: "The check was stopped. Verdicts already written are kept.", testId: "action-check-job",
  // The user's ruling 16 of 2026-12-08: the card says how many captions may not match.
  found: (data) => {
    const count = (v: unknown) => {
      const n = Number(v ?? 0);
      return Number.isFinite(n) && n > 0 ? n : 0;
    };
    const checked = count(data.checked);
    const no = count(data.no);
    // Rows written while their question was out are left unchecked (caption-check-job.md § The job).
    const changed = count(data.changed);
    const parts: string[] = [];
    if (checked > 0 && no > 0) parts.push(`${no} of ${checked} ${checked === 1 ? "caption" : "captions"} may not match.`);
    else if (checked > 0) parts.push(checked === 1 ? "The caption matches." : `All ${checked} captions match.`);
    if (changed > 0) {
      parts.push(`${changed} ${changed === 1 ? "image was" : "images were"} edited during the check and not checked.`);
    }
    return parts.length ? { text: parts.join(" "), warn: no > 0 || changed > 0 } : null;
  },
};

const LOOKING: JobWords = {
  noun: "look-for job", doing: "Looking", finished: "Looking finished.",
  stopped: "Looking was stopped. Answers already given are kept.", testId: "action-look-for-job",
  found: (data) => {
    const asked = Number(data.asked ?? 0);
    const yes = Number(data.yes ?? 0);
    if (!Number.isFinite(asked) || asked <= 0) return null;
    return { text: `${Number.isFinite(yes) ? yes : 0} of ${asked} answered yes.`, warn: false };
  },
};

/** Follow-up on a completed `recaption` 5-image trial: displays the 5 written captions
 *  right on the card so the user can judge the prompt, then offers Run the rest with
 *  the same snapshot and provider-warning safeguards as Confirm. */
function RecaptionTrialFollowup({ chatId, actionId, trialJobId }: {
  chatId: string;
  actionId: number;
  trialJobId: string;
}) {
  const qc = useQueryClient();
  const live = useJobStore((s) => s.activeJobs.get(trialJobId));
  const { data: job, error: jobErr } = useQuery({
    queryKey: ["job", trialJobId],
    queryFn: () => jobsApi.get(trialJobId),
    retry: false,
  });
  const trialEnded =
    (!!job && TERMINAL_JOB_STATUSES.has(job.status))
    || (!!live && TERMINAL_JOB_STATUSES.has(live.status))
    || httpStatus(jobErr) === 404;

  const { data: preview, error: previewErr } = useQuery({
    queryKey: actionContinuePreviewKey(chatId, actionId),
    queryFn: () => chatsApi.actionContinuePreview(chatId, actionId),
    enabled: trialEnded,
    retry: false,
  });

  const cont = useMutation({
    mutationFn: ({ snapshot }: { snapshot: boolean }) =>
      chatsApi.continueAction(chatId, actionId, {
        expected_count: preview!.remaining_count,
        detail: preview!.detail,
        snapshot,
      }),
    onSettled: () => Promise.all([
      qc.invalidateQueries({ queryKey: chatKey(chatId) }),
      qc.invalidateQueries({ queryKey: actionContinuePreviewKey(chatId, actionId) }),
    ]),
    onError: (err) => toast.error(apiErrorDetail(err, "Could not start the remaining captions")),
  });

  if (!trialEnded) return null;
  if (previewErr) {
    return (
      <div style={{ color: "var(--warn)", fontSize: 12 }}>
        {apiErrorDetail(previewErr, "Could not inspect the trial results.")}
      </div>
    );
  }
  if (!preview) {
    return <div style={{ color: "var(--fg-mute)", fontSize: 12 }}>Loading trial results…</div>;
  }

  const plans = preview.snapshot_options.length === 1 && preview.snapshot_options[0] && preview.snapshot_refusal
    ? []
    : preview.snapshot_options;
  const off = cont.isPending || preview.refusals.length > 0 || preview.remaining_count <= 0 || plans.length === 0;

  let snapText: string;
  let snapWarn = false;
  if (plans.length === 0) {
    snapText = preview.snapshot_refusal ?? "Versioning is off.";
    snapWarn = true;
  } else if (plans.length === 2) {
    snapText = "Take a snapshot before running the rest? Without one, the remaining captions cannot be restored separately.";
  } else if (plans[0]) {
    snapText = "A snapshot is taken before running the rest, so you can restore what it changes.";
  } else if (preview.versioning_mode === "off") {
    snapText = "No snapshot can be taken with versioning off, so the remaining previous captions cannot be recovered.";
    snapWarn = true;
  } else {
    snapText = "No snapshot will be taken before running the rest (disabled in Settings → Analyst).";
  }

  const captionedCount = preview.trial_samples.filter((s) => s.captioned !== false).length;
  const failedCount = preview.trial_samples.length - captionedCount;

  return (
    <div
      data-testid="recaption-trial-followup"
      style={{ display: "flex", flexDirection: "column", gap: 6, marginTop: 2, paddingTop: 6, borderTop: "1px solid var(--line)" }}
    >
      {preview.trial_samples.length > 0 && captionedCount === 0 && (
        <div style={{ color: "var(--warn)", fontSize: 12 }} data-testid="recaption-trial-none">
          None of the {preview.trial_samples.length} trial {preview.trial_samples.length === 1 ? "image" : "images"} received a new caption.
          {preview.remaining_count > 0 && ` Run the rest will include all ${preview.remaining_count} matching ${preview.remaining_count === 1 ? "image" : "images"}.`}
        </div>
      )}

      {preview.trial_samples.length > 0 && captionedCount > 0 && (
        <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
          <span style={{ color: "var(--fg-mute)", fontSize: 11.5 }}>
            {failedCount > 0
              ? `Trial results (${captionedCount} of ${preview.trial_samples.length} captioned; ${failedCount} failed and will be included in Run the rest):`
              : `Trial results (${preview.trial_samples.length} ${preview.trial_samples.length === 1 ? "image" : "images"}):`}
          </span>
          <div style={{ display: "flex", flexDirection: "column", gap: 4, maxHeight: 220, overflowY: "auto" }}>
            {preview.trial_samples.map((s) => (
              <div
                key={s.id}
                data-testid="recaption-trial-sample"
                style={{ display: "flex", gap: 8, alignItems: "flex-start", padding: "4px 6px", borderRadius: "var(--r-sm)", background: "var(--surface-2)" }}
              >
                <img
                  src={imagesApi.thumbnailUrl(s.id)}
                  alt=""
                  loading="lazy"
                  style={{ width: 40, height: 40, objectFit: "cover", borderRadius: "var(--r-sm)", flexShrink: 0 }}
                />
                <div style={{ flex: 1, minWidth: 0, fontSize: 12, wordBreak: "break-word" }}>
                  <div style={{ fontSize: 11, color: "var(--fg-mute)" }}>{s.filename}</div>
                  <div>
                    {s.captioned === false
                      ? <em style={{ color: "var(--warn)" }}>No new caption — will be included in Run the rest.</em>
                      : (s.caption_text || <em style={{ color: "var(--fg-mute)" }}>(no caption)</em>)}
                  </div>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {preview.model_warning && (
        <div style={{ fontSize: 11.5, color: "var(--warn)" }} data-testid="recaption-continue-warning">
          {preview.model_warning}
        </div>
      )}

      {preview.remaining_count > 0 && (
        <div style={{ fontSize: 11.5, color: snapWarn ? "var(--warn)" : "var(--fg-mute)" }} data-testid="recaption-continue-snapshot-plan">
          {snapText}
        </div>
      )}

      {preview.refusals.map((r) => (
        <div key={r} style={{ color: "var(--warn)", fontSize: 12 }} data-testid="recaption-continue-refusal">{r}</div>
      ))}

      {preview.remaining_count > 0 && (
        <div style={{ display: "flex", gap: 6, justifyContent: "flex-end", flexWrap: "wrap" }}>
          {plans.length === 2 ? (
            <>
              <button
                className="btn sm primary"
                disabled={off}
                data-testid="action-recaption-continue-snapshot"
                onClick={() => cont.mutate({ snapshot: true })}
              >
                {cont.isPending ? "Starting…" : `Snapshot, then run the rest (${preview.remaining_count})`}
              </button>
              <button
                className="btn sm primary"
                disabled={off}
                data-testid="action-recaption-continue-no-snapshot"
                onClick={() => cont.mutate({ snapshot: false })}
              >
                {cont.isPending ? "Starting…" : "Run the rest without a snapshot"}
              </button>
            </>
          ) : (
            <button
              className="btn sm primary"
              disabled={off}
              data-testid="action-recaption-continue"
              onClick={() => cont.mutate({ snapshot: plans[0] ?? false })}
            >
              {cont.isPending
                ? "Starting…"
                : plans[0] === false
                  ? `Run the rest without a snapshot (${preview.remaining_count})`
                  : `Run the rest (${preview.remaining_count})`}
            </button>
          )}
        </div>
      )}
    </div>
  );
}

/** A look-for run the action started (batch G2c): its newest job, its counts, and the two
 *  things to do next, as the gallery's dialog offers them. The run's own query, under
 *  `look-for`, is refetched by TopBar when one of its jobs ends. */
function LookForRunLine({ datasetId, runId, firstJobId }: { datasetId: string; runId: string; firstJobId: string | null }) {
  const qc = useQueryClient();
  const openBeside = useOpenBeside();
  const { data: run, error } = useQuery({
    queryKey: lookForKeys.run(datasetId, runId),
    queryFn: () => lookForApi.get(runId),
    retry: false,
  });
  const rest = useMutation({
    mutationFn: () => lookForApi.rest(runId),
    onSuccess: (data) => {
      if (!data.job_id) toast(data.message ?? "Every image has an answer.");
      qc.invalidateQueries({ queryKey: lookForKeys.all(datasetId) });
    },
    onError: (err) => toast.error(apiErrorDetail(err, "The rest could not start.")),
  });
  const jobId = run?.last_job_id ?? firstJobId;
  if (httpStatus(error) === 404) {
    return <div style={{ color: "var(--fg-mute)" }} data-testid="action-look-for-run">This run has been deleted since.</div>;
  }
  const open = () => {
    if (!run) return;
    const filter = encodeFilterLink({ label: `Found "${run.phrase}"`, spec: { look_for_run: run.id, look_for_answer: "yes" } });
    openBeside(`/datasets/${datasetId}/gallery?filter=${filter}`, { page: "gallery", datasetId, filter }, { split: true });
  };
  return (
    <>
      {jobId && <HandedOnJobLine jobId={jobId} words={LOOKING} />}
      {run && (
        <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap", color: "var(--fg-mute)" }}
          data-testid="action-look-for-run">
          <span style={{ flex: 1, minWidth: 0 }}>
            {run.yes} yes · {run.no} no{run.unasked > 0 ? ` · ${run.unasked} not asked yet` : ""}
          </span>
          {run.yes > 0 && (
            <button className="btn sm ghost" onClick={open} data-testid="action-look-for-open">Open in gallery</button>
          )}
          {run.unasked > 0 && !run.running && (
            <button className="btn sm" onClick={() => rest.mutate()} disabled={rest.isPending} data-testid="action-look-for-rest">
              {rest.isPending ? "Starting…" : `Run the rest (${run.unasked})`}
            </button>
          )}
        </div>
      )}
    </>
  );
}

/** The job the action queued (a score or caption job): the action is done once it is
 *  queued, so the card follows this job to say whether the work itself went through. */
function HandedOnJobLine({ jobId, words }: { jobId: string; words: JobWords }) {
  const live = useJobStore((s) => s.activeJobs.get(jobId));
  const { data: job, error, refetch } = useQuery({
    queryKey: ["job", jobId],
    queryFn: () => jobsApi.get(jobId),
    retry: false,
    // The global job stream carries the live progress; this is the durable row, read
    // again once the stream says the job ended, and polled slowly in case it never does.
    // An error stops the polling: finished jobs are swept after 30 days, and an old chat
    // would otherwise ask for a row that is gone every 5 s.
    refetchInterval: (q) =>
      q.state.status === "error" || (q.state.data && TERMINAL_JOB_STATUSES.has(q.state.data.status)) ? false : 5000,
  });
  const liveEnded = !!live && TERMINAL_JOB_STATUSES.has(live.status);
  useEffect(() => {
    if (liveEnded) void refetch();
  }, [liveEnded, refetch]);

  const status = job && TERMINAL_JOB_STATUSES.has(job.status) ? job.status : live?.status ?? job?.status;
  let text: string;
  let color = "var(--fg-mute)";
  if (!live && httpStatus(error) === 404) {
    text = `The ${words.noun}'s record has been cleared since.`;
  } else if (!live && error) {
    text = apiErrorDetail(error, `Could not read the ${words.noun}.`);
  } else if (status === "completed" && !(job && TERMINAL_JOB_STATUSES.has(job.status))) {
    // The stream says it ended; its failure count is on the row, read again just now.
    text = `${words.doing} finished; checking the result…`;
  } else if (status === "completed" && (job?.result_data?.budget_stopped === true || (typeof job?.result_data?.not_sent === "number" && job.result_data.not_sent > 0))) {
    const notSent = typeof job?.result_data?.not_sent === "number" ? job.result_data.not_sent : 0;
    const failed = failedItems(job);
    const summary = typeof job?.result_data?.failure_summary === "string" ? ` ${job.result_data.failure_summary}` : "";
    const parts: string[] = [];
    if (notSent > 0) parts.push(`${notSent} of ${job?.total_items ?? notSent} not sent`);
    if (failed > 0) parts.push(`${failed} failed`);
    text = `${words.doing} stopped at the daily budget${parts.length ? ` (${parts.join(", ")})` : ""}.${summary}${foundOf(words, job).text}`;
    color = "var(--warn)";
  } else if (status === "completed" && failedItems(job) > 0) {
    // A caption job ends `completed` even when images failed: they are counted in its
    // result, and a provider that is down fails every one of them (PM-023).
    const failed = failedItems(job);
    const summary = typeof job?.result_data?.failure_summary === "string" ? ` ${job.result_data.failure_summary}` : "";
    text = `${words.doing} finished, but ${failed} of ${job?.total_items ?? failed} failed.${summary}${foundOf(words, job).text}`;
    color = job && failed >= job.total_items ? "var(--bad)" : "var(--warn)";
  } else if (status === "completed") {
    const found = foundOf(words, job);
    text = `${words.finished}${found.text}`;
    color = found.warn ? "var(--warn)" : "var(--good)";
  } else if (status === "failed") {
    text = `${words.doing} failed: ${job?.error_msg || live?.message || "see Logs"}`;
    color = "var(--bad)";
  } else if (status === "cancelled") {
    text = words.stopped;
    color = "var(--warn)";
  } else if (status === "running") {
    text = `${words.doing}…${live && live.total > 0 ? ` ${live.done} of ${live.total}` : ""}`;
  } else {
    text = `${words.doing} is waiting for the job queue.`;
  }
  return (
    <div role="status" style={{ color }} data-testid={words.testId} data-status={status ?? "pending"}>
      {text}
    </div>
  );
}

/** What a finished job found, its text with a leading space ("" when its words say
 *  nothing), and whether it wants the warning colour. */
function foundOf(
  words: JobWords, job: { result_data?: Record<string, unknown> | null } | undefined,
): { text: string; warn: boolean } {
  const found = words.found && job?.result_data ? words.found(job.result_data) : null;
  return found ? { text: ` ${found.text}`, warn: found.warn } : { text: "", warn: false };
}

/** How many items a finished job counted as failed (`result_data.failed_count`, written
 *  by a caption job), 0 when it says nothing. */
function failedItems(job: { result_data?: Record<string, unknown> | null } | undefined): number {
  const n = Number(job?.result_data?.failed_count ?? 0);
  return Number.isFinite(n) && n > 0 ? n : 0;
}

/** The value a single-select choice has now: the user's pick if still offered, else default. */
function choiceValue(c: ActionChoice, picked: Record<string, string>): string | null {
  const mine = picked[c.key];
  if (mine && c.options.some((o) => o.value === mine)) return mine;
  return c.default;
}

/** Selected values for a `multiple` choice, in option order. Preserves an explicit empty
 *  pick (`""`) so unchecking the last box never snaps back to `default`. */
function multiValues(c: ActionChoice, picked: Record<string, string>): string[] {
  const raw = Object.prototype.hasOwnProperty.call(picked, c.key) ? picked[c.key] : (c.default ?? "");
  const allowed = new Set(c.options.map((o) => o.value));
  const chosen = new Set(raw.split(",").map((s) => s.trim()).filter((s) => allowed.has(s)));
  return c.options.map((o) => o.value).filter((v) => chosen.has(v));
}

function isChoiceActive(c: ActionChoice, choices: ActionChoice[], picked: Record<string, string>): boolean {
  if (!c.when_key || !c.when_value) return true;
  const parent = choices.find((x) => x.key === c.when_key);
  if (!parent) return false;
  return parent.multiple
    ? multiValues(parent, picked).includes(c.when_value)
    : choiceValue(parent, picked) === c.when_value;
}

function choiceComplete(choices: ActionChoice[], picked: Record<string, string>): boolean {
  return choices.every((c) => {
    if (!isChoiceActive(c, choices, picked)) return true;
    return c.multiple ? multiValues(c, picked).length > 0 : choiceValue(c, picked) !== null;
  });
}

function resolveChoice(choices: ActionChoice[], picked: Record<string, string>): Record<string, string> {
  const out: Record<string, string> = {};
  for (const c of choices) {
    if (!isChoiceActive(c, choices, picked)) continue;
    if (c.multiple) {
      const vals = multiValues(c, picked);
      if (vals.length > 0) out[c.key] = vals.join(",");
    } else {
      const v = choiceValue(c, picked);
      if (v !== null) out[c.key] = v;
    }
  }
  return out;
}

function checkWord(key: string): string {
  if (key === "embeddings") return "CLIP embeddings";
  if (key === "dino") return "DINOv2 embeddings";
  return key;
}

/** An axios error's HTTP status, if it has one. */
function httpStatus(err: unknown): number | undefined {
  return (err as { response?: { status?: number } } | null)?.response?.status;
}

function joinWords(words: string[]): string {
  return words.length <= 1 ? words.join("") : `${words.slice(0, -1).join(", ")} and ${words[words.length - 1]}`;
}
