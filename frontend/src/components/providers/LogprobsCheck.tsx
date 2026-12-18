import { providersApi, type LogprobsProbe } from "../../api/providers";
import ProbeCheck from "./ProbeCheck";
import { LOGPROBS_VERDICT } from "./probeVerdicts";

/** Whether one model on one provider returns the token logprobs the caption check reads,
 *  and the button that checks it (`POST /providers/{id}/probe-logprobs`,
 *  docs/dev/analyst/caption-check-job.md § The logprobs probe). Used on Settings → LLM
 *  Providers for a provider's default model, and in the Captioning page's Check captions
 *  panel for the model picked there. */
export default function LogprobsCheck({ providerId, model, verdict, compact }: {
  providerId: string;
  model: string;
  verdict: LogprobsProbe | undefined;
  /** Leave out the "Logprobs for <model>" lead, where the model is named beside it. */
  compact?: boolean;
}) {
  return (
    <ProbeCheck
      model={model}
      verdict={verdict}
      compact={compact}
      lead="Logprobs for"
      buttonLabel="Check logprobs"
      {...LOGPROBS_VERDICT}
      testId="logprobs-check"
      mutationKey={["probe-logprobs", providerId, model]}
      mutationFn={() => providersApi.probeLogprobs(providerId, model)}
      // A new verdict changes which models the caption check may run.
      invalidates={[["providers"], ["caption-check-options"]]}
    />
  );
}
