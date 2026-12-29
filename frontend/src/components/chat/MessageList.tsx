import { useEffect, useLayoutEffect, useMemo, useRef } from "react";
import { stripBlocks, type ChatMessage, type DroppedAction } from "../../api/chats";
import type { NoteItem } from "../../api/notes";
import type { Finding, FilterSpec } from "../../api/health";
import type { ProviderOut } from "../../api/providers";
import type { ReflagCheckKey } from "../../api/quality";
import type { AttachedFilter, ChatStream } from "../../store/chatStore";
import FindingCard from "../health/FindingCard";
import { imagesApi } from "../../api/images";
import { FilterRefChip, ImageRefChip } from "./chatRefs";
import { useChatRefs } from "./chatRefIndex";
import ChatMarkdown from "./ChatMarkdown";
import ActionList from "./ActionList";
import PlanCard from "./PlanCard";
import ProposalList from "./ProposalList";
import ToolCalls from "./ToolCalls";

/** What a reply that did not finish normally says under its text. */
const ERROR_TEXT: Record<string, string> = {
  timeout: "The provider went quiet, so Crucible stopped waiting.",
  interrupted: "Crucible stopped before the reply finished.",
  empty: "The model sent an empty reply.",
  transient: "The provider could not answer just now. Try again.",
  rejected: "The provider refused the request.",
  fatal: "The request failed.",
  tools: "The model kept asking for tools after its limit and wrote no answer.",
  budget: "The reply stopped before its next step: it could have passed a token budget.",
  length: "Cut off at the provider's Max tokens.",
  context: "This chat is too big for the model's context. Start a new chat, or send less.",
  context_full: "Cut off when the model's context filled up. Start a new chat, or send less.",
};

/** One row as shown: a stored message, or the reply being written. */
interface Row {
  key: string;
  role: "user" | "assistant";
  content: string;
  message: ChatMessage | null;
  live: boolean;
  /** Image ids of a user row not stored yet. */
  images?: string[];
  /** Attached gallery filter of a user row not stored yet. */
  filter?: AttachedFilter | null;
}

/** The stored messages with the live reply laid over them. The stream's copy wins for
 *  its own row while it runs; its user message shows until the stored copy arrives. */
function mergeRows(messages: ChatMessage[], stream: ChatStream | undefined): Row[] {
  const rows: Row[] = messages.map((m) => ({ key: `m${m.id}`, role: m.role, content: m.content, message: m, live: false }));
  if (!stream) return rows;
  if (stream.userText !== null && !(stream.userMessageId && messages.some((m) => m.id === stream.userMessageId))) {
    rows.push({
      key: "live-user", role: "user", content: stream.userText, message: null, live: false,
      images: stream.userImages, filter: stream.userFilter,
    });
  }
  const i = stream.messageId === null ? -1 : rows.findIndex((r) => r.message?.id === stream.messageId);
  // A resume knows its row before its `start` brings the text: keep the stored text
  // until then rather than blanking it.
  const content = stream.phase === "connecting" && i >= 0 ? rows[i].content : stream.text;
  const live: Row = { key: i >= 0 ? rows[i].key : "live-reply", role: "assistant", content, message: i >= 0 ? rows[i].message : null, live: stream.phase !== "ended" };
  if (i >= 0) rows[i] = live;
  else rows.push(live);
  return rows;
}

