import { useEffect, useRef, useState } from "react";
import type { ModelInfo, OllamaModel, Wd14ModelInfo } from "../../types";
import type { ProviderOut } from "../../api/providers";
import type { StepConfig } from "../../constants/captioningWorkflow";
import { STYLE_LABELS, coerceStyleForModel, modelType } from "../../constants/captionStyles";
import { captionModelIds, resolveModelId, takesPrompt } from "../../constants/captionModels";
import DelimiterControls from "../caption/DelimiterControls";
import ResolutionPicker from "../caption/ResolutionPicker";
import PresetChips from "../caption/PresetChips";
import StepModelPicker, { ModelNote } from "./StepModelPicker";

/** One pipeline step after step 1, in the Captioning page's Pipeline section. */
export default function PipelineStepCard({
  stepNumber, step, localModels, wd14Models, providers, ollamaModels, ollamaImageMaxPx, onChange, onRemove,
}: {
  stepNumber: number;
  step: StepConfig;
  localModels: ModelInfo[];
  wd14Models: Wd14ModelInfo[];
  providers: ProviderOut[];
  ollamaModels: OllamaModel[];
  ollamaImageMaxPx?: number | null;
  onChange: (updated: Partial<StepConfig>) => void;
  onRemove: () => void;
}) {
  const [expanded, setExpanded] = useState(true);
  const [tempDraft, setTempDraft] = useState(step.temperature == null ? "" : String(step.temperature));
  const tempFocusedRef = useRef(false);

  useEffect(() => {
    if (!tempFocusedRef.current) {
      setTempDraft(step.temperature == null ? "" : String(step.temperature));
    }
  }, [step.temperature]);

  const isStepWd14 = step.model.startsWith("wd14:");
  const isStepOAI = step.model.startsWith("openai_compat:");
  const isStepOllama = step.model.startsWith("ollama:");
  const stepModelType = modelType(step.model);
  const stepStyles = isStepWd14 ? [] : (stepModelType ? (STYLE_LABELS[stepModelType] ?? []) : []);
  const stepProvider = isStepOAI ? providers.find((p) => step.model === `openai_compat:${p.id}`) : undefined;
  const stepResolvedModel = isStepOAI ? resolveModelId(step.model, step.providerModelInput) : step.model;
  const stepMaxImagePx = isStepOAI
    ? (stepProvider?.max_image_px ?? null)
    : isStepOllama
      ? (ollamaImageMaxPx ?? null)
      : null;
  const stepCapSourceLabel = isStepOAI
    ? (stepProvider?.name || "this provider")
    : isStepOllama
      ? "Ollama"
      : undefined;

  // `captionModelIds` takes the endpoint payload; the card is handed its four lists
  // already unpacked, so rebuild the shape here rather than take a new prop. An empty
  // `localModels` means that payload has not resolved yet — the static caption registry
  // is never empty — which is this card's stand-in for the page effect's
  // `if (!modelsData) return`, keeping the informational note off the first paint.
  const offeredIds = captionModelIds(
    { local_models: localModels, ollama_models: ollamaModels, wd14_models: wd14Models, openai_compat_models: [] },
    providers,
  );

  return (
    <div className="panel" style={{ background: "var(--surface-2)" }}>
      <div className="panel-h" style={{ padding: "10px 14px" }}>
        <h3 style={{ flex: 1, minWidth: 0, display: "flex" }}>
          <button
            type="button"
            aria-expanded={expanded}
            onClick={() => setExpanded((v) => !v)}
            style={{
              flex: 1,
              minWidth: 0,
              display: "flex",
              alignItems: "center",
              gap: 12,
              background: "none",
              border: 0,
              padding: 0,
              color: "inherit",
              font: "inherit",
              letterSpacing: "inherit",
              textAlign: "left",
              cursor: "pointer",
            }}
          >
            <span>Step {stepNumber}</span>
            <span style={{ flex: 1 }} />
            {step.model && <span className="badge solid mono" style={{ fontSize: 10.5 }}>{step.model.split(":")[0]}</span>}
            <svg
              width="10" height="10" viewBox="0 0 10 10" fill="none" stroke="currentColor" strokeWidth="1.6"
              style={{ flexShrink: 0, opacity: 0.5, transform: expanded ? "rotate(180deg)" : "none", transition: "transform .15s" }}
              aria-hidden="true"
            >
              <path d="M2 3.5l3 3 3-3"/>
            </svg>
          </button>
        </h3>
        <button
          type="button"
          className="icon-btn"
          style={{ color: "var(--bad)" }}
          onClick={onRemove}
          title="Remove step"
          aria-label="Remove step"
        >×</button>
      </div>
      {expanded && (
        <div style={{ padding: "4px 18px" }}>
          <div className="form-row">
            <div className="lbl-col">
              <h4>Model</h4>
            </div>
            <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
              <StepModelPicker
                selectedModel={step.model}
                setSelectedModel={(v) => onChange({ model: v, style: coerceStyleForModel(v, step.style, step.model), customPrompt: "" })}
                providerModelInput={step.providerModelInput}
                setProviderModelInput={(v) => onChange({ providerModelInput: v })}
                localModels={localModels}
                wd14Models={wd14Models}
                providers={providers}
                ollamaModels={ollamaModels}
              />
              <ModelNote
                model={stepResolvedModel}
                listedId={step.model}
                offeredIds={offeredIds}
                modelsLoaded={localModels.length > 0}
              />
            </div>
          </div>

          {isStepWd14 && (
            <div className="form-row">
              <div className="lbl-col"><h4>Threshold</h4></div>
              <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                <input type="range" min={0} max={1} step={0.05} value={step.wd14Threshold} onChange={(e) => onChange({ wd14Threshold: parseFloat(e.target.value) })} style={{ flex: 1 }} />
                <span className="mono" style={{ fontSize: 13, minWidth: 36 }}>{step.wd14Threshold.toFixed(2)}</span>
              </div>
            </div>
          )}

          {stepStyles.length > 0 && (
            <div className="form-row">
              <div className="lbl-col"><h4>Style</h4></div>
              <div className="row-flex">
                {stepStyles.map((s) => (
                  <button key={s} className={`btn sm${step.style === s ? " primary" : ""}`} onClick={() => onChange({ style: s })}>{s}</button>
                ))}
              </div>
            </div>
          )}

          {takesPrompt(step.model) && (
            <div className="form-row">
              <div className="lbl-col">
                <h4>Prompt</h4>
                <p>Used by JoyCaption, Ollama, and OpenAI-compatible models. Use <span className="mono" style={{ fontSize: 11 }}>{"{previous_caption}"}</span> to reference the previous step's output.</p>
              </div>
              <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                <PresetChips
                  current={{ model: step.model, style: step.style, prompt: step.customPrompt }}
                  onLoad={(p) => onChange({ customPrompt: p.prompt, style: coerceStyleForModel(step.model, p.style) })}
                  // Mirrors `PromptPresetManager`: a preset with no model, loaded into a surface
                  // whose preset loader sets the model, hands that surface an id the backend refuses.
                  saveBlockedReason={step.model ? undefined : "Pick a model for this step first"}
                />
                <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12.5, cursor: "pointer" }}>
                  <input
                    type="checkbox"
                    checked={step.usePreviousCaption}
                    onChange={(e) => onChange({ usePreviousCaption: e.target.checked })}
                  />
                  Include previous caption
                </label>
                <textarea
                  className="input"
                  style={{ height: 80 }}
                  value={step.customPrompt}
                  onChange={(e) => onChange({ customPrompt: e.target.value })}
                  placeholder="Optional additional instructions…"
                />
              </div>
            </div>
          )}

          {isStepOAI && (
            <div className="form-row">
              <div className="lbl-col">
                <h4>Sampling &amp; reasoning</h4>
                <p>Leave temperature blank for model default.</p>
              </div>
              <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                  <label style={{ fontSize: 12.5, color: "var(--fg-mute)" }} htmlFor={`step-${step.id}-temp`}>Temperature</label>
                  <input
                    id={`step-${step.id}-temp`}
                    type="number"
                    className="input"
                    style={{ width: 110 }}
                    min={0}
                    max={2}
                    step="any"
                    placeholder="Model default"
                    value={tempDraft}
                    onFocus={() => { tempFocusedRef.current = true; }}
                    onChange={(e) => {
                      const raw = e.target.value;
                      setTempDraft(raw);
                      const trimmed = raw.trim();
                      if (!trimmed) {
                        onChange({ temperature: null });
                        return;
                      }
                      const n = parseFloat(trimmed);
                      if (Number.isFinite(n)) onChange({ temperature: Math.min(2, Math.max(0, n)) });
                    }}
                    onBlur={() => {
                      tempFocusedRef.current = false;
                      const trimmed = tempDraft.trim();
                      if (!trimmed) {
                        setTempDraft("");
                        onChange({ temperature: null });
                        return;
                      }
                      const n = parseFloat(trimmed);
                      if (Number.isFinite(n)) {
                        const clamped = Math.min(2, Math.max(0, n));
                        setTempDraft(String(clamped));
                        onChange({ temperature: clamped });
                      } else {
                        setTempDraft(step.temperature == null ? "" : String(step.temperature));
                      }
                    }}
                  />
                  <span style={{ fontSize: 11.5, color: "var(--fg-dim)" }}>0–2</span>
                </div>
                <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12.5, cursor: "pointer" }}>
                  <input
                    type="checkbox"
                    checked={Boolean(step.disableThinking)}
                    onChange={(e) => onChange({ disableThinking: e.target.checked })}
                  />
                  Disable thinking (skip reasoning blocks when supported)
                </label>
              </div>
            </div>
          )}

          {!isStepWd14 && (
            <div className="form-row">
              <div className="lbl-col">
                <h4>Target resolution</h4>
                <p>Center-crop &amp; resize before inference.</p>
              </div>
              <ResolutionPicker
                targetWidth={step.targetWidth}
                targetHeight={step.targetHeight}
                onChange={(w, h) => onChange({ targetWidth: w, targetHeight: h })}
                maxImagePx={stepMaxImagePx}
                capSourceLabel={stepCapSourceLabel}
              />
            </div>
          )}

          <div className="form-row">
            <div className="lbl-col">
              <h4>Existing captions</h4>
              <p>How to handle images that already have a caption.</p>
            </div>
            <DelimiterControls
              mode={step.delimiterMode}
              delimiterParts={step.delimiterParts}
              onChange={(m, parts) => onChange({ delimiterMode: m, delimiterParts: parts })}
            />
          </div>

          <div className="form-row">
            <div className="lbl-col">
              <h4>Post-processing</h4>
            </div>
            <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
              {([
                { label: "Strip refusal phrases", key: "stripRefusals" as const },
                { label: "Strip thinking blocks", key: "stripThinking" as const },
                { label: "Normalize underscores in prose (word_word → word word)", key: "stripUnderscores" as const },
                { label: "Strip hedging phrases", key: "stripHedges" as const },
                { label: "Merge redundant tags (tag styles only)", key: "dedupeTags" as const },
              ] as { label: string; key: keyof StepConfig }[]).map((opt) => (
                <label key={opt.key} style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12.5, cursor: "pointer" }}>
                  <input
                    type="checkbox"
                    checked={!!step[opt.key]}
                    onChange={(e) => onChange({ [opt.key]: e.target.checked })}
                  />
                  {opt.label}
                </label>
              ))}
            </div>
          </div>

          {stepProvider && !stepProvider.sends_images ? (
            <p style={{ fontSize: 11.5, color: "var(--warn)", margin: "0 0 8px" }}>
              Send images is turned off for “{stepProvider.name}”. Turn on Send images for it in Settings → LLM Providers.
            </p>
          ) : stepProvider?.is_remote && (
            <p style={{ fontSize: 11.5, color: "var(--warn)", margin: "0 0 8px" }}>
              Remote API — images will be sent to {stepProvider.base_url}
            </p>
          )}
        </div>
      )}
    </div>
  );
}
