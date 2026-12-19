import type { ReactNode } from "react";
import { HelpCircle } from "lucide-react";
import { useFixedPopover } from "../../hooks/useFixedPopover";
import { useCopyMode } from "../../utils/copyReview";

interface HelpTipProps {
  /** Accessible label for the `?` button and its popover dialog. */
  label: string;
  /** Optional heading shown at the top of the popover. */
  title?: string;
  /** Preferred horizontal alignment relative to the trigger. */
  align?: "left" | "right";
  /** Preferred popover width in px (clamped to viewport). */
  width?: number;
  children: ReactNode;
}

/**
 * Compact inline `?` button that opens a non-modal help popover on click.
 * Uses `useFixedPopover` so it works inside scrolling cards, split panes,
 * and modals without clipping, and closes cleanly on Escape or outside click.
 */
export default function HelpTip({
  label,
  title,
  align = "left",
  width = 300,
  children,
}: HelpTipProps) {
  const mode = useCopyMode();
  const { open, setOpen, anchorRef, triggerRef, panelRef, panelStyle } =
    useFixedPopover<HTMLSpanElement>({ align, width });

  if (mode === "before") return null;

  return (
    <span
      ref={anchorRef}
      style={{
        position: "relative",
        display: "inline-flex",
        alignItems: "center",
        verticalAlign: "middle",
        marginLeft: 5,
      }}
    >
      <button
        ref={triggerRef}
        type="button"
        aria-label={label}
        aria-haspopup="dialog"
        aria-expanded={open}
        title={label}
        onClick={(e) => {
          e.stopPropagation();
          setOpen((v) => !v);
        }}
        style={{
          display: "inline-flex",
          alignItems: "center",
          justifyContent: "center",
          width: 18,
          height: 18,
          padding: 0,
          border: "none",
          borderRadius: "999px",
          background: open ? "var(--surface-3)" : "transparent",
          color: open ? "var(--fg)" : "var(--fg-mute)",
          cursor: "pointer",
          lineHeight: 1,
        }}
        className="hover:text-fg"
      >
        <HelpCircle size={14} />
      </button>

      {open && (
        <div
          ref={panelRef}
          role="dialog"
          aria-label={label}
          onClick={(e) => e.stopPropagation()}
          style={{
            ...panelStyle,
            background: "var(--surface-2)",
            border: "1px solid var(--line-2)",
            borderRadius: "var(--r)",
            boxShadow: "var(--shadow-lg)",
            padding: "10px 12px",
            fontSize: 12,
            lineHeight: 1.5,
            fontWeight: 400,
            color: "var(--fg-soft)",
            textAlign: "left",
            textTransform: "none",
            letterSpacing: "normal",
            whiteSpace: "normal",
          }}
        >
          {title && (
            <div style={{ fontWeight: 600, color: "var(--fg)", marginBottom: 4, fontSize: 12.5 }}>
              {title}
            </div>
          )}
          <div>{children}</div>
        </div>
      )}
    </span>
  );
}
