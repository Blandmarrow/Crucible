import { useState } from "react";
import { ArrowDown, ArrowUp } from "lucide-react";
import ModalShell from "../common/ModalShell";
import {
  BAR_ACTION_LABELS, DEFAULT_CHOICE, moveAction, toggleShown, type BarActionId, type SelectionBarChoice,
} from "./selectionBarActions";

interface Props {
  choice: SelectionBarChoice;
  /** Shown actions that do not fit this pane's bar right now, so sit in More. */
  overflow: ReadonlySet<BarActionId>;
  onChange: (next: SelectionBarChoice) => void;
  onReset: () => void;
  onClose: () => void;
}

/**
 * "Customize bar…": which selection-bar actions show, and in what order. Each change
 * saves at once (one choice for every dataset); Done only closes. Reordering is ↑/↓
 * buttons, as in Settings → Labels: drag and drop buys little for eighteen rows. Rows
 * are keyed by action id, so the button just pressed travels with its row and keeps
 * focus, and a run of presses walks an action up the list.
 *
 * The dialog keeps its own copy of the choice and edits that, saving each edit as it
 * goes. Rendering from the saved choice instead lags a tick (the query cache tells
 * its observers on the next tick), and a controlled checkbox that does not change in
 * the same render snaps back first: it flickers, and an automated click reads it as
 * not having changed at all.
 */
export default function CustomizeBarDialog({ choice: initial, overflow, onChange, onReset, onClose }: Props) {
  const [choice, setChoice] = useState(initial);
  const change = (next: SelectionBarChoice) => { setChoice(next); onChange(next); };
  const shown = new Set(choice.shown);
  return (
    <ModalShell
      label="Customize the selection bar"
      onClose={onClose}
      closeOnBackdrop
      style={{ width: "min(420px, 94vw)", maxHeight: "86vh", display: "flex", flexDirection: "column" }}
    >
      <h3>Customize the selection bar</h3>
      <p style={{ margin: "0 0 10px", fontSize: 12.5, color: "var(--fg-mute)" }}>
        Ticked actions show on the bar in this order. Any that don't fit the pane move into
        More. Saved for every dataset.
      </p>
      <ul
        aria-label="Selection bar actions"
        style={{ listStyle: "none", margin: 0, padding: 0, overflowY: "auto", flex: 1, minHeight: 0 }}
      >
        {choice.order.map((id, i) => {
          const label = BAR_ACTION_LABELS[id];
          const on = shown.has(id);
          return (
            <li
              key={id}
              style={{
                display: "flex", alignItems: "center", gap: 8, padding: "3px 6px",
                borderRadius: "var(--r)", fontSize: 13,
                background: on ? "var(--surface-2)" : "transparent",
              }}
            >
              <label style={{ display: "flex", alignItems: "center", gap: 8, flex: 1, minWidth: 0, color: on ? "var(--fg)" : "var(--fg-mute)" }}>
                <input
                  type="checkbox"
                  checked={on}
                  onChange={() => change(toggleShown(choice, id))}
                  aria-label={`Show ${label} on the bar`}
                />
                <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{label}</span>
              </label>
              {on && overflow.has(id) && (
                <span style={{ fontSize: 11, color: "var(--warn)" }}>in More: no room</span>
              )}
              <button
                className="btn ghost sm"
                style={{ padding: "2px 6px" }}
                aria-label={`Move ${label} up`}
                // aria-disabled, not disabled: a button disabled under focus drops it.
                aria-disabled={i === 0 || undefined}
                onClick={() => change(moveAction(choice, i, -1))}
              >
                <ArrowUp size={13} />
              </button>
              <button
                className="btn ghost sm"
                style={{ padding: "2px 6px" }}
                aria-label={`Move ${label} down`}
                aria-disabled={i === choice.order.length - 1 || undefined}
                onClick={() => change(moveAction(choice, i, 1))}
              >
                <ArrowDown size={13} />
              </button>
            </li>
          );
        })}
      </ul>
      <div style={{ display: "flex", justifyContent: "space-between", gap: 8, marginTop: 12 }}>
        <button className="btn ghost" onClick={() => { setChoice(DEFAULT_CHOICE); onReset(); }}>Reset to default</button>
        <button className="btn primary" onClick={onClose}>Done</button>
      </div>
    </ModalShell>
  );
}
