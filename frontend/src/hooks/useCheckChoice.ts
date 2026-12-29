import { useEffect, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { captioningApi, type CheckModel, type CheckOptions, type CheckProvider } from "../api/captioning";
import type { VisionProbe } from "../api/providers";
import { CAPTION_CHECK_CHOICE_KEY } from "../constants/storage";
import { loadPersisted, savePersisted } from "../utils/persistentState";

export interface CheckChoice { providerId: string; model: string }

/** The model a provider starts on: a passed (both logprobs & vision), measured one,
 *  else any fully passed one, else a logprobs-passed one, else its default model.
 *  `models` comes sorted that way from the server. */
export function startModel(p: CheckProvider): string {
  return (
    p.models.find((m) => m.ok && m.vision_ok === true)?.model
    ?? p.models.find((m) => m.ok)?.model
    ?? p.default_model
  );
}

/** Consistent wording for which check(s) still need to pass before running. */
export function missingChecksMessage(
  choice: Pick<CheckChoiceState, "logprobsOk" | "visionOk">,
  form: "run" | "banner",
): string {
  if (form === "banner") {
    if (!choice.logprobsOk && !choice.visionOk) {
      return "This model has not passed the logprobs and vision checks. Press Change to run them.";
    }
    if (!choice.logprobsOk) {
      return "This model has not passed the logprobs check. Press Change to run it.";
    }
    return "This model has not passed the vision check. Press Change to run it.";
  }
  if (!choice.logprobsOk && !choice.visionOk) {
    return "Run Check logprobs and Check vision for this model first.";
  }
  if (!choice.logprobsOk) {
    return "Run Check logprobs for this model first.";
  }
  return "Run Check vision for this model first.";
}

/** Fired on `window` when one instance saves a pick, so the others load it. */
const CHOICE_EVENT = "crucible:caption-check-choice";

function loadChoice(): CheckChoice {
  const saved = loadPersisted<CheckChoice>(CAPTION_CHECK_CHOICE_KEY, { providerId: "", model: "" });
  // A hand-edited entry of the wrong shape starts over rather than throwing on `.trim()`.
  return typeof saved.providerId === "string" && typeof saved.model === "string"
    ? saved : { providerId: "", model: "" };
}

export interface CheckChoiceState {
  /** `undefined` until the options load. */
  options: CheckOptions | undefined;
  providers: CheckProvider[];
  /** The remembered provider, else the first eligible one. */
  provider: CheckProvider | undefined;
  /** The model as typed (untrimmed), for the picker's input. */
  modelInput: string;
  model: string;
  verdict: CheckModel | undefined;
  visionVerdict: VisionProbe | undefined;
  logprobsOk: boolean;
  visionOk: boolean;
  /** A provider and model are chosen and the model passed both logprobs and vision checks. */
  ready: boolean;
  /** True when a choice was saved in this browser and still names an eligible provider. */
  remembered: boolean;
  choose: (next: CheckChoice) => void;
  pickProvider: (id: string) => void;
}

/** The caption check's provider and model, remembered per browser under
 *  `CAPTION_CHECK_CHOICE_KEY` and checked against the live options before use. Shared by
 *  the Captioning panel, the gallery dialog and the detail page's button. */
export function useCheckChoice(): CheckChoiceState {
  const { data: options } = useQuery({
    queryKey: ["caption-check-options"],
    queryFn: captioningApi.checkOptions,
  });
  const providers = useMemo(() => options?.providers ?? [], [options]);

  const [choice, setChoice] = useState<CheckChoice>(loadChoice);
  // Several instances live at once (the panel, the dialog, the detail page's button, maybe
  // in two panes), so each follows a pick made by another: a same-tab event, and `storage`
  // for another tab. Without it a button would keep sending images to the provider the user
  // just moved away from.
  useEffect(() => {
    const reload = () => setChoice(loadChoice());
    const onStorage = (e: StorageEvent) => { if (e.key === null || e.key.endsWith(CAPTION_CHECK_CHOICE_KEY)) reload(); };
    window.addEventListener(CHOICE_EVENT, reload);
    window.addEventListener("storage", onStorage);
    return () => {
      window.removeEventListener(CHOICE_EVENT, reload);
      window.removeEventListener("storage", onStorage);
    };
  }, []);
  // A remembered provider that no longer sends images (or is gone) falls to the first
  // one, on its starting model.
  const rememberedProvider = providers.find((p) => p.id === choice.providerId);
  const provider = rememberedProvider ?? providers[0];
  const modelInput = rememberedProvider ? choice.model : provider ? startModel(provider) : "";
  const choose = (next: CheckChoice) => {
    setChoice(next);
    savePersisted(CAPTION_CHECK_CHOICE_KEY, next);
    window.dispatchEvent(new Event(CHOICE_EVENT));
  };
  const pickProvider = (id: string) => {
    const p = providers.find((x) => x.id === id);
    if (p) choose({ providerId: p.id, model: startModel(p) });
  };

  const model = modelInput.trim();
  const verdict = provider?.models.find((m) => m.model === model);
  const visionVerdict = model ? provider?.vision_probe?.[model] : undefined;
  const logprobsOk = verdict?.ok === true;
  const visionOk = visionVerdict?.ok === true || verdict?.vision_ok === true;
  const ready = !!provider && !!model && logprobsOk && visionOk;
  return {
    options, providers, provider, modelInput, model, verdict, visionVerdict, logprobsOk, visionOk, ready,
    remembered: !!rememberedProvider && !!choice.model, choose, pickProvider,
  };
}
