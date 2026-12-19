import type { ReactNode } from "react";

import { contentGroupName, type ContentGroup, type ContentSort, type ContentTypical } from "../../api/contentGroups";
import type { Label } from "../../api/labels";
import LabelPicker, { LabelCheckList } from "../common/LabelPicker";
import { LICENSE_OPTIONS, OTHER_PREFIX } from "../../constants/licenses";
import {
  MISSING_LICENSE, QUALITY_OPTIONS, SCORE_FIELDS, scoreChipLabel,
  type QualityFilter, type ScoreFilter,
} from "../../constants/galleryOptions";

/**
 * The gallery's filter controls, each drawn in one of two places: on the filter row when
 * the user has pinned it, or in the Filters panel when not (`FiltersPanel.tsx`). Never
 * both at once — two copies of one input would each hold a draft of the same filter.
 *
 * **Props only, no `useState`.** Every value here, drafts included, lives in
 * `GalleryPage`, because a control moves between the row and the panel (and the panel
 * unmounts when it closes): local state would be lost on each move, and a debounced
 * pair split across a remount is PM-012's restore loss over again.
 *
 * `fill` stretches a control to its panel cell; on the row each keeps its natural width.
 */

const fillStyle = (fill?: boolean) => (fill ? { width: "100%" } : { width: "auto" });

