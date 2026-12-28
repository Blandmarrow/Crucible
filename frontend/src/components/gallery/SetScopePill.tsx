import { useId, useState } from "react";
import { AlertTriangle, Download, Tag, Undo2, X } from "lucide-react";

import type { ImageSetInfo } from "../../api/chats";
import { usePopover } from "../../hooks/usePopover";

export type SetPart = "keep" | "extra" | "runner_up";

const PART_ORDER: SetPart[] = ["keep", "runner_up", "extra"];

function partDisplayName(part: string): string {
  if (part === "keep") return "Keep";
  if (part === "runner_up") return "Runner-ups";
  if (part === "extra") return "Extra copies";
  return part;
}

function isSetPart(v: string): v is SetPart {
  return v === "keep" || v === "extra" || v === "runner_up";
}

interface Props {
  label: string;
  title: string;
  gone: boolean;
  imageSetInfo?: ImageSetInfo;
  activePart?: SetPart;
  hasPreviousFilters: boolean;
  previousFiltersTooltip?: string;
  saveLabelPending?: boolean;
  onSwitchPart: (part: SetPart) => void;
  onExportSet: () => void;
  onSaveAsLabel: (name: string) => Promise<void>;
  onRestorePreviousFilters?: () => void;
  onExitSet: () => void;
}

/**
 * Inline emerald Toolbar Set Pill + anchored Set Scope Popover (`GalleryPage`).
 *
 * Replaces the old multi-button inline cluster so activating a fixed Image Set
 * causes zero vertical push on the gallery grid. Preserves `data-testid="link-filter"`,
 * `data-set="true"`, and `data-set-gone` on the pill container for E2E compatibility.
 */
