import type { Dispatch, SetStateAction } from "react";
import { FLAG_OPTIONS } from "../../constants/flags";

export interface ScopeOption<K extends string> {
  key: K;
  label: string;
  /** Null while counting, or where no count applies. */
  count: number | null;
  /** Draw the count as a warning (a Selected with nothing selected). */
  warn?: boolean;
}

/** The Captioning page's "Which images" block, shared by Write and Check mode: the mode's
 *  own options (Uncaptioned only, Answered "no", …) as a radio row with counts, then the
 *  filters both modes share — subfolder, minimum aesthetic score and flags to skip. The
 *  filter values are one set per dataset, held by the page (the user's ruling of
 *  2026-12-09), so a skip flag set in one mode holds in the other. */
export default function WhichImages<K extends string>({
  name, options, value, onChange,
  subfolders, activeSubfolder, setActiveSubfolder,
  minAestheticScore, setMinAestheticScore,
  excludeFlags, setExcludeFlags,
  subfolderIgnored, blockedReason, blockedTestId = "scope-blocked-note",
}: {
  /** The radio group's name; each mode needs its own, as both stay mounted. */
  name: string;
  options: ScopeOption<K>[];
  value: K;
  onChange: (k: K) => void;
  subfolders: { path: string; image_count: number }[];
  activeSubfolder: string | undefined;
  setActiveSubfolder: (v: string | undefined) => void;
  minAestheticScore: string;
  setMinAestheticScore: (v: string) => void;
  excludeFlags: Set<string>;
  setExcludeFlags: Dispatch<SetStateAction<Set<string>>>;
  /** True for Selected, where the selection names the images and the subfolder is not read. */
  subfolderIgnored: boolean;
  blockedReason?: string;
  blockedTestId?: string;
}) {
  const named = subfolders.filter((sf) => sf.path);
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 14, padding: "14px 0 8px" }}>
      <div role="radiogroup" aria-label="Which images" style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
        {options.map((opt) => (
          <label key={opt.key} className="scope-opt">
            <input type="radio" name={name} checked={value === opt.key} onChange={() => onChange(opt.key)} />
            <span>{opt.label}</span>
            {opt.count !== null && (
              <span className="mono" style={opt.warn ? { color: "var(--warn)" } : undefined}>{opt.count.toLocaleString()}</span>
            )}
          </label>
        ))}
      </div>
      {blockedReason && (
        <p data-testid={blockedTestId} style={{ color: "var(--warn)", fontSize: 11.5, margin: 0 }}>
          {blockedReason}
        </p>
      )}

      <div style={{ display: "flex", flexWrap: "wrap", gap: 16, alignItems: "flex-end" }}>
        {named.length > 0 && (
          <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 12, color: "var(--fg-mute)" }}
            className={subfolderIgnored ? "dimmed" : undefined}>
            Subfolder{subfolderIgnored ? " · not used for Selected" : ""}
            <select
              className="select"
              value={activeSubfolder ?? ""}
              onChange={(e) => setActiveSubfolder(e.target.value || undefined)}
              style={{ minWidth: 200 }}
            >
              <option value="">All subfolders</option>
              {named.map((sf) => (
                <option key={sf.path} value={sf.path}>{sf.path} ({sf.image_count})</option>
              ))}
            </select>
          </label>
        )}
        <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 12, color: "var(--fg-mute)" }}>
          Min aesthetic score
          <input
            type="number"
            className="input mono"
            style={{ width: 100 }}
            placeholder="None"
            min={0} max={10} step={0.5}
            value={minAestheticScore}
            onChange={(e) => setMinAestheticScore(e.target.value)}
          />
        </label>
      </div>

      <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
        <span style={{ fontSize: 12, color: "var(--fg-mute)" }}>Skip images flagged as</span>
        <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
          {FLAG_OPTIONS.map((opt) => {
            const on = excludeFlags.has(opt.key);
            return (
              <button
                key={opt.key}
                type="button"
                className={`chip${on ? " on" : ""}`}
                aria-pressed={on}
                onClick={() => setExcludeFlags((prev) => {
                  const next = new Set(prev);
                  if (on) next.delete(opt.key); else next.add(opt.key);
                  return next;
                })}
              >
                {opt.label}
              </button>
            );
          })}
        </div>
      </div>
    </div>
  );
}
