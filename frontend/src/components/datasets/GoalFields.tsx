import { useId } from "react";
import {
  CAPTION_TOKEN_LIMIT_MAX, CAPTION_TOKEN_LIMIT_MIN, DEFAULT_CAPTION_TOKEN_LIMIT,
  DEFAULT_TARGET_RESOLUTION, GOAL_MAX_LEN, TARGET_RESOLUTION_MAX, TARGET_RESOLUTION_MIN,
  parseTarget, parseTokenLimit, type GoalDraft,
} from "./goalDraft";

/**
 * The analyst's goal fields (M12) for the New and Edit dataset dialogs. Both are
 * optional: the goal says what the dataset is for (separate from the description,
 * which usually says where the images came from), the target resolution is the
 * short side the Health page checks images against, and the caption token limit is how
 * many tokens the model reads (the caption editor, Health and Stats all use it).
 */
export default function GoalFields({ value, onChange }: { value: GoalDraft; onChange: (v: GoalDraft) => void }) {
  const uid = useId();
  const targetInvalid = parseTarget(value.target) === undefined;
  const tokenLimitInvalid = parseTokenLimit(value.tokenLimit) === undefined;
  const note = { fontWeight: 400, color: "var(--fg-mute)", fontSize: 11 } as const;
  return (
    <>
      <div>
        <label className="label" htmlFor={`${uid}-goal`}>
          Goal <span style={note}>(optional — what the dataset is for)</span>
        </label>
        <textarea
          id={`${uid}-goal`}
          className="input"
          rows={2}
          maxLength={GOAL_MAX_LEN}
          placeholder="e.g. SDXL style LoRA of watercolour landscapes"
          value={value.goal}
          onChange={(e) => onChange({ ...value, goal: e.target.value })}
          style={{ resize: "vertical" }}
        />
      </div>
      <div>
        <label className="label" htmlFor={`${uid}-target`}>
          Target resolution <span style={note}>(optional — short side in px; blank uses {DEFAULT_TARGET_RESOLUTION})</span>
        </label>
        <input
          id={`${uid}-target`}
          className="input"
          inputMode="numeric"
          placeholder={String(DEFAULT_TARGET_RESOLUTION)}
          value={value.target}
          aria-invalid={targetInvalid || undefined}
          onChange={(e) => onChange({ ...value, target: e.target.value })}
          style={{ maxWidth: 140 }}
        />
        {targetInvalid && (
          <div role="status" aria-live="polite" data-testid="target-invalid" style={{ fontSize: 11.5, color: "var(--bad)", marginTop: 4 }}>
            A whole number from {TARGET_RESOLUTION_MIN} to {TARGET_RESOLUTION_MAX}, or blank.
          </div>
        )}
      </div>
      <div>
        <label className="label" htmlFor={`${uid}-token-limit`}>
          Caption token limit{" "}
          <span style={note}>
            (optional — blank uses {DEFAULT_CAPTION_TOKEN_LIMIT}, CLIP&apos;s limit; T5 models such as Flux read 512)
          </span>
        </label>
        <input
          id={`${uid}-token-limit`}
          className="input"
          inputMode="numeric"
          placeholder={String(DEFAULT_CAPTION_TOKEN_LIMIT)}
          value={value.tokenLimit}
          aria-invalid={tokenLimitInvalid || undefined}
          onChange={(e) => onChange({ ...value, tokenLimit: e.target.value })}
          style={{ maxWidth: 140 }}
        />
        {tokenLimitInvalid && (
          <div role="status" aria-live="polite" data-testid="token-limit-invalid" style={{ fontSize: 11.5, color: "var(--bad)", marginTop: 4 }}>
            A whole number from {CAPTION_TOKEN_LIMIT_MIN} to {CAPTION_TOKEN_LIMIT_MAX}, or blank.
          </div>
        )}
      </div>
    </>
  );
}
