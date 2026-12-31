import { useState } from "react";
import { useIsMutating, useMutation, useQueryClient } from "@tanstack/react-query";
import type { ToolProbe } from "../../api/providers";
import { apiErrorDetail } from "../../utils/apiError";

/** The one body behind `ToolCheck`, `LogprobsCheck` and `VisionCheck`: a verdict badge for
 *  one model on one provider, the button that checks it, the verdict's detail and the
 *  reason a check found no verdict.
 *
 *  A check can take minutes, so its pending state is read from the mutation cache by key,
 *  not from this instance: leaving the page and coming back still shows "Checking…", and a
 *  second click cannot start a second check. A check that reaches no verdict says why, but
 *  only until a newer verdict replaces the one it was made against. */
export interface ProbeCheckProps {
  model: string;
  verdict: ToolProbe | undefined;
  /** Leave out the lead, where the model is named beside it. */
  compact?: boolean;
  /** Lead text before the model name, e.g. "Tools for". */
  lead: string;
  buttonLabel: string;
  /** Badge text for a passed check and a failed one. */
  okText: string;
  failText: string;
  /** Test id of the wrapper; the badge gets `${testId}-verdict`. */
  testId: string;
  mutationKey: readonly unknown[];
  mutationFn: () => Promise<unknown>;
  /** Query keys a new verdict makes stale. */
  invalidates: readonly (readonly unknown[])[];
}

export default function ProbeCheck({
  model, verdict, compact, lead, buttonLabel, okText, failText, testId, mutationKey, mutationFn, invalidates,
}: ProbeCheckProps) {
  const qc = useQueryClient();
  const runningOwn = useIsMutating({ mutationKey }) > 0;
  const runningAll = useIsMutating({ mutationKey: ["probe-all", mutationKey[1], mutationKey[2]] }) > 0;
  const running = runningOwn || runningAll;
  // The reason a check found no verdict, and the verdict it was made against: a newer
  // verdict (from another check) makes it stale.
  const [failure, setFailure] = useState<{ message: string; against: string | undefined } | null>(null);

  const check = useMutation({
    mutationKey,
    mutationFn,
    onMutate: () => setFailure(null),
    onSuccess: () => Promise.all(invalidates.map((queryKey) => qc.invalidateQueries({ queryKey }))),
    onError: (err) => setFailure({ message: apiErrorDetail(err, "The check could not finish."), against: verdict?.checked_at }),
  });
  const showFailure = failure && failure.against === verdict?.checked_at ? failure.message : null;

  return (
    <div style={{ fontSize: 12.5 }} data-testid={testId}>
      <div style={{ display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap" }}>
        {!compact && (
          <span style={{ overflowWrap: "anywhere" }}>
            {lead} <span className="mono">{model}</span>
          </span>
        )}
        <span className={`badge ${verdict ? (verdict.ok ? "good" : "warn") : ""}`} data-testid={`${testId}-verdict`}>
          {verdict ? (verdict.ok ? okText : failText) : "not checked"}
        </span>
        <button className="btn sm" disabled={running || !model} onClick={() => check.mutate()}>
          {running ? "Checking…" : buttonLabel}
        </button>
      </div>
      {verdict && (
        <div style={{ fontSize: 11.5, color: "var(--fg-dim)", marginTop: 4 }}>
          {/* A probe's detail may end without a stop ("P(yes) 0.97, thinking off"). */}
          {verdict.detail}{/[.!?]$/.test(verdict.detail) ? "" : "."} Checked {new Date(verdict.checked_at).toLocaleString()}.
        </div>
      )}
      {showFailure && (
        <div role="alert" style={{ fontSize: 11.5, color: "var(--warn)", marginTop: 4 }}>
          No verdict, so nothing changed: {showFailure}
        </div>
      )}
    </div>
  );
}
