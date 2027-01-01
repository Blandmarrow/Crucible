import client from "./client";
import { apiErrorDetail } from "../utils/apiError";
import type { FilterSpec } from "./health";
import type { AnalystPlan } from "./plans";

/** What the analyst's context can carry, each behind its own toggle. `images` is sent only
 *  when the provider's Send images switch is on and the model has passed the vision check
 *  (`ContextPreview.images` says which). Mirrors `backend/schemas/chat.py::PRIVACY_CATEGORIES`. */
export const PRIVACY_CATEGORIES = ["numbers", "identity", "notes", "tags", "captions", "file_names", "sources", "prompts", "images"] as const;
export type PrivacyCategory = (typeof PRIVACY_CATEGORIES)[number];
export type Privacy = Partial<Record<PrivacyCategory, boolean>>;

export const PRIVACY_LABELS: Record<PrivacyCategory, { label: string; help: string }> = {
  numbers: { label: "Numbers", help: "Counts, distributions and the findings" },
  identity: { label: "Name and goal", help: "The dataset's name and what it is for" },
  notes: { label: "Notes", help: "This dataset's notes, About me, and attached reference docs" },
  tags: { label: "Tags", help: "The most common tags in tag-style captions, and an image's labels and detections" },
  captions: { label: "Captions", help: "A sample of up to 20 captions (this also reveals tags)" },
  file_names: { label: "File names", help: "Images' file names and subfolders, never a full path" },
  sources: { label: "Sources", help: "Where images came from: source names and custom license text, never URLs or attributions" },
  prompts: { label: "Prompts", help: "The generation prompts stored with an image, when the analyst looks one up" },
  images: { label: "Images", help: "Images from this dataset, which the model looks at. Sent only when the provider's Send images is on and the model has passed the vision check." },
};

export interface Chat {
  id: string;
  dataset_id: string;
  title: string;
  provider_id: string | null;
  model: string;
  /** The chat's own override; null follows the provider. */
  privacy: Privacy | null;
  created_at: string;
  updated_at: string;
  message_count: number;
}

export type MessageStatus = "complete" | "partial" | "cancelled" | "error";

export interface CategoryManifest {
  sent: boolean;
  chars: number;
  items: number;
}

export interface ContextManifest {
  categories: Record<string, CategoryManifest>;
  privacy_source: "chat" | "provider" | "none";
  history_messages: number;
  history_dropped: number;
  history_withheld: number;
  total_chars: number;
  estimated_tokens: number;
  /** What this send may carry, in characters (docs/dev/analyst/chat-history.md § Sizing to
   *  the window); null on a manifest stored before it was sized. */
  history_budget_chars?: number | null;
  tool_turn_chars?: number | null;
  tool_result_chars?: number | null;
  max_tool_rounds?: number | null;
  max_calls_per_round?: number | null;
  max_images_per_reply?: number | null;
  sizing?: "default" | "window" | "billed cap" | "local ceiling" | null;
  note_numbers: Record<string, string[]>;
  /** The tools the request offered (phase 3); absent on a reply stored before them. */
  tools_offered?: string[];
  /** Why tools were omitted when eligible (e.g. "context_window"). */
  tools_omitted_reason?: "context_window" | null;
  /** How many tool calls the reply made. */
  tool_calls?: number;
}

/** One tool call a reply made and exactly what its result sent the model
 *  (docs/dev/analyst/tool-loop.md). Key it on `id`: `call_id` can repeat across rounds. */
export interface ToolCall {
  id: number;
  round: number;
  call_id: string;
  name: string;
  /** The raw text the model sent, valid JSON or not. */
  arguments: string;
  /** Whether the tool ran, not whether it found anything. */
  status: "ok" | "error";
  result_text: string;
  categories: string[] | null;
  chars: number;
  /** The images whose pixels went with the call, by the chat's numbers (batch F3). */
  images?: number[] | null;
}

export type NoteSection = "preference" | "decision" | "open_item" | "about_me";
export type SettingField = "goal" | "target_resolution" | "caption_token_limit" | "license";

/** One change a reply proposed: to the notes, to a dataset field (`set`), or a
 *  finding's dismissal (docs/dev/analyst/proposals.md). */
