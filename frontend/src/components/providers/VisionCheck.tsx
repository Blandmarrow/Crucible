import { providersApi, type VisionProbe } from "../../api/providers";
import ProbeCheck from "./ProbeCheck";
import { VISION_VERDICT } from "./probeVerdicts";

/** Whether one model on one provider can see images, and the button that checks it
 *  (`POST /providers/{id}/probe-vision`). Used on Settings → LLM Providers for a
 *  provider's default model, and in "What gets sent" for the chat's own model. */
export default function VisionCheck({ providerId, model, verdict, compact }: {
  providerId: string;
  model: string;
  verdict: VisionProbe | undefined;
  compact?: boolean;
}) {
  return (
    <ProbeCheck
      model={model}
      verdict={verdict}
      compact={compact}
      lead="Vision for"
      buttonLabel="Check vision"
      {...VISION_VERDICT}
      testId="vision-check"
      mutationKey={["probe-vision", providerId, model]}
      mutationFn={() => providersApi.probeVision(providerId, model)}
      // A new verdict changes whether a chat on this provider and model may send images.
      invalidates={[["providers"], ["chat-preview"]]}
    />
  );
}
