import type { ModelInfo, OllamaModel, Wd14ModelInfo } from "../../types";
import type { ProviderOut } from "../../api/providers";
import ModelPicker from "../providers/ModelPicker";
import { captionBackend } from "../../constants/captionModels";
import { isSelfActivationKey } from "../../utils/keyboard";

/**
 * The note under a model picker, or nothing. Two predicates, deliberately distinct
 * (see `constants/captionModels.ts`):
 *
 *  - `captionBackend(model) === null` — the backend validator *will* 422 this id,
 *    so Run is blocked and the note says so.
 *  - the id is not among the models we were offered — which is just as likely to
 *    mean Ollama is down or a provider query is still resolving as it is to mean
 *    the model is gone, so this is informational only and never blocks.
 */
export function ModelNote({ model, listedId, offeredIds, modelsLoaded }: {
  model: string;
  listedId: string;
  offeredIds: string[];
  modelsLoaded: boolean;
}) {
  if (model && captionBackend(model) === null) {
    return (
      <span style={{ color: "var(--bad)", fontSize: 11.5 }}>
        “{model}” is not a captioning model — captioning cannot run while it is selected.
      </span>
    );
  }
  if (modelsLoaded && listedId && !offeredIds.includes(listedId)) {
    return (
      <span style={{ color: "var(--warn)", fontSize: 11.5 }}>
        “{listedId}” is not in the current model list — the service may be offline, or the model may have been removed.
      </span>
    );
  }
  return null;
}

const GROUP_LABEL = { fontSize: 10.5, color: "var(--fg-dim)", letterSpacing: ".04em", textTransform: "uppercase", padding: "6px 0 2px", marginTop: 2 } as const;

export default function StepModelPicker({
  selectedModel, setSelectedModel,
  providerModelInput, setProviderModelInput,
  localModels, wd14Models, providers, ollamaModels,
  label,
}: {
  selectedModel: string;
  setSelectedModel: (v: string) => void;
  providerModelInput: string;
  setProviderModelInput: (v: string) => void;
  localModels: ModelInfo[];
  wd14Models: Wd14ModelInfo[];
  providers: ProviderOut[];
  ollamaModels: OllamaModel[];
  label?: string;
}) {
  const localProviders = providers.filter((p) => !p.is_remote);
  const cloudProviders = providers.filter((p) => p.is_remote);
  const renderProvider = (p: ProviderOut) => {
    const baseId = `openai_compat:${p.id}`;
    const isSelected = selectedModel.startsWith(baseId);
    const blocked = !p.sends_images;
    const selectProvider = () => {
      if (blocked) return;
      setSelectedModel(baseId);
      setProviderModelInput(p.default_model);
    };
    return (
      <div key={p.id} style={{ display: "flex", flexDirection: "column", gap: 4 }}>
        <div
          className={`model-row${isSelected ? " sel" : ""}${blocked ? " dimmed" : ""}`}
          role="button"
          aria-pressed={isSelected}
          aria-disabled={blocked ? "true" : undefined}
          tabIndex={0}
          title={blocked ? "Send images is off for this provider. Enable it in Settings → LLM Providers." : undefined}
          style={blocked ? { opacity: 0.55, cursor: "not-allowed" } : undefined}
          onClick={selectProvider}
          onKeyDown={(e) => { if (isSelfActivationKey(e)) { e.preventDefault(); selectProvider(); } }}
        >
          <div className="ind" />
          <div style={{ flex: 1, minWidth: 0 }}>
            <div className="mr-name" style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
              <span>{p.name}</span>
              {blocked && (
                <span className="badge" style={{ fontSize: 10, color: "var(--warn)" }}>
                  Send images off — enable in Settings
                </span>
              )}
            </div>
            <div className="mr-desc">{p.base_url}</div>
          </div>
        </div>
        {isSelected && (
          <div style={{ marginLeft: 12 }} onClick={(e) => e.stopPropagation()}>
            <ModelPicker
              value={providerModelInput}
              onChange={setProviderModelInput}
              providerId={p.id}
              baseUrl={p.base_url}
              placeholder={`Model name (default: ${p.default_model || "none"})`}
            />
          </div>
        )}
      </div>
    );
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
      {label && <div style={{ ...GROUP_LABEL, padding: "0 0 2px", marginTop: 0 }}>{label}</div>}

      {localModels.map((m) => {
        const isSelected = selectedModel === m.id;
        const select = () => { setSelectedModel(m.id); setProviderModelInput(""); };
        return (
          <div
            key={m.id}
            className={`model-row${isSelected ? " sel" : ""}`}
            role="button"
            aria-pressed={isSelected}
            tabIndex={0}
            onClick={select}
            onKeyDown={(e) => { if (isSelfActivationKey(e)) { e.preventDefault(); select(); } }}
          >
            <div className="ind" />
            <div style={{ flex: 1, minWidth: 0 }}>
              <div className="mr-name">{m.name}</div>
              <div className="mr-desc">{m.description}</div>
            </div>
            <span className="mr-vram">{m.vram_mb ? `${(m.vram_mb / 1024).toFixed(1)} GB` : "—"}</span>
          </div>
        );
      })}

      <div style={GROUP_LABEL}>Tagger</div>
      {wd14Models.map((m) => {
        const isSelected = selectedModel === m.id;
        const select = () => { setSelectedModel(m.id); setProviderModelInput(""); };
        return (
          <div
            key={m.id}
            className={`model-row${isSelected ? " sel" : ""}`}
            role="button"
            aria-pressed={isSelected}
            tabIndex={0}
            onClick={select}
            onKeyDown={(e) => { if (isSelfActivationKey(e)) { e.preventDefault(); select(); } }}
          >
            <div className="ind" />
            <div style={{ flex: 1, minWidth: 0 }}>
              <div className="mr-name">{m.name}</div>
              <div className="mr-desc">{m.description}</div>
            </div>
            <span className="mr-vram">{(m.ram_mb / 1024).toFixed(1)} GB</span>
          </div>
        );
      })}

      <div style={GROUP_LABEL}>Local Providers</div>
      <div style={{ display: "flex", gap: 8 }}>
        <select
          className="select"
          style={{ flex: 1 }}
          value={ollamaModels.some((m) => m.id === selectedModel) ? selectedModel : ""}
          onChange={(e) => {
            if (e.target.value) { setSelectedModel(e.target.value); setProviderModelInput(""); }
          }}
        >
          <option value="">Ollama — select —</option>
          {ollamaModels.map((m) => (
            <option key={m.id} value={m.id}>
              {m.name}{m.size_mb > 0 ? ` (${(m.size_mb / 1024).toFixed(1)} GB)` : ""}
            </option>
          ))}
        </select>
        <input
          className="input"
          placeholder="or type name…"
          value={selectedModel.startsWith("ollama:") && !ollamaModels.some((m) => m.id === selectedModel) ? selectedModel.replace("ollama:", "") : ""}
          onChange={(e) => {
            setSelectedModel(e.target.value ? `ollama:${e.target.value}` : "");
            setProviderModelInput("");
          }}
          style={{ width: 130 }}
        />
      </div>
      {localProviders.map(renderProvider)}
      {cloudProviders.length > 0 && (
        <>
          <div style={GROUP_LABEL}>Cloud Providers</div>
          {cloudProviders.map(renderProvider)}
        </>
      )}
    </div>
  );
}
