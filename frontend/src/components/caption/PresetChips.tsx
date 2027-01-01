import { useState } from "react";
import toast from "react-hot-toast";
import type { PromptPreset } from "../../api/appData";
import { BUILT_IN_PROMPT_PRESETS, type BuiltInPromptPreset } from "../../constants/captionModels";
import { usePromptPresets } from "../../hooks/usePromptPresets";

/** Saved caption prompt presets as a row of chips, placed directly above the prompt they
 *  fill (the user's ruling of 2026-12-09: never folded away). Built-in read-only presets
 *  sit beside user-saved chips without a delete button. Used by the Captioning page's
 *  step 1 and by each pipeline step card. */
export default function PresetChips({ current, onLoad, onLoadBuiltIn, saveBlockedReason }: {
  current: { model: string; style: string; prompt: string };
  onLoad: (p: PromptPreset) => void;
  onLoadBuiltIn?: (p: BuiltInPromptPreset) => void;
  /** Set when there is nothing worth saving yet (a step with no model). */
  saveBlockedReason?: string;
}) {
  const { presets, emptyMessage, save, remove } = usePromptPresets();
  const [saving, setSaving] = useState(false);
  const [name, setName] = useState("");

  async function handleSave() {
    if (!name.trim() || saveBlockedReason) return;
    if (!(await save({ name: name.trim(), model: current.model, style: current.style, prompt: current.prompt }))) return;
    setName("");
    setSaving(false);
    toast.success("Preset saved");
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
      <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
        <span style={{ fontSize: 12, color: "var(--fg-mute)", marginRight: 4 }}>Presets</span>
        {BUILT_IN_PROMPT_PRESETS.map((p) => {
          const on = current.prompt === p.prompt;
          return (
            <span key={p.id} className={`chip${on ? " on" : ""}`}>
              <button
                type="button"
                aria-pressed={on}
                title="Built-in preset"
                onClick={() => {
                  if (onLoadBuiltIn) onLoadBuiltIn(p);
                  else onLoad({ id: p.id, name: p.name, model: current.model, style: current.style, prompt: p.prompt });
                  toast.success(`Loaded "${p.name}"`);
                }}
                className="chip-load"
              >
                {p.name} <span className="chip-sub">· {p.subtitle}</span>
              </button>
            </span>
          );
        })}
        {presets.length === 0 && (
          <span style={{ fontSize: 12, color: "var(--fg-dim)" }}>{emptyMessage}</span>
        )}
        {presets.map((p) => {
          const on = p.prompt === current.prompt && p.style === current.style;
          return (
            <span key={p.id} className={`chip${on ? " on" : ""}`} style={{ paddingRight: 6 }}>
              <button
                type="button"
                aria-pressed={on}
                onClick={() => { onLoad(p); toast.success(`Loaded "${p.name}"`); }}
                className="chip-load"
              >
                {p.name} <span className="chip-sub">· {p.style}</span>
              </button>
              <button type="button" className="chip-x" onClick={() => remove(p.id)} title="Delete preset" aria-label="Delete preset">
                ×
              </button>
            </span>
          );
        })}
        {!saving && (
          <button
            type="button"
            className="btn ghost sm"
            style={{ marginLeft: "auto" }}
            disabled={!!saveBlockedReason}
            title={saveBlockedReason}
            onClick={() => { setName(""); setSaving(true); }}
          >
            + Save current as preset
          </button>
        )}
      </div>
      {saving && (
        <div style={{ display: "flex", gap: 6 }}>
          <input
            className="input"
            placeholder="Preset name…"
            value={name}
            onChange={(e) => setName(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter") handleSave(); if (e.key === "Escape") setSaving(false); }}
            autoFocus
            style={{ flex: 1 }}
          />
          <button type="button" className="btn sm primary" disabled={!name.trim()} onClick={handleSave}>OK</button>
          <button type="button" className="btn sm ghost" onClick={() => setSaving(false)}>Cancel</button>
        </div>
      )}
    </div>
  );
}
