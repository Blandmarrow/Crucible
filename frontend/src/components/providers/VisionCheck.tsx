import { providersApi, type VisionProbe } from "../../api/providers";
import ProbeCheck from "./ProbeCheck";
import {
  BATCH_MODE_LABELS,
  isVisionResolutionStale,
  VISION_REGIME_LABELS,
  VISION_REGIME_TOOLTIPS,
  VISION_VERDICT,
} from "./probeVerdicts";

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
  const regime = verdict?.ok ? verdict.vision_regime : null;
  const recMode = verdict?.ok ? verdict.recommended_batch_mode : null;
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
        // A new verdict changes whether a chat on this provider and model may send images,
        // updates the per-image token estimate in the preview, and changes eligible tagger,
        // caption-check, look-for, and analyst action models.
        invalidates={[["providers"], ["chat-preview"], ["attributes"], ["caption-check-options"], ["chat-action-preview"]]}
      />
      {regime && (
        <div
          style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap", fontSize: 11.5, color: "var(--fg-dim)", marginTop: 4 }}
          data-testid="vision-regime-badge"
        >
          <span
            className="badge info"
            style={{ fontSize: 10.5, cursor: VISION_REGIME_TOOLTIPS[regime] ? "help" : undefined }}
            title={VISION_REGIME_TOOLTIPS[regime]}
          >
            {VISION_REGIME_LABELS[regime] ?? regime}
          </span>
          {recMode && (
            <span>
              Recommended batching: <strong>{BATCH_MODE_LABELS[recMode] ?? recMode}</strong>
            </span>
          )}
          {verdict?.image_tokens_512 != null && verdict?.image_tokens != null && (
            <span className="mono" style={{ color: "var(--fg-mute)" }}>
              ({verdict.image_tokens_512.toLocaleString()} tok @ 512px → {verdict.image_tokens.toLocaleString()} tok @ {verdict.max_image_px ?? "?"}px)
            </span>
          )}
        </div>
      )}
      {verdict?.ok && verdict.capped_by_probe && !staleResolution && (
        <div
          style={{ fontSize: 11.5, color: "var(--warn)", marginTop: 4 }}
          data-testid="vision-check-capped-warning"
        >
          Vision only passed at {(verdict.probe_px ?? 256).toLocaleString()} px
          {(verdict.failed_px ?? maxImagePx) != null
            ? ` (${(verdict.failed_px ?? maxImagePx)!.toLocaleString()} px failed)`
            : ""}. Lower Max image size and re-check so jobs do not send oversized images.
        </div>
      )}
      {staleResolution && verdict?.capped_by_probe && verdict.failed_px != null && maxImagePx != null && (
        <div style={{ fontSize: 11.5, color: "var(--fg-dim)", marginTop: 4 }} data-testid="vision-check-stale-px">
          Max image size changed ({verdict.failed_px.toLocaleString()} → {maxImagePx.toLocaleString()} px)
          {" "}since the {(verdict.probe_px ?? 256).toLocaleString()} px cap. Click Check vision to re-verify,
          or it will re-check automatically on next use.
        </div>
      )}
      {staleResolution && !verdict?.capped_by_probe && verdict?.max_image_px != null && maxImagePx != null && (
        <div style={{ fontSize: 11.5, color: "var(--fg-dim)", marginTop: 4 }} data-testid="vision-check-stale-px">
          Max image size changed ({verdict.max_image_px.toLocaleString()} → {maxImagePx.toLocaleString()} px).
          Click Check vision to re-measure tokens/image.
        </div>
      )}
    </>
  );
}
