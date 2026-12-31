import { create } from "zustand";
import type { QueryClient } from "@tanstack/react-query";
import toast from "react-hot-toast";
import {
  chatKey,
  chatsApi,
  chatsKey,
  openReplyStream,
  SendRefused,
  type ChatMessage,
  type ReplyEvent,
  type ToolCall,
} from "../api/chats";
import type { FilterSpec } from "../api/health";
import { PROVIDER_RUNTIME_KEY } from "../api/providers";
import { apiErrorDetail } from "../utils/apiError";

export interface AttachedFilter {
  spec: FilterSpec;
  label: string;
}

/** A reply being written, as the browser sees it. Lives here rather than in a
 *  component, so the stream survives a pane remount, a pane move or leaving the page
 *  (`docs/dev/analyst/chat-stream.md` § The stream lives outside React). */
export interface ChatStream {
  chatId: string;
  datasetId: string;
  /** The user's message, shown until the stored copy arrives. Null on a resume. */
  userText: string | null;
  /** Ids of the images sent with that message, for its optimistic row. */
  userImages: string[];
  /** Gallery filter sent with that message, for its optimistic row. */
  userFilter: AttachedFilter | null;
  userMessageId: number | null;
  /** The assistant row, known once `start` arrives. */
  messageId: number | null;
  text: string;
  phase: "connecting" | "streaming" | "ended";
  stopping: boolean;
  usage: { tokens_in: number; tokens_out: number; estimated: boolean; tokens_cached?: number | null } | null;
  /** The reply's tool calls stored so far (phase 3), from `start` and `tool_result`. */
  toolCalls: ToolCall[];
  /** Calls the model made whose results have not arrived: the tools running now. */
  running: { call_id: string; name: string; arguments: string }[];
  /** Shown when the reply is queued behind another LLM request on the same provider/server. */
  waitingReason: string | null;
}

/** Images one message may carry (the server refuses more). */
export const MAX_ATTACHED = 8;

interface ChatStore {
  /** By chat id; at most one reply runs per chat (the server's 409 says so too). */
  streams: Record<string, ChatStream>;
  /** The chat each dataset last showed, so a pane coming back to it reopens it. */
  openChat: Record<string, string>;
  setOpenChat: (datasetId: string, chatId: string | null) => void;
  /** Images waiting for a dataset's next chat message, by dataset id. Not persisted. */
  attached: Record<string, string[]>;
  /** Gallery filter waiting for a dataset's next chat message, by dataset id. Not persisted. */
  attachedFilter: Record<string, AttachedFilter | null>;
  /** Add images (deduped, in order, up to MAX_ATTACHED); returns how many did not fit. */
  attach: (datasetId: string, ids: string[]) => number;
  detach: (datasetId: string, id: string) => void;
  clearAttached: (datasetId: string) => void;
  attachFilter: (datasetId: string, spec: FilterSpec, label: string) => void;
  clearAttachedFilter: (datasetId: string) => void;
  /** The chat pane a gallery drag is over (its `data-chat-pane` key), so the pane can show
   *  itself as the drop target: the drag lives in another pane's tree (batch F4). */
  dropHover: string | null;
  setDropHover: (pane: string | null) => void;
  /** Latest 409 GPU-busy send refusal per chat id, surfaced inline in ChatStatusStrip. */
  gpuBusyNotice: Record<string, { message: string; at: number }>;
  clearGpuBusyNotice: (chatId: string) => void;
}

export const useChatStore = create<ChatStore>((set, get) => ({
  streams: {},
  openChat: {},
  attached: {},
  attachedFilter: {},
  dropHover: null,
  gpuBusyNotice: {},
  setDropHover: (pane) => set((s) => (s.dropHover === pane ? s : { dropHover: pane })),
  clearGpuBusyNotice: (chatId) =>
    set((s) => {
      if (!(chatId in s.gpuBusyNotice)) return s;
      const gpuBusyNotice = { ...s.gpuBusyNotice };
      delete gpuBusyNotice[chatId];
      return { gpuBusyNotice };
    }),
  attach: (datasetId, ids) => {
    const cur = get().attached[datasetId] ?? [];
    const next = [...cur];
    let left = 0;
    for (const id of new Set(ids)) {
      if (next.includes(id)) continue;
      if (next.length >= MAX_ATTACHED) left += 1;
      else next.push(id);
    }
    set((s) => ({ attached: { ...s.attached, [datasetId]: next } }));
    return left;
  },
  detach: (datasetId, id) =>
    set((s) => ({ attached: { ...s.attached, [datasetId]: (s.attached[datasetId] ?? []).filter((x) => x !== id) } })),
  clearAttached: (datasetId) =>
    set((s) => {
      if (!(datasetId in s.attached)) return s;
      const attached = { ...s.attached };
      delete attached[datasetId];
      return { attached };
    }),
  attachFilter: (datasetId, spec, label) =>
    set((s) => ({ attachedFilter: { ...s.attachedFilter, [datasetId]: { spec, label } } })),
  clearAttachedFilter: (datasetId) =>
    set((s) => {
      if (!(datasetId in s.attachedFilter)) return s;
      const attachedFilter = { ...s.attachedFilter };
      delete attachedFilter[datasetId];
      return { attachedFilter };
    }),
  setOpenChat: (datasetId, chatId) =>
    set((s) => {
      const openChat = { ...s.openChat };
      if (chatId) openChat[datasetId] = chatId;
      else delete openChat[datasetId];
      return { openChat };
    }),
}));

