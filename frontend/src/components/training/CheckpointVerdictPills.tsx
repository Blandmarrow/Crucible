import { Circle, Flame, Star, XCircle } from "lucide-react";
import type { CheckpointVerdict } from "../../types/training";
import {
  CHECKPOINT_VERDICT_META,
  CHECKPOINT_VERDICT_ORDER,
} from "../../utils/trainingVerdicts";

export interface CheckpointVerdictPillsProps {
  verdict: CheckpointVerdict | null;
  disabled?: boolean;
  step?: number;
  testIdPrefix?: string;
  onChange: (next: CheckpointVerdict | null) => void;
  /** Called only on pointer clicks (`e.detail > 0`), e.g. to restore modal focus for Space peek. */
  onPointerSelect?: () => void;
}

function VerdictIcon({ id, active }: { id: CheckpointVerdict; active: boolean }) {
  if (id === "sweet_spot") {
    return <Star size={11} fill={active ? "currentColor" : "none"} aria-hidden="true" />;
  }
  if (id === "underfit") {
    return <Circle size={11} strokeWidth={active ? 2.5 : 2} aria-hidden="true" />;
  }
  if (id === "overcooked") {
    return <Flame size={11} aria-hidden="true" />;
  }
  return <XCircle size={11} aria-hidden="true" />;
}

export default function CheckpointVerdictPills({
  verdict,
  disabled = false,
  step,
  testIdPrefix,
  onChange,
  onPointerSelect,
}: CheckpointVerdictPillsProps) {
  return (
    <div
      className="training-verdict-group"
      role="group"
      aria-label={step != null ? `Verdict for step ${step}` : "Checkpoint verdict"}
      data-testid={testIdPrefix}
    >
      {CHECKPOINT_VERDICT_ORDER.map((id) => {
        const meta = CHECKPOINT_VERDICT_META[id];
        const active = verdict === id;
        return (
          <button
            key={id}
            type="button"
            className={`training-verdict-pill tone-${meta.tone}`}
            aria-pressed={active}
            aria-label={meta.label}
            title={active ? `${meta.label} — click to clear` : `${meta.label} — ${meta.description}`}
            disabled={disabled}
            data-testid={testIdPrefix ? `${testIdPrefix}-${id}` : undefined}
            onClick={(e) => {
              onChange(active ? null : id);
              if (e.detail > 0) onPointerSelect?.();
            }}
          >
            <VerdictIcon id={id} active={active} />
            <span className="training-verdict-label">{meta.label}</span>
          </button>
        );
      })}
    </div>
  );
}
