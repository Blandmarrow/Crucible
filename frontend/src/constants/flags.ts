export const FLAG_OPTIONS = [
  { key: "is_blurry",        label: "Blurry" },
  { key: "is_noisy",         label: "Noisy" },
  { key: "is_uniform",       label: "Near-uniform" },
  { key: "has_watermark",    label: "Watermarked" },
  { key: "is_duplicate",     label: "Duplicate" },
  { key: "is_nsfw",          label: "NSFW" },
  { key: "has_ai_artifacts", label: "AI artifacts" },
  { key: "has_negations",    label: "Negative phrasing" },
  { key: "gate_rejected",    label: "Gate-rejected" },
] as const;

export type FlagKey = (typeof FLAG_OPTIONS)[number]["key"];
