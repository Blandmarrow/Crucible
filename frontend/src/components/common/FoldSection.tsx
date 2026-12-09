import { useId, type ReactNode } from "react";

/** A panel whose header opens and closes it. Closed, the header shows `summary`: one
 *  short line saying what the section is set to, so a folded page still reads. The open
 *  state is the caller's (see `hooks/useFoldState.ts`), so a page can remember it. */
export default function FoldSection({ title, summary, open, onToggle, extra, children, testId }: {
  title: string;
  /** Shown in the header while the section is closed. */
  summary?: ReactNode;
  open: boolean;
  onToggle: () => void;
  /** Shown in the header whether open or closed, after the title. */
  extra?: ReactNode;
  children: ReactNode;
  testId?: string;
}) {
  const bodyId = useId();
  return (
    <section className="panel" aria-label={title} data-testid={testId}>
      {/* The accordion pattern: a button inside the heading, not a heading inside a button. */}
      <h3 className="fold-title">
        <button type="button" className="fold-h" aria-expanded={open} aria-controls={open ? bodyId : undefined} onClick={onToggle}>
          <svg className="fold-chev" viewBox="0 0 10 10" width="10" height="10" fill="none" stroke="currentColor" strokeWidth="1.6" aria-hidden>
            <path d="M3.5 2l3 3-3 3" />
          </svg>
          <span className="fold-name">{title}</span>
          {extra}
          {!open && summary && <span className="fold-sum">{summary}</span>}
        </button>
      </h3>
      {open && <div id={bodyId} className="fold-b">{children}</div>}
    </section>
  );
}
