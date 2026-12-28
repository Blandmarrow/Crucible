import { useId } from "react";
import { ChevronDown, ChevronRight } from "lucide-react";
import type { Finding, OutdatedFlag } from "../../api/health";
import { SEVERITY_CLASS, SEVERITY_LABEL } from "./severity";

function formatOutdatedLine(od: OutdatedFlag): string {
  const prev =
    od.recorded_min === null || od.recorded_max === null
      ? "an earlier threshold"
      : Math.abs(od.recorded_min - od.recorded_max) <= 1e-9
        ? `${od.recorded_min}${od.has_legacy ? " and earlier" : ""}`
        : `${od.recorded_min}–${od.recorded_max}${od.has_legacy ? " and earlier" : ""}`;
  return `Flags were made at ${od.label.toLowerCase()} threshold ${prev} (now ${od.current_threshold}). Re-flagging would change this finding from ${od.before_outside_rejects.toLocaleString()} to ${od.after_outside_rejects.toLocaleString()}.`;
}

const UNIT_LABEL: Record<Finding["unit"], [string, string]> = {
  images: ["image", "images"],
  tags: ["tag", "tags"],
  groups: ["group", "groups"],
};

/** One finding as a card, shared by the Health page and the analyst chat's strip. Its
 *  buttons come from the finding's own data, never from the page: "Show images" and
 *  "Open in gallery" only with a `filter_spec`, the fix button only with a `fix`
 *  (`docs/dev/analyst/ui.md` § The finding row). `compact` drops the evidence line,
 *  for the chat, where the reply already explains it. With `onToggle` the card is the
 *  Health page's: grouped under its severity, so no badge, and folded, with the evidence
 *  and "Open in gallery" shown only when expanded. */
export default function FindingCard({ finding: f, onShow, onOpenGallery, onFix, onDismiss, outdated, onReflag, onRetagStale, compact = false, testId, expanded = false, onToggle }: {
  finding: Finding;
  onShow: () => void;
  onOpenGallery: () => void;
  onFix: () => void;
  /** Absent: no Dismiss button. */
  onDismiss?: () => void;
  /** Present when stored flags for this finding were made with an earlier threshold. */
  outdated?: OutdatedFlag;
  onReflag?: () => void;
  /** Present when the page can launch a scoped batch re-tag for stale attributes. */
  onRetagStale?: () => void;
  compact?: boolean;
  testId?: string;
  expanded?: boolean;
  /** Present: the card folds, and this opens or closes it. */
  onToggle?: () => void;
}) {
  const bodyId = useId();
  if (onToggle) {
    return (
      <FoldingCard
        f={f} bodyId={bodyId} expanded={expanded} onToggle={onToggle}
        onShow={onShow} onOpenGallery={onOpenGallery} onFix={onFix} onDismiss={onDismiss}
        outdated={outdated} onReflag={onReflag} onRetagStale={onRetagStale} testId={testId}
      />
    );
  }
  const [one, many] = UNIT_LABEL[f.unit];
  const delta = f.was === null ? null : f.count - f.was;
  const isStaleAttr = f.id === "stale_attributes";
  const galleryLabel = isStaleAttr ? "Review in Gallery" : "Open in gallery";
  return (
    <li
      className="card"
      data-testid={testId ?? `finding-${f.id}`}
      style={{ padding: compact ? "8px 12px" : "10px 14px", display: "flex", flexDirection: "column", gap: 6 }}
    >
      <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
        <span className={`badge dot ${SEVERITY_CLASS[f.severity]}`}>{SEVERITY_LABEL[f.severity]}</span>
        <strong style={{ fontSize: compact ? 13 : 13.5 }}>{f.title}</strong>
        {f.total > 0 && (
          <span className="mono" style={{ fontSize: 12, color: "var(--fg-mute)" }}>
            {f.count.toLocaleString()} of {f.total.toLocaleString()} {f.total === 1 ? one : many}
          </span>
        )}
        {delta !== null && delta !== 0 && (
          <span style={{ fontSize: 11.5, color: delta > 0 ? "var(--bad)" : "var(--good)" }} title="Against the snapshot">
            was {f.was!.toLocaleString()}
          </span>
        )}
        {f.dismissal && compact && (
          <span style={{ fontSize: 11.5, color: "var(--fg-dim)" }}>dismissed</span>
        )}
        <span style={{ marginLeft: "auto", display: "flex", gap: 6, flexWrap: "wrap" }}>
          {isStaleAttr && onRetagStale && (
            <button className="btn sm primary" onClick={onRetagStale} data-testid="finding-retag-stale">
              Re-tag stale…
            </button>
          )}
          {f.filter_spec && (
            <>
              <button className="btn sm" onClick={onShow} aria-label={`Show images: ${f.title}`}>Show images</button>
              <button className="btn sm ghost" onClick={onOpenGallery} aria-label={`${galleryLabel}: ${f.title}`}>{galleryLabel}</button>
            </>
          )}
          {f.fix && <button className="btn sm" onClick={onFix}>{f.fix.label}</button>}
          {onDismiss && (
            <button className="btn sm ghost" onClick={onDismiss} aria-label={`Dismiss: ${f.title}`}>Dismiss…</button>
          )}
        </span>
      </div>
      {!compact && f.resurfaced && f.dismissal && (
        <div style={{ fontSize: 12, color: "var(--warn)" }}>
          Back after a dismissal (“{f.dismissal.reason}”): it was {f.dismissal.count_then ?? "?"} then and has more than doubled.
        </div>
      )}
      {!compact && <Numbers numbers={f.numbers} />}
    </li>
  );
}