export default function MessageList({ chatId, datasetId, chatProvider, providers, messages, stream, findings, liveNotes, onAskForNotes, onShowFinding, onShowImages, onEditContentGroups, onReflagCheck, onOpenGallery, onFix }: {
  chatId: string;
  datasetId: string;
  chatProvider?: ProviderOut | null;
  providers?: ProviderOut[];
  messages: ChatMessage[];
  stream: ChatStream | undefined;
  findings: Map<string, Finding>;
  liveNotes: Map<string, NoteItem> | null;
  /** Absent while a send is not possible. */
  onAskForNotes?: () => void;
  onShowFinding: (f: Finding) => void;
  /** An action card's "Show images": its scope as it is now. */
  onShowImages: (title: string, spec: FilterSpec) => void;
  /** Open ContentGroupsModal from a custom content-groups action card. */
  onEditContentGroups?: () => void;
  /** Open ReflagModal from a finished threshold action card. */
  onReflagCheck?: (check: ReflagCheckKey) => void;
  onOpenGallery: (f: Finding) => void;
  onFix: (f: Finding) => void;
}) {
  const rows = useMemo(() => mergeRows(messages, stream), [messages, stream]);
  const box = useRef<HTMLDivElement>(null);
  const pinned = useRef(true);

  // Follow the reply while the reader is at the bottom; leave them alone once they
  // scroll up to read something earlier.
  useLayoutEffect(() => {
    const el = box.current;
    if (el && pinned.current) el.scrollTop = el.scrollHeight;
  }, [rows]);
  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const onScroll = () => { pinned.current = el.scrollHeight - el.scrollTop - el.clientHeight < 40; };
    el.addEventListener("scroll", onScroll, { passive: true });
    return () => el.removeEventListener("scroll", onScroll);
  }, []);

  const lastReply = [...rows].reverse().find((r) => r.role === "assistant")?.key;

  return (
    <div className="chat-messages" ref={box} aria-live="polite" aria-busy={!!stream && stream.phase !== "ended"} data-testid="chat-messages">
      {rows.length === 0 && (
        <div style={{ color: "var(--fg-mute)", fontSize: 13, margin: "auto 0", textAlign: "center" }}>
          Ask about this dataset. The analyst sees its findings, and whatever else this chat's
          privacy settings allow (“What gets sent”).
        </div>
      )}
      {rows.map((r) =>
        r.role === "user" ? (
          <div key={r.key} className="chat-msg user" data-testid="chat-user-message">
            {r.content}
            <UserImages numbers={r.message?.attachments ?? null} ids={r.images ?? null} datasetId={datasetId} />
            <UserFilter filterNumber={r.message?.attached_filter ?? null} pending={r.filter ?? null} datasetId={datasetId} />
          </div>
        ) : (
          <Reply
            key={r.key}
            chatId={chatId}
            datasetId={datasetId}
            chatProvider={chatProvider}
            providers={providers}
            liveNotes={liveNotes}
            onAskForNotes={r.key === lastReply ? onAskForNotes : undefined}
            row={r}
            stream={r.live || (stream && r.message?.id === stream.messageId) ? stream : undefined}
            findings={findings}
            stripOpen={r.key === lastReply}
            onShowFinding={onShowFinding}
            onShowImages={onShowImages}
            onEditContentGroups={onEditContentGroups}
            onReflagCheck={onReflagCheck}
            onOpenGallery={onOpenGallery}
            onFix={onFix}
          />
        ),
      )}
    </div>
  );
}

/** The images sent with a user message: chips by number once the chat's numbers are
 *  known, plain thumbnails for the optimistic row. */
function UserImages({ numbers, ids, datasetId }: { numbers: number[] | null; ids: string[] | null; datasetId: string }) {
  const refs = useChatRefs();
  if (numbers && numbers.length > 0) {
    return (
      <div data-testid="chat-user-attachments" style={{ display: "flex", flexWrap: "wrap", gap: 6, marginTop: 6 }}>
        {numbers.map((n) => {
          const image = refs?.images.get(n) ?? { n, image_id: null, file_name: null };
          return <ImageRefChip key={n} image={image} datasetId={datasetId} />;
        })}
      </div>
    );
  }
  if (ids && ids.length > 0) {
    return (
      <div data-testid="chat-user-attachments" style={{ display: "flex", flexWrap: "wrap", gap: 6, marginTop: 6 }}>
        {ids.map((id) => (
          <img key={id} src={imagesApi.thumbnailUrl(id)} alt="" style={{ width: 40, height: 40, objectFit: "cover", borderRadius: 4 }} />
        ))}
      </div>
    );
  }
  return null;
}

/** The gallery filter sent with a user message: a FilterRefChip once stored, or a plain
 *  badge while the optimistic user row is waiting for the stored copy. */
function UserFilter({ filterNumber, pending, datasetId }: {
  filterNumber: number | null; pending: AttachedFilter | null; datasetId: string;
}) {
  const refs = useChatRefs();
  if (filterNumber != null) {
    const ref = refs?.filters.get(filterNumber);
    if (!ref) return null;
    return (
      <div data-testid="chat-user-attached-filter" style={{ marginTop: 6 }}>
        <FilterRefChip filter={ref} datasetId={datasetId} />
      </div>
    );
  }
  if (pending) {
    return (
      <div data-testid="chat-user-attached-filter" style={{ marginTop: 6 }}>
        <span className="badge info">Filter: {pending.label}</span>
      </div>
    );
  }
  return null;
}

