import { useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import toast from "react-hot-toast";
import { ArrowDown, ArrowUp, ChevronDown, ChevronRight, Search, X } from "lucide-react";
import { APP_NOTES_KEY, datasetNotesKey, notesApi, type NoteItem, type Notes } from "../../api/notes";
import { apiErrorDetail } from "../../utils/apiError";


interface SectionDef {
  section: string;
  title: string;
  pill: string;
  hint: string;
  placeholder: string;
}

const DATASET_SECTIONS: SectionDef[] = [
  { section: "preference", title: "Preferences", pill: "Prefs", hint: "Standing rules for this dataset.", placeholder: "Trigger word zxc comes first." },
  { section: "decision", title: "Decisions", pill: "Decisions", hint: "What you decided, and why.", placeholder: "Removed 30 blurry images, kept 5 with deliberate motion blur." },
  { section: "open_item", title: "Open items", pill: "Open", hint: "What is still to do.", placeholder: "Re-caption the night shots." },
];
const APP_SECTIONS: SectionDef[] = [
  { section: "about_me", title: "About me", pill: "About me", hint: "Shared by every dataset.", placeholder: "I train SDXL LoRAs with kohya." },
];

/** Heuristic for when a note benefits from 3-line clamping with a Show more toggle. */
function isLongNote(text: string): boolean {
  return text.length > 150 || text.split("\n").length > 3;
}

/**
 * One scope of notes (a dataset's, or the app-wide "About me"), as editable items
 * grouped by collapsible section inside a bounded scroll body. Items, not one text box:
 * the analyst proposes changes one item at a time. A dismissal of a health finding shows
 * here too, as a preference; removing it brings the finding back.
 */
export default function NotesEditor({ scope, datasetId }: { scope: "dataset" | "app"; datasetId?: string }) {
  const qc = useQueryClient();
  const key = scope === "dataset" ? datasetNotesKey(datasetId!) : APP_NOTES_KEY;
  const api = scope === "dataset" ? notesApi.dataset(datasetId!) : notesApi.app();
  const sections = scope === "dataset" ? DATASET_SECTIONS : APP_SECTIONS;

  const [query, setQuery] = useState("");
  const [sectionFilter, setSectionFilter] = useState<string>("all");
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({});
  const [hideDismissals, setHideDismissals] = useState(false);

  const { data } = useQuery<Notes>({ queryKey: key, queryFn: () => api.list() });

  const refresh = () => {
    qc.invalidateQueries({ queryKey: key });
    // A dismissal is a note: removing or restoring one changes the report.
    if (scope === "dataset") qc.invalidateQueries({ queryKey: ["dataset-health", datasetId] });
  };
  const onError = (err: unknown) => toast.error(apiErrorDetail(err, "Could not save the note"));

  const add = useMutation({
    mutationFn: (v: { section: string; text: string }) =>
      api.add({ ...v, decided_at: v.section === "decision" ? new Date().toISOString() : undefined }),
    onSuccess: refresh,
    onError,
  });
  const update = useMutation({
    mutationFn: (v: { id: string; text?: string; position?: number }) =>
      api.update(v.id, { text: v.text, position: v.position }),
    onSuccess: refresh,
    onError,
  });
  const remove = useMutation({
    mutationFn: (id: string) => api.remove(id),
    onSuccess: (item) => {
      refresh();
      toast((t) => (
        <span>
          Note removed{" "}
          <button className="btn sm ghost" onClick={() => { toast.dismiss(t.id); restore.mutate(item.id); }}>Undo</button>
        </span>
      ));
    },
    onError,
  });
  const restore = useMutation({ mutationFn: (id: string) => api.restore(id), onSuccess: refresh, onError });

  const items = data?.items ?? [];
  const trimmedQuery = query.trim().toLowerCase();
  const isQueryActive = trimmedQuery.length > 0;

  const countsBySection = Object.fromEntries(
    sections.map((s) => [s.section, items.filter((i) => i.section === s.section).length]),
  );

  const visibleSections = sectionFilter === "all"
    ? sections
    : sections.filter((s) => s.section === sectionFilter);

  const sectionData = visibleSections.map((def) => {
    const rawItems = items.filter((i) => i.section === def.section);
    const dismissalCount = def.section === "preference"
      ? rawItems.filter((i) => Boolean(i.finding_id)).length
      : 0;
    const afterDismissals = def.section === "preference" && hideDismissals
      ? rawItems.filter((i) => !i.finding_id)
      : rawItems;
    const filteredItems = isQueryActive
      ? afterDismissals.filter((i) => i.text.toLowerCase().includes(trimmedQuery))
      : afterDismissals;
    const reorderDisabled = isQueryActive || (def.section === "preference" && hideDismissals && dismissalCount > 0);
    return { def, rawItems, dismissalCount, filteredItems, reorderDisabled };
  });

  const totalMatches = sectionData.reduce((sum, s) => sum + s.filteredItems.length, 0);
  const showSearch = items.length > 0 || query.length > 0;
  const showControls = showSearch || scope === "dataset";
  const busy = add.isPending || update.isPending || remove.isPending || restore.isPending;

  const handleQueryChange = (next: string) => {
    setQuery(next);
    const trimmed = next.trim().toLowerCase();
    if (!trimmed) return;
    // Open any collapsed section that matches the new search query, while still
    // letting the user manually collapse sections afterwards.
    setCollapsed((prev) => {
      let changed = false;
      const updated = { ...prev };
      for (const s of sections) {
        if (!updated[s.section]) continue;
        const hasMatch = items.some((i) => {
          if (i.section !== s.section) return false;
          if (s.section === "preference" && hideDismissals && i.finding_id) return false;
          return i.text.toLowerCase().includes(trimmed);
        });
        if (hasMatch) {
          updated[s.section] = false;
          changed = true;
        }
      }
      return changed ? updated : prev;
    });
  };

  const pickSection = (sec: string) => {
    setSectionFilter((cur) => (cur === sec && sec !== "all" ? "all" : sec));
    if (sec !== "all") {
      setCollapsed((prev) => ({ ...prev, [sec]: false }));
    }
  };

  const toggleSection = (sec: string) => {
    setCollapsed((prev) => ({ ...prev, [sec]: !prev[sec] }));
  };

  // The scope's "used / limit" line is the Health page's notes rail (`NotesRail`),
  // which reads this same query.
  return (
    <>
      {showControls && (
        <div className="health-notes-controls">
          {showSearch && (
            <div style={{ position: "relative", display: "flex", alignItems: "center" }}>
              <Search
                size={13}
                aria-hidden="true"
                style={{ position: "absolute", left: 8, color: "var(--fg-dim)", pointerEvents: "none" }}
              />
              <input
                type="search"
                className="input"
                data-testid="notes-search"
                aria-label="Filter notes"
                placeholder="Filter notes…"
                value={query}
                onChange={(e) => handleQueryChange(e.target.value)}
                onKeyDown={(e) => { if (e.key === "Escape" && query) { e.stopPropagation(); setQuery(""); } }}
                style={{ width: "100%", fontSize: 12, paddingLeft: 26, paddingRight: query ? 26 : 8, height: 28 }}
              />
              {query && (
                <button
                  type="button"
                  className="icon-btn"
                  aria-label="Clear notes filter"
                  onClick={() => setQuery("")}
                  style={{ position: "absolute", right: 3, width: 22, height: 22 }}
                >
                  <X size={12} aria-hidden="true" />
                </button>
              )}
            </div>
          )}

          {scope === "dataset" && (
            <div className="note-pill-row" role="group" aria-label="Filter notes by section">
              <button
                type="button"
                className="note-pill"
                aria-pressed={sectionFilter === "all"}
                data-testid="notes-pill-all"
                onClick={() => pickSection("all")}
              >
                <span>All</span>
                <span className="note-pill-count">{items.length}</span>
              </button>
              {sections.map((s) => (
                <button
                  key={s.section}
                  type="button"
                  className="note-pill"
                  aria-pressed={sectionFilter === s.section}
                  data-testid={`notes-pill-${s.section}`}
                  onClick={() => pickSection(s.section)}
                >
                  <span>{s.pill}</span>
                  <span className="note-pill-count">{countsBySection[s.section] ?? 0}</span>
                </button>
              ))}
            </div>
          )}
        </div>
      )}

      <div className="health-notes-body">
        {isQueryActive && totalMatches === 0 && (
          <div style={{ fontSize: 12, color: "var(--fg-mute)", display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            <span>No notes match &ldquo;{query.trim()}&rdquo;.</span>
            <button type="button" className="link-btn" style={{ fontSize: 12 }} onClick={() => setQuery("")}>
              Clear filter
            </button>
          </div>
        )}

        {sectionData.map(({ def, rawItems, dismissalCount, filteredItems, reorderDisabled }) => {
          const isOpen = !collapsed[def.section];
          const reorderReason = isQueryActive
            ? "Clear filter to reorder notes"
            : "Show dismissals to reorder notes";
          return (
            <NoteSection
              key={def.section}
              def={def}
              items={filteredItems}
              totalCount={rawItems.length}
              isFiltered={isQueryActive || (def.section === "preference" && hideDismissals && dismissalCount > 0)}
              open={isOpen}
              onToggleOpen={() => toggleSection(def.section)}
              dismissalCount={dismissalCount}
              hideDismissals={hideDismissals}
              onToggleDismissals={() => setHideDismissals((v) => !v)}
              reorderDisabled={reorderDisabled}
              reorderReason={reorderReason}
              busy={busy}
              maxChars={data?.cap_chars}
              onAdd={(text, done) => add.mutate({ section: def.section, text }, { onSuccess: done })}
              // `mutateAsync`, not a `mutate` callback: one mutation serves every row, and
              // only its latest call's callbacks run, so a row saved just before another
              // would never hear that it was.
              onEdit={(id, text) => update.mutateAsync({ id, text })}
              onMove={(id, position) => update.mutate({ id, position })}
              onRemove={(id) => remove.mutate(id)}
            />
          );
        })}
      </div>
    </>
  );
}

function NoteSection({
  def, items, totalCount, isFiltered, open, onToggleOpen,
  dismissalCount, hideDismissals, onToggleDismissals, reorderDisabled, reorderReason,
  busy, maxChars, onAdd, onEdit, onMove, onRemove,
}: {
  def: SectionDef;
  items: NoteItem[];
  totalCount: number;
  isFiltered: boolean;
  open: boolean;
  onToggleOpen: () => void;
  dismissalCount: number;
  hideDismissals: boolean;
  onToggleDismissals: () => void;
  reorderDisabled: boolean;
  reorderReason: string;
  busy: boolean;
  /** The scope's limit, the only one a single note has (Settings → Analyst). */
  maxChars: number | undefined;
  /** `done` runs once the note is saved, so a refused one keeps its text. */
  onAdd: (text: string, done: () => void) => void;
  /** Resolves once the edit is saved and rejects when it is refused, so a refused one
   *  keeps the editor and its text. The refusal's toast is the mutation's own. */
  onEdit: (id: string, text: string) => Promise<unknown>;
  onMove: (id: string, position: number) => void;
  onRemove: (id: string) => void;
}) {
  const [draft, setDraft] = useState("");
  const submit = () => {
    const text = draft.trim();
    if (!text) return;
    onAdd(text, () => setDraft(""));
  };
  const countLabel = isFiltered ? `${items.length}/${totalCount}` : String(totalCount);

  return (
    <section aria-label={def.title}>
      <h3 style={{ margin: 0, fontSize: 13, fontWeight: 600, marginBottom: open ? 4 : 0 }}>
        <button
          type="button"
          className="note-section-toggle"
          aria-expanded={open}
          data-testid={`note-section-toggle-${def.section}`}
          title={def.hint}
          onClick={onToggleOpen}
        >
          {open ? (
            <ChevronDown size={13} aria-hidden="true" style={{ flexShrink: 0, color: "var(--fg-mute)" }} />
          ) : (
            <ChevronRight size={13} aria-hidden="true" style={{ flexShrink: 0, color: "var(--fg-mute)" }} />
          )}
          <span>{def.title}</span>
          <span className="badge" style={{ fontSize: 10.5, padding: "0 6px" }}>{countLabel}</span>
        </button>
      </h3>

      {open && (
        <>
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap", marginBottom: 6 }}>
            <span style={{ fontSize: 11.5, color: "var(--fg-dim)" }}>{def.hint}</span>
            {dismissalCount > 0 && (
              <button
                type="button"
                className="link-btn"
                data-testid="notes-toggle-dismissals"
                onClick={onToggleDismissals}
                style={{ fontSize: 11 }}
              >
                {hideDismissals ? `Show dismissals (${dismissalCount})` : `Hide dismissals (${dismissalCount})`}
              </button>
            )}
          </div>

          <ol style={{ listStyle: "none", margin: 0, padding: 0, display: "flex", flexDirection: "column", gap: 4 }}>
            {items.map((item, i) => (
              <NoteRow
                key={item.id}
                item={item}
                first={i === 0}
                last={i === items.length - 1}
                reorderDisabled={reorderDisabled}
                reorderReason={reorderReason}
                busy={busy}
                maxChars={maxChars}
                onEdit={(text) => onEdit(item.id, text)}
                onUp={() => onMove(item.id, i - 1)}
                onDown={() => onMove(item.id, i + 1)}
                onRemove={() => onRemove(item.id)}
              />
            ))}
          </ol>

          <div style={{ display: "flex", gap: 6, marginTop: 6 }}>
            <input
              className="input"
              aria-label={`Add to ${def.title}`}
              placeholder={def.placeholder}
              value={draft}
              maxLength={maxChars}
              onChange={(e) => setDraft(e.target.value)}
              onKeyDown={(e) => { if (e.key === "Enter") submit(); }}
              style={{ flex: 1, fontSize: 12.5 }}
            />
            <button className="btn sm" onClick={submit} disabled={!draft.trim() || busy}>Add</button>
          </div>
        </>
      )}
    </section>
  );
}

function NoteRow({ item, first, last, reorderDisabled, reorderReason, busy, maxChars, onEdit, onUp, onDown, onRemove }: {
  item: NoteItem;
  first: boolean;
  last: boolean;
  /** Filtering hides sibling rows, so index-based moves would write a stale position. */
  reorderDisabled: boolean;
  reorderReason: string;
  /** A save is in flight: the move buttons wait, since their indices would be stale. */
  busy: boolean;
  maxChars: number | undefined;
  onEdit: (text: string) => Promise<unknown>;
  onUp: () => void;
  onDown: () => void;
  onRemove: () => void;
}) {
  const [editing, setEditing] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [text, setText] = useState(item.text);
  // The editor stays open until its save is answered, so two things must not send again:
  // a blur while that save is in flight (Enter, then a click elsewhere), and a blur on
  // text the server has just refused, which would repeat the refusal on every click away.
  // Enter still retries it.
  const saving = useRef(false);
  const refused = useRef<string | null>(null);
  const save = async (fromBlur = false) => {
    if (saving.current) return;
    const t = text.trim();
    if (!t || t === item.text) { setEditing(false); setText(item.text); return; }
    if (fromBlur && t === refused.current) return;
    saving.current = true;
    try {
      await onEdit(t);
      refused.current = null;
      setEditing(false);
    } catch {
      refused.current = t;
    } finally {
      saving.current = false;
    }
  };

  const long = isLongNote(item.text);
  const moveDisabledTitle = reorderDisabled ? reorderReason : undefined;

  return (
    <li data-testid="note-item" className="note-row">
      {editing ? (
        <textarea
          className="input"
          autoFocus
          // Room for a long note, which a limit raised in Settings now allows.
          rows={Math.min(12, Math.max(2, Math.ceil(text.length / 80)))}
          value={text}
          // Never below the note's own length: a limit lowered since must not cut it.
          maxLength={maxChars === undefined ? undefined : Math.max(maxChars, item.text.length)}
          aria-label="Edit note"
          onChange={(e) => setText(e.target.value)}
          onBlur={() => { void save(true); }}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); void save(); }
            if (e.key === "Escape") { e.stopPropagation(); refused.current = null; setText(item.text); setEditing(false); }
          }}
          style={{ width: "100%", fontSize: 12.5 }}
        />
      ) : (
        <>
          <button
            type="button"
            // Re-seed from the server each time: another pane may have changed it, and
            // a stale draft would be saved back over that change on blur.
            onClick={() => { setText(item.text); setEditing(true); }}
            title="Click to edit"
            className="note-text"
          >
            <span
              className={long && !expanded ? "note-text-clamped" : undefined}
              style={{ display: long && !expanded ? undefined : "block" }}
            >
              {item.finding_id && <span className="badge" style={{ marginRight: 6 }} title={`Dismisses the health finding “${item.finding_id}”`}>dismissal</span>}
              {item.text}
              {item.decided_at && (
                <span style={{ color: "var(--fg-dim)", fontSize: 11, marginLeft: 6 }}>{new Date(item.decided_at).toLocaleDateString()}</span>
              )}
            </span>
          </button>
          {long && (
            <button
              type="button"
              className="note-expand-btn"
              aria-expanded={expanded}
              data-testid="note-expand-toggle"
              onClick={() => setExpanded((v) => !v)}
            >
              {expanded ? "Show less" : "Show more"}
            </button>
          )}
          <span className="note-row-actions">
            <button
              type="button"
              className="icon-btn"
              aria-label="Move up"
              title={moveDisabledTitle ?? "Move up"}
              disabled={first || busy || reorderDisabled}
              onClick={onUp}
              style={{ width: 22, height: 22 }}
            >
              <ArrowUp size={12} aria-hidden="true" />
            </button>
            <button
              type="button"
              className="icon-btn"
              aria-label="Move down"
              title={moveDisabledTitle ?? "Move down"}
              disabled={last || busy || reorderDisabled}
              onClick={onDown}
              style={{ width: 22, height: 22 }}
            >
              <ArrowDown size={12} aria-hidden="true" />
            </button>
            <button
              type="button"
              className="icon-btn"
              aria-label="Remove note"
              title="Remove note"
              onClick={onRemove}
              style={{ width: 22, height: 22 }}
            >
              <X size={12} aria-hidden="true" />
            </button>
          </span>
        </>
      )}
    </li>
  );
}