/** The Health page's card. The fix leads, since it is what the finding asks for; the
 *  caret button carries the title, so a screen reader hears what it opens. */
function FoldingCard({ f, bodyId, expanded, onToggle, onShow, onOpenGallery, onFix, onDismiss, outdated, onReflag, onRetagStale, testId }: {
  f: Finding;
  bodyId: string;
  expanded: boolean;
  onToggle: () => void;
  onShow: () => void;
  onOpenGallery: () => void;
  onFix: () => void;
  onDismiss?: () => void;
  outdated?: OutdatedFlag;
  onReflag?: () => void;
  onRetagStale?: () => void;
  testId?: string;
}) {
  const [one, many] = UNIT_LABEL[f.unit];
  const delta = f.was === null ? null : f.count - f.was;
  const Caret = expanded ? ChevronDown : ChevronRight;
  const isStaleAttr = f.id === "stale_attributes";
  const galleryLabel = isStaleAttr ? "Review in Gallery" : "Open in gallery";
  return (
    <li
      className="card"
      data-testid={testId ?? `finding-${f.id}`}
      style={{ padding: "10px 12px", display: "flex", flexDirection: "column", gap: 6 }}
    >
      <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
        <button
          type="button"
          onClick={onToggle}
          aria-expanded={expanded}
          aria-controls={bodyId}
          style={{ font: "inherit", background: "none", border: "none", padding: 0, color: "var(--fg)", cursor: "pointer", display: "flex", alignItems: "center", gap: 6, textAlign: "left" }}
        >
          <Caret size={14} style={{ color: "var(--fg-mute)", flexShrink: 0 }} aria-hidden />
          <strong style={{ fontSize: 13.5, fontWeight: 500 }}>{f.title}</strong>
        </button>
        {f.total > 0 && (
          <span className="mono" style={{ fontSize: 12, color: "var(--fg-mute)" }}>
            {f.count.toLocaleString()} of {f.total.toLocaleString()} {f.total === 1 ? one : many}
          </span>
        )}
        {delta !== null && delta !== 0 && (
          <span style={{ fontSize: 11.5, color: delta > 0 ? "var(--bad)" : "var(--good)" }} title="Against the snapshot">
            was {f.was!.toLocaleString()}
          </span>
        )}
        {outdated && (
          <span className="badge warn" style={{ fontSize: 10.5 }} title="Flags were made with another threshold">
            Out of date
          </span>
        )}
        <span style={{ marginLeft: "auto", display: "flex", gap: 6, flexWrap: "wrap" }}>
          {outdated && onReflag && (
            <button className="btn sm primary" onClick={onReflag} aria-label={`Re-flag: ${f.title}`}>
              Re-flag…
            </button>
          )}
          {isStaleAttr && onRetagStale && (
            <button className="btn sm primary" onClick={onRetagStale} data-testid="finding-retag-stale">
              Re-tag stale…
            </button>
          )}
          {f.fix && <button className={outdated && onReflag ? "btn sm" : "btn sm primary"} onClick={onFix}>{f.fix.label}</button>}
          {f.filter_spec && (
            <button className="btn sm" onClick={onShow} aria-label={`Show images: ${f.title}`}>Show images</button>
          )}
          {onDismiss && (
            <button className="btn sm ghost" onClick={onDismiss} aria-label={`Dismiss: ${f.title}`}>Dismiss…</button>
          )}
        </span>
      </div>
      {expanded && (
        <div id={bodyId} style={{ paddingLeft: 20, display: "flex", flexDirection: "column", gap: 6 }}>
          {f.resurfaced && f.dismissal && (
            <div style={{ fontSize: 12, color: "var(--warn)" }}>
              Back after a dismissal (“{f.dismissal.reason}”): it was {f.dismissal.count_then ?? "?"} then and has more than doubled.
            </div>
          )}
          {outdated && (
            <div style={{ fontSize: 12, color: "var(--warn)" }}>
              {formatOutdatedLine(outdated)}
            </div>
          )}
          <Numbers numbers={f.numbers} />
          {f.filter_spec && (
            <span>
              <button className="btn sm ghost" onClick={onOpenGallery} aria-label={`${galleryLabel}: ${f.title}`}>{galleryLabel}</button>
            </span>
          )}
          {!f.filter_spec && !(f.resurfaced && f.dismissal) && numberEntries(f.numbers).length === 0 && !hintOf(f.numbers) && (
            <span style={{ fontSize: 11.5, color: "var(--fg-dim)" }}>Nothing more to show.</span>
          )}
        </div>
      )}
    </li>
  );
}

