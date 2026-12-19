import type { CheckChoiceState } from "../../hooks/useCheckChoice";
import ModelPicker from "../providers/ModelPicker";
import LogprobsCheck from "../providers/LogprobsCheck";
import CopySwap from "../common/CopySwap";
import { useCopyMode } from "../../utils/copyReview";

/** The caption check's provider select, passed-model buttons, model input and logprobs
 *  check, driven by `useCheckChoice()`. Used by the Captioning panel and the gallery
 *  dialog. Renders nothing without an eligible provider; the caller words that case. */
export default function CheckModelPicker({ choice }: { choice: CheckChoiceState }) {
  const copyMode = useCopyMode();
  const { providers, provider, model, modelInput, verdict, choose, pickProvider } = choice;
  if (providers.length === 0) return null;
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
            {provider.models.some((m) => m.ok) && (
              <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                {provider.models.filter((m) => m.ok).map((m) => (
                  <button key={m.model} type="button"
                    className={`btn sm${m.model === model ? " primary" : ""}`}
                    onClick={() => choose({ providerId: provider.id, model: m.model })}
                    title={
                      m.measured
                        ? (copyMode === "before" ? "The configuration Crucible measured and recommends" : "Recommended and verified settings")
                        : "Passed the logprobs check"
                    }>
                    {m.model}{m.measured ? (copyMode === "before" ? " · measured" : " · recommended") : ""}
                  </button>
                ))}
              </div>
            )}
            <ModelPicker key={provider.id} providerId={provider.id} value={modelInput}
              onChange={(v) => choose({ providerId: provider.id, model: v })} />
          </div>
          {model && <LogprobsCheck key={`${provider.id}:${model}`} providerId={provider.id} model={model} verdict={verdict} compact />}
          {verdict?.measured && (
            <p style={{ margin: 0, color: "var(--good)" }}>
              <CopySwap
                before={`The measured configuration: thinking off, images at ${provider.side} px.`}
                after={`Recommended settings: thinking off, images at ${provider.side} px.`}
              />
            </p>
          )}
          {provider.warning && <p style={{ margin: 0, color: "var(--warn)" }}>{provider.warning}</p>}
        </>
      )}
    </>
  );
}
