import { useId, useState } from "react";
import type { Budget, ContextFit } from "../../api/chats";
import { imagesApi } from "../../api/images";
import { MAX_ATTACHED } from "../../store/chatStore";
import ContextMeter from "./ContextMeter";
import { useCopyMode } from "../../utils/copyReview";

/** The message box: Enter sends, Shift+Enter starts a new line. While a reply is
 *  being written, Send becomes Stop. Under it, the context meter, then the budget for a
 *  billed provider. The meter only warns: Send stays on whatever it says. */
export default function Composer({ draft, onDraft, onSend, onStop, writing, stopping, canStop, canSend, blockedReason, budget, estimate, context, attached = [], onDetach, imagesNote = null }: {
  draft: string;
  onDraft: (v: string) => void;
  /** Resolves true when the message was accepted, so the box can clear. */
  onSend: (text: string) => Promise<boolean>;
  onStop: () => void;
  writing: boolean;
  stopping: boolean;
  /** False until the reply has a row to stop (its `start` event). */
  canStop: boolean;
  canSend: boolean;
  /** Why Send is off, shown in place of the budget line. */
  blockedReason: string | null;
  budget: Budget | undefined;
  estimate: number | undefined;
  /** How the next send sits in the model's context window; absent with no provider. */
  context?: ContextFit | null;
  /** Ids of the images waiting to go with the next message. */
  attached?: string[];
  onDetach?: (id: string) => void;
  /** Why the attached images would go as numbers only; null when they will be seen. */
  imagesNote?: string | null;
}) {
  const id = useId();
  const [sending, setSending] = useState(false);
  const empty = !draft.trim();
  const overBudget = !!budget?.would_exceed;
  const disabled = writing || sending || empty || !canSend || overBudget;

  const send = async () => {
    if (disabled) return;
    setSending(true);
    try {
      if (await onSend(draft)) onDraft("");
    } finally {
      setSending(false);
    }
  };

  return (
    <div className="chat-composer">
      {attached.length > 0 && (
        <div data-testid="chat-attachments" style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 6 }}>
          {attached.map((imgId) => (
            <span key={imgId} data-testid="chat-attachment" style={{ position: "relative", display: "inline-flex" }}>
              <img src={imagesApi.thumbnailUrl(imgId)} alt="" style={{ width: 40, height: 40, objectFit: "cover", borderRadius: 4 }} />
              <button
                type="button"
                className="btn"
                aria-label="Remove image"
                onClick={() => onDetach?.(imgId)}
                style={{ position: "absolute", top: -6, right: -6, padding: "0 5px", lineHeight: "16px", fontSize: 12 }}
              >
                ×
              </button>
            </span>
          ))}
          <span style={{ fontSize: 11.5, color: "var(--fg-dim)" }}>{attached.length} / {MAX_ATTACHED}</span>
        </div>
      )}
      {attached.length > 0 && imagesNote && (
        <div data-testid="chat-attachments-note" style={{ fontSize: 11.5, color: "var(--fg-mute)" }}>
          Sent as numbers only: {imagesNote}
        </div>
      )}
      <label htmlFor={id} className="sr-only">Message</label>
      <textarea
        id={id}
        className="input"
        rows={3}
        maxLength={20_000}
        placeholder="Ask about this dataset…"
        value={draft}
        onChange={(e) => onDraft(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            void send();
          }
        }}
      />
      {context && !blockedReason && <ContextMeter fit={context} />}
      <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
        <BudgetLine budget={budget} estimate={estimate} blockedReason={blockedReason} hasMeter={!!context} />
        {writing ? (
          <button className="btn" onClick={onStop} disabled={stopping || !canStop} style={{ marginLeft: "auto" }}>
            {stopping ? "Stopping…" : "Stop"}
          </button>
        ) : (
          <button className="btn primary" onClick={() => void send()} disabled={disabled} style={{ marginLeft: "auto" }}>
            Send
          </button>
        )}
      </div>
    </div>
  );
}

function BudgetLine({ budget, estimate, blockedReason, hasMeter }: {
  budget: Budget | undefined; estimate: number | undefined; blockedReason: string | null;
  /** The context meter above already shows the token estimate. */
  hasMeter: boolean;
}) {
  const copyMode = useCopyMode();
  const style = { fontSize: 11.5, color: "var(--fg-dim)", minWidth: 0 } as const;
  if (blockedReason) return <span style={{ ...style, color: "var(--warn)" }}>{blockedReason}</span>;
  if (!budget) return <span style={style}>{estimate && !hasMeter ? `About ${estimate.toLocaleString()} tokens of context` : ""}</span>;
  if (!budget.billed) {
    const freeNote = copyMode === "before" ? "A free provider, so no budget applies" : "Free provider (no token budget limit)";
    const freeInline = copyMode === "before" ? "a free provider, so no budget applies" : "free provider (no budget limit)";
    return hasMeter
      ? <span style={style}>{freeNote}</span>
      : <span style={style}>About {(estimate ?? 0).toLocaleString()} tokens of context · {freeInline}</span>;
  }
  const line = `Up to ${budget.estimate.toLocaleString()} tokens · this chat ${budget.chat_used.toLocaleString()} of ${budget.chat_budget.toLocaleString()} · today ${budget.day_used.toLocaleString()} of ${budget.day_budget.toLocaleString()}`;
  if (budget.would_exceed) {
    return (
      <span role="alert" style={{ ...style, color: "var(--bad)" }} data-testid="chat-over-budget">
        {copyMode === "before"
          ? `This send could pass a budget (${line}). Raise it in Settings → Analyst, or start a new chat.`
          : `This message could exceed your token budget (${line}). Raise the limit in Settings → Analyst, or start a new chat.`}
      </span>
    );
  }
  return (
    <span
      style={style}
      title={
        copyMode === "before"
          ? "A billed provider: the most this send could use, and where the budgets stand"
          : "Billed provider: max tokens for this message and current budget usage"
      }
    >
      {line}
    </span>
  );
}
