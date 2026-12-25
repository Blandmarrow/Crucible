import type { VisionProbe } from "../../api/providers";

/** The badge words for each check's pass and fail, shared by the check itself (`ProbeCheck`)
 *  and the "Other models checked" line under it (`OtherModelsChecked`), so the two read alike. */
export const TOOL_VERDICT = { okText: "supported", failText: "not supported" } as const;
export const LOGPROBS_VERDICT = { okText: "returns logprobs", failText: "no logprobs" } as const;
export const VISION_VERDICT = { okText: "sees images", failText: "does not see images" } as const;

const MIN_PROBE_IMAGE_PX = 128;
const MAX_PROBE_IMAGE_PX = 4096;

/** Mirror of `analyst_images.probe_image_px`: clamps `max_image_px` to the square size
 *  Check vision draws (128..4096), so uncapped values above 4096 match their 4096 probe. */
export function clampProbePx(maxImagePx: number): number {
  return Math.min(Math.max(maxImagePx, MIN_PROBE_IMAGE_PX), MAX_PROBE_IMAGE_PX);
}

/** Whether a passing vision verdict has a stored `image_tokens` measurement whose probe
 *  resolution no longer matches the provider's current `max_image_px`. */
export function isVisionResolutionStale(
  verdict: VisionProbe | undefined,
  maxImagePx: number | undefined,
): boolean {
  return Boolean(
    verdict?.ok
    && verdict.image_tokens != null
    && verdict.max_image_px != null
    && maxImagePx != null
    && verdict.max_image_px !== clampProbePx(maxImagePx),
  );
}
