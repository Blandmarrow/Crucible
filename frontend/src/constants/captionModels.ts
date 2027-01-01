import type { CaptioningModels } from "../api/captioning";
import type { ProviderOut } from "../api/providers";
import type { ModelInfo, OllamaModel, Wd14ModelInfo } from "../types";

/**
 * Which captioning backend a model id dispatches to — a hand-mirror of
 * `_caption_backend` in `backend/routers/captioning.py`, same six prefixes in the
 * same order.
 *
 * `POST /captioning/run` and `/pipeline` both run this through a pydantic
 * `@field_validator`, so an id matching nothing here is a **422 for the whole
 * request** — in a pipeline that means step 1 never runs either. This exists so
 * the frontend can refuse the Run *before* sending it, naming the offending
 * step. Keep in step with the backend function; `test_captioning_model_registry.py`
 * holds the parity test.
 *
 * Deliberately NOT `modelType` from `captionStyles.ts`, and the two must stay
 * separate: `modelType` answers "which STYLE_LABELS vocabulary does this model
 * offer", so it returns null for `wd14:` (no style list) — which is perfectly
 * runnable. Gating Run on `modelType` would disable WD14 taggers.
 */
export function captionBackend(model: string): string | null {
  if (model.startsWith("florence2")) return "florence2";
  if (model === "paligemma2") return "paligemma2";
  if (model.startsWith("joycaption_")) return "joycaption_";
  if (model.startsWith("ollama:")) return "ollama:";
  if (model.startsWith("openai_compat:")) return "openai_compat:";
  if (model.startsWith("wd14:")) return "wd14:";
  return null;
}

/**
 * Whether a model reads a custom prompt: the backends whose `caption_image` takes
 * `custom_prompt` (JoyCaption, Ollama, OpenAI-compatible). Florence-2, PaliGemma-2
 * and WD14 ignore it, so a prompt box, a `{previous_caption}` toggle or the detail
 * page's Fix mode offered for them would be a silent no-op.
 *
 * Built on `captionBackend`, never on `modelType` — see the note above.
 */
export function takesPrompt(model: string): boolean {
  const backend = captionBackend(model);
  return backend === "joycaption_" || backend === "ollama:" || backend === "openai_compat:";
}

/** The placeholder the backend fills with the image's caption (`_resolve_prompt`). */
export const PREVIOUS_CAPTION = "{previous_caption}";

/**
 * The instruction an "Include … caption" toggle sends when the prompt box is empty. A
 * custom prompt *replaces* the style preset in every prompt-taking backend, so the bare
 * placeholder would send the caption alone, with no instruction at all.
 */
const REFINE_PROMPT = [
  "Here is an existing caption for this image:",
  "",
  PREVIOUS_CAPTION,
  "",
  "Write an improved caption for the image, keeping what the existing caption gets right. " +
    "Reply with the caption only.",
].join("\n");

/**
 * `prompt` with `{previous_caption}` added when `on` and the prompt does not already
 * place it — the Captioning page's "Include … caption" toggles, step 1 and later steps,
 * and the Runs page's fill from that page. An empty prompt becomes `REFINE_PROMPT`.
 */
export function withPreviousCaption(prompt: string, on: boolean): string {
  if (!on || prompt.includes(PREVIOUS_CAPTION)) return prompt;
  return prompt.trim() ? `${prompt}\n\n${PREVIOUS_CAPTION}` : REFINE_PROMPT;
}

export const VERIFY_PRUNE_PROMPT = [
  "Here is an automated draft caption for this image. It may contain invented, misread, or unsupported details:",
  "",
  PREVIOUS_CAPTION,
  "",
  "Audit every claim against the image. Remove any object, action, text, colour, count, clothing detail, " +
    "or background element that is not clearly visible, and remove negative statements about what is absent " +
    "(such as 'no people' or 'no visible buildings'). Fix clearly wrong visible details only where the image " +
    "makes the correction unambiguous. Do not invent new details, do not speculate, and keep accurate parts " +
    "of the caption intact in the same style. Reply with the revised caption only.",
].join("\n");

export interface BuiltInPromptPreset {
  id: string;
  name: string;
  subtitle: string;
  prompt: string;
  /** Default temperature applied at send time when thinking is disabled and the user left temperature blank. */
  nonThinkingTemperature?: number;
}

