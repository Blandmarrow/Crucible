import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { captioningApi, type CheckModel, type CheckOptions, type CheckProvider } from "../api/captioning";
import { CAPTION_CHECK_CHOICE_KEY } from "../constants/storage";
import { loadPersisted, savePersisted } from "../utils/persistentState";

export interface CheckChoice { providerId: string; model: string }

/** The model a provider starts on: a passed, measured one, else any passed one, else its
 *  default model. `models` comes sorted that way from the server. */
export function startModel(p: CheckProvider): string {
  return p.models.find((m) => m.ok)?.model ?? p.default_model;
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
  /** A provider and model are chosen and the model passed the logprobs check. */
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

  const [choice, setChoice] = useState<CheckChoice>(() => {
    const saved = loadPersisted<CheckChoice>(CAPTION_CHECK_CHOICE_KEY, { providerId: "", model: "" });
    // A hand-edited entry of the wrong shape starts over rather than throwing on `.trim()`.
    return typeof saved.providerId === "string" && typeof saved.model === "string"
      ? saved : { providerId: "", model: "" };
  });
  // A remembered provider that no longer sends images (or is gone) falls to the first
  // one, on its starting model.
  const rememberedProvider = providers.find((p) => p.id === choice.providerId);
  const provider = rememberedProvider ?? providers[0];
  const modelInput = rememberedProvider ? choice.model : provider ? startModel(provider) : "";
  const choose = (next: CheckChoice) => {
    setChoice(next);
    savePersisted(CAPTION_CHECK_CHOICE_KEY, next);
  };
  const pickProvider = (id: string) => {
    const p = providers.find((x) => x.id === id);
    if (p) choose({ providerId: p.id, model: startModel(p) });
  };

  const model = modelInput.trim();
  const verdict = provider?.models.find((m) => m.model === model);
  const ready = !!provider && !!model && verdict?.ok === true;
  return {
    options, providers, provider, modelInput, model, verdict, ready,
    remembered: !!rememberedProvider && !!choice.model, choose, pickProvider,
  };
}
