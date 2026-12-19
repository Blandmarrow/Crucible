import { useId, useState, type ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import toast from "react-hot-toast";
import { PRIVACY_CATEGORIES, PRIVACY_LABELS, type PrivacyCategory } from "../../api/chats";
import { APP_NOTES_KEY } from "../../api/notes";
import { providersApi, type ProviderOut } from "../../api/providers";
import { settingsApi, type Thresholds } from "../../api/settings";
import { apiErrorDetail } from "../../utils/apiError";
import NumberField from "../common/NumberField";
import { NOTES_WARN_SHARE, notesTokens } from "../health/notesShare";
import ToolCheck from "../providers/ToolCheck";
import OtherModelsChecked from "../providers/OtherModelsChecked";
import { TOOL_VERDICT } from "../providers/probeVerdicts";
import CopySwap from "../common/CopySwap";
import HelpTip from "../common/HelpTip";
import { useCopyMode } from "../../utils/copyReview";

const MIN_BUDGET = 1_000;
const MAX_BUDGET = 2 ** 31 - 1;
const clampBudget = (n: number) => Math.min(MAX_BUDGET, Math.max(MIN_BUDGET, Math.round(n)));

/** Settings → Analyst: the two token budgets, what each provider may be sent by
 *  default, and whether its model may call tools. The rules behind them are
 *  docs/dev/analyst/chat.md § Privacy: three layers, docs/dev/analyst/sending.md
 *  § Budgets and docs/dev/analyst/tools.md § The probe. */
export default function AnalystPanel() {
  const copyMode = useCopyMode();
  return (
    <div className="panel-b" style={{ display: "flex", flexDirection: "column", gap: 24 }}>
      <p style={{ fontSize: 12.5, color: "var(--fg-mute)", margin: 0 }}>
        <CopySwap
          before="The analyst is the chat on each dataset's Analyst page. It reads the dataset's findings, and whatever else the settings below allow, and suggests what to do."
          after="Configure token budgets, history limits, snapshots, and privacy defaults for each dataset's Analyst chat."
        />
      </p>
      <Budgets />
      <NotesLimits />
      <HistoryLimit
        field="analyst_local_history_chars"
        fallback={96_000}
        title="History for local providers"
        text={copyMode === "before" ? (
          <>
            The most of the conversation so far a free provider is sent with each message, and the most a
            reply's tool lookups may add, however large its model's context. More history means the analyst
            remembers more of a long chat, and a local model takes longer over every message. A smaller
            context holds it lower. With the context size unknown, up to 6,000 tokens are sent.
          </>
        ) : (
          <>
            Max chat history sent to a free or local provider on each message.
            <HelpTip label="About local history limit" title="Local history limit">
              Caps both prior chat messages and tool lookups added during a reply. Larger limits keep
              more context in long chats, but slow down local models. If the model's context size is
              smaller or unknown, Crucible caps history lower (up to 6,000 tokens when unknown).
            </HelpTip>
          </>
        )}
      />
      <HistoryLimit
        field="analyst_billed_history_chars"
        fallback={24_000}
        title="History for billed providers"
        text={copyMode === "before" ? (
          <>
            How much of the conversation so far a billed provider is sent with each message, and how much a
            reply's tool lookups may add. More history means the analyst remembers more of a long chat, and
            each message costs more.
          </>
        ) : (
          <>
            Max chat history sent to a billed provider on each message.
            <HelpTip label="About billed history limit" title="Billed history limit">
              Caps both prior chat messages and tool lookups added during a reply. Higher limits
              remember more of long conversations, at higher per-message token cost.
            </HelpTip>
          </>
        )}
      />
      <ActionSnapshots />
      <ProviderPrivacy />
      <div style={{ fontSize: 12, color: "var(--fg-mute)" }}>
        <CopySwap
          before={
            <>
              <strong style={{ color: "var(--fg)" }}>Reasoning models need room.</strong> A model that thinks
              before it answers spends its thinking from the same Max tokens as the reply. Gemini 2.5 Flash
              stopped after two sentences at 1,024 and finished at 2,048. If replies end early with “cut off
              at Max tokens”, raise the provider's Max tokens on the LLM Providers tab.
            </>
          }
          after={
            <>
              <strong style={{ color: "var(--fg)" }}>Tip for reasoning models:</strong>{" "}
              Thinking tokens count against Max tokens. If replies cut off early, raise Max tokens on the LLM Providers tab.
            </>
          }
        />
      </div>
    </div>
  );
}

function Budgets() {
  const qc = useQueryClient();
  const uid = useId();
  const { data: thresholds } = useQuery({ queryKey: ["settings", "thresholds"], queryFn: settingsApi.getThresholds, staleTime: 60_000 });
  const [draft, setDraft] = useState<Pick<Thresholds, "analyst_chat_budget_tokens" | "analyst_daily_budget_tokens"> | null>(null);
  const chat = draft?.analyst_chat_budget_tokens ?? thresholds?.analyst_chat_budget_tokens ?? 200_000;
  const daily = draft?.analyst_daily_budget_tokens ?? thresholds?.analyst_daily_budget_tokens ?? 1_000_000;
  const changed = !!thresholds && (chat !== thresholds.analyst_chat_budget_tokens || daily !== thresholds.analyst_daily_budget_tokens);

  const save = useMutation({
    mutationFn: () => settingsApi.updateThresholds({ analyst_chat_budget_tokens: chat, analyst_daily_budget_tokens: daily }),
    onSuccess: (data) => {
      qc.setQueryData(["settings", "thresholds"], data);
      setDraft(null);
      // Every open chat's budget line reads these.
      qc.invalidateQueries({ queryKey: ["chat-preview"] });
      toast.success("Budgets saved");
    },
    onError: (err) => toast.error(apiErrorDetail(err, "Could not save the budgets")),
  });

  return (
    <section>
      <h3 style={{ fontSize: 13, fontWeight: 600, margin: "0 0 4px" }}>Token budgets</h3>
      <p style={{ fontSize: 12, color: "var(--fg-mute)", margin: "0 0 10px" }}>
        <CopySwap
          before="Only a billed provider meets these; a free one is never capped. Before each send Crucible adds the context to a full-length reply, and refuses the send if that could pass either budget. A deleted chat's tokens still count toward today."
          after={
            <>
              Applies to billed providers only (free local servers are never capped).
              <HelpTip label="How token budgets work" title="Token budgets">
                Before sending a message, Crucible estimates the full request plus a max-length reply
                and blocks the send if it would exceed either limit. Tokens from deleted chats still
                count toward today's daily total.
              </HelpTip>
            </>
          }
        />
      </p>
      <div style={{ display: "flex", gap: 16, flexWrap: "wrap", alignItems: "flex-end" }}>
        <div>
          <label className="label" htmlFor={`${uid}-chat`}>Per chat (tokens)</label>
          <NumberField
            id={`${uid}-chat`}
            className="input"
            min={MIN_BUDGET}
            step={1000}
            value={chat}
            clamp={clampBudget}
            onCommit={(n) => setDraft({ analyst_chat_budget_tokens: n, analyst_daily_budget_tokens: daily })}
            style={{ width: 160 }}
          />
        </div>
        <div>
          <label className="label" htmlFor={`${uid}-day`}>Per day (tokens)</label>
          <NumberField
            id={`${uid}-day`}
            className="input"
            min={MIN_BUDGET}
            step={1000}
            value={daily}
            clamp={clampBudget}
            onCommit={(n) => setDraft({ analyst_chat_budget_tokens: chat, analyst_daily_budget_tokens: n })}
            style={{ width: 160 }}
          />
        </div>
        <button className="btn primary" disabled={!changed || save.isPending} onClick={() => save.mutate()}>Save budgets</button>
      </div>
    </section>
  );
}

const MIN_NOTES = 500;
const MAX_NOTES = 100_000;
const clampNotes = (n: number) => Math.min(MAX_NOTES, Math.max(MIN_NOTES, Math.round(n)));

/** The two notes limits (docs/dev/analyst/notes.md § The caps), and what share of each
 *  provider's context window notes filled to them would take. */
function NotesLimits() {
  const qc = useQueryClient();
  const uid = useId();
  const { data: thresholds } = useQuery({ queryKey: ["settings", "thresholds"], queryFn: settingsApi.getThresholds, staleTime: 60_000 });
  const { data: providers } = useQuery({ queryKey: ["providers"], queryFn: providersApi.list, staleTime: 30_000 });
  const [draft, setDraft] = useState<Pick<Thresholds, "analyst_dataset_notes_chars" | "analyst_app_notes_chars"> | null>(null);
  const dataset = draft?.analyst_dataset_notes_chars ?? thresholds?.analyst_dataset_notes_chars ?? 4000;
  const app = draft?.analyst_app_notes_chars ?? thresholds?.analyst_app_notes_chars ?? 2000;
  const changed = !!thresholds && (dataset !== thresholds.analyst_dataset_notes_chars || app !== thresholds.analyst_app_notes_chars);
  // A dataset chat is sent both scopes: its own notes and About me.
  const tokens = notesTokens(dataset + app);

  const save = useMutation({
    mutationFn: () => settingsApi.updateThresholds({ analyst_dataset_notes_chars: dataset, analyst_app_notes_chars: app }),
    onSuccess: (data) => {
      qc.setQueryData(["settings", "thresholds"], data);
      setDraft(null);
      // Every notes counter shows the limit, and a chat's preview counts the notes.
      qc.invalidateQueries({ queryKey: ["dataset-notes"] });
      qc.invalidateQueries({ queryKey: APP_NOTES_KEY });
      qc.invalidateQueries({ queryKey: ["chat-preview"] });
      toast.success("Notes limits saved");
    },
    onError: (err) => toast.error(apiErrorDetail(err, "Could not save the notes limits")),
  });

  return (
    <section>
      <h3 style={{ fontSize: 13, fontWeight: 600, margin: "0 0 4px" }}>Notes limits</h3>
      <p style={{ fontSize: 12, color: "var(--fg-mute)", margin: "0 0 10px" }}>
        How much each dataset's notes, and your About me notes, may hold. Every chat sends them whole, so
        longer notes leave less room for the findings and the reply. Lowering a limit keeps what is
        already written; notes over it can be shortened or removed, but not added to.
      </p>
      <div style={{ display: "flex", gap: 16, flexWrap: "wrap", alignItems: "flex-end" }}>
        <div>
          <label className="label" htmlFor={`${uid}-dataset`}>Per dataset (characters)</label>
          <NumberField
            id={`${uid}-dataset`}
            className="input"
            min={MIN_NOTES}
            max={MAX_NOTES}
            step={500}
            value={dataset}
            clamp={clampNotes}
            onCommit={(n) => setDraft({ analyst_dataset_notes_chars: n, analyst_app_notes_chars: app })}
            style={{ width: 160 }}
          />
        </div>
        <div>
          <label className="label" htmlFor={`${uid}-app`}>About me (characters)</label>
          <NumberField
            id={`${uid}-app`}
            className="input"
            min={MIN_NOTES}
            max={MAX_NOTES}
            step={500}
            value={app}
            clamp={clampNotes}
            onCommit={(n) => setDraft({ analyst_dataset_notes_chars: dataset, analyst_app_notes_chars: n })}
            style={{ width: 160 }}
          />
        </div>
        <button className="btn primary" disabled={!changed || save.isPending} onClick={() => save.mutate()}>Save limits</button>
      </div>
      <div style={{ fontSize: 12, color: "var(--fg-mute)", margin: "12px 0 6px" }}>
        Full notes come to about {tokens.toLocaleString()} tokens. Their share of each provider's context:
      </div>
      {providers && providers.length === 0 && (
        <div style={{ fontSize: 12, color: "var(--fg-dim)" }}>No providers yet. Add one on the LLM Providers tab.</div>
      )}
      <div style={{ display: "grid", gap: 8 }}>
        {providers?.map((p) => <NotesShare key={p.id} provider={p} tokens={tokens} />)}
      </div>
    </section>
  );
}

// Stored in characters, shown and typed in tokens: the server's 6,000-4,000,000 characters
// are multiples of 4, so tokens × 4 round-trips exactly.
const CHARS_PER_TOKEN = 4;
const MIN_HISTORY_TOKENS = 6_000 / CHARS_PER_TOKEN;
const MAX_HISTORY_TOKENS = 4_000_000 / CHARS_PER_TOKEN;
const clampHistory = (n: number) => Math.min(MAX_HISTORY_TOKENS, Math.max(MIN_HISTORY_TOKENS, Math.round(n)));

/** The most history a local or a billed provider is sent (docs/dev/analyst/chat.md
 *  § Sizing to the window). The field is in tokens, the column in characters. */
function HistoryLimit({ field, fallback, title, text }: {
  field: "analyst_local_history_chars" | "analyst_billed_history_chars";
  fallback: number;
  title: string;
  text: ReactNode;
}) {
  const qc = useQueryClient();
  const uid = useId();
  const { data: thresholds } = useQuery({ queryKey: ["settings", "thresholds"], queryFn: settingsApi.getThresholds, staleTime: 60_000 });
  const [draft, setDraft] = useState<number | null>(null);
  const saved = Math.round((thresholds?.[field] ?? fallback) / CHARS_PER_TOKEN);
  const value = draft ?? saved;
  const changed = !!thresholds && value !== saved;

  const save = useMutation({
    mutationFn: () => settingsApi.updateThresholds({ [field]: value * CHARS_PER_TOKEN }),
    onSuccess: (data) => {
      qc.setQueryData(["settings", "thresholds"], data);
      setDraft(null);
      // A chat's preview shows how much history it keeps.
      qc.invalidateQueries({ queryKey: ["chat-preview"] });
      toast.success("History size saved");
    },
    onError: (err) => toast.error(apiErrorDetail(err, "Could not save the history size")),
  });

  return (
    <section aria-labelledby={`${uid}-title`}>
      <h3 id={`${uid}-title`} style={{ fontSize: 13, fontWeight: 600, margin: "0 0 4px" }}>{title}</h3>
      <p style={{ fontSize: 12, color: "var(--fg-mute)", margin: "0 0 10px" }}>{text}</p>
      <div style={{ display: "flex", gap: 16, flexWrap: "wrap", alignItems: "flex-end" }}>
        <div>
          <label className="label" htmlFor={`${uid}-history`}>Tokens</label>
          <NumberField
            id={`${uid}-history`}
            className="input"
            min={MIN_HISTORY_TOKENS}
            max={MAX_HISTORY_TOKENS}
            step={250}
            value={value}
            clamp={clampHistory}
            onCommit={setDraft}
            style={{ width: 160 }}
          />
        </div>
        <span style={{ fontSize: 12, color: "var(--fg-mute)", paddingBottom: 8 }}>
          An estimate: Crucible counts about 4 characters per token.
        </span>
        <button className="btn primary" disabled={!changed || save.isPending} onClick={() => save.mutate()}>Save</button>
      </div>
    </section>
  );
}

/** Whether an analyst action takes a snapshot before it runs (docs/dev/analyst/actions.md
 *  § Preview, confirm, reject and undo). Saved at once, like a provider's switches. */
function ActionSnapshots() {
  const qc = useQueryClient();
  const uid = useId();
  const { data: thresholds } = useQuery({ queryKey: ["settings", "thresholds"], queryFn: settingsApi.getThresholds, staleTime: 60_000 });
  const save = useMutation({
    mutationFn: (on: boolean) => settingsApi.updateThresholds({ analyst_snapshot_before_action: on }),
    onSuccess: (data) => {
      qc.setQueryData(["settings", "thresholds"], data);
      // A pending card says whether its action will take one.
      qc.invalidateQueries({ queryKey: ["chat-action-preview"] });
    },
    onError: (err) => toast.error(apiErrorDetail(err, "Could not save the snapshot setting")),
  });
  return (
    <section>
      <h3 style={{ fontSize: 13, fontWeight: 600, margin: "0 0 4px" }}>Snapshots before actions</h3>
      <p style={{ fontSize: 12, color: "var(--fg-mute)", margin: "0 0 10px" }}>
        <CopySwap
          before="A snapshot lets you restore what an analyst action changed, from the Versions page. It needs versioning on, and each one adds a version. Off, actions run without one and work with versioning off. Deleting duplicates always takes one, since it deletes files."
          after={
            <>
              Save a restore point before confirmed analyst actions run (requires Versioning).
              <HelpTip label="About action snapshots" title="Snapshots before actions">
                When enabled, each confirmed action creates a snapshot you can restore from the Versions
                page. When disabled, actions run even with Versioning turned off. Deleting duplicate files
                always requires a snapshot.
              </HelpTip>
            </>
          }
        />
      </p>
      <label htmlFor={`${uid}-snapshot`} style={{ display: "flex", gap: 6, alignItems: "center", fontSize: 12.5 }}>
        <input
          id={`${uid}-snapshot`}
          type="checkbox"
          checked={thresholds?.analyst_snapshot_before_action ?? true}
          disabled={!thresholds || save.isPending}
          onChange={(e) => save.mutate(e.target.checked)}
        />
        Take a snapshot before each action
      </label>
    </section>
  );
}

/** One provider's row: full notes against its default model's context window. */
function NotesShare({ provider: p, tokens }: { provider: ProviderOut; tokens: number }) {
  const model = p.default_model;
  // The key Settings → LLM Providers invalidates when a provider is saved.
  const { data: win, isLoading, isError } = useQuery({
    queryKey: ["provider-context-window", p.id, model],
    queryFn: () => providersApi.contextWindow(p.id, model || undefined),
    enabled: !!model,
    staleTime: 30_000,
  });
  const text = { fontSize: 11.5, color: "var(--fg-dim)" } as const;
  const head = <strong style={{ fontSize: 12, color: "var(--fg)" }}>{p.name}</strong>;

  let body: React.ReactNode;
  let share: number | null = null;
  if (!model) {
    body = <span style={text}>No default model: set one on the LLM Providers tab.</span>;
  } else if (isLoading) {
    body = <span style={text}>Checking {model}'s context…</span>;
  } else if (isError || !win) {
    body = <span style={text}>Could not ask {p.name} for {model}'s context size.</span>;
  } else if (win.tokens == null || win.tokens <= 0) {
    body = (
      <span style={text}>
        {win.source === "not_loaded"
          ? `${model} isn't loaded, so its context size isn't known yet.`
          : `${model}'s context size is unknown: type one on the LLM Providers tab.`}
      </span>
    );
  } else {
    share = tokens / win.tokens;
    const warn = share > NOTES_WARN_SHARE;
    const colour = share > 1 ? "var(--bad)" : warn ? "var(--warn)" : "var(--accent)";
    body = (
      <div style={{ display: "grid", gap: 3 }}>
        <div
          role="meter"
          aria-label={`Full notes' share of ${p.name}'s context`}
          aria-valuemin={0}
          aria-valuemax={win.tokens}
          aria-valuenow={Math.min(tokens, win.tokens)}
          style={{ height: 4, borderRadius: 2, background: "var(--surface-3)", overflow: "hidden" }}
        >
          <div style={{ width: `${Math.min(100, share * 100)}%`, height: "100%", background: colour }} />
        </div>
        <span style={{ ...text, color: warn ? colour : text.color }}>
          {Math.round(share * 100)}% of {model}'s {win.tokens.toLocaleString()}-token context
          {warn && (share > 1 ? ": notes alone would not fit." : ": little room is left for the findings and the reply.")}
        </span>
      </div>
    );
  }
  return (
    <div data-testid={`notes-share-${p.id}`} data-share={share ?? undefined} style={{ display: "grid", gap: 2 }}>
      {head}
      {body}
    </div>
  );
}

function ProviderPrivacy() {
  const { data: providers, isLoading } = useQuery({ queryKey: ["providers"], queryFn: providersApi.list, staleTime: 30_000 });
  return (
    <section>
      <h3 style={{ fontSize: 13, fontWeight: 600, margin: "0 0 4px" }}>
        <CopySwap before="What each provider may be sent" after="Default privacy and tools per provider" />
      </h3>
      <p style={{ fontSize: 12, color: "var(--fg-mute)", margin: "0 0 10px" }}>
        <CopySwap
          before={
            <>
              By default a billed provider gets numbers only, and a free one gets everything. A chat can make
              its own choice under “What gets sent”; a chat that has not follows the boxes here. The default
              comes from the provider's <em>billed</em> box, which overrides the guess from its address: a
              paid service reached through a tunnel on <code style={{ fontSize: 11 }}>localhost</code> looks
              local, so tick <em>billed</em> on it, or it is sent everything.
            </>
          }
          after={
            <>
              Billed providers default to summary numbers only; free providers default to full dataset details.
              <HelpTip label="How provider privacy defaults work" title="Privacy defaults">
                Individual chats can override these checkboxes under “What gets sent”. Defaults follow
                each provider's Billed setting. If you reach a paid API through a localhost tunnel, mark
                it Billed so it does not receive full dataset details by default.
              </HelpTip>
            </>
          }
        />
      </p>
      <p style={{ fontSize: 12, color: "var(--fg-mute)", margin: "0 0 10px" }}>
        <CopySwap
          before={
            <>
              <strong style={{ color: "var(--fg)" }}>Tools.</strong> A model that passes “Check tool support”
              can look things up during a reply, such as the captions behind a finding, within what the boxes
              allow. Each row checks the provider's default model; a chat on another model checks its own under
              “What gets sent”. The check makes two short calls to the model; on a billed provider they count
              toward today's budget. A model that has not passed it chats without tools.
            </>
          }
          after={
            <>
              <strong style={{ color: "var(--fg)" }}>Tools:</strong>{" "}
              Models that pass “Check tool support” can inspect findings and captions during chat, within the checkboxes above.
              <HelpTip label="How tool checks work" title="Tool support checks">
                Each row tests the provider's default model. If a chat uses a different model, test it
                under “What gets sent”. The check makes two short calls (counted toward today's budget on
                billed providers). Unchecked models chat without tools.
              </HelpTip>
            </>
          }
        />
      </p>
      {isLoading && <div style={{ fontSize: 12.5, color: "var(--fg-dim)" }}>Loading…</div>}
      {providers && providers.length === 0 && (
        <div style={{ fontSize: 12.5, color: "var(--fg-dim)" }}>No providers yet. Add one on the LLM Providers tab.</div>
      )}
      <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
        {providers?.map((p) => <ProviderRow key={p.id} provider={p} />)}
      </div>
    </section>
  );
}

function ProviderRow({ provider: p }: { provider: ProviderOut }) {
  const qc = useQueryClient();
  const uid = useId();
  const custom = p.analyst_privacy !== null;

  const update = useMutation({
    mutationFn: (body: { analyst_privacy?: Record<string, boolean>; analyst_privacy_reset?: boolean }) =>
      providersApi.update(p.id, body),
    // Returned, so the boxes show the pending choice until the list is refetched.
    onSuccess: () => Promise.all([
      qc.invalidateQueries({ queryKey: ["providers"] }),
      qc.invalidateQueries({ queryKey: ["chat-preview"] }),
    ]),
    onError: (err) => toast.error(apiErrorDetail(err, "Could not save the provider's privacy")),
  });
  // The choice being saved, from the click until the list is refetched (a controlled
  // checkbox is put back at the end of the click otherwise).
  const [pending, setPending] = useState<Record<string, boolean> | null>(null);
  const shown = pending ?? p.analyst_privacy_effective;

  const toggle = (cat: PrivacyCategory, on: boolean) => {
    const next: Record<string, boolean> = {};
    for (const c of PRIVACY_CATEGORIES) next[c] = c === cat ? on : !!shown[c];
    setPending(next);
    update.mutate({ analyst_privacy: next }, { onSettled: () => setPending(null) });
  };

  return (
    <div className="card" style={{ padding: "10px 14px" }} data-testid={`analyst-privacy-${p.id}`}>
      <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 8, flexWrap: "wrap" }}>
        <strong style={{ fontSize: 13 }}>{p.name}</strong>
        <span className={`badge ${p.is_billed ? "warn" : ""}`}>{p.is_billed ? "billed" : "free"}</span>
        <span style={{ fontSize: 11.5, color: "var(--fg-dim)" }}>
          {custom || pending ? "Your choice" : `The ${p.is_billed ? "billed" : "free"} defaults`}
        </span>
        {custom && (
          <button
            className="btn sm ghost"
            style={{ marginLeft: "auto" }}
            disabled={update.isPending}
            onClick={() => update.mutate({ analyst_privacy_reset: true })}
          >
            Back to the defaults
          </button>
        )}
      </div>
      <fieldset className="cmp-fieldset" disabled={update.isPending}>
        <legend className="sr-only">What {p.name} may be sent</legend>
        <div style={{ display: "flex", gap: "6px 16px", flexWrap: "wrap" }}>
          {PRIVACY_CATEGORIES.map((c) => (
            <label key={c} htmlFor={`${uid}-${c}`} title={PRIVACY_LABELS[c].help} style={{ display: "flex", gap: 6, alignItems: "center", fontSize: 12.5 }}>
              <input
                id={`${uid}-${c}`}
                type="checkbox"
                checked={!!shown[c]}
                onChange={(e) => toggle(c, e.target.checked)}
              />
              {PRIVACY_LABELS[c].label}
            </label>
          ))}
        </div>
      </fieldset>
      <ToolSupport provider={p} />
    </div>
  );
}

/** Whether the provider's default model may call tools (`ToolCheck`), and the other
 *  models checked on it. A chat on another model checks its own from "What gets sent". */
function ToolSupport({ provider: p }: { provider: ProviderOut }) {
  const model = p.default_model;
  return (
    <div style={{ marginTop: 10 }} data-testid={`analyst-tools-${p.id}`}>
      {model ? (
        <ToolCheck providerId={p.id} model={model} verdict={p.tools_probe?.[model]} />
      ) : (
        <div style={{ fontSize: 11.5, color: "var(--fg-dim)" }}>
          Set a default model on the LLM Providers tab to check it for tools.
        </div>
      )}
      <OtherModelsChecked probes={p.tools_probe} exclude={model} {...TOOL_VERDICT} testId={`analyst-tools-others-${p.id}`} />
    </div>
  );
}
