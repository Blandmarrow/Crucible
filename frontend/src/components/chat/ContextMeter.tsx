import type { ContextFit } from "../../api/chats";

const fmt = (n: number) => n.toLocaleString();

/** How full the model's context window the next send would make it (the preview's
 *  `context`, docs/dev/analyst/chat-stream.md § The context meter). A warning only: Send
 *  stays on whatever it says, since the estimate is characters ÷ 4 and a typed size can
 *  be stale. The bar's solid part is the request, its faint part the room kept for the
 *  reply: Max tokens. What tool results may add is in the tooltip, not the state. */
export default function ContextMeter({ fit }: { fit: ContextFit }) {
  const { window: size, prompt, reply_reserve: reserve, tool_reserve: tools, state } = fit;
  const tip = `${fit.detail} The request is estimated at characters ÷ 4, so it is approximate. `
    + `The room kept for the reply is its Max tokens.`
    + (tools ? ` A reply that looks things up can add up to about ${fmt(tools)} more, not counted here.` : "");
  const text = { fontSize: 11.5, color: "var(--fg-dim)", minWidth: 0 } as const;

  if (size == null) {
    const why = fit.source === "not_loaded"
      ? "the model isn't loaded, so its context size isn't known yet"
      : "its context size is unknown: set it in Settings → LLM Providers";
    return (
      <div data-testid="chat-context-meter" data-state={state} title={tip} style={text}>
        Context: about {fmt(prompt)} tokens · {why}
      </div>
    );
  }

  const colour = state === "over" ? "var(--bad)" : state === "tight" ? "var(--warn)" : "var(--accent)";
  const used = Math.min(100, (prompt / size) * 100);
  const kept = Math.min(100 - used, (reserve / size) * 100);
  const line = state === "over"
    ? `This chat is about ${fmt(prompt)} tokens, more than the model's context of ${fmt(size)}. Start a new chat, or send less.`
    : state === "tight"
      ? `Context: about ${fmt(prompt)} of ${fmt(size)} tokens. The reply may be cut off: it can need up to ${fmt(reserve)} more.`
      : `Context: about ${fmt(prompt)} of ${fmt(size)} tokens · ${fmt(reserve)} kept for the reply`;

  return (
    <div data-testid="chat-context-meter" data-state={state} title={tip} style={{ display: "grid", gap: 3 }}>
      <div
        role="meter"
        aria-label="Context used"
        aria-valuemin={0}
        aria-valuemax={size}
        aria-valuenow={Math.min(prompt, size)}
        style={{ height: 4, borderRadius: 2, background: "var(--surface-3)", display: "flex", overflow: "hidden" }}
      >
        <div style={{ width: `${used}%`, background: colour }} />
        <div style={{ width: `${kept}%`, background: colour, opacity: 0.35 }} />
      </div>
      {/* Polite, not role="alert": the line changes on every settled keystroke, and an
          alert would be read out again each time. */}
      <span
        aria-live="polite"
        style={{ ...text, color: state === "over" ? "var(--bad)" : state === "tight" ? "var(--warn)" : text.color }}
      >
        {line}
      </span>
    </div>
  );
}