// The fetches themselves: outside the store's state, since an AbortController is not
// data a component renders. Keyed by chat id, like `streams`.
const controllers = new Map<string, AbortController>();
const resumed = new Set<number>();
// Chats being deleted: no resume may start for them (a refetch mid-delete can still
// show the reply `partial`, and its resume would 404 once the delete commits).
const forgotten = new Set<string>();

function patch(chatId: string, change: Partial<ChatStream>) {
  useChatStore.setState((s) => {
    const cur = s.streams[chatId];
    if (!cur) return s;
    return { streams: { ...s.streams, [chatId]: { ...cur, ...change } } };
  });
}

function drop(chatId: string, ac?: AbortController) {
  // A run drops only its own entry: a later run on the same chat may have replaced it.
  if (ac && controllers.get(chatId) !== ac) return;
  controllers.delete(chatId);
  useChatStore.setState((s) => {
    if (!(chatId in s.streams)) return s;
    const streams = { ...s.streams };
    delete streams[chatId];
    return { streams };
  });
}

function onEvent(qc: QueryClient, chatId: string, e: ReplyEvent) {
  const cur = useChatStore.getState().streams[chatId];
  if (!cur) return;
  switch (e.event) {
    case "start":
      patch(chatId, {
        messageId: e.data.message_id,
        userMessageId: e.data.user_message_id ?? cur.userMessageId,
        text: e.data.content,
        phase: "streaming",
        toolCalls: e.data.tool_calls ?? [],
        running: [],
        waitingReason: e.data.waiting_reason || null,
      });
      break;
    case "waiting_for_slot":
      patch(chatId, { waitingReason: e.data.reason || null });
      break;
    case "delta":
      patch(chatId, { text: cur.text + e.data.text, waitingReason: null });
      break;
    case "tool_call":
      patch(chatId, {
        running: [...cur.running, { call_id: e.data.call_id, name: e.data.name, arguments: e.data.arguments }],
        waitingReason: null,
      });
      break;
    case "tool_result": {
      // The first running call with this id: ids can repeat across rounds, not within one.
      const i = cur.running.findIndex((r) => r.call_id === e.data.call_id);
      patch(chatId, {
        toolCalls: [...cur.toolCalls, e.data],
        running: i < 0 ? cur.running : [...cur.running.slice(0, i), ...cur.running.slice(i + 1)],
      });
      // The call may have numbered images or filters the reply is about to cite, so
      // fetch the chat's numbers before the text that names them arrives.
      void qc.invalidateQueries({ queryKey: chatKey(chatId) });
      break;
    }
    case "usage":
      patch(chatId, { usage: e.data });
      break;
    case "done":
    case "error":
      patch(chatId, { text: e.data.content, phase: "ended", toolCalls: e.data.tool_calls ?? cur.toolCalls, running: [], waitingReason: null });
      break;
  }
}

/** The stored chat, then the stream entry dropped: in that order, so the reply never
 *  blinks out between the streamed copy and the stored one. */
async function settle(qc: QueryClient, s: ChatStream, ac: AbortController) {
  try {
    await Promise.all([
      qc.invalidateQueries({ queryKey: chatKey(s.chatId) }),
      qc.invalidateQueries({ queryKey: chatsKey(s.datasetId) }),
    ]);
  } finally {
    // The budget figures moved with the call, whatever it cost. Every chat's: today's
    // budget is shared by all of them. Refresh providers too in case first-use auto-probes
    // stored new verdicts during this turn.
    qc.invalidateQueries({ queryKey: ["chat-preview"] });
    qc.invalidateQueries({ queryKey: ["providers"] });
    qc.invalidateQueries({ queryKey: ["caption-check-options"] });
    qc.invalidateQueries({ queryKey: ["attributes"] });
    drop(s.chatId, ac);
  }
}

/** Open the stream and read it to the end in the background. The promise returned
 *  resolves as soon as the outcome of the request itself is known: true once the
 *  server accepted it, false when it refused or could not be reached (nothing stored). */
