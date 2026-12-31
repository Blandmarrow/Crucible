import type { VisionProbe } from "../../api/providers";
import type { TagOptionModel, TagOptionProvider } from "../../types/attributes";

/** The badge words for each check's pass and fail, shared by the check itself (`ProbeCheck`)
 *  and the "Other models checked" line under it (`OtherModelsChecked`), so the two read alike. */
export const TOOL_VERDICT = { okText: "supported", failText: "not supported" } as const;
export const LOGPROBS_VERDICT = { okText: "returns logprobs", failText: "no logprobs" } as const;
export const VISION_VERDICT = { okText: "sees images", failText: "does not see images" } as const;

export const VISION_REGIME_LABELS: Record<string, string> = {
  flat_cost: "Flat cost",
  area_scaled: "Area-scaled",
  low_ceiling: "Low token ceiling",
  single_point: "Single-point",
  unmeasured: "Unmeasured",
};

export const VISION_REGIME_TOOLTIPS: Record<string, string> = {
  flat_cost:
    "Token cost barely changes with image size, so 2×2 contact sheets save ~4× image tokens.",
  area_scaled:
    "Larger images cost more tokens, so sending 4 separate 512 px images matches a 2×2 grid's cost with no grid mix-ups.",
  low_ceiling:
    "Even a large image uses few tokens (≤450), so a contact sheet would squash too much detail — 1×1 is best.",
  single_point:
    "Vision check only measured up to 512 px, so Crucible defaults safely to 1×1.",
  unmeasured:
    "Server did not report image token counts, so Crucible defaults safely to 1×1.",
};

export const BATCH_MODE_LABELS: Record<string, string> = {
  contact_sheet: "2×2 contact sheets",
  sheet_2x2: "2×2 contact sheet",
  sheet_3x3: "3×3 contact sheet",
  multi_part: "4×1 multi-part",
  "1x1": "1×1 single-image",
};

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
  if (!verdict?.ok || maxImagePx == null) return false;
  const currentPx = clampProbePx(maxImagePx);
  if (verdict.capped_by_probe === true && verdict.failed_px != null) {
    return verdict.failed_px !== currentPx;
  }
  return Boolean(
    verdict.image_tokens != null
    && verdict.max_image_px != null
    && verdict.max_image_px !== currentPx,
  );
}

/** Whether a model from `tag-options` can be picked for attribute tagging (passed or
 *  unchecked — failed and capped models stay excluded). */
export function isTagModelSelectable(m: Pick<TagOptionModel, "ok" | "vision_status">): boolean {
  return m.ok || m.vision_status === "unchecked";
}

/** Preferred default provider and model for the attribute tagger: verified first, then
 *  unchecked models (which auto-probe at job Step 0). */
export function pickInitialTagChoice(providers: TagOptionProvider[]): { providerId: string; model: string } | null {
  if (providers.length === 0) return null;
  const prov = providers.find((p) => p.models.some((m) => m.ok))
    ?? providers.find((p) => p.models.some(isTagModelSelectable))
    ?? providers[0];
  return { providerId: prov.id, model: pickTagModelForProvider(prov) };
}

export function pickTagModelForProvider(prov: TagOptionProvider | undefined): string {
  return prov?.models.find((m) => m.ok)?.model
    ?? prov?.models.find(isTagModelSelectable)?.model
    ?? "";
}
