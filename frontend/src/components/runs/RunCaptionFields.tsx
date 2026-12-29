import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import toast from "react-hot-toast";
import { captioningApi } from "../../api/captioning";
import { providersApi } from "../../api/providers";
import { settingsApi } from "../../api/settings";
import { appDataApi } from "../../api/appData";
import { captionBackend, captionModelOptions, takesPrompt, withPreviousCaption } from "../../constants/captionModels";
import { STYLE_LABELS, coerceStyleForModel, modelType } from "../../constants/captionStyles";
import { CAPTIONING_WORKFLOW_DEFAULTS } from "../../constants/captioningWorkflow";
import { captionModelId, type CaptionForm } from "./runForms";
import { FLAG_OPTIONS } from "../../constants/flags";
import { usePromptPresets } from "../../hooks/usePromptPresets";
import DelimiterControls from "../caption/DelimiterControls";
import ResolutionPicker from "../caption/ResolutionPicker";
import ModelPicker from "../providers/ModelPicker";

const OPTION_ROWS: { key: keyof CaptionForm; label: string }[] = [
  { key: "stripRefusals", label: "Strip refusal phrases & identity guesses" },
  { key: "stripThinking", label: "Strip thinking blocks (<think>…</think> and reasoning preambles)" },
  { key: "stripUnderscores", label: "Normalize underscores in prose (word_word → word word)" },
  { key: "stripHedges", label: "Strip hedging phrases (\"It appears to be…\" → \"…\")" },
  { key: "dedupeTags", label: "Merge redundant tags (drop \"tail\" when \"long tail\" present; tag styles only)" },
  { key: "saveBackup", label: "Save backup of previous caption to .txt.bak" },
  { key: "renameOnCaption", label: "Rename files using subfolder name and increment" },
];

/** The caption stage's settings on the Runs page: the Captioning page's fields, minus
 *  scope (the run captions only its own images) and the pipeline steps. */
