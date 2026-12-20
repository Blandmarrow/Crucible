import { Fragment, useEffect } from "react";
import { X } from "lucide-react";
import ModalShell from "./ModalShell";
import { SHORTCUT_GROUPS, type ShortcutEntry } from "../../constants/shortcuts";
import { isTextEntryTarget } from "../../utils/keyboard";

interface Props {
  onClose: () => void;
}

function KeyCombo({ item }: { item: ShortcutEntry }) {
  const joiner =
    item.join === "then" ? (
      <span style={{ fontSize: 10.5, color: "var(--fg-dim)", padding: "0 2px" }}>then</span>
    ) : item.join === "+" ? (
      <span style={{ fontSize: 11, color: "var(--fg-dim)" }}>+</span>
    ) : item.join === "/" ? (
      <span style={{ fontSize: 11, color: "var(--fg-dim)" }}>/</span>
    ) : null;

  return (
    <span style={{ display: "inline-flex", alignItems: "center", gap: 3, flexShrink: 0 }}>
      {item.keys.map((k, idx) => (
        <Fragment key={`${k}-${idx}`}>
          {idx > 0 && joiner}
          <kbd className="kbd">{k}</kbd>
        </Fragment>
      ))}
    </span>
  );
}

export default function KeyboardShortcutsModal({ onClose }: Props) {
  // Let `?` toggle the modal closed regardless of whether focus is on the
  // outer ModalShell panel (`tabIndex=-1`) or an inner control.
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (isTextEntryTarget(e)) return;
      if (e.key === "?" && !e.ctrlKey && !e.metaKey && !e.altKey) {
        e.preventDefault();
        e.stopPropagation();
        onClose();
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [onClose]);

  return (
    <ModalShell
      label="Keyboard shortcuts"
      onClose={onClose}
      closeOnBackdrop
      style={{ maxWidth: 740, width: "92vw", maxHeight: "84vh", display: "flex", flexDirection: "column", padding: 0 }}
    >
      <div
        style={{
          display: "flex", alignItems: "center", justifyContent: "space-between",
          padding: "14px 18px", borderBottom: "1px solid var(--line)", flexShrink: 0,
        }}
      >
        <div>
          <h2 style={{ margin: 0, fontSize: 15, fontWeight: 600 }}>Keyboard shortcuts</h2>
          <p style={{ margin: "2px 0 0", fontSize: 12, color: "var(--fg-mute)" }}>
            Shortcuts pause automatically while typing in a text field or inside a dialog.
          </p>
        </div>
        <button type="button" className="icon-btn" aria-label="Close keyboard shortcuts" onClick={onClose}>
          <X size={15} />
        </button>
      </div>

      <div
        style={{
          padding: "16px 18px 20px", overflowY: "auto",
          display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(300px, 1fr))",
          gap: "18px 24px", alignContent: "start",
        }}
      >
        {SHORTCUT_GROUPS.map((group) => (
          <section key={group.title} style={{ minWidth: 0 }}>
            <h3
              style={{
                margin: "0 0 8px", fontSize: 11, fontWeight: 600,
                letterSpacing: ".08em", textTransform: "uppercase", color: "var(--fg-dim)",
              }}
            >
              {group.title}
            </h3>
            {group.note && (
              <p style={{ margin: "0 0 8px", fontSize: 11.5, color: "var(--fg-mute)", lineHeight: 1.45 }}>
                {group.note}
              </p>
            )}
            <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
              {group.items.map((item) => (
                <div
                  key={`${group.title}-${item.description}`}
                  style={{
                    display: "flex", alignItems: "center", justifyContent: "space-between",
                    gap: 12, fontSize: 12.5, lineHeight: 1.35,
                  }}
                >
                  <span style={{ color: "var(--fg-mute)" }}>{item.description}</span>
                  <KeyCombo item={item} />
                </div>
              ))}
            </div>
          </section>
        ))}
      </div>
    </ModalShell>
  );
}
