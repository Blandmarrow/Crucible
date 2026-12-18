import { providersApi, type ToolProbe } from "../../api/providers";
import ProbeCheck from "./ProbeCheck";
import { TOOL_VERDICT } from "./probeVerdicts";

/** Whether one model on one provider may call tools, and the button that checks it
 *  (`POST /providers/{id}/probe-tools`, docs/dev/analyst/tools.md § The probe). Used on
 *  Settings → Analyst for a provider's default model and in "What gets sent" for the
 *  chat's own model. The pending state and the no-verdict line are `ProbeCheck`'s. */
export default function ToolCheck({ providerId, model, verdict }: {
  providerId: string;
  model: string;
  verdict: ToolProbe | undefined;
}) {
  return (
    <ProbeCheck
      model={model}
      verdict={verdict}
      lead="Tools for"
      buttonLabel="Check tool support"
      {...TOOL_VERDICT}
      testId="tool-check"
      mutationKey={["probe-tools", providerId, model]}
      mutationFn={() => providersApi.probeTools(providerId, model)}
      // A new verdict changes which tools every chat on this provider and model is offered.
      invalidates={[["providers"], ["chat-preview"]]}
    />
  );
}
