import { useId, useState } from "react";
import ModalShell from "../common/ModalShell";
import { imagesApi } from "../../api/images";
import { imagesReasonWords } from "./imagesReason";
import ToolCheck from "../providers/ToolCheck";
import VisionCheck from "../providers/VisionCheck";
import { isVisionResolutionStale } from "../providers/probeVerdicts";
import type { ProviderOut } from "../../api/providers";
import {
  PRIVACY_CATEGORIES,
  PRIVACY_LABELS,
  type Chat,
  type ContentPart,
  type ContextManifest,
  type ContextPreview,
  type Privacy,
  type PrivacyCategory,
} from "../../api/chats";

/** What sized the history, after its message count: the model's window, a cap, or the
 *  fixed size when the window is unknown (docs/dev/analyst/chat-history.md § Sizing to the window).
 *  In tokens, as Settings → Analyst shows the caps: the budget's characters ÷ 4. A
 *  window-sized history says it is what the window leaves, and, with tools offered, half
 *  of it: a figure far below the Settings limit otherwise reads as a cap of its own. */
function historySize(m: ContextManifest, window: number | null | undefined): string {
  const chars = m.history_budget_chars;
  if (chars == null || !m.sizing) return "";
  const n = Math.round(chars / 4).toLocaleString();
  switch (m.sizing) {
    case "window": {
      const ctx = window ? `the model's ${window.toLocaleString()}-token context` : "the model's context";
      return m.tools_offered?.length
        ? ` (up to about ${n} tokens: half the room left in ${ctx}, the other half kept for tool results)`
        : ` (up to about ${n} tokens: the room left in ${ctx} after the rest of the message and the reply)`;
    }
    case "billed cap": return ` (up to about ${n} tokens, the billed limit in Settings → Analyst)`;
    case "local ceiling": return ` (up to about ${n} tokens, the local limit in Settings → Analyst)`;
    default: return ` (up to about ${n} tokens; the model's context size is unknown)`;
  }
}

/** The line under the Images box: whether images could go to this model, and why not. */
function imagesStatus(images: ContextPreview["images"], visionHeldOff = false): string {
  const why = imagesReasonWords(images, visionHeldOff);
  return why === null ? "Can be sent to this model." : `Not sent: ${why}.`;
}

const contentChars = (c: string | ContentPart[]) =>
  typeof c === "string" ? c.length : c.reduce((n, p) => n + (p.type === "text" ? p.text.length : 0), 0);

/** A message's content: text in the pre as ever, an image part as a small thumbnail. */
function MessageContent({ content }: { content: string | ContentPart[] }) {
  const pre = { whiteSpace: "pre-wrap", overflowWrap: "anywhere", fontSize: 11.5, margin: "6px 0 0", color: "var(--fg)" } as const;
  if (typeof content === "string") return <pre className="mono" style={pre}>{content}</pre>;
  return (
    <>
      {content.map((p, i) =>
        p.type === "text" ? (
          <pre key={i} className="mono" style={pre}>{p.text}</pre>
        ) : (
          <span key={i} data-testid="context-image" style={{ display: "inline-flex", alignItems: "center", gap: 6, margin: "6px 8px 0 0", fontSize: 11.5, color: "var(--fg-mute)" }}>
            <img src={imagesApi.thumbnailUrl(p.image_id)} alt="" style={{ width: 40, height: 40, objectFit: "cover", borderRadius: 4 }} />
            image {p.number}
          </span>
        ),
      )}
    </>
  );
}

/** What this chat may send, and exactly what the next send would send. The preview is
 *  `POST /chats/{id}/preview-context`, which calls the same `build_context` as a real
 *  send, so what is shown here cannot drift from what goes out. */