export function QualityControl({ value, onChange, fill }: {
  value: QualityFilter;
  onChange: (v: QualityFilter) => void;
  fill?: boolean;
}) {
  return (
    <select className="select" style={fillStyle(fill)} value={value} aria-label="Quality"
      onChange={(e) => onChange(e.target.value as QualityFilter)}>
      {QUALITY_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
    </select>
  );
}

export function LicenseControl({ value, customOptions, onChange, fill }: {
  value: string;
  /** Free-text `other:` licenses in use in this dataset (see `useCustomLicenses`). */
  customOptions: string[];
  onChange: (v: string) => void;
  fill?: boolean;
}) {
  return (
    <select className="select" style={fillStyle(fill)} value={value}
      aria-label="Filter by license"
      onChange={(e) => onChange(e.target.value)}>
      <option value="">All licenses</option>
      <option value={MISSING_LICENSE}>Missing license only</option>
      {LICENSE_OPTIONS.map((l) => (
        <option key={l.id} value={l.id}>{l.label}</option>
      ))}
      {customOptions.length > 0 && (
        <optgroup label="Used in this dataset">
          {customOptions.map((lic) => (
            <option key={lic} value={lic}>{lic.slice(OTHER_PREFIX.length)}</option>
          ))}
        </optgroup>
      )}
    </select>
  );
}

/** Frame lineage. The caller draws it only when the dataset has videos — the "look
 *  untouched for image-only datasets" rule `VideoStrip` follows. */
export function FramesControl({ videos, value, onChange, fill }: {
  videos: { id: string; filename: string }[];
  value: string | undefined;
  onChange: (v: string | undefined) => void;
  fill?: boolean;
}) {
  return (
    <select className="select" style={fill ? { width: "100%" } : { width: "auto", maxWidth: 220 }} value={value ?? ""}
      aria-label="Filter by source video"
      title={videos.find((v) => v.id === value)?.filename ?? "All images"}
      onChange={(e) => onChange(e.target.value || undefined)}>
      <option value="">All images</option>
      {videos.map((v) => (
        <option key={v.id} value={v.id}>Frames from {v.filename}</option>
      ))}
    </select>
  );
}

/** The detection-label box. `value` is the *draft* half of the page's debounced pair;
 *  `onClear` must clear both halves at once, bypassing the debounce (PM-012). */
export function ObjectsControl({ value, onChange, onClear, fill }: {
  value: string;
  onChange: (v: string) => void;
  onClear: () => void;
  fill?: boolean;
}) {
  return (
    <div style={{ position: "relative", display: "flex", alignItems: "center", ...(fill ? { width: "100%" } : {}) }}>
      <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4"
        style={{ position: "absolute", left: 8, width: 13, height: 13, color: "var(--fg-mute)", pointerEvents: "none" }}>
        <rect x="2" y="3" width="12" height="10" rx="1.5"/>
        <circle cx="8" cy="8" r="2.5"/>
      </svg>
      <input
        className="input"
        placeholder="Objects: cat, dog…"
        style={{ paddingLeft: 26, paddingRight: 24, width: fill ? "100%" : 160 }}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        title="Filter by detected object label"
      />
      {value && (
        <button
          onClick={onClear}
          style={{ position: "absolute", right: 6, background: "none", border: "none", cursor: "pointer", color: "var(--fg-mute)", fontSize: 14, lineHeight: 1, padding: 0 }}
          title="Clear"
        >×</button>
      )}
    </div>
  );
}

/**
 * The label filter. On the row it is `LabelPicker`, a dropdown, since a chip per label
 * cost the toolbar permanent width for every label anyone ever defined. In the panel it is
 * the picker's body, `LabelCheckList`, drawn in place — a dropdown inside a dropdown would
 * be one click too many — and **without autofocus**, the rule for any panel that stays open.
 *
 * A pure view: the mutual exclusion between labels and "unlabelled", the page reset and
 * persistence all stay in `GalleryPage`.
 */
export function LabelsControl({
  variant, labels, counts, selected, match, missing, summary, onToggle, onSetMatch, onToggleMissing,
}: {
  variant: "row" | "panel";
  labels: Label[];
  counts?: Record<string, number>;
  selected: string[];
  match: "any" | "all";
  missing: boolean;
  /** What the row's collapsed picker reads. */
  summary: ReactNode;
  onToggle: (id: string) => void;
  onSetMatch: (m: "any" | "all") => void;
  onToggleMissing: () => void;
}) {
  const footer = (
    <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
      {/* Any/All only appears once it can mean something. */}
      {selected.length > 1 && (
        <span style={{ display: "inline-flex", gap: 2 }} role="group" aria-label="Label match mode">
          {(["any", "all"] as const).map((m) => (
            <button
              key={m}
              aria-pressed={match === m}
              onClick={() => onSetMatch(m)}
              style={{
                padding: "2px 7px", fontSize: 11.5, borderRadius: "var(--r)", cursor: "pointer",
                background: match === m ? "var(--accent)" : "var(--surface-2)",
                color: match === m ? "var(--on-accent)" : "var(--fg-mute)",
                border: "1px solid var(--line)",
              }}
            >
              {m === "any" ? "Any" : "All"}
            </button>
          ))}
        </span>
      )}

      <button
        aria-pressed={missing}
        title="Only images carrying no label at all"
        onClick={onToggleMissing}
        style={{
          padding: "2px 8px", borderRadius: "var(--r)", fontSize: 12, cursor: "pointer",
          background: missing ? "var(--accent)" : "var(--surface-2)",
          color: missing ? "var(--on-accent)" : "var(--fg-mute)",
          border: "1px solid var(--line)", whiteSpace: "nowrap",
        }}
      >
        Unlabelled
      </button>
    </div>
  );

  if (variant === "panel") {
    return (
      <LabelCheckList
        labels={labels}
        selected={selected}
        counts={counts}
        ariaLabel="Label filters"
        onToggle={onToggle}
        footer={footer}
      />
    );
  }
  return (
    <LabelPicker
      labels={labels}
      selected={selected}
      counts={counts}
      ariaLabel="Label filters"
      triggerAriaLabel="Filter by label"
      active={selected.length > 0 || missing}
      triggerContent={summary}
      onToggle={onToggle}
      footer={footer}
    />
  );
}

/** A removable chip naming one engaged filter on the row. The `×`'s name is the link
 *  chip's pattern, "Remove filter: <what>". */
export function FilterChip({ label, onRemove, title }: {
  label: string;
  onRemove: () => void;
  /** Kept only by the score chips, whose `title="Remove filter"` the e2e suite counts. */
  title?: string;
}) {
  return (
    <span className="chip on" style={{ padding: "2px 6px 2px 10px", whiteSpace: "nowrap", cursor: "default" }}>
      {label}
      <button
        type="button"
        className="chip-x"
        aria-label={`Remove filter: ${label}`}
        title={title}
        onClick={onRemove}
        style={{ fontSize: 14 }}
      >×</button>
    </span>
  );
}

export function ScoreChips({ filters, onRemove }: {
  filters: ScoreFilter[];
  onRemove: (index: number) => void;
}) {
  return (
    <>
      {filters.map((f, i) => (
        <FilterChip key={i} label={scoreChipLabel(f)} title="Remove filter" onRemove={() => onRemove(i)} />
      ))}
    </>
  );
}

/**
 * "+ Score filter" and the form it opens. The draft (`open`, `field`, `min`, `max`) is the
 * page's, not persisted, and left alone by Reset — it is form state, not a filter.
 *
 * Escape closes the form and stops there: inside the Filters panel the panel's own
 * document-level Escape listener would otherwise close the whole panel too.
 */
export function ScoreAddForm({
  open, field, min, max, onOpen, onCancel, onField, onMin, onMax, onApply,
}: {
  open: boolean;
  field: string;
  min: string;
  max: string;
  onOpen: () => void;
  onCancel: () => void;
  onField: (v: string) => void;
  onMin: (v: string) => void;
  onMax: (v: string) => void;
  onApply: () => void;
}) {
  if (!open) {
    return (
      <button className="btn ghost sm" onClick={onOpen} style={{ whiteSpace: "nowrap", alignSelf: "flex-start" }}>
        <svg width="11" height="11" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="2">
          <path d="M8 2v12M2 8h12"/>
        </svg>
        Score filter
      </button>
    );
  }
  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "Enter") onApply();
  };
  return (
    // Escape is caught on the wrapper, so the field select is covered as well as the inputs.
    <div style={{ display: "flex", alignItems: "center", gap: 4, flexWrap: "wrap" }}
      onKeyDown={(e) => { if (e.key === "Escape") { e.stopPropagation(); onCancel(); } }}>
      <select className="select" style={{ width: "auto" }} value={field} onChange={(e) => onField(e.target.value)}
        aria-label="Score field">
        {SCORE_FIELDS.map((f) => <option key={f.value} value={f.value}>{f.label}</option>)}
      </select>
      <span style={{ fontSize: 12, color: "var(--fg-mute)" }}>≥</span>
      <input className="input" type="number" placeholder="min" value={min}
        onChange={(e) => onMin(e.target.value)} style={{ width: 62 }} onKeyDown={onKeyDown} />
      <span style={{ fontSize: 12, color: "var(--fg-mute)" }}>≤</span>
      <input className="input" type="number" placeholder="max" value={max}
        onChange={(e) => onMax(e.target.value)} style={{ width: 62 }} onKeyDown={onKeyDown} />
      <button className="btn sm" onClick={onApply} disabled={!min && !max}>Apply</button>
      <button className="icon-btn" style={{ fontSize: 14 }} aria-label="Cancel score filter" onClick={onCancel}>×</button>
    </div>
  );
}

