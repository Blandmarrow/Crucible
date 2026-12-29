import type { CheckChoiceState } from "../../hooks/useCheckChoice";
import ModelPicker from "../providers/ModelPicker";
import LogprobsCheck from "../providers/LogprobsCheck";
import VisionCheck from "../providers/VisionCheck";

/** The caption check's provider select, passed-model buttons, model input, logprobs
 *  check and vision check, driven by `useCheckChoice()`. Used by the Captioning panel
 *  and the gallery dialogs. Renders nothing without an eligible provider; the caller
 *  words that case. */
export default function CheckModelPicker({ choice }: { choice: CheckChoiceState }) {
  const { providers, provider, model, modelInput, verdict, visionVerdict, choose, pickProvider } = choice;
  if (providers.length === 0) return null;
  const readyModels = provider ? provider.models.filter((m) => m.ok && m.vision_ok === true) : [];
  return (
    <>
      <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
        <span style={{ color: "var(--fg-mute)" }}>Provider</span>
        <select className="select" value={provider?.id ?? ""} onChange={(e) => pickProvider(e.target.value)}>
          {providers.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
        </select>
      </label>

      {provider && (
        <>
          <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            <span style={{ color: "var(--fg-mute)" }}>Model</span>
            {readyModels.length > 0 && (
              <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                {readyModels.map((m) => (
                  <button key={m.model} type="button"
                    className={`btn sm${m.model === model ? " primary" : ""}`}
                    onClick={() => choose({ providerId: provider.id, model: m.model })}
                    title={
                      m.measured
                        ? provider.side > 768
                          ? `Recommended (measured at 768 px; sending ${provider.side} px)`
                          : "Recommended and verified settings"
                        : "Passed the logprobs and vision checks"
                    }>
                    {m.model}{m.measured ? " · recommended" : ""}
                  </button>
                ))}
              </div>
            )}
            <ModelPicker key={provider.id} providerId={provider.id} value={modelInput}
              onChange={(v) => choose({ providerId: provider.id, model: v })} />
          </div>
          {model && (
            <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
              <LogprobsCheck key={`lp:${provider.id}:${model}`} providerId={provider.id} model={model} verdict={verdict} compact />
              <VisionCheck
                key={`vis:${provider.id}:${model}`}
                providerId={provider.id}
                model={model}
                verdict={visionVerdict}
                maxImagePx={provider.max_image_px}
                compact
              />
            </div>
          )}
          {verdict?.measured && (
            <p style={{ margin: 0, color: "var(--good)" }}>
              {provider.side > 768
                ? `Recommended settings: thinking off. Measured at 768 px; sending ${provider.side} px.`
                : `Recommended settings: thinking off, images at ${provider.side} px.`}
            </p>
          )}
          {provider.warning && <p style={{ margin: 0, color: "var(--warn)" }}>{provider.warning}</p>}
        </>
      )}
    </>
  );
}
