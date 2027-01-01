import { useEffect, useRef, useState } from "react";

/** OpenAI-compatible sampling & reasoning overrides (temperature + disable thinking),
 *  shared by CaptioningPage (Step 1) and PipelineStepCard (Steps 2+). Keeps an
 *  uncommitted text draft while focused so decimals like "0.05" or "1.05" can be
 *  typed without numeric round-tripping clobbering the cursor. */
export default function SamplingReasoningFields({
  inputId,
  temperature,
  onTemperatureChange,
  disableThinking,
  onDisableThinkingChange,
  disableThinkingLabel,
  placeholder = "Model default",
  checkboxClassName,
  gap = 8,
}: {
  inputId: string;
  temperature: number | null;
  onTemperatureChange: (v: number | null) => void;
  disableThinking: boolean;
  onDisableThinkingChange: (v: boolean) => void;
  disableThinkingLabel: string;
  placeholder?: string;
  checkboxClassName?: string;
  gap?: number;
}) {
  const [tempDraft, setTempDraft] = useState(temperature == null ? "" : String(temperature));
  const tempFocusedRef = useRef(false);

  useEffect(() => {
    if (!tempFocusedRef.current) {
      setTempDraft(temperature == null ? "" : String(temperature));
    }
  }, [temperature]);

  return (
    <div style={{ display: "flex", flexDirection: "column", gap }}>
      <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
        <label htmlFor={inputId} style={{ fontSize: 12.5, color: "var(--fg-mute)" }}>
          Temperature
        </label>
        <input
          id={inputId}
          type="number"
          className="input"
          style={{ width: 110 }}
          min={0}
          max={2}
          step={0.1}
          placeholder={placeholder}
          value={tempDraft}
          onFocus={() => { tempFocusedRef.current = true; }}
          onChange={(e) => {
            const raw = e.target.value;
            setTempDraft(raw);
            const trimmed = raw.trim();
            if (!trimmed) {
              onTemperatureChange(null);
              return;
            }
            const n = parseFloat(trimmed);
            if (Number.isFinite(n)) onTemperatureChange(Math.min(2, Math.max(0, n)));
          }}
          onBlur={() => {
            tempFocusedRef.current = false;
            const trimmed = tempDraft.trim();
            if (!trimmed) {
              setTempDraft("");
              onTemperatureChange(null);
              return;
            }
            const n = parseFloat(trimmed);
            if (Number.isFinite(n)) {
              const clamped = Math.min(2, Math.max(0, n));
              setTempDraft(String(clamped));
              onTemperatureChange(clamped);
            } else {
              setTempDraft(temperature == null ? "" : String(temperature));
            }
          }}
        />
        <span style={{ fontSize: 11.5, color: "var(--fg-dim)" }}>0–2</span>
      </div>
      <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12.5, cursor: "pointer" }}>
        <input
          type="checkbox"
          className={checkboxClassName}
          checked={disableThinking}
          onChange={(e) => onDisableThinkingChange(e.target.checked)}
        />
        {disableThinkingLabel}
      </label>
    </div>
  );
}
