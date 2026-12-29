import type { ReactNode } from "react";
import { BookOpen, HelpCircle, X } from "lucide-react";
import { useFixedPopover } from "../../hooks/useFixedPopover";
import { PAGE_GUIDES, type PageGuideKey } from "../../constants/pageGuides";
import { PAGE_DOC_TARGETS } from "../../constants/docsCatalog";
import { useDocViewerStore } from "../../store/docViewerStore";

interface PageGuideProps {
  page: PageGuideKey;
  /** Optional footer slot (for example, reopening the getting-started checklist). */
  footer?: ReactNode | ((close: () => void) => ReactNode);
}

/**
 * On-demand page-header `?` popover with a plain-language mini-guide for the
 * current feature page. Non-modal (`role="dialog"`), Escape returns focus.
 */
export default function PageGuide({ page, footer }: PageGuideProps) {
  const guide = PAGE_GUIDES[page];
  const { open, setOpen, anchorRef, triggerRef, panelRef, panelStyle } =
    useFixedPopover<HTMLSpanElement>({ align: "right", width: guide.legend ? 390 : 350 });

  return (
    <span ref={anchorRef} style={{ position: "relative", display: "inline-flex" }}>
      <button
        ref={triggerRef}
        type="button"
        className="btn ghost sm"
        aria-label={`About ${guide.pageName}`}
        aria-haspopup="dialog"
        aria-expanded={open}
        title={`About ${guide.pageName}`}
        onClick={() => setOpen((v) => !v)}
        style={{
          padding: "0 8px",
          gap: 5,
          color: open ? "var(--fg)" : "var(--fg-mute)",
          background: open ? "var(--surface-3)" : undefined,
        }}
      >
        <HelpCircle size={14} />
        <span style={{ fontSize: 12 }}>Guide</span>
      </button>

      {open && (
        <div
          ref={panelRef}
          role="dialog"
          aria-label={guide.title}
          style={{
            ...panelStyle,
            background: "var(--surface-2)",
            border: "1px solid var(--line-2)",
            borderRadius: "var(--r)",
            boxShadow: "var(--shadow-lg)",
            padding: "14px 16px",
            color: "var(--fg)",
            textAlign: "left",
          }}
        >
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, marginBottom: 8 }}>
            <div style={{ fontWeight: 600, fontSize: 13.5, color: "var(--fg)" }}>{guide.title}</div>
            <button
              type="button"
              className="icon-btn"
              aria-label="Close guide"
              style={{ width: 22, height: 22 }}
              onClick={() => {
                setOpen(false);
                triggerRef.current?.focus();
              }}
            >
              <X size={13} />
            </button>
          </div>

          <p style={{ margin: "0 0 10px", fontSize: 12.5, lineHeight: 1.5, color: "var(--fg-mute)" }}>
            {guide.summary}
          </p>

          <ul style={{ margin: 0, paddingLeft: 16, display: "flex", flexDirection: "column", gap: 6, fontSize: 12, lineHeight: 1.45, color: "var(--fg-mute)" }}>
            {guide.points.map((pt, i) => (
              <li key={i}>{pt}</li>
            ))}
          </ul>

          {guide.legend && guide.legend.length > 0 && (
            <div
              data-testid="page-guide-legend"
              style={{
                marginTop: 10,
                paddingTop: 8,
                borderTop: "1px solid var(--line)",
                display: "flex",
                flexDirection: "column",
                gap: 6,
              }}
            >
              <div style={{ fontSize: 11, fontWeight: 600, letterSpacing: ".04em", textTransform: "uppercase", color: "var(--fg-dim)" }}>
                How organization works
              </div>
              {guide.legend.map((item) => (
                <div key={item.name} style={{ display: "flex", flexDirection: "column", gap: 2, fontSize: 11.5, lineHeight: 1.4 }}>
                  <span style={{ display: "inline-flex", alignItems: "center", gap: 6, fontWeight: 600, color: item.swatch === "emerald" ? "var(--accent-text)" : "var(--fg)" }}>
                    <span
                      aria-hidden="true"
                      style={{
                        width: 10,
                        height: 10,
                        borderRadius: item.swatch === "emerald" ? "50%" : 3,
                        flexShrink: 0,
                        background: item.swatch === "emerald" ? "var(--accent)" : "var(--surface-3)",
                        border: item.swatch === "dashed"
                          ? "1px dashed var(--fg-mute)"
                          : item.swatch === "emerald"
                            ? "1px solid var(--accent)"
                            : "1px solid var(--line-2)",
                      }}
                    />
                    {item.name}
                  </span>
                  <span style={{ color: "var(--fg-mute)", paddingLeft: 16 }}>{item.desc}</span>
                </div>
              ))}
            </div>
          )}

          {guide.nextStep && (
            <p style={{ margin: "10px 0 0", paddingTop: 8, borderTop: "1px solid var(--line)", fontSize: 12, color: "var(--fg-mute)" }}>
              {guide.nextStep}
            </p>
          )}

          <div
            style={{
              marginTop: 10,
              paddingTop: 8,
              borderTop: "1px solid var(--line)",
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              gap: 8,
              flexWrap: "wrap",
            }}
          >
            <button
              type="button"
              className="btn ghost sm"
              data-testid="page-guide-full-docs"
              onClick={() => {
                setOpen(false);
                triggerRef.current?.focus();
                useDocViewerStore.getState().openDoc(PAGE_DOC_TARGETS[page]);
              }}
              style={{ padding: "0 6px", gap: 5, fontSize: 12, color: "var(--accent-text)" }}
            >
              <BookOpen size={13} />
              Read full documentation
            </button>
            {footer && (typeof footer === "function" ? footer(() => setOpen(false)) : footer)}
          </div>
        </div>
      )}
    </span>
  );
}