export default function SetScopePill({
  label,
  title,
  gone,
  imageSetInfo,
  activePart,
  hasPreviousFilters,
  previousFiltersTooltip,
  saveLabelPending = false,
  onSwitchPart,
  onExportSet,
  onSaveAsLabel,
  onRestorePreviousFilters,
  onExitSet,
}: Props) {
  const { open, setOpen, anchorRef, triggerRef } = usePopover<HTMLDivElement>();
  const popoverId = useId();
  const [saveLabelOpen, setSaveLabelOpen] = useState(false);
  const [saveLabelName, setSaveLabelName] = useState("");

  if (gone) {
    return (
      <span
        className="gallery-set-pill"
        data-testid="link-filter"
        data-set="true"
        data-set-gone="true"
        title={title}
      >
        <span
          style={{
            display: "inline-flex",
            alignItems: "center",
            gap: 6,
            padding: "5px 8px 5px 10px",
            minWidth: 0,
            fontWeight: 500,
            lineHeight: 1.2,
          }}
        >
          <AlertTriangle size={12} style={{ flexShrink: 0 }} aria-hidden="true" />
          <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", minWidth: 0 }}>
            {label}
          </span>
        </span>
        <button
          type="button"
          className="gallery-set-pill-x"
          aria-label="Exit image set"
          title="Exit image set"
          onClick={onExitSet}
        >
          ×
        </button>
      </span>
    );
  }

  const partCounts = imageSetInfo?.part_counts;
  const kind = imageSetInfo?.kind;
  const partCountKeys = partCounts ? Object.keys(partCounts).filter(isSetPart) : [];

  const availableParts: SetPart[] = (() => {
    if (kind === "quota_set") return ["keep", "runner_up"];
    if (kind === "near_duplicates") return ["keep", "extra"];
    if (partCountKeys.length > 1) {
      return PART_ORDER.filter((p) => partCountKeys.includes(p));
    }
    return [];
  })();

  const showPartSwitcher = activePart != null && availableParts.length > 1;
  const activePartCount = activePart
    ? (partCounts !== undefined ? (partCounts[activePart] ?? 0) : undefined)
    : undefined;
  const activeScopeCount = activePart
    ? (activePartCount ?? imageSetInfo?.member_count)
    : imageSetInfo?.member_count;
  const activePartSummary = activePart
    ? activePartCount !== undefined
      ? `${partDisplayName(activePart)} (${activePartCount.toLocaleString()})`
      : partDisplayName(activePart)
    : null;

  const handleSaveSubmit = async () => {
    const trimmed = saveLabelName.trim();
    if (!trimmed || saveLabelPending) return;
    try {
      await onSaveAsLabel(trimmed);
      setSaveLabelOpen(false);
      setSaveLabelName("");
    } catch {
      // Error toast is handled by the caller's mutation.
    }
  };

  return (
    <div ref={anchorRef} style={{ position: "relative", display: "inline-flex" }}>
      <span
        className="gallery-set-pill"
        data-testid="link-filter"
        data-set="true"
        title={title}
      >
        <button
          type="button"
          ref={triggerRef}
          className="gallery-set-pill-trigger"
          aria-haspopup="dialog"
          aria-expanded={open}
          aria-controls={open ? popoverId : undefined}
          onClick={() => setOpen((o) => !o)}
        >
          <span
            aria-hidden="true"
            style={{
              width: 7,
              height: 7,
              borderRadius: "50%",
              background: "var(--accent)",
              flexShrink: 0,
            }}
          />
          <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", minWidth: 0 }}>
            {label}
          </span>
          {activePartSummary && (
            <span
              style={{
                flexShrink: 0,
                opacity: 0.85,
                fontSize: 11,
                fontFamily: '"Geist Mono", ui-monospace, monospace',
              }}
            >
              · {activePartSummary}
            </span>
          )}
          <span aria-hidden="true" style={{ flexShrink: 0, fontSize: 10, opacity: 0.8 }}>▾</span>
        </button>

        <button
          type="button"
          className="gallery-set-pill-x"
          aria-label="Exit image set"
          title="Exit image set"
          onClick={() => {
            setOpen(false);
            setSaveLabelOpen(false);
            onExitSet();
          }}
        >
          ×
        </button>
      </span>

      {open && (
        <div
          id={popoverId}
          role="dialog"
          aria-label="Image set scope"
          className="gallery-set-popover"
          data-testid="image-set-popover"
        >
          <div style={{ display: "flex", flexDirection: "column", gap: 2 }}>
            <div style={{ fontSize: 12, fontWeight: 600, color: "var(--fg)", lineHeight: 1.35, wordBreak: "break-word" }}>
              {label}
            </div>
            {imageSetInfo?.exists && activeScopeCount != null && (
              <div style={{ fontSize: 11, color: "var(--fg-mute)" }}>
                {activeScopeCount.toLocaleString()} image{activeScopeCount === 1 ? "" : "s"} in active scope
              </div>
            )}
          </div>

          {showPartSwitcher && (
            <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
              <span style={{ fontSize: 11, color: "var(--fg-mute)", fontWeight: 500 }}>Set part</span>
              <div className="seg" role="group" aria-label="Image set part" style={{ width: "100%" }}>
                {availableParts.map((p) => {
                  const count = partCounts !== undefined ? (partCounts[p] ?? 0) : undefined;
                  const selected = activePart === p;
                  return (
                    <button
                      key={p}
                      type="button"
                      aria-pressed={selected}
                      data-testid={`image-set-part-${p}`}
                      onClick={() => {
                        if (!selected) onSwitchPart(p);
                      }}
                      style={{
                        flex: 1,
                        padding: "4px 8px",
                        fontSize: 11.5,
                        whiteSpace: "nowrap",
                      }}
                    >
                      {partDisplayName(p)}
                      {count !== undefined ? ` (${count.toLocaleString()})` : ""}
                    </button>
                  );
                })}
              </div>
            </div>
          )}

          <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
            <button
              type="button"
              className="btn sm"
              data-testid="image-set-export-btn"
              onClick={() => {
                setOpen(false);
                onExportSet();
              }}
              style={{ justifyContent: "flex-start" }}
            >
              <Download size={12} /> Export this Set
            </button>

            <button
              type="button"
              className="btn sm"
              data-testid="image-set-save-as-label-btn"
              aria-expanded={saveLabelOpen}
              onClick={() => setSaveLabelOpen((o) => !o)}
              style={{ justifyContent: "flex-start" }}
            >
              <Tag size={12} /> Save as Label
            </button>

            {saveLabelOpen && (
              <div style={{ display: "flex", alignItems: "center", gap: 4 }}>
                <input
                  className="input"
                  placeholder="Label name…"
                  value={saveLabelName}
                  autoFocus
                  onChange={(e) => setSaveLabelName(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && saveLabelName.trim()) {
                      void handleSaveSubmit();
                    } else if (e.key === "Escape") {
                      e.stopPropagation();
                      setSaveLabelOpen(false);
                    }
                  }}
                  style={{ flex: 1, minWidth: 0, height: 26, fontSize: 12 }}
                  data-testid="image-set-label-name-input"
                />
                <button
                  type="button"
                  className="btn sm primary"
                  disabled={!saveLabelName.trim() || saveLabelPending}
                  onClick={() => void handleSaveSubmit()}
                  data-testid="image-set-label-save-confirm"
                >
                  Save
                </button>
              </div>
            )}

            {hasPreviousFilters && onRestorePreviousFilters && (
              <button
                type="button"
                className="btn sm"
                data-testid="restore-previous-filters"
                title={previousFiltersTooltip}
                onClick={() => {
                  setOpen(false);
                  onRestorePreviousFilters();
                }}
                style={{ justifyContent: "flex-start" }}
              >
                <Undo2 size={12} /> Back to my filters
              </button>
            )}
          </div>

          <div style={{ borderTop: "1px solid var(--line)", paddingTop: 6, display: "flex" }}>
            <button
              type="button"
              className="btn ghost sm danger"
              data-testid="image-set-exit-btn"
              onClick={() => {
                setOpen(false);
                setSaveLabelOpen(false);
                onExitSet();
              }}
              style={{ width: "100%", justifyContent: "flex-start" }}
            >
              <X size={12} /> Exit Set
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
