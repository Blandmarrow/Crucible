import { useEffect, useId, useRef, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import toast from "react-hot-toast";
import { datasetsApi } from "../../api/datasets";
import type { Dataset } from "../../types";
import type { HealthReport } from "../../api/health";
import { apiErrorDetail } from "../../utils/apiError";
import {
  CAPTION_TOKEN_LIMIT_MAX, CAPTION_TOKEN_LIMIT_MIN, DEFAULT_CAPTION_TOKEN_LIMIT,
  DEFAULT_TARGET_RESOLUTION, GOAL_MAX_LEN, TARGET_RESOLUTION_MAX, TARGET_RESOLUTION_MIN,
  goalDraftOf, parseTarget, parseTokenLimit, type GoalDraft,
} from "../datasets/goalDraft";

/**
 * The Health page's goal card: the dataset's goal, target resolution and caption token
 * limit, edited in place (the same three fields as the dataset dialogs' `GoalFields`),
 * and how the report
 * compares with the last snapshot.
 */
export default function GoalCard({ dataset, report }: { dataset: Dataset | undefined; report: HealthReport | undefined }) {
  const qc = useQueryClient();
  const uid = useId();
  const [draft, setDraft] = useState<GoalDraft | null>(null);
  // Closing the editor unmounts whatever had focus; hand it back to Edit, so a keyboard
  // user stays at the goal card rather than starting over from the top of the page.
  const editRef = useRef<HTMLButtonElement>(null);
  const refocus = useRef(false);
  const close = () => { refocus.current = true; setDraft(null); };
  useEffect(() => {
    if (!draft && refocus.current) { refocus.current = false; editRef.current?.focus(); }
  }, [draft]);
  const target = draft ? parseTarget(draft.target) : undefined;
  const tokenLimit = draft ? parseTokenLimit(draft.tokenLimit) : undefined;
  const changed = !!draft && !!dataset
    && (draft.goal !== (dataset.goal ?? "") || target !== (dataset.target_resolution ?? null)
      || tokenLimit !== (dataset.caption_token_limit ?? null));

  const save = useMutation({
    mutationFn: () => datasetsApi.update(dataset!.id, {
      goal: draft!.goal, target_resolution: target ?? null, caption_token_limit: tokenLimit ?? null,
    }),
    onSuccess: (ds) => {
      // The saved row at once, so the card never shows the old goal while it refetches.
      qc.setQueryData(["dataset", ds.id], ds);
      close();
      qc.invalidateQueries({ queryKey: ["datasets"] });
      // The goal and target change which findings apply, and a chat sends the goal.
      qc.invalidateQueries({ queryKey: ["dataset-health", dataset!.id] });
      qc.invalidateQueries({ queryKey: ["chat-preview"] });
      // The token limit sets the Stats token histogram's buckets.
      qc.invalidateQueries({ queryKey: ["dataset-stats", dataset!.id] });
      toast.success("Goal saved");
    },
    // The draft stays open, so nothing typed is lost.
    onError: (err) => toast.error(apiErrorDetail(err, "Could not save the goal")),
  });

  const label = { fontSize: 11.5, color: "var(--fg-mute)", textTransform: "uppercase", letterSpacing: ".05em" } as const;

  return (
    <div className="card" style={{ padding: "12px 14px", display: "flex", flexDirection: "column", gap: 8 }} data-testid="goal-card">
      {draft ? (
        <div
          style={{ display: "flex", gap: 12, alignItems: "flex-start", flexWrap: "wrap" }}
          onKeyDown={(e) => { if (e.key === "Escape") { e.stopPropagation(); close(); } }}
        >
          <label htmlFor={`${uid}-goal`} style={{ ...label, paddingTop: 8 }}>Goal</label>
          <textarea
            id={`${uid}-goal`}
            className="input"
            rows={2}
            autoFocus
            maxLength={GOAL_MAX_LEN}
            placeholder="e.g. SDXL style LoRA of watercolour landscapes"
            value={draft.goal}
            onChange={(e) => setDraft({ ...draft, goal: e.target.value })}
            style={{ flex: "1 1 320px", resize: "vertical", fontSize: 13 }}
          />
          <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            <span style={{ display: "flex", gap: 6, alignItems: "center", fontSize: 12.5, color: "var(--fg-mute)" }}>
              <label htmlFor={`${uid}-target`}>Target</label>
              <input
                id={`${uid}-target`}
                className="input mono"
                inputMode="numeric"
                placeholder={String(DEFAULT_TARGET_RESOLUTION)}
                value={draft.target}
                aria-invalid={target === undefined || undefined}
                onChange={(e) => setDraft({ ...draft, target: e.target.value })}
                style={{ width: 80 }}
              />
              px
            </span>
            {target === undefined && (
              <div role="status" aria-live="polite" data-testid="target-invalid" style={{ fontSize: 11.5, color: "var(--bad)", maxWidth: 220 }}>
                A whole number from {TARGET_RESOLUTION_MIN} to {TARGET_RESOLUTION_MAX}, or blank.
              </div>
            )}
            <span style={{ display: "flex", gap: 6, alignItems: "center", fontSize: 12.5, color: "var(--fg-mute)" }}>
              <label htmlFor={`${uid}-token-limit`}>Caption limit</label>
              <input
                id={`${uid}-token-limit`}
                className="input mono"
                inputMode="numeric"
                placeholder={String(DEFAULT_CAPTION_TOKEN_LIMIT)}
                value={draft.tokenLimit}
                aria-invalid={tokenLimit === undefined || undefined}
                onChange={(e) => setDraft({ ...draft, tokenLimit: e.target.value })}
                style={{ width: 80 }}
              />
              tokens
            </span>
            {tokenLimit === undefined && (
              <div role="status" aria-live="polite" data-testid="token-limit-invalid" style={{ fontSize: 11.5, color: "var(--bad)", maxWidth: 220 }}>
                A whole number from {CAPTION_TOKEN_LIMIT_MIN} to {CAPTION_TOKEN_LIMIT_MAX}, or blank.
              </div>
            )}
          </div>
          <span style={{ display: "flex", gap: 6 }}>
            <button className="btn ghost sm" onClick={close}>Cancel</button>
            <button
              className="btn primary sm"
              disabled={!changed || target === undefined || tokenLimit === undefined || save.isPending}
              onClick={() => save.mutate()}
            >
              Save
            </button>
          </span>
        </div>
      ) : (
        <div style={{ display: "flex", gap: 14, alignItems: "center", flexWrap: "wrap" }}>
          <span style={label}>Goal</span>
          <span style={{ flex: "1 1 320px", fontSize: 13.5, whiteSpace: "pre-wrap" }} data-testid="goal-text">
            {dataset?.goal ? (
              dataset.goal
            ) : (
              <em style={{ color: "var(--fg-mute)", fontSize: 12.5 }}>None set. A goal tells the analyst what the images are for.</em>
            )}
            {dataset ? (
              <span
                style={{ color: "var(--fg-mute)" }}
                data-testid="goal-target-resolution"
                title={
                  dataset.target_resolution
                    ? `Custom target short side for this dataset (${dataset.target_resolution} px)`
                    : `Using default target short side (${DEFAULT_TARGET_RESOLUTION} px). Click Edit to customize.`
                }
              >
                {" · target "}
                {dataset.target_resolution ?? DEFAULT_TARGET_RESOLUTION} px
                {!dataset.target_resolution && " (default)"}
              </span>
            ) : null}
            {dataset ? (
              <span
                style={{ color: "var(--fg-mute)" }}
                data-testid="goal-token-limit"
                title={
                  dataset.caption_token_limit
                    ? `Custom caption token limit for this dataset (${dataset.caption_token_limit} tokens)`
                    : `Using default CLIP caption limit (${DEFAULT_CAPTION_TOKEN_LIMIT} tokens). Click Edit to customize.`
                }
              >
                {" · caption limit "}
                {dataset.caption_token_limit ?? DEFAULT_CAPTION_TOKEN_LIMIT} tokens
                {!dataset.caption_token_limit && " (default)"}
              </span>
            ) : null}
          </span>
          <button
            ref={editRef}
            className="btn ghost sm"
            disabled={!dataset}
            onClick={() => dataset && setDraft(goalDraftOf(dataset.goal, dataset.target_resolution, dataset.caption_token_limit))}
            aria-label="Edit goal"
          >
            Edit
          </button>
        </div>
      )}
      {report && <BaselineLine report={report} />}
    </div>
  );
}

function BaselineLine({ report }: { report: HealthReport }) {
  const b = report.baseline;
  const style = { fontSize: 12, color: "var(--fg-mute)" } as const;
  if (!b) return <div style={style}>No snapshot yet. Take one on the Versions page to see what changes.</div>;
  const name = b.version_name ?? "the last snapshot";
  if (b.missing) return <div style={style}>Compared with {name}: no baseline, since it was taken before findings were recorded.</div>;
  const resolved = report.resolved.length;
  const worse = report.findings.filter((f) => f.was !== null && f.count > f.was).length;
  return (
    <div style={style}>
      Compared with <span className="mono">{name}</span>, taken {new Date(b.created_at).toLocaleString()}
      {resolved > 0 && <>: <span style={{ color: "var(--good)" }}>{resolved} resolved</span></>}
      {worse > 0 && <>{resolved > 0 ? ", " : ": "}<span style={{ color: "var(--bad)" }}>{worse} worse</span></>}
      .
    </div>
  );
}
