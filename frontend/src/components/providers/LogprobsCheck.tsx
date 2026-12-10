import { useState } from "react";
import { useIsMutating, useMutation, useQueryClient } from "@tanstack/react-query";
import { providersApi, type LogprobsProbe } from "../../api/providers";
import { apiErrorDetail } from "../../utils/apiError";

/** Whether one model on one provider returns the token logprobs the caption check reads,
 *  and the button that checks it (`POST /providers/{id}/probe-logprobs`,
 *  docs/dev/analyst/caption-check-job.md § The logprobs probe). Used on Settings → LLM
 *  Providers for a provider's default model, and in the Captioning page's Check captions
 *  panel for the model picked there.
 *
 *  `ToolCheck`'s twin, kept apart rather than shared so each stays plain: the pending state
 *  is read from the mutation cache by key (leaving the page keeps "Checking…", and a second
 *  click cannot start a second check), and a check that reaches no verdict says why until
 *  a newer verdict replaces it. */
export default function LogprobsCheck({ providerId, model, verdict, compact }: {
  providerId: string;
  model: string;
  verdict: LogprobsProbe | undefined;
  /** Leave out the "Logprobs for <model>" lead, where the model is named beside it. */
  compact?: boolean;
}) {
  const qc = useQueryClient();
  const mutationKey = ["probe-logprobs", providerId, model];
  const running = useIsMutating({ mutationKey }) > 0;
  const [failure, setFailure] = useState<{ message: string; against: string | undefined } | null>(null);

  const check = useMutation({
    mutationKey,
    mutationFn: () => providersApi.probeLogprobs(providerId, model),
    onMutate: () => setFailure(null),
    // A new verdict changes which models the caption check may run.
    onSuccess: () => Promise.all([
      qc.invalidateQueries({ queryKey: ["providers"] }),
      qc.invalidateQueries({ queryKey: ["caption-check-options"] }),
    ]),
    onError: (err) => setFailure({ message: apiErrorDetail(err, "The check could not finish."), against: verdict?.checked_at }),
  });
  const showFailure = failure && failure.against === verdict?.checked_at ? failure.message : null;

  return (
    <div style={{ fontSize: 12.5 }} data-testid="logprobs-check">
      <div style={{ display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap" }}>
        {!compact && (
          <span style={{ overflowWrap: "anywhere" }}>
            Logprobs for <span className="mono">{model}</span>
          </span>
        )}
        <span className={`badge ${verdict ? (verdict.ok ? "good" : "warn") : ""}`} data-testid="logprobs-check-verdict">
          {verdict ? (verdict.ok ? "returns logprobs" : "no logprobs") : "not checked"}
        </span>
        <button className="btn sm" disabled={running || !model} onClick={() => check.mutate()}>
          {running ? "Checking…" : "Check logprobs"}
        </button>
      </div>
      {verdict && (
        <div style={{ fontSize: 11.5, color: "var(--fg-dim)", marginTop: 4 }}>
          {/* The probe's detail names the thinking mode it found ("P(yes) 0.97, thinking off"). */}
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