export default function ContextDialog({ chat, preview, loading, busy, provider, onPrivacy, onClose }: {
  chat: Chat;
  preview: ContextPreview | undefined;
  loading: boolean;
  busy: boolean;
  /** The chat's provider: its name, what it allows (for showing a pending return to its
   *  defaults), and its tool-check verdicts. */
  provider: ProviderOut | null | undefined;
  /** A new override for the chat, or null to follow the provider again; `done` runs
   *  once the save has settled, whatever its outcome. */
  onPrivacy: (p: Privacy | null, done: () => void) => void;
  onClose: () => void;
}) {
  const uid = useId();
  const providerPrivacy = provider?.analyst_privacy_effective ?? null;
  const providerName = provider?.name ?? null;
  // The model this chat sends to: its own, or the provider's default.
  const model = (chat.model || provider?.default_model || "").trim();
  // The choice being saved (null: back to the provider's), shown from the click until
  // the save and its refetches land. State, not the mutation's variables: React puts
  // a controlled checkbox back at the end of the click, before those arrive.
  const [pendingPrivacy, setPending] = useState<Privacy | null | undefined>(undefined);
  const choose = (p: Privacy | null) => {
    setPending(p);
    onPrivacy(p, () => setPending(undefined));
  };
  const effective: Partial<Record<string, boolean>> | undefined =
    pendingPrivacy === undefined ? preview?.privacy : pendingPrivacy ?? providerPrivacy ?? undefined;
  const source = pendingPrivacy === undefined ? preview?.manifest.privacy_source : pendingPrivacy ? "chat" : "provider";

  const toggle = (cat: PrivacyCategory, on: boolean) => {
    if (!effective) return;
    // The whole set, so the chat's choice stays as shown even if the provider's
    // defaults change later.
    const next: Privacy = {};
    for (const c of PRIVACY_CATEGORIES) next[c] = c === cat ? on : !!effective[c];
    choose(next);
  };

  return (
    <ModalShell label="What gets sent" onClose={onClose} closeOnBackdrop style={{ width: "min(880px, 94vw)", maxHeight: "88vh", display: "flex", flexDirection: "column" }}>
      <h3>What gets sent</h3>
      <p style={{ margin: "0 0 12px" }}>
        {providerName ? <>Sent to <strong>{providerName}</strong>. </> : null}
        {source === "chat"
          ? "This chat has its own choice."
          : "This chat follows the provider's defaults (Settings → Analyst)."}{" "}
        Tags, captions, file names, sources and prompts are marked as data, never as instructions.
      </p>

      <fieldset className="cmp-fieldset" disabled={busy || !effective} style={{ marginBottom: 12 }}>
        <legend>This chat may send</legend>
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(230px, 1fr))", gap: "6px 16px" }}>
          {PRIVACY_CATEGORIES.map((c) => {
            const m = preview?.manifest.categories[c];
            return (
              <label key={c} htmlFor={`${uid}-${c}`} style={{ display: "flex", gap: 8, alignItems: "flex-start", fontSize: 12.5, color: "var(--fg)" }}>
                <input
                  id={`${uid}-${c}`}
                  type="checkbox"
                  checked={!!effective?.[c]}
                  onChange={(e) => toggle(c, e.target.checked)}
                  style={{ marginTop: 2 }}
                />
                <span>
                  {PRIVACY_LABELS[c].label}
                  <span style={{ display: "block", fontSize: 11, color: "var(--fg-dim)" }}>
                    {PRIVACY_LABELS[c].help}
                    {m?.sent && (m.items > 0 || m.chars > 0)
                      ? ` · ${m.items.toLocaleString()} item${m.items === 1 ? "" : "s"}, ${m.chars.toLocaleString()} chars`
                      : ""}
                  </span>
                  {c === "images" && preview && (
                    <span style={{ display: "block", fontSize: 11.5, color: "var(--fg-mute)", marginTop: 2 }} data-testid="context-images">
                      {imagesStatus(preview.images, preview.vision_probe_held_off)}
                      {preview.images.sendable && preview.manifest.tools_offered?.includes("view_images")
                        ? ` The analyst can ask to see up to ${preview.images.view_per_reply.toLocaleString()} image${preview.images.view_per_reply === 1 ? "" : "s"} per reply.`
                        : ""}
                    </span>
                  )}
                </span>
              </label>
            );
          })}
        </div>
        {source === "chat" && (
          <button className="btn sm ghost" style={{ marginTop: 8, alignSelf: "flex-start" }} onClick={() => choose(null)}>
            Follow the provider's defaults again
          </button>
        )}
      </fieldset>

      {preview && (
        <p style={{ fontSize: 12, color: "var(--fg-mute)", margin: "0 0 8px" }} data-testid="context-tools">
          {preview.manifest.tools_offered?.length ? (
            <>
              Enabled tools: <span className="mono">{preview.manifest.tools_offered.join(", ")}</span>. Tool
              results follow the privacy checkboxes above and appear under each reply
              {preview.manifest.tools_offered.some((t) => t === "search_docs" || t === "read_doc")
                ? " (doc lookup tools read only Crucible's built-in manual and carry no dataset data)"
                : ""}
              .
              {preview.manifest.max_tool_rounds != null && preview.manifest.max_calls_per_round != null && (
                <>
                  {" "}Up to {preview.manifest.max_tool_rounds.toLocaleString()} step
                  {preview.manifest.max_tool_rounds === 1 ? "" : "s"},{" "}
                  {preview.manifest.max_calls_per_round.toLocaleString()} call
                  {preview.manifest.max_calls_per_round === 1 ? "" : "s"} per step
                  {preview.manifest.tool_turn_chars != null
                    ? `, and about ${Math.round(preview.manifest.tool_turn_chars / 4).toLocaleString()} tokens (${preview.manifest.tool_turn_chars.toLocaleString()} chars) of tool results`
                    : ""}{" "}
                  per reply (Settings → Analyst).
                </>
              )}
            </>
          ) : preview.manifest.tools_omitted_reason === "context_window" ? (
            "Tools are left out for this message because the model's context window is too small to fit the tool definitions and results. Load a larger context window (or turn categories off above) to use tools."
          ) : provider && model && provider.tools_probe?.[model]?.ok === false ? (
            "No tools enabled. This model failed the tool check below."
          ) : preview.tools_probe_held_off ? (
            "No tools enabled. The last automatic tool check could not finish, so auto-checking is paused for this chat. Adjust Max tokens or run Check tool support below."
          ) : (
            "No tools enabled yet. Tool support will check automatically on your next message, or run Check tool support below."
          )}
        </p>
      )}
      {preview && provider && model && !preview.manifest.tools_offered?.length
        && !(preview.manifest.tools_omitted_reason === "context_window" && provider.tools_probe?.[model]?.ok === true) && (
        <div style={{ margin: "0 0 10px" }}>
          <ToolCheck providerId={provider.id} model={model} verdict={provider.tools_probe?.[model]} />
        </div>
      )}

      {preview && provider && model && (
        preview.images.reason === "unchecked"
        || preview.images.reason === "failed"
        || preview.images.reason === "capped_by_probe"
        || (preview.images.sendable && isVisionResolutionStale(provider.vision_probe?.[model], provider.max_image_px))
      ) && (
        <div style={{ margin: "0 0 10px" }}>
          <VisionCheck providerId={provider.id} model={model} verdict={provider.vision_probe?.[model]} maxImagePx={provider.max_image_px} />
        </div>
      )}

      {preview && (preview.filter_privacy_warnings?.length ?? 0) > 0 && (
        <p
          data-testid="context-filter-privacy-warning"
          style={{ fontSize: 12, color: "var(--warn)", margin: "0 0 8px" }}
        >
          Your attached gallery filter names{" "}
          <strong>
            {preview.filter_privacy_warnings!.map((c) => PRIVACY_LABELS[c]?.label ?? c).join(", ")}
          </strong>
          , which is currently off in this chat. Its description is sent with your message like typed text;
          remove the filter chip in the composer if you do not want to share it.
        </p>
      )}

      {preview && (
        <p style={{ fontSize: 12, color: "var(--fg-mute)", margin: "0 0 8px" }}>
          About {preview.manifest.estimated_tokens.toLocaleString()} tokens ({preview.manifest.total_chars.toLocaleString()} characters).
          History: {preview.manifest.history_messages} message{preview.manifest.history_messages === 1 ? "" : "s"}
          {historySize(preview.manifest, preview.context?.window)}
          {preview.manifest.history_dropped ? `, ${preview.manifest.history_dropped} older omitted for length` : ""}
          {preview.manifest.history_withheld
            ? `, ${preview.manifest.history_withheld} earlier repl${preview.manifest.history_withheld === 1 ? "y" : "ies"} withheld due to stricter privacy settings`
            : ""}
          .
        </p>
      )}

      <div style={{ overflowY: "auto", flex: 1, minHeight: 120, display: "flex", flexDirection: "column", gap: 8 }} data-testid="context-preview">
        {loading && !preview && <div style={{ fontSize: 12.5, color: "var(--fg-mute)" }}>Building the context…</div>}
        {preview?.messages.map((m, i) => (
          <details key={i} open={m.role === "system"} className="card" style={{ padding: "6px 10px" }}>
            <summary style={{ cursor: "pointer", fontSize: 12, color: "var(--fg-mute)" }}>
              {m.role === "system" ? "System message and context" : m.role === "user" ? "You" : "Analyst"} · {contentChars(m.content).toLocaleString()} chars
            </summary>
            <MessageContent content={m.content} />
          </details>
        ))}
      </div>

      <div style={{ display: "flex", justifyContent: "flex-end", marginTop: 12 }}>
        <span style={{ marginRight: "auto", fontSize: 11.5, color: "var(--fg-dim)", alignSelf: "center" }}>
          Chat {chat.title ? `“${chat.title}”` : "untitled"}
        </span>
        <button className="btn" onClick={onClose}>Close</button>
      </div>
    </ModalShell>
  );
}