function Reply({ chatId, datasetId, chatProvider, providers, liveNotes, onAskForNotes, row, stream, findings, stripOpen, onShowFinding, onShowImages, onEditContentGroups, onReflagCheck, onOpenGallery, onFix }: {
  chatId: string;
  datasetId: string;
  chatProvider?: ProviderOut | null;
  providers?: ProviderOut[];
  liveNotes: Map<string, NoteItem> | null;
  onAskForNotes?: () => void;
  row: Row;
  stream: ChatStream | undefined;
  findings: Map<string, Finding>;
  stripOpen: boolean;
  onShowFinding: (f: Finding) => void;
  onShowImages: (title: string, spec: FilterSpec) => void;
  onEditContentGroups?: () => void;
  onReflagCheck?: (check: ReflagCheckKey) => void;
  onOpenGallery: (f: Finding) => void;
  onFix: (f: Finding) => void;
}) {
  const m = row.message;
  const writing = row.live || (!stream && m?.status === "partial");
  // Ids the current report no longer knows are left out, not shown as dead cards.
  const related = (m?.related_findings ?? []).map((id) => findings.get(id)).filter((f): f is Finding => !!f);
  // The blocks are shown as the proposals and action cards below, never as text: even
  // mid-stream.
  const text = stripBlocks(row.content, writing);
  const proposals = m?.proposals ?? [];
  const actions = m?.actions ?? [];
  const plans = m?.plans ?? [];
  // Tier 1 plan steps create real ChatAction rows attached to the plan's message for Undo;
  // render their Undo controls inside PlanCard rather than duplicating them in ActionList.
  const planActionIds = new Set<number>();
  for (const p of plans) {
    for (const s of p.steps) {
      if (s.chat_action_id != null) planActionIds.add(s.chat_action_id);
    }
  }
  const nonPlanActions = planActionIds.size ? actions.filter((a) => !planActionIds.has(a.id)) : actions;
  const actionsById = actions.length ? new Map(actions.map((a) => [a.id, a])) : undefined;
  const droppedActions = m?.dropped_actions ?? [];
  const invalidRefs = m?.invalid_refs ?? [];
  // The stream's calls while it is the live copy; the stored ones after.
  const toolCalls = stream ? (stream.toolCalls.length || !m ? stream.toolCalls : m.tool_calls ?? []) : m?.tool_calls ?? [];
  const running = stream && stream.phase !== "ended" ? stream.running : [];

  return (
    <div className="chat-msg assistant" data-testid="chat-reply" data-status={writing ? "writing" : m?.status}>
      <ToolCalls calls={toolCalls} running={running} datasetId={datasetId} />
      {text ? (
        <ChatMarkdown text={text} findings={findings} refsCeiling={writing ? null : (m?.refs_ceiling ?? null)} />
      ) : writing ? (
        <span style={{ color: "var(--fg-mute)", fontSize: 12.5 }}>
          {stream?.phase === "connecting"
            ? "Sending…"
            : stream?.waitingReason || "Waiting for the first words…"}
        </span>
      ) : null}
      {writing && text && stream?.waitingReason && (
        <div style={{ color: "var(--fg-mute)", fontSize: 12, marginTop: 6 }}>
          {stream.waitingReason}
        </div>
      )}
      {writing && text && !stream?.waitingReason && <span className="chat-cursor" aria-hidden />}

      {!writing && !text && row.content && proposals.length === 0 && actions.length === 0 && plans.length === 0 && droppedActions.length === 0 && (
        <span style={{ color: "var(--fg-mute)", fontSize: 12.5 }}>
          The reply held only suggestions, and none of them could be read.
        </span>
      )}
      {!writing && m && <Ending message={m} />}
      {!writing && <InvalidRefsNotice invalidRefs={invalidRefs} />}

      {!writing && <ProposalList chatId={chatId} datasetId={datasetId} proposals={proposals} liveNotes={liveNotes} findings={findings} />}
      {!writing && <ActionList chatId={chatId} datasetId={datasetId} actions={nonPlanActions} onShowImages={onShowImages} onEditContentGroups={onEditContentGroups} onReflagCheck={onReflagCheck} />}
      {!writing && plans.map((p) => (
        <PlanCard
          key={p.id}
          chatId={chatId}
          datasetId={datasetId}
          plan={p}
          actionsById={actionsById}
          chatProvider={chatProvider}
          providers={providers}
        />
      ))}
      {!writing && <DroppedActionsNotice dropped={droppedActions} />}
      {!writing && onAskForNotes && m?.status === "complete" && proposals.length === 0 && (
        <button className="btn sm ghost" style={{ marginTop: 8 }} onClick={onAskForNotes} title="Ask the analyst to write what you agreed as suggested notes">
          Ask it to note this
        </button>
      )}

      {!writing && related.length > 0 && (
        <details open={stripOpen} style={{ marginTop: 10 }}>
          <summary style={{ cursor: "pointer", fontSize: 12, color: "var(--fg-mute)" }}>
            Related findings ({related.length})
          </summary>
          <ul aria-label="Related findings" style={{ listStyle: "none", margin: "8px 0 0", padding: 0, display: "flex", flexDirection: "column", gap: 6 }}>
            {related.map((f) => (
              <FindingCard
                key={f.id}
                finding={f}
                compact
                testId={`related-${f.id}`}
                onShow={() => onShowFinding(f)}
                onOpenGallery={() => onOpenGallery(f)}
                onFix={() => onFix(f)}
              />
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

/** How the reply ended, and what it cost. */
function Ending({ message: m }: { message: ChatMessage }) {
  // The cached part is shown only when the server reported it: a server that says
  // nothing and one that cached nothing are not the same, and 0 is worth seeing.
  const cached = m.tokens_cached != null ? ` (${m.tokens_cached.toLocaleString()} cached)` : "";
  const tokens = m.tokens_in !== null || m.tokens_out !== null
    ? `${(m.tokens_in ?? 0).toLocaleString()} in${cached} · ${(m.tokens_out ?? 0).toLocaleString()} out${m.tokens_estimated ? " (estimated)" : ""}`
    : null;
  return (
    <>
      {m.status === "cancelled" && (
        <div style={{ fontSize: 12, color: "var(--fg-mute)", marginTop: 6 }} data-testid="chat-stopped">Stopped. What arrived is kept.</div>
      )}
      {m.status === "error" && (
        <div role="alert" style={{ fontSize: 12.5, color: "var(--bad)", marginTop: 6 }} data-testid="chat-error">
          {m.error_detail || ERROR_TEXT[m.error_kind ?? ""] || "The reply failed."}
        </div>
      )}
      {/* A reply that kept its text but did not end normally: cut off at Max tokens or
          by a full context, or stopped by a budget before its next tool round. */}
      {m.status === "complete" && m.error_kind && (
        <div style={{ fontSize: 12, color: "var(--warn)", marginTop: 6 }} data-testid="chat-ended-early">
          {m.error_detail || ERROR_TEXT[m.error_kind] || "The reply ended early."}
        </div>
      )}
      {(m.model || tokens) && (
        <div className="chat-msg-meta">
          {m.model && <span className="mono">{m.model}</span>}
          {tokens && (
            <span
              data-testid="chat-msg-tokens"
              title={m.tokens_cached != null
                ? "Cached: input the provider had already read for an earlier request. It is part of the input count, and a billed provider usually charges less for it."
                : undefined}
            >
              {tokens} tokens
            </span>
          )}
        </div>
      )}
    </>
  );
}

/** Reasons why suggested action lines in a reply were dropped or adjusted (Decision 25 Step 3). */
function DroppedActionsNotice({ dropped }: { dropped: DroppedAction[] }) {
  if (!dropped.length) return null;
  const full = dropped.filter((d) => !d.partial);
  const partial = dropped.filter((d) => d.partial);
  const summarize = (items: DroppedAction[]) => {
    const counts = new Map<string, number>();
    for (const d of items) {
      const reason = d.reason || "could not be used";
      counts.set(reason, (counts.get(reason) ?? 0) + 1);
    }
    return Array.from(counts.entries())
      .map(([reason, n]) => (n > 1 ? `${n}× ${reason}` : reason))
      .join("; ");
  };
  return (
    <div style={{ fontSize: 12, color: "var(--warn)", marginTop: 6 }} data-testid="chat-dropped-actions">
      {full.length > 0 && (
        <div>
          {full.length === 1
            ? `1 suggestion could not be used: ${summarize(full)}.`
            : `${full.length} suggestions could not be used: ${summarize(full)}.`}
        </div>
      )}
      {partial.length > 0 && (
        <div>
          {partial.length === 1
            ? `1 suggestion was adjusted: ${summarize(partial)}.`
            : `${partial.length} suggestions were adjusted: ${summarize(partial)}.`}
        </div>
      )}
    </div>
  );
}

/** Made-up image/filter numbers or unknown guide links cited in prose (Decision 25 Step 3). */
function InvalidRefsNotice({ invalidRefs }: { invalidRefs: string[] }) {
  if (!invalidRefs.length) return null;
  const numberLabels: string[] = [];
  const docLabels: string[] = [];
  for (const ref of invalidRefs) {
    if (ref.startsWith("doc:")) docLabels.push(ref.slice(4));
    else numberLabels.push(ref.replace(":", " "));
  }
  return (
    <div style={{ fontSize: 12, color: "var(--warn)", marginTop: 6 }} data-testid="chat-invalid-refs">
      {numberLabels.length > 0 && (
        <div>Referenced numbers not issued by this chat (left unlinked): {numberLabels.join(", ")}.</div>
      )}
      {docLabels.length > 0 && (
        <div>Unknown guide links (left unlinked): {docLabels.join(", ")}.</div>
      )}
    </div>
  );
}