export interface Proposal {
  id: number;
  seq: number;
  op: "add" | "edit" | "remove" | "set" | "dismiss";
  /** A note section; for `set`, the field; for `dismiss`, "dismissal". */
  section: NoteSection | SettingField | "dismissal";
  /** Edit and remove: the note the reply's numbering named, and its text then.
   *  Set: the field's value when the reply was stored ("" when unset). */
  target_item_id: string | null;
  target_text: string | null;
  /** Add and edit: the proposed text. Set: the value. Dismiss: the reason. */
  new_text: string | null;
  /** Dismiss: the finding. */
  finding_id: string | null;
  /** Set on the licence: images using the default when the reply was stored. */
  count_at_proposal: number | null;
  status: "pending" | "accepted" | "rejected" | "stale";
  applied_item_id: string | null;
}

export const NOTE_SECTION_LABELS: Record<NoteSection, string> = {
  preference: "Preferences",
  decision: "Decisions",
  open_item: "Open items",
  about_me: "About me",
};

export const SETTING_FIELD_LABELS: Record<SettingField, string> = {
  goal: "the goal",
  target_resolution: "the target resolution",
  caption_token_limit: "the caption token limit",
  license: "the default license",
};

export type ActionStatus = "pending" | "rejected" | "running" | "done" | "partial" | "failed" | "stale" | "undone";

/** One action a reply proposed, run only when the user confirms it, after a snapshot
 *  unless the user's setting says not (docs/dev/analyst/actions.md and
 *  docs/dev/analyst/action-lifecycle.md). */
export interface Action {
  id: number;
  seq: number;
  action: string;
  /** What it acts on: a finding, a filter number or image numbers (batch D), every
   *  image (`all`, batch E), custom content groups (`content_groups`, Decision 24), or a
   *  global quality flag threshold (`threshold`, Decision 25 Step 16). */
  scope_kind: "finding" | "filter" | "images" | "all" | "content_groups" | "threshold";
  finding_id: string | null;
  scope_refs: { filter?: number; images?: number[]; ops?: Record<string, unknown>[]; prompt?: string; style?: string; setting_key?: string; value?: number } | null;
  /** A label action's label name, a folder path (`""` for root), `set_threshold`'s setting key, or a caption edit's text to find / tag to merge. */
  arg: string | null;
  /** A caption edit's replacement (`""` deletes), the tag to keep (batch E), or `set_threshold`'s formatted value. */
  arg2: string | null;
  /** Done (or partial with saved changes), by an action with its own Undo. */
  undoable: boolean;
  /** False for an action that changes no image (look_for, update_content_groups, set_threshold). */
  changes_images: boolean;
  /** What the card refreshes after an action with no job runs or is undone. */
  invalidates: "labels" | "captions" | "subfolders" | "content_groups" | "thresholds" | null;
  /** The heading at the count the reply proposed; a pending card's preview has the
   *  count as it is now. */
  title: string;
  count_at_proposal: number;
  choice: Record<string, string> | null;
  status: ActionStatus;
  /** The `analyst_action` job, once confirmed. */
  job_id: string | null;
  /** The snapshot it took first. */
  version_id: string | null;
  /** `score`: `{images, checks, score_job_id, aesthetic_model}`; `caption_uncaptioned`:
   *  `{images, model, caption_job_id}`; `check_captions`: `{images, model, check_job_id}`;
   *  the file actions add a `summary` sentence. */
  result: Record<string, unknown> | null;
  error: string | null;
  /** Whether confirm planned a snapshot: null until confirmed, and on actions confirmed
   *  before the setting existed, which all took one. */
  snapshot: boolean | null;
}

/** A choice the card asks for, from options the server gives. */
export interface ActionChoice {
  key: string;
  label: string;
  /** `note` and `warning` are shown while the option is the one picked: the style a
   *  captioning model will use, and a model that sends the images away or bills. */
  options: { value: string; label: string; note?: string | null; warning?: string | null }[];
  /** Pre-selected, or null to make the user pick. For `multiple`, comma-separated values. */
  default: string | null;
  note: string | null;
  /** True for a checkbox group serialized as comma-separated values. */
  multiple?: boolean;
  /** Shown and required only while choice `when_key` includes `when_value`. */
  when_key?: string | null;
  when_value?: string | null;
}

