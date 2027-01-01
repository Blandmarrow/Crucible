import { useId, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { chatsApi, chatsKey } from "../../api/chats";
import { datasetAttachmentsKey, noteAttachmentsApi } from "../../api/noteAttachments";
import { APP_NOTES_KEY, datasetNotesKey, notesApi, type Notes } from "../../api/notes";
import { providersApi } from "../../api/providers";
import DocsPanel from "./DocsPanel";
import NotesEditor from "./NotesEditor";
import { NOTES_WARN_SHARE, notesTokens } from "./notesShare";

type NoteScope = "dataset" | "app";
type Tab = NoteScope | "docs";
const TABS: { id: Tab; label: string }[] = [
  { id: "dataset", label: "This dataset" },
  { id: "app", label: "About me" },
  { id: "docs", label: "Docs" },
];

/**
 * The Health page's notes column: one scope at a time behind three tabs (dataset notes,
 * app-wide "About me", and attached reference docs), with how full the active notes scope
 * is and what share of a model's context it takes (`docs/dev/analyst/ui.md` § The notes rail).
 */
export default function NotesRail({ datasetId }: { datasetId: string }) {
  const uid = useId();
  const [tab, setTab] = useState<Tab>("dataset");
  const tabRefs = useRef<Record<Tab, HTMLButtonElement | null>>({ dataset: null, app: null, docs: null });

  // The query NotesEditor reads too, so the meter costs no request of its own.
  const noteScope: NoteScope = tab === "app" ? "app" : "dataset";
  const { data: notes } = useQuery<Notes>({
    queryKey: noteScope === "dataset" ? datasetNotesKey(datasetId) : APP_NOTES_KEY,
    queryFn: () => (noteScope === "dataset" ? notesApi.dataset(datasetId) : notesApi.app()).list(),
    enabled: tab !== "docs",
  });

  // Shared with DocsPanel, so the count badge costs no extra request when Docs is opened.
  const { data: attachments } = useQuery({
    queryKey: datasetAttachmentsKey(datasetId),
    queryFn: () => noteAttachmentsApi.list(datasetId),
  });
  const docCount = attachments?.items.length ?? 0;

  // The tablist pattern: arrows move across the tabs, and the tab that moves is selected.
  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight" && e.key !== "Home" && e.key !== "End") return;
    e.preventDefault();
    const idx = TABS.findIndex((t) => t.id === tab);
    const nextIdx =
      e.key === "Home"
        ? 0
        : e.key === "End"
          ? TABS.length - 1
          : (idx + (e.key === "ArrowRight" ? 1 : -1) + TABS.length) % TABS.length;
    const next = TABS[nextIdx].id;
    setTab(next);
    tabRefs.current[next]?.focus();
  };

  return (
    <aside
      aria-label="Notes"
      className="card health-notes-rail"
    >
      <div style={{ padding: "12px 14px 0", flexShrink: 0 }}>
        <h2 style={{ margin: 0, fontSize: 14, fontWeight: 600 }}>Notes</h2>
        <p style={{ margin: "3px 0 0", fontSize: 12, color: "var(--fg-mute)" }}>
          What you want remembered. The analyst reads these before it advises.
        </p>
      </div>
      <div role="tablist" aria-label="Notes scope" className="tabs" style={{ padding: "8px 10px 0", marginBottom: 0, flexShrink: 0 }}>
        {TABS.map((t) => (
          <button
            key={t.id}
            ref={(el) => { tabRefs.current[t.id] = el; }}
            role="tab"
            id={`${uid}-tab-${t.id}`}
            aria-selected={tab === t.id}
            aria-controls={`${uid}-panel`}
            tabIndex={tab === t.id ? 0 : -1}
            className={`tab${tab === t.id ? " active" : ""}`}
            onClick={() => setTab(t.id)}
            onKeyDown={onKeyDown}
          >
            {t.label}
            {t.id === "docs" && docCount > 0 && (
              <span className="badge" style={{ marginLeft: 5, fontSize: 10, padding: "0 5px" }}>
                {docCount}
              </span>
            )}
          </button>
        ))}
      </div>
      <div
        role="tabpanel"
        id={`${uid}-panel`}
        aria-labelledby={`${uid}-tab-${tab}`}
        className="health-notes-panel"
      >
        {tab === "docs" ? (
          <DocsPanel datasetId={datasetId} />
        ) : (
          <>
            {notes && (
              <div className="health-notes-meter-wrap">
                <NotesMeter notes={notes} datasetId={datasetId} scope={tab} />
              </div>
            )}
            {/* Keyed on the tab, so a half-typed note never carries into the other scope. */}
            <NotesEditor key={tab} scope={tab} datasetId={datasetId} />
          </>
        )}
      </div>
    </aside>
  );
}