const HUMAN_KEYS: Record<string, string> = {
  min_images: "minimum",
  under_tokens: "under (tokens)",
  token_limit: "token limit",
  limit_from: "limit from",
  target_short_side: "target short side (px)",
  target_from: "target from",
  smallest_short_side: "smallest short side (px)",
  bucket_share_under: "bucket share under",
  buckets_used: "buckets used",
  duplicate_copies: "copies",
  below_score: "below score",
  iqr_k: "IQR factor",
  tag_style: "tag-style",
  flagged_at_threshold: "flagged at threshold",
  outdated_images: "outdated images",
  would_be_count: "after re-flag",
  pixel_edited: "pixel-edited",
  rubric_changed: "rubric-changed",
};

function formatValue(v: unknown): string {
  if (Array.isArray(v)) {
    return v
      .map((x) => (x && typeof x === "object" && "tag" in x ? `${(x as { tag: string }).tag} (${(x as { count: number }).count})` : String(x)))
      .join(", ");
  }
  if (v && typeof v === "object") return Object.entries(v).map(([k, n]) => `${k}: ${n}`).join(", ");
  return String(v);
}

/** The evidence behind a finding: its thresholds and the values found. A `hint`
 *  is shown as plain guidance rather than a value. */
const numberEntries = (numbers: Record<string, unknown>) =>
  Object.entries(numbers).filter(([k, v]) => k !== "hint" && v !== null && v !== undefined);
const hintOf = (numbers: Record<string, unknown>) => (typeof numbers.hint === "string" ? numbers.hint : null);

function Numbers({ numbers }: { numbers: Record<string, unknown> }) {
  const entries = numberEntries(numbers);
  const hint = hintOf(numbers);
  if (!entries.length && !hint) return null;
  return (
    <div style={{ fontSize: 11.5, color: "var(--fg-dim)", display: "flex", gap: 14, flexWrap: "wrap" }}>
      {entries.map(([k, v]) => (
        <span key={k}>
          <span style={{ color: "var(--fg-mute)" }}>{HUMAN_KEYS[k] ?? k.replace(/_/g, " ")}:</span> {formatValue(v)}
        </span>
      ))}
      {hint && <em>{hint}</em>}
    </div>
  );
}