/** What confirming would do now. Fetching it changes nothing. */
export interface ActionPreview {
  action: Action;
  title: string;
  count: number;
  filter_spec: FilterSpec | null;
  choices: ActionChoice[];
  /** `score`: `{checks: string[]}`; a caption edit: `{examples: {before, after}[]}`, up to
   *  three; any action may add `notes: string[]`, shown as they are. */
  detail: Record<string, unknown>;
  /** The card's thumbnails: the first 12 images, or all of an image scope (at most 100). */
  sample_ids: string[];
  /** Crucible's words for a filter or image scope ("filter 3"); null for a finding. */
  scope_words: string | null;
  /** The action has its own Undo on the card, and takes no snapshot. */
  undo: boolean;
  /** False for an action that changes no image (look_for, update_content_groups, set_threshold), and so takes no snapshot. */
  changes_images: boolean;
  /** An action that asks about the snapshot (an in-place upscale with the setting off):
   *  the choice it depends on, and per value the plans Confirm may send; two means both
   *  buttons. `snapshot_refusal` is shown for a value whose one plan is a snapshot while
   *  versioning is off. */
  snapshot_key: string | null;
  /** The value of that choice that overwrites the originals ("replace"). */
  snapshot_asks: string | null;
  snapshot_plans: Record<string, boolean[]> | null;
  /** True when the action unconditionally asks about a snapshot when the setting is off (`recaption`). */
  snapshot_asks_always?: boolean;
  snapshot_options?: boolean[] | null;
  snapshot_refusal: string | null;
  versioning_mode: string;
  /** Whether confirming now would take a snapshot first: the Settings → Analyst setting,
   *  or always for the action that deletes files. Sent back with Confirm. */
  snapshot: boolean;
  /** Why Confirm would be refused now; empty when it would go ahead. */
  refusals: string[];
  /** The finding has gone since the reply. */
  stale: boolean;
}

/** One image from a `recaption` 5-image trial, with its newly written caption. */
export interface RecaptionTrialSample {
  id: string;
  filename: string;
  caption_text: string;
  /** False when the trial did not write a new caption for this image (included in Run the rest). */
  captioned?: boolean;
}

/** Preview for continuing a completed `recaption` trial onto the remaining images. */
export interface RecaptionContinuePreview {
  trial_samples: RecaptionTrialSample[];
  remaining_count: number;
  model_label: string;
  model_warning: string | null;
  detail: Record<string, unknown>;
  versioning_mode: string;
  snapshot: boolean;
  snapshot_asks_always: boolean;
  snapshot_options: boolean[];
  snapshot_refusal: string | null;
  refusals: string[];
  trial_job_status: string | null;
}

/** A reply's `crucible-notes`, `crucible-actions`, `crucible-content-groups`, and
 *  `crucible-recaption` blocks, closed or not: hidden from the displayed text, which
 *  shows the parsed proposals and action cards instead. A closing fence counts only at
 *  the start of a line; the end of the text closes an unclosed block. */
const BLOCKS = /```[ \t]*crucible-(?:notes|actions|content-groups|recaption)[ \t]*\r?\n[\s\S]*?(?:^[ \t]*```|(?![\s\S]))/gim;
/** A fence line still arriving at the end of a reply being written, such as
 *  "```crucible-no": hidden until its newline shows what it opens. */