/**
 * First-class Content group filter (Decision 22): group picker with counts, optional
 * Most/Least typical 25% selector, rank order selector, and an "Edit groups…" button
 * opening the shared Auto/Custom modal. Props-only (no `useState`) so pinning/unpinning
 * never loses state.
 */
export function ContentGroupControl({
  groups,
  groupId,
  typical,
  sort,
  variant,
  onChangeGroup,
  onChangeTypical,
  onChangeSort,
  onOpenEditor,
}: {
  groups: ContentGroup[];
  groupId: string;
  typical: "" | ContentTypical;
  sort: ContentSort;
  variant: "row" | "panel";
  onChangeGroup: (id: string) => void;
  onChangeTypical: (t: "" | ContentTypical) => void;
  onChangeSort: (s: ContentSort) => void;
  onOpenEditor: () => void;
}) {
  const fill = variant === "panel";
  const hasGroups = groups.length > 0;
  const activeGroup = groups.find((g) => g.id === groupId);
  const isOther = activeGroup?.kind === "other";
  return (
    <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap", ...(fill ? { width: "100%" } : {}) }}>
      <select
        className="select"
        data-testid={variant === "row" ? "content-group-select" : "content-group-select-panel"}
        aria-label="Filter by content group"
        disabled={!hasGroups}
        value={groupId}
        onChange={(e) => onChangeGroup(e.target.value)}
        style={fill ? { flex: "1 1 160px", width: "100%" } : { width: "auto", maxWidth: 210 }}
      >
        <option value="">{hasGroups ? "All content groups" : "Not grouped yet"}</option>
        {groups.map((g) => (
          <option key={g.id} value={g.id}>
            {contentGroupName(g)} ({g.live_size.toLocaleString()})
          </option>
        ))}
      </select>
      {groupId && (
        <>
          <select
            className="select"
            data-testid={variant === "row" ? "content-typical" : "content-typical-panel"}
            aria-label="Typical"
            value={typical || "all"}
            onChange={(e) => {
              const v = e.target.value;
              onChangeTypical(v === "all" ? "" : (v as ContentTypical));
            }}
            style={{ width: "auto" }}
          >
            <option value="all">All of the group</option>
            <option value="most">{isOther ? "Clearest 25%" : "Most typical 25%"}</option>
            <option value="least">{isOther ? "Borderline 25%" : "Least typical 25%"}</option>
          </select>
          <select
            className="select"
            data-testid={variant === "row" ? "content-sort" : "content-sort-panel"}
            aria-label="Content group order"
            value={sort}
            onChange={(e) => onChangeSort(e.target.value as ContentSort)}
            style={{ width: "auto" }}
          >
            <option value="most">{isOther ? "Clearest first" : "Most typical first"}</option>
            <option value="least">{isOther ? "Borderline first" : "Least typical first"}</option>
            <option value="gallery">Gallery sort</option>
          </select>
        </>
      )}
      <button
        type="button"
        className="btn ghost sm"
        data-testid={variant === "row" ? "content-edit-groups" : "content-edit-groups-panel"}
        onClick={onOpenEditor}
        style={{ whiteSpace: "nowrap" }}
      >
        {hasGroups ? "Edit groups…" : "Set up groups…"}
      </button>
    </div>
  );
}