export const BUILT_IN_PROMPT_PRESETS: readonly BuiltInPromptPreset[] = [
  {
    id: "builtin:verify-prune",
    name: "Verify & Prune",
    subtitle: "audit",
    prompt: VERIFY_PRUNE_PROMPT,
    nonThinkingTemperature: 0,
  },
];

/**
 * Effective temperature sent for an OpenAI-compatible step: keeps any explicit
 * `userTemp` untouched; when blank and the prompt matches a built-in preset with
 * `nonThinkingTemperature` while `disableThinking` is on, supplies that value at
 * send time without mutating stored workflow state (preventing leaks into other
 * presets, dialogs, or thinking-enabled runs).
 */
export function effectiveStepTemperature(
  prompt: string,
  disableThinking: boolean,
  userTemp: number | null,
): number | null {
  if (userTemp !== null) return userTemp;
  if (!disableThinking) return null;
  const preset = BUILT_IN_PROMPT_PRESETS.find((p) => p.prompt === prompt);
  return preset?.nonThinkingTemperature ?? null;
}

/**
 * The detail page's Fix mode prompt (#105): a fixed template around the user's note.
 * The backend fills `{previous_caption}` from the stored caption, which Fix saves first
 * when the draft is dirty, so the model sees what the user sees.
 */
export function buildFixPrompt(note: string): string {
  return [
    "Here is the current caption for this image:",
    "",
    PREVIOUS_CAPTION,
    "",
    "A person checked it against the image and says it needs this correction:",
    "",
    note.trim(),
    "",
    "Rewrite the caption so it fixes this. Keep everything else that is accurate, and " +
      "keep the same format, style and length. Reply with the caption only.",
  ].join("\n");
}

export type CaptionModelOption = { id: string; label: string; group: string };

/**
 * Every model id `GET /captioning/models` currently offers, in picker order.
 *
 * `providers` is passed separately because the Settings page reads it from its own
 * `["providers"]` query; callers holding only the captioning payload pass
 * `data?.openai_compat_models ?? []`.
 *
 * Membership here is **not** a validity predicate — an empty Ollama group only
 * means the daemon is down (the backend swallows the error and returns `[]`), and
 * `providers` may still be resolving. Use `captionBackend` to decide whether a
 * request would be refused; use this list only for informational wording.
 */
export function captionModelOptions(
  data: CaptioningModels | undefined,
  providers: ProviderOut[],
): CaptionModelOption[] {
  const opts: CaptionModelOption[] = [];
  for (const m of data?.local_models ?? []) {
    opts.push({ id: m.id, label: m.name, group: "Local models" });
  }
  for (const m of data?.wd14_models ?? []) {
    opts.push({ id: m.id, label: m.name, group: "Tagger" });
  }
  for (const m of data?.ollama_models ?? []) {
    opts.push({ id: m.id, label: m.name, group: "Ollama" });
  }
  for (const p of providers) {
    opts.push({
      id: `openai_compat:${p.id}`,
      label: p.name,
      group: p.is_remote ? "Cloud providers" : "Local providers",
    });
  }
  return opts;
}

/** The ids of `captionModelOptions`, for membership checks. */
export function captionModelIds(
  data: CaptioningModels | undefined,
  providers: ProviderOut[],
): string[] {
  return captionModelOptions(data, providers).map((o) => o.id);
}

/** The id a run sends for a picked model: an `openai_compat:{provider}` row plus the model
 *  name typed under it, else the picked id as is. */
export function resolveModelId(base: string, providerModelInput: string): string {
  if (base.startsWith("openai_compat:") && providerModelInput) {
    return `${base}:${providerModelInput}`;
  }
  return base;
}

/** A short name for a picked model, for a folded section's summary line. */
export function modelDisplayName(
  id: string,
  providerModelInput: string,
  lists: { localModels: ModelInfo[]; wd14Models: Wd14ModelInfo[]; providers: ProviderOut[]; ollamaModels: OllamaModel[] },
): string {
  if (!id) return "No model";
  const named = lists.localModels.find((m) => m.id === id) ?? lists.wd14Models.find((m) => m.id === id)
    ?? lists.ollamaModels.find((m) => m.id === id);
  if (named) return named.name;
  if (id.startsWith("openai_compat:")) {
    const p = lists.providers.find((x) => id === `openai_compat:${x.id}`);
    const model = providerModelInput || p?.default_model || "";
    return p ? (model ? `${p.name} · ${model}` : p.name) : id;
  }
  if (id.startsWith("ollama:")) return id.slice("ollama:".length);
  return id;
}