const PARTIAL_FENCE = /(^|\n)[ \t]*```[^\n]*$/;
export function stripBlocks(text: string, writing = false): string {
  const shown = writing ? text.replace(PARTIAL_FENCE, "$1") : text;
  return shown.replace(BLOCKS, "").replace(/\n{3,}/g, "\n\n").trim();
}

/** What "Ask it to note this" sends: a narrow follow-up for a model that agreed to
 *  something but wrote no block. */
export const ASK_FOR_NOTES =
  "Please write the crucible-notes block for what we agreed, and nothing else.";

/** Why one suggested action line in a reply could not be used or was adjusted (Decision 25 Step 3). */
export interface DroppedAction {
  action: string | null;
  reason: string;
  partial?: boolean;
}

/** Highest committed `ChatRef.n` per kind when an assistant reply finished. */
export interface RefsCeiling {
  image: number;
  filter: number;
}

export interface ChatMessage {
  id: number;
  seq: number;
  role: "user" | "assistant";
  content: string;
  /** The chat's image numbers attached to a user message, or null when none. */
  attachments?: number[] | null;
  /** The chat's filter number attached to a user message, or null when none. */
  attached_filter?: number | null;
  status: MessageStatus;
  error_kind: string | null;
  error_detail: string | null;
  model: string | null;
  tokens_in: number | null;
  tokens_out: number | null;
  tokens_estimated: boolean;
  /** The part of `tokens_in` the server read from its prompt cache; null when it did
   *  not say, which is not 0 (docs/dev/analyst/request-cost.md). */
  tokens_cached?: number | null;
  context_manifest: ContextManifest | null;
  /** Finding ids for the strip under a reply, chosen by Crucible. */
  related_findings: string[] | null;
  /** Why suggested action lines in this reply could not be used (Decision 25 Step 3). */
  dropped_actions?: DroppedAction[] | null;
  /** Unissued image/filter ref tags cited in prose (e.g. "filter:8"), left unlinked. */
  invalid_refs?: string[] | null;
  /** Highest committed ref numbers per kind when this reply finished, scoping chips. */
  refs_ceiling?: RefsCeiling | null;
  /** The reply's note proposals; empty on a user message. */
  proposals: Proposal[];
  /** The reply's proposed actions; empty on a user message. */
  actions: Action[];
  /** The reply's proposed Plan-and-Run curation plans; empty when none. */
  plans?: AnalystPlan[];
  /** The reply's tool calls, in order; empty when it made none. */
  tool_calls: ToolCall[];
  created_at: string;
}

/** An image number the chat gave out (docs/dev/analyst/refs.md). `image_id` and
 *  `file_name` are null once the image has left the dataset. */
export interface ImageRef {
  n: number;
  image_id: string | null;
  file_name: string | null;
}

/** A filter number the chat gave out: the spec the gallery opens, and Crucible's own
 *  words for it. `replaced` is true when it names a content group replaced by a regroup;
 *  `is_set` marks a fixed image set, and `gone` is true when that set has been deleted. */
export interface FilterRef {
  n: number;
  spec: FilterSpec;
  label: string;
  replaced?: boolean;
  is_set?: boolean;
  gone?: boolean;
}

/** Lightweight lookup of a fixed image set for the gallery chip. */
export interface ImageSetInfo {
  id: string;
  exists: boolean;
  kind: string | null;
  label: string;
  part: string | null;
  member_count: number;
  part_counts?: Record<string, number>;
}

export interface ChatRefs {
  images: ImageRef[];
  filters: FilterRef[];
}

export interface ChatDetail extends Chat {
  messages: ChatMessage[];
  /** Every image and filter number the chat gave out, for the reply's chips. */
  refs: ChatRefs;
}

export interface Budget {
  billed: boolean;
  /** The most the next send could use: its context plus a full-length reply. */
  estimate: number;
  chat_used: number;
  chat_budget: number;
  day_used: number;
  day_budget: number;
  would_exceed: boolean;
}

/** Where a context size came from (`backend/services/context_window.py`). */
export type ContextSource = "typed" | "server" | "not_loaded" | "unknown";

/** How the next send sits in the model's context window: the composer's meter. A
 *  warning only, never a refusal. */
export interface ContextFit {
  /** The window, or null when neither the user nor the server gave one. */
  window: number | null;
  source: ContextSource;
  detail: string;
  /** The request's estimate, characters ÷ 4. */
  prompt: number;
  /** Max tokens: the reply's own room. */
  reply_reserve: number;
  /** What a reply that uses tools may add to its later requests; 0 with no tools.
   *  Shown, not counted in `state`. */
  tool_reserve: number;
  state: "ok" | "tight" | "over" | "unknown";
}

/** A message's content when it carries images: text and image parts in order. */
export type ContentPart =
  | { type: "text"; text: string }
  | { type: "image"; number: number; image_id: string };

export interface ContextPreview {
  messages: { role: "system" | "user" | "assistant"; content: string | ContentPart[] }[];
  manifest: ContextManifest;
  privacy: Record<PrivacyCategory, boolean>;
  budget: Budget;
  /** Null when the chat has no provider yet. */
  context: ContextFit | null;
  /** Whether images could be sent to this chat's model, and if not, why. `reason` is null
   *  exactly when `sendable` is true. */
  images: { sendable: boolean; reason: ImagesReason | null; view_per_call: number; view_per_reply: number };
  /** True when chat auto-probing is paused after a model-side inconclusive attempt. */
  tools_probe_held_off?: boolean;
  vision_probe_held_off?: boolean;
  /** Attached ids left out because they are no longer images of the chat's dataset
   *  (deleted or moved since they were attached); the page takes them out of the draft. */
  dropped_images: string[];
  /** True when the attached gallery filter referred to a deleted video/run or replaced
   *  content group; the page clears it from the draft. */
  dropped_filter?: boolean;
  /** Disabled privacy categories whose words appear in the attached gallery filter. */
  filter_privacy_warnings?: PrivacyCategory[];
}

export type ImagesReason = "no_provider" | "privacy" | "send_images" | "unchecked" | "failed" | "capped_by_probe";

export interface ChatUpdate {
  title?: string;
  provider_id?: string | null;
  model?: string;
  /** null clears the override. Never sent with `provider_id`: the server refuses that. */
  privacy?: Privacy | null;
}

export const chatsKey = (datasetId: string) => ["chats", datasetId] as const;
export const chatKey = (chatId: string) => ["chat", chatId] as const;
export const chatPreviewKey = (chatId: string) => ["chat-preview", chatId] as const;
export const actionPreviewKey = (chatId: string, actionId: number) => ["chat-action-preview", chatId, actionId] as const;
export const actionContinuePreviewKey = (chatId: string, actionId: number) =>
  ["chat-action-preview", "continue", chatId, actionId] as const;
export const imageSetKey = (datasetId: string, setId: string, part?: string) =>
  ["image-set", datasetId, setId, part ?? ""] as const;

export const chatsApi = {
  list: (datasetId: string) => client.get<Chat[]>(`/datasets/${datasetId}/chats`).then((r) => r.data),
  create: (datasetId: string, body: { title?: string; provider_id?: string | null; model?: string }) =>
    client.post<Chat>(`/datasets/${datasetId}/chats`, body).then((r) => r.data),
  get: (chatId: string) => client.get<ChatDetail>(`/chats/${chatId}`).then((r) => r.data),
  update: (chatId: string, body: ChatUpdate) => client.patch<Chat>(`/chats/${chatId}`, body).then((r) => r.data),
  remove: (chatId: string) => client.delete(`/chats/${chatId}`),
  preview: (chatId: string, draft: string, imageIds: string[], filterSpec?: FilterSpec | null, signal?: AbortSignal) =>
    client.post<ContextPreview>(
      `/chats/${chatId}/preview-context`,
      { draft, image_ids: imageIds, ...(filterSpec ? { filter_spec: filterSpec } : {}) },
      { signal },
    ).then((r) => r.data),
  actOnProposal: (chatId: string, proposalId: number, action: "accept" | "reject" | "undo") =>
    client.post<Proposal>(`/chats/${chatId}/proposals/${proposalId}/${action}`).then((r) => r.data),
  actionPreview: (chatId: string, actionId: number) =>
    client.get<ActionPreview>(`/chats/${chatId}/actions/${actionId}/preview`).then((r) => r.data),
  confirmAction: (chatId: string, actionId: number, body: { expected_count: number; choice: Record<string, string>; detail: Record<string, unknown>; snapshot: boolean }) =>
    client.post<Action>(`/chats/${chatId}/actions/${actionId}/confirm`, body).then((r) => r.data),
  actionContinuePreview: (chatId: string, actionId: number) =>
    client.get<RecaptionContinuePreview>(`/chats/${chatId}/actions/${actionId}/continue-preview`).then((r) => r.data),
  continueAction: (chatId: string, actionId: number, body: { expected_count: number; detail: Record<string, unknown>; snapshot: boolean }) =>
    client.post<Action>(`/chats/${chatId}/actions/${actionId}/continue`, body).then((r) => r.data),
  actOnAction: (chatId: string, actionId: number, verb: "reject" | "undo") =>
    client.post<Action>(`/chats/${chatId}/actions/${actionId}/${verb}`).then((r) => r.data),
  cancel: (chatId: string, messageId: number) =>
    client.post<ChatMessage>(`/chats/${chatId}/messages/${messageId}/cancel`).then((r) => r.data),
  getImageSet: (datasetId: string, setId: string, part?: string) =>
    client.get<ImageSetInfo>(`/datasets/${datasetId}/image-sets/${setId}`, { params: part ? { part } : undefined }).then((r) => r.data),
};

/** One server-sent event from a reply's stream (`docs/dev/analyst/sending.md` § Events). */
export type ReplyEvent =
  | { event: "start"; data: { chat_id: string; message_id: number; user_message_id: number | null; content: string; tool_calls?: ToolCall[]; waiting_reason?: string } }
  | { event: "waiting_for_slot"; data: { reason: string } }
  | { event: "delta"; data: { text: string } }
  /** A tool call the model made, before it runs. */
  | { event: "tool_call"; data: { round: number; call_id: string; name: string; arguments: string } }
  /** The call stored, with what its result sent. */
  | { event: "tool_result"; data: ToolCall }
  | { event: "usage"; data: { tokens_in: number; tokens_out: number; estimated: boolean; tokens_cached?: number | null } }
  | { event: "done" | "error"; data: ChatMessage };

/** A refusal before the stream opened (no provider, a reply already running, a
 *  budget): the server's own reason, read as `apiErrorDetail` reads an axios error. */
export class SendRefused extends Error {
  status: number;
  readonly code?: string;
  constructor(status: number, message: string, code?: string) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

/** The longest the reply stream may send nothing at all, keep-alives included. */
const STREAM_IDLE_MS = 60_000;

/** Open a reply's event stream: `POST …/messages` to send, or `GET …/stream` to pick a
 *  running reply back up. `EventSource` cannot send a body, so this is `fetch` and a
 *  stream reader. Resolves once the stream ends; a refusal throws `SendRefused`. */
export async function openReplyStream(
  url: string,
  init: { method: "POST" | "GET"; body?: unknown; signal?: AbortSignal },
  onEvent: (e: ReplyEvent) => void,
  /** The server accepted the request and the stream is open. */
  onOpen?: () => void,
): Promise<void> {
  const res = await fetch(`/api/v1${url}`, {
    method: init.method,
    headers: init.body === undefined ? { Accept: "text/event-stream" } : { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: init.body === undefined ? undefined : JSON.stringify(init.body),
    signal: init.signal,
  });
  if (!res.ok || !res.body) {
    let data: unknown = null;
    try { data = await res.json(); } catch { /* not JSON: fall back to the status */ }
    // The same parsing as an axios error, so a 422's field list reads the same way.
    const message = apiErrorDetail({ response: { data } }, `The request failed (${res.status})`);
    const code = res.headers.get("x-crucible-error-code") ?? undefined;
    throw new SendRefused(res.status, message, code);
  }

  onOpen?.();
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  // A stream that goes quiet without erroring (a proxy holding the socket open) would
  // leave the composer on "Stop" for good. The server pings every 15 s (sse-starlette's
  // default), so a minute without one byte, keep-alive included, means it is gone.
  let stalled = false;
  let idle: ReturnType<typeof setTimeout> | undefined;
  const arm = () => {
    clearTimeout(idle);
    idle = setTimeout(() => { stalled = true; void reader.cancel(); }, STREAM_IDLE_MS);
  };
  arm();
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      arm();
      buffer += value;
      // Events end with a blank line; sse-starlette writes CRLF.
      const blocks = buffer.split(/\r?\n\r?\n/);
      buffer = blocks.pop() ?? "";
      for (const block of blocks) {
        const parsed = parseEvent(block);
        if (parsed) onEvent(parsed);
      }
    }
  } finally {
    clearTimeout(idle);
  }
  // The caller reads this as a lost connection and reconciles from the server.
  if (stalled) throw new Error("The reply stream went quiet");
  const tail = parseEvent(buffer);
  if (tail) onEvent(tail);
}

function parseEvent(block: string): ReplyEvent | null {
  let event = "message";
  const data: string[] = [];
  for (const line of block.split(/\r?\n/)) {
    if (!line || line.startsWith(":")) continue; // a keep-alive comment
    const colon = line.indexOf(":");
    const field = colon === -1 ? line : line.slice(0, colon);
    let value = colon === -1 ? "" : line.slice(colon + 1);
    if (value.startsWith(" ")) value = value.slice(1);
    if (field === "event") event = value;
    else if (field === "data") data.push(value);
  }
  if (!data.length) return null;
  try {
    return { event, data: JSON.parse(data.join("\n")) } as ReplyEvent;
  } catch {
    return null;
  }
}