function run(qc: QueryClient, stream: ChatStream, url: string, method: "POST" | "GET", body?: unknown): Promise<boolean> {
  const ac = new AbortController();
  controllers.set(stream.chatId, ac);
  useChatStore.setState((s) => ({ streams: { ...s.streams, [stream.chatId]: stream } }));
  let opened = false;
  let accept: (ok: boolean) => void = () => {};
  const accepted = new Promise<boolean>((resolve) => { accept = resolve; });

  void (async () => {
    try {
      await openReplyStream(
        url,
        { method, body, signal: ac.signal },
        (e) => onEvent(qc, stream.chatId, e),
        () => { opened = true; accept(true); },
      );
    } catch (err) {
      if (ac.signal.aborted) {
        // Our own abort (the chat is being deleted): nothing to report.
      } else if (err instanceof SendRefused) {
        if (method === "POST" && err.status === 409 && err.code === "gpu_busy") {
          useChatStore.setState((s) => ({
            gpuBusyNotice: { ...s.gpuBusyNotice, [stream.chatId]: { message: err.message, at: Date.now() } },
          }));
          void qc.invalidateQueries({ queryKey: PROVIDER_RUNTIME_KEY });
        }
        toast.error(err.message);
      } else if (opened) {
        // The connection dropped mid-reply. The server keeps writing it, so the stored
        // row (refetched below) shows what arrived, and reopening the chat resumes it:
        // the reply may resume again, since this was not the ended-as-partial loop.
        if (stream.messageId !== null) resumed.delete(stream.messageId);
        const id = useChatStore.getState().streams[stream.chatId]?.messageId;
        if (id) resumed.delete(id);
        toast.error("Lost the connection to the reply. Reopen the chat to pick it back up.");
      } else {
        toast.error(apiErrorDetail(err, "Could not reach Crucible's server."));
      }
    } finally {
      accept(opened);
      // Aborted: the chat is being deleted and `forgetStream` already dropped the entry.
      // A refetch now could show the reply still `partial` and start a resume.
      if (!ac.signal.aborted) {
        const last = useChatStore.getState().streams[stream.chatId] ?? stream;
        await settle(qc, last, ac);
      }
    }
  })();
  return accepted;
}

/** Send a message and stream the reply. Resolves false when the server refused the
 *  send (nothing was stored), so the composer can keep the draft. */
export function sendMessage(
  qc: QueryClient, datasetId: string, chatId: string, content: string,
  imageIds: string[] = [], filter: AttachedFilter | null = null,
): Promise<boolean> {
  if (useChatStore.getState().streams[chatId]) return Promise.resolve(false);
  useChatStore.getState().clearGpuBusyNotice(chatId);
  return run(qc, {
    chatId, datasetId, userText: content, userImages: imageIds, userFilter: filter, userMessageId: null, messageId: null,
    text: "", phase: "connecting", stopping: false, usage: null, toolCalls: [], running: [], waitingReason: null,
  }, `/chats/${chatId}/messages`, "POST", {
    content, image_ids: imageIds, ...(filter ? { filter_spec: filter.spec } : {}),
  });
}

/** Pick a reply that is still being written back up, after a reload or on reopening a
 *  chat. A reply that ended meanwhile answers with its final event at once. */
export function resumeReply(qc: QueryClient, datasetId: string, chatId: string, messageId: number) {
  // Once per reply per page load. A row left `partial` with no run behind it (the
  // startup sweep has not seen it yet) would otherwise resume, refetch as `partial`
  // and resume again, forever.
  if (useChatStore.getState().streams[chatId] || resumed.has(messageId) || forgotten.has(chatId)) return;
  resumed.add(messageId);
  void run(qc, {
    chatId, datasetId, userText: null, userImages: [], userFilter: null, userMessageId: null, messageId,
    text: "", phase: "connecting", stopping: false, usage: null, toolCalls: [], running: [], waitingReason: null,
  }, `/chats/${chatId}/messages/${messageId}/stream`, "GET");
}

/** Stop a reply, keeping what arrived. The stream then ends with the stored message. */
export async function stopReply(chatId: string, messageId: number): Promise<ChatMessage | null> {
  patch(chatId, { stopping: true });
  try {
    return await chatsApi.cancel(chatId, messageId);
  } catch (err) {
    patch(chatId, { stopping: false });
    toast.error(apiErrorDetail(err, "Could not stop the reply"));
    return null;
  }
}

/** Stop listening without stopping the reply: for a chat being deleted, whose stream
 *  the server ends itself. */
export function forgetStream(chatId: string) {
  forgotten.add(chatId);
  controllers.get(chatId)?.abort();
  useChatStore.getState().clearGpuBusyNotice(chatId);
  drop(chatId);
}

/** The delete failed: the chat may resume again. `forgetStream` dropped a live reply
 *  before the DELETE, so refetch the chat and pick a still-partial reply back up. */
export async function unforgetStream(qc: QueryClient, datasetId: string, chatId: string) {
  forgotten.delete(chatId);
  await qc.invalidateQueries({ queryKey: chatKey(chatId) });
  // A refetch that failed leaves the old copy in the cache. The delete may have gone
  // through with only its answer lost, and a resume would then ask for a chat that is gone.
  if (qc.getQueryState(chatKey(chatId))?.status !== "success") return;
  const messages = qc.getQueryData<{ messages: ChatMessage[] }>(chatKey(chatId))?.messages;
  const last = messages?.[messages.length - 1];
  if (last?.role === "assistant" && last.status === "partial") {
    resumed.delete(last.id);
    resumeReply(qc, datasetId, chatId, last.id);
  }
}