export default function RunCaptionFields({ value, onChange }: { value: CaptionForm; onChange: (v: CaptionForm) => void }) {
  const set = <K extends keyof CaptionForm>(k: K, v: CaptionForm[K]) => onChange({ ...value, [k]: v });
  const [filling, setFilling] = useState(false);

  const { data: modelsData } = useQuery({ queryKey: ["captioning-models"], queryFn: captioningApi.models });
  const { data: providers = [] } = useQuery({ queryKey: ["providers"], queryFn: providersApi.list, staleTime: 30_000 });
  const { data: thresholds } = useQuery({
    queryKey: ["settings", "thresholds"],
    queryFn: settingsApi.getThresholds,
    staleTime: 60_000,
  });
  const { presets, emptyMessage: presetsEmptyMessage } = usePromptPresets();

  const options = useMemo(() => captionModelOptions(modelsData, providers), [modelsData, providers]);
  const groups = useMemo(() => {
    const out = new Map<string, typeof options>();
    for (const o of options) out.set(o.group, [...(out.get(o.group) ?? []), o]);
    return [...out.entries()];
  }, [options]);

  const isWd14 = value.base.startsWith("wd14:");
  const isOllama = value.base.startsWith("ollama:");
  const selectedProvider = value.base.startsWith("openai_compat:")
    ? providers.find((p) => value.base === `openai_compat:${p.id}`)
    : undefined;
  const maxImagePx = value.base.startsWith("openai_compat:")
    ? (selectedProvider?.max_image_px ?? null)
    : isOllama
      ? (thresholds?.ollama_image_max_px ?? null)
      : null;
  const capSourceLabel = value.base.startsWith("openai_compat:")
    ? (selectedProvider?.name || "this provider")
    : isOllama
      ? "Ollama"
      : undefined;
  const type = modelType(captionModelId(value));
  const styles = isWd14 ? [] : (type ? (STYLE_LABELS[type] ?? []) : []);

  function chooseModel(base: string) {
    const p = providers.find((pr) => base === `openai_compat:${pr.id}`);
    onChange({
      ...value,
      base,
      providerModel: p?.default_model ?? "",
      style: coerceStyleForModel(base, value.style, value.base),
    });
  }

  async function fillFromCaptioningPage() {
    setFilling(true);
    try {
      const saved = await appDataApi.getCaptioningWorkflow();
      if (!saved) {
        toast("The Captioning page has nothing saved yet");
        return;
      }
      const w = { ...CAPTIONING_WORKFLOW_DEFAULTS, ...saved };
      // Model, prompt and post-processing only. The page's scope (uncaptioned / all) does
      // not apply to a run, which captions its own images, so `overwrite` stays as it is.
      onChange({
        ...value,
        base: w.selectedModel,
        providerModel: w.providerModelInput,
        style: coerceStyleForModel(w.selectedModel, w.style),
        // The page's step-1 "Include current caption" is a toggle there but has no field
        // here, so it is baked into the prompt the way the page itself sends it.
        customPrompt: withPreviousCaption(
          w.customPrompt,
          w.usePreviousCaption && takesPrompt(w.selectedModel),
        ),
        wd14Threshold: w.wd14Threshold,
        targetWidth: w.targetWidth,
        targetHeight: w.targetHeight,
        delimiterMode: w.delimiterMode,
        delimiterParts: w.delimiterParts,
        stripRefusals: w.stripRefusals,
        stripThinking: w.stripThinking,
        stripUnderscores: w.stripUnderscores,
        stripHedges: w.stripHedges,
        dedupeTags: w.dedupeTags,
        saveBackup: w.saveBackup,
        renameOnCaption: w.renameOnCaption,
        temperature: w.temperature == null ? "" : String(w.temperature),
        disableThinking: Boolean(w.disableThinking),
      });
      toast.success("Filled from the Captioning page");
    } catch {
      toast.error("Could not read the Captioning page's settings");
    } finally {
      setFilling(false);
    }
  }

  const model = captionModelId(value);
  return (
    <>
      <div className="form-row">
        <div className="lbl-col">
          <h4>Caption model</h4>
          <p>Only this run's own images are captioned.</p>
        </div>
        <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
          <button className="btn ghost sm" style={{ alignSelf: "flex-start" }} disabled={filling} onClick={fillFromCaptioningPage}>
            Fill from the Captioning page
          </button>
          <select className="select" value={value.base} onChange={(e) => chooseModel(e.target.value)}>
            <option value="">— choose a model —</option>
            {groups.map(([group, opts]) => (
              <optgroup key={group} label={group}>
                {opts.map((o) => {
                  const prov = o.id.startsWith("openai_compat:")
                    ? providers.find((p) => o.id === `openai_compat:${p.id}`)
                    : undefined;
                  const disabled = Boolean(prov && !prov.sends_images);
                  return (
                    <option key={o.id} value={o.id} disabled={disabled}>
                      {o.label}{disabled ? " (Send images off)" : ""}
                    </option>
                  );
                })}
              </optgroup>
            ))}
            {value.base && !options.some((o) => o.id === value.base) && <option value={value.base}>{value.base}</option>}
          </select>
          {selectedProvider && (
            <ModelPicker
              key={selectedProvider.id}
              value={value.providerModel}
              onChange={(v) => set("providerModel", v)}
              providerId={selectedProvider.id}
              baseUrl={selectedProvider.base_url}
              placeholder={`Model name (default: ${selectedProvider.default_model || "none"})`}
            />
          )}
          {selectedProvider && !selectedProvider.sends_images && (
            <span data-testid="run-caption-send-images-warning" style={{ color: "var(--bad)", fontSize: 11.5 }}>
              “{selectedProvider.name}” has Send images turned off and cannot be used for captioning. Turn on Send images for it in Settings → LLM Providers.
            </span>
          )}
          {model && captionBackend(model) === null && (
            <span style={{ color: "var(--bad)", fontSize: 11.5 }}>“{model}” is not a captioning model.</span>
          )}
        </div>
      </div>

      {isWd14 && (
        <div className="form-row">
          <div className="lbl-col"><h4>Tag threshold</h4><p>Minimum confidence (0–1) for a tag to be included.</p></div>
          <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
            <input type="range" min={0} max={1} step={0.05} value={value.wd14Threshold}
              onChange={(e) => set("wd14Threshold", parseFloat(e.target.value))} style={{ flex: 1 }} />
            <span className="mono" style={{ fontSize: 13, minWidth: 36 }}>{value.wd14Threshold.toFixed(2)}</span>
          </div>
        </div>
      )}

      {styles.length > 0 && (
        <div className="form-row">
          <div className="lbl-col"><h4>Style</h4><p>Output format for the generated caption.</p></div>
          <div className="row-flex" style={{ flexWrap: "wrap" }}>
            {styles.map((s) => (
              <button key={s} className={`btn sm${value.style === s ? " primary" : ""}`} onClick={() => set("style", s)}>{s}</button>
            ))}
          </div>
        </div>
      )}

      {takesPrompt(model) && (
        <div className="form-row">
          <div className="lbl-col"><h4>Prompt</h4><p>Instructions for the model. Used by JoyCaption, Ollama, and OpenAI-compatible models.</p></div>
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            <textarea className="input" style={{ height: 90 }} value={value.customPrompt}
              onChange={(e) => set("customPrompt", e.target.value)} placeholder="Leave blank to use the style preset prompt…" />
            {presets.length === 0 ? (
              <span style={{ fontSize: 12, color: "var(--fg-dim)" }}>{presetsEmptyMessage}</span>
            ) : (
              <div className="row-flex" style={{ flexWrap: "wrap", gap: 6 }}>
                <span style={{ fontSize: 12, color: "var(--fg-mute)" }}>Presets:</span>
                {presets.map((p) => (
                  <button key={p.id} className="btn ghost sm" title={p.prompt}
                    onClick={() => onChange({ ...value, customPrompt: p.prompt, style: coerceStyleForModel(model, p.style) })}>
                    {p.name}
                  </button>
                ))}
              </div>
            )}
          </div>
        </div>
      )}

      {value.base.startsWith("openai_compat:") && (
        <div className="form-row">
          <div className="lbl-col">
            <h4>Sampling &amp; reasoning</h4>
            <p>Optional provider overrides. Leave temperature blank to use the model default.</p>
          </div>
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <label style={{ fontSize: 12.5, color: "var(--fg-mute)" }} htmlFor="run-caption-temperature">Temperature</label>
              <input
                id="run-caption-temperature"
                type="number"
                className="input"
                style={{ width: 110 }}
                min={0}
                max={2}
                step={0.1}
                placeholder="Model default"
                value={value.temperature}
                onChange={(e) => set("temperature", e.target.value)}
              />
              <span style={{ fontSize: 11.5, color: "var(--fg-dim)" }}>0–2</span>
            </div>
            <label className="row-flex" style={{ gap: 8 }}>
              <input
                type="checkbox"
                className="checkbox"
                checked={value.disableThinking}
                onChange={(e) => set("disableThinking", e.target.checked)}
              />
              <span style={{ fontSize: 12.5 }}>Disable thinking (skip reasoning blocks when supported)</span>
            </label>
          </div>
        </div>
      )}

      {!isWd14 && (
        <div className="form-row">
          <div className="lbl-col"><h4>Target resolution</h4><p>Center-crop &amp; resize before inference.</p></div>
          <ResolutionPicker
            targetWidth={value.targetWidth}
            targetHeight={value.targetHeight}
            onChange={(w, h) => onChange({ ...value, targetWidth: w, targetHeight: h })}
            maxImagePx={maxImagePx}
            capSourceLabel={capSourceLabel}
          />
        </div>
      )}

      <div className="form-row">
        <div className="lbl-col"><h4>Existing captions</h4><p>The run's images already hold their prompt as a caption.</p></div>
        <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
          <label className="row-flex" style={{ gap: 8 }}>
            <input type="checkbox" className="checkbox" checked={value.overwrite} onChange={(e) => set("overwrite", e.target.checked)} />
            <span style={{ fontSize: 12.5 }}>Caption images that already have a caption</span>
          </label>
          <DelimiterControls mode={value.delimiterMode} delimiterParts={value.delimiterParts}
            onChange={(m, parts) => onChange({ ...value, delimiterMode: m, delimiterParts: parts })} />
        </div>
      </div>

      <div className="form-row">
        <div className="lbl-col"><h4>Quality filters</h4><p>Skip images below quality criteria.</p></div>
        <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <label style={{ fontSize: 12.5, color: "var(--fg-mute)" }}>Min aesthetic score</label>
            <input type="number" className="input" style={{ width: 80 }} placeholder="None" min={0} max={10} step={0.5}
              value={value.minAesthetic} onChange={(e) => set("minAesthetic", e.target.value)} />
          </div>
          <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
            {FLAG_OPTIONS.map((opt) => (
              <label key={opt.key} className="row-flex" style={{ gap: 6, fontSize: 12.5 }}>
                <input type="checkbox" className="checkbox" checked={value.excludeFlags.includes(opt.key)}
                  onChange={(e) => set("excludeFlags", e.target.checked
                    ? [...value.excludeFlags, opt.key]
                    : value.excludeFlags.filter((k) => k !== opt.key))} />
                <span>Skip {opt.label.toLowerCase()}</span>
              </label>
            ))}
          </div>
        </div>
      </div>

      <div className="form-row">
        <div className="lbl-col"><h4>Options</h4><p>Post-processing applied to each caption.</p></div>
        <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
          {OPTION_ROWS.map((o) => (
            <label key={o.key} className="row-flex" style={{ gap: 8 }}>
              <input type="checkbox" className="checkbox" checked={value[o.key] as boolean}
                onChange={(e) => set(o.key, e.target.checked as CaptionForm[typeof o.key])} />
              <span style={{ fontSize: 12.5 }}>{o.label}</span>
            </label>
          ))}
        </div>
      </div>
    </>
  );
}