/** "Used / limit" as a bar, and the scope's share of the context of the model this
 *  dataset's latest chat uses. No chat, or a window the server does not know: no share. */
function NotesMeter({ notes, datasetId, scope }: { notes: Notes; datasetId: string; scope: NoteScope }) {
  const used = notes.used_chars;
  const cap = notes.cap_chars;
  const full = cap > 0 ? used / cap : 0;
  const target = useLatestChatModel(datasetId);
  const { data: win } = useQuery({
    // The key Settings → LLM Providers invalidates when a provider is saved.
    queryKey: ["provider-context-window", target?.providerId, target?.model],
    queryFn: () => providersApi.contextWindow(target!.providerId, target!.model),
    enabled: !!target,
    staleTime: 30_000,
  });
  const share = target && win?.tokens && win.tokens > 0 ? notesTokens(used) / win.tokens : null;
  const shareWarn = share !== null && share > NOTES_WARN_SHARE;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 5 }}>
      <div style={{ display: "flex", justifyContent: "space-between", gap: 10, flexWrap: "wrap", fontSize: 12, color: "var(--fg-mute)" }}>
        <span className="mono" style={{ color: full > 0.9 ? "var(--warn)" : undefined }}>
          {used.toLocaleString()} / {cap.toLocaleString()} characters
        </span>
        {share !== null && (
          <span
            style={{ color: shareWarn ? "var(--warn)" : undefined }}
            title={`What ${scope === "dataset" ? "this dataset's notes" : "your About me notes"} take of ${target!.model}'s ${win!.tokens!.toLocaleString()}-token context, the model of this dataset's latest chat`}
          >
            ≈ {formatShare(share)} of {target!.model}'s context
          </span>
        )}
      </div>
      <div
        role="meter"
        aria-label="Notes used of the limit"
        aria-valuemin={0}
        aria-valuemax={cap}
        aria-valuenow={Math.min(used, cap)}
        style={{ height: 4, borderRadius: 2, background: "var(--surface-3)", overflow: "hidden" }}
      >
        <div style={{ width: `${Math.min(100, full * 100)}%`, height: "100%", background: full > 0.9 ? "var(--warn)" : "var(--accent)" }} />
      </div>
      <span style={{ fontSize: 11.5, color: "var(--fg-dim)" }}>
        Notes are kept short so they fit beside the findings. The limit is in Settings → Analyst.
      </span>
    </div>
  );
}

function formatShare(share: number): string {
  const pct = share * 100;
  if (pct < 0.1) return "<0.1%";
  if (pct < 10) return `${pct.toFixed(1)}%`;
  return `${Math.round(pct)}%`;
}

/** The provider and model of this dataset's most recently updated chat that has a
 *  provider: a blank chat model means the provider's default. */
function useLatestChatModel(datasetId: string): { providerId: string; model: string } | null {
  const { data: chats } = useQuery({ queryKey: chatsKey(datasetId), queryFn: () => chatsApi.list(datasetId) });
  const { data: providers } = useQuery({ queryKey: ["providers"], queryFn: providersApi.list, staleTime: 30_000 });
  if (!chats || !providers) return null;
  const latest = chats
    .filter((c) => c.provider_id)
    .sort((a, b) => b.updated_at.localeCompare(a.updated_at))[0];
  if (!latest) return null;
  const provider = providers.find((p) => p.id === latest.provider_id);
  if (!provider) return null;
  const model = latest.model || provider.default_model;
  return model ? { providerId: provider.id, model } : null;
}
