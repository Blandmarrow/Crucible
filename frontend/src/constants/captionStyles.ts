export const STYLE_LABELS: Record<string, string[]> = {
  florence2: ["short", "detailed", "tags"],
  florence2_promptgen: ["short", "detailed", "promptgen"],
  paligemma2: ["short", "detailed", "tags", "booru"],
  ollama: ["detailed", "short", "tags", "booru"],
  openai_compat: ["detailed", "short", "tags", "booru"],
  joycaption: [
    "descriptive", "casual", "straightforward", "sd_prompt", "midjourney",
    "danbooru", "e621", "rule34", "booru_like", "art_critic", "product", "social_media",
  ],
};

/**
 * Which `STYLE_LABELS` vocabulary a model offers, or null for one with no styles.
 *
 * Not a validity predicate, and not interchangeable with `captionBackend` in
 * `constants/captionModels.ts`: `wd14:*` returns null here while being perfectly
 * runnable, so gating anything on this disables it. See the docstring there.
 */
export function modelType(model: string): string | null {
  if (model.startsWith("ollama:")) return "ollama";
  if (model.startsWith("openai_compat:")) return "openai_compat";
  if (model === "paligemma2") return "paligemma2";
  if (model === "florence2_promptgen") return "florence2_promptgen";
  if (model.startsWith("florence2")) return "florence2";
  if (model.startsWith("joycaption")) return "joycaption";
  return null;
}

/**
 * Coerce a possibly stale `style` to one supported by `model`: `"tags"` for
 * WD14, or `"detailed"` (falling back to `styles[0]`) when `currentStyle` is not
 * supported or when switching away from WD14's `"tags"` into a prose-capable model.
 */
export function coerceStyleForModel(model: string, currentStyle: string, prevModel?: string): string {
  if (model.startsWith("wd14:")) return "tags";
  const type = modelType(model);
  const styles = type ? (STYLE_LABELS[type] ?? []) : [];
  if (styles.length === 0) return currentStyle;
  const fallback = styles.includes("detailed") ? "detailed" : styles[0];
  if (prevModel?.startsWith("wd14:") && currentStyle === "tags") return fallback;
  return styles.includes(currentStyle) ? currentStyle : fallback;
}
