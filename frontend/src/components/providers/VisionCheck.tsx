import { providersApi, type VisionProbe } from "../../api/providers";
import ProbeCheck from "./ProbeCheck";
import { isVisionResolutionStale, VISION_VERDICT } from "./probeVerdicts";

/** Whether one model on one provider can see images, and the button that checks it
 *  (`POST /providers/{id}/probe-vision`). Used on Settings → LLM Providers for a
 *  provider's default model, and in "What gets sent" for the chat's own model. */
export default function VisionCheck({ providerId, model, verdict, compact, maxImagePx }: {
  providerId: string;
  model: string;
  verdict: VisionProbe | undefined;
  compact?: boolean;
  /** The provider's current `max_image_px`; when it differs from the resolution at which
   *  `verdict.image_tokens` was measured, a note invites a re-check to re-measure. */
  maxImagePx?: number;
}) {
  const staleResolution = isVisionResolutionStale(verdict, maxImagePx);
  return (
    <>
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
        // A new verdict changes whether a chat on this provider and model may send images
        // and updates the per-image token estimate in the preview.
        invalidates={[["providers"], ["chat-preview"]]}
      />
      {staleResolution && (
        <div style={{ fontSize: 11.5, color: "var(--fg-dim)", marginTop: 4 }} data-testid="vision-check-stale-px">
          Max image size changed ({verdict!.max_image_px!.toLocaleString()} → {maxImagePx!.toLocaleString()} px).
          Click Check vision to re-measure tokens/image.
        </div>
      )}
    </>
  );
}
