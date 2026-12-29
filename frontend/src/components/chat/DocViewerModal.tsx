import { isValidElement, useCallback, useEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import Markdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { ArrowLeft, BookOpen, X } from "lucide-react";
import ModalShell from "../common/ModalShell";
import { docsApi, userDocKey, useUserDocsIndex, type UserDocSection, type UserDocSummary } from "../../api/docs";
import { apiErrorDetail } from "../../utils/apiError";

export interface DocViewerTarget {
  slug: string;
  anchor?: string;
}

interface Props {
  initial: DocViewerTarget;
  onClose: () => void;
}

function extractText(node: ReactNode): string {
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(extractText).join("");
  if (isValidElement<{ children?: ReactNode }>(node)) return extractText(node.props.children);
  return "";
}

function githubSlug(text: string): string {
  return text
    .toLowerCase()
    .trim()
    .replace(/[^\p{L}\p{N}_\s-]/gu, "")
    .replace(/ /g, "-");
}

/** Map 1-based markdown line numbers of `##` / `###` headings to the backend's exact
 *  section anchors in document order (skipping fenced code blocks), so rendered heading
 *  IDs match `doc.sections` 100% even under duplicate heading names or StrictMode. */
function mapHeadingLinesToAnchors(markdown: string, sections: UserDocSection[]): Map<number, string> {
  const result = new Map<number, string>();
  const lines = markdown.split(/\r?\n/);
  let fenceChar = "";
  let fenceLen = 0;
  let sectionIdx = 0;

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const fenceMatch = /^ {0,3}(`{3,}|~{3,})/.exec(line);
    if (fenceMatch) {
      const marker = fenceMatch[1];
      if (!fenceChar) {
        fenceChar = marker[0];
        fenceLen = marker.length;
        continue;
      }
      if (marker[0] === fenceChar && marker.length >= fenceLen && line.trim() === marker) {
        fenceChar = "";
        fenceLen = 0;
        continue;
      }
    }
    if (fenceChar) continue;

    const headingMatch = /^ {0,3}(#{2,3})\s+(.+?)\s*#*\s*$/.exec(line);
    if (headingMatch && sectionIdx < sections.length) {
      result.set(i + 1, sections[sectionIdx].anchor);
      sectionIdx += 1;
    }
  }
  return result;
}

/** Parse a relative `.md` or `#anchor` link into an in-modal target; returns null for
 *  external URLs or paths outside the allowlisted top-level `docs/*.md` index. */
function parseDocHref(
  href: string,
  currentSlug: string,
  docsIndex: Map<string, UserDocSummary>,
): DocViewerTarget | null {
  if (href.startsWith("#")) {
    const anchor = href.slice(1).trim().toLowerCase();
    return anchor ? { slug: currentSlug, anchor } : null;
  }
  if (/^[a-z][a-z0-9+.-]*:/i.test(href) || href.startsWith("//")) return null;
  const [rawPath, rawAnchor] = href.split("#", 2);
  const cleaned = rawPath.replace(/^\.\//, "");
  if (cleaned.includes("/") || cleaned.includes("..") || !cleaned.toLowerCase().endsWith(".md")) {
    return null;
  }
  const slug = cleaned.slice(0, -3).toLowerCase();
  const known = docsIndex.size > 0 ? docsIndex.has(slug) : /^[a-z0-9-]+$/.test(slug);
  if (!known) return null;
  const anchor = rawAnchor?.trim().toLowerCase() || undefined;
  return { slug, anchor };
}

const HIGHLIGHT_STYLE: CSSProperties = {
  background: "color-mix(in srgb, var(--accent) 14%, transparent)",
  boxShadow: "0 0 0 2px color-mix(in srgb, var(--accent) 45%, transparent)",
  borderRadius: 6,
  padding: "2px 6px",
  marginLeft: -6,
  marginRight: -6,
  transition: "background 0.4s ease, box-shadow 0.4s ease",
};

interface NavState {
  current: DocViewerTarget;
  history: DocViewerTarget[];
  tick: number;
}

/** In-app viewer for Crucible's built-in user documentation (`docs/*.md`), opened from
 *  `[[doc:slug#anchor]]` chips in analyst replies. Uses `ModalShell` (`closeOnBackdrop`)
 *  and safe `react-markdown` + `remark-gfm` (no `rehype-raw`, no remote images). */
export default function DocViewerModal({ initial, onClose }: Props) {
  const [nav, setNav] = useState<NavState>(() => ({ current: initial, history: [], tick: 0 }));
  const { current, history, tick: navTick } = nav;
  const [highlightedAnchor, setHighlightedAnchor] = useState<string | null>(null);
  const scrollRef = useRef<HTMLDivElement>(null);

  const docsIndex = useUserDocsIndex();
  const { data: doc, isLoading, error } = useQuery({
    queryKey: userDocKey(current.slug),
    queryFn: () => docsApi.get(current.slug),
    staleTime: 5 * 60_000,
  });

  const navigate = useCallback((next: DocViewerTarget) => {
    setNav((s) => ({
      current: next,
      history:
        s.current.slug !== next.slug || s.current.anchor !== next.anchor
          ? [...s.history, s.current]
          : s.history,
      tick: s.tick + 1,
    }));
  }, []);

  const goBack = useCallback(() => {
    setNav((s) => {
      if (s.history.length === 0) return s;
      return {
        current: s.history[s.history.length - 1],
        history: s.history.slice(0, -1),
        tick: s.tick + 1,
      };
    });
  }, []);

  const headingAnchorByLine = useMemo(
    () => (doc ? mapHeadingLinesToAnchors(doc.markdown, doc.sections) : new Map<number, string>()),
    [doc],
  );

  // Scroll to the requested anchor once the document is rendered, and briefly highlight it.
  useEffect(() => {
    const container = scrollRef.current;
    if (!doc || !container) return;

    if (!current.anchor) {
      container.scrollTop = 0;
      return;
    }

    const targetAnchor = current.anchor;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const raf = requestAnimationFrame(() => {
      const headings = container.querySelectorAll<HTMLElement>("h2[id], h3[id]");
      let target: HTMLElement | null = null;
      for (const el of headings) {
        if (el.id === targetAnchor) {
          target = el;
          break;
        }
      }
      if (!target) return;
      const reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
      target.scrollIntoView({ behavior: reduced ? "auto" : "smooth", block: "start" });
      setHighlightedAnchor(targetAnchor);
      timer = setTimeout(() => {
        setHighlightedAnchor((prev) => (prev === targetAnchor ? null : prev));
      }, 1600);
    });

    return () => {
      cancelAnimationFrame(raf);
      if (timer !== undefined) clearTimeout(timer);
    };
  }, [doc, current.anchor, navTick]);

  const components = useMemo<Components>(() => {
    const resolveHeadingId = (line: number | undefined, children: ReactNode): string => {
      if (line !== undefined) {
        const exact = headingAnchorByLine.get(line);
        if (exact) return exact;
      }
      const fallback = githubSlug(extractText(children));
      if (doc) {
        const match = doc.sections.find((s) => s.anchor === fallback);
        if (match) return match.anchor;
      }
      return fallback;
    };

    return {
      h1: ({ children }) => {
        // The modal header already shows `doc.title`; avoid repeating the top H1.
        if (doc && extractText(children).trim().toLowerCase() === doc.title.trim().toLowerCase()) {
          return null;
        }
        return (
          <h1 style={{ fontSize: 19, fontWeight: 600, margin: "0 0 12px", color: "var(--fg)", letterSpacing: "-0.015em" }}>
            {children}
          </h1>
        );
      },
      h2: ({ node, children }) => {
        const id = resolveHeadingId(node?.position?.start?.line, children);
        return (
          <h2
            id={id}
            style={{
              fontSize: 16,
              fontWeight: 600,
              margin: "20px 0 8px",
              paddingBottom: 4,
              borderBottom: "1px solid var(--line)",
              color: "var(--fg)",
              scrollMarginTop: 12,
              ...(current.anchor === id && highlightedAnchor === id ? HIGHLIGHT_STYLE : undefined),
            }}
          >
            {children}
          </h2>
        );
      },
      h3: ({ node, children }) => {
        const id = resolveHeadingId(node?.position?.start?.line, children);
        return (
          <h3
            id={id}
            style={{
              fontSize: 14,
              fontWeight: 600,
              margin: "16px 0 6px",
              color: "var(--fg)",
              scrollMarginTop: 12,
              ...(current.anchor === id && highlightedAnchor === id ? HIGHLIGHT_STYLE : undefined),
            }}
          >
            {children}
          </h3>
        );
      },
      p: ({ children }) => (
        <p style={{ margin: "0 0 10px", color: "var(--fg)", fontSize: 13.5, lineHeight: 1.6 }}>
          {children}
        </p>
      ),
      a: ({ href, children }) => {
        if (href) {
          const internal = parseDocHref(href, current.slug, docsIndex);
          if (internal) {
            return (
              <a
                href={href}
                onClick={(e) => {
                  e.preventDefault();
                  navigate(internal);
                }}
              >
                {children}
              </a>
            );
          }
          if (/^https?:\/\//i.test(href)) {
            return (
              <a href={href} target="_blank" rel="noreferrer noopener">
                {children}
              </a>
            );
          }
        }
        return <span>{children}</span>;
      },
      img: ({ alt, src }) => (
        <span style={{ color: "var(--fg-dim)" }} title={typeof src === "string" ? src : undefined}>
          [image not loaded{alt ? `: ${alt}` : ""}]
        </span>
      ),
    };
  }, [current.anchor, current.slug, doc, docsIndex, headingAnchorByLine, highlightedAnchor, navigate]);

  const title = doc?.title ?? docsIndex.get(current.slug)?.title ?? current.slug;

  return (
    <ModalShell
      label={`Guide: ${title}`}
      onClose={onClose}
      closeOnBackdrop
      style={{
        width: "min(860px, 94vw)",
        maxWidth: "94vw",
        maxHeight: "88vh",
        display: "flex",
        flexDirection: "column",
        padding: 0,
        overflow: "hidden",
      }}
    >
      <div
        data-testid="doc-viewer-modal"
        style={{ display: "flex", flexDirection: "column", flex: 1, minHeight: 0, overflow: "hidden" }}
      >
        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: 10,
            flexWrap: "wrap",
            padding: "12px 18px",
            borderBottom: "1px solid var(--line)",
            background: "var(--surface-2)",
            flexShrink: 0,
          }}
        >
          {history.length > 0 && (
            <button
              type="button"
              className="btn ghost sm"
              onClick={goBack}
              aria-label="Back"
              data-testid="doc-viewer-back"
            >
              <ArrowLeft size={14} /> Back
            </button>
          )}
          <BookOpen size={16} aria-hidden="true" style={{ color: "var(--accent-text)", flexShrink: 0 }} />
          <h3
            data-testid="doc-viewer-title"
            style={{
              margin: 0,
              fontSize: 15,
              fontWeight: 600,
              color: "var(--fg)",
              flex: "1 1 160px",
              minWidth: 0,
              overflow: "hidden",
              textOverflow: "ellipsis",
              whiteSpace: "nowrap",
            }}
          >
            {title}
          </h3>
          {doc && doc.sections.length > 0 && (
            <select
              className="select"
              aria-label="Jump to section"
              data-testid="doc-viewer-section-select"
              value={current.anchor && doc.sections.some((s) => s.anchor === current.anchor) ? current.anchor : ""}
              onChange={(e) => {
                const nextAnchor = e.target.value || undefined;
                setNav((s) => ({
                  ...s,
                  current: { ...s.current, anchor: nextAnchor },
                  tick: s.tick + 1,
                }));
              }}
              style={{ maxWidth: 260, minWidth: 140, fontSize: 12 }}
            >
              <option value="">Top of page</option>
              {doc.sections.map((s) => (
                <option key={s.anchor} value={s.anchor}>
                  {s.level >= 3 ? `  ↳ ${s.heading}` : s.heading}
                </option>
              ))}
            </select>
          )}
          <button
            type="button"
            className="icon-btn"
            onClick={onClose}
            aria-label="Close guide"
            title="Close"
          >
            <X size={16} />
          </button>
        </div>

        <div
          ref={scrollRef}
          data-testid="doc-viewer-body"
          style={{
            flex: 1,
            minHeight: 160,
            overflowY: "auto",
            padding: "18px 22px",
            color: "var(--fg)",
            fontSize: 13.5,
            lineHeight: 1.6,
          }}
        >
          {isLoading ? (
            <div style={{ color: "var(--fg-mute)", fontSize: 13 }}>Loading guide…</div>
          ) : error ? (
            <div style={{ color: "var(--bad)", fontSize: 13 }}>
              {apiErrorDetail(error, "Could not load this guide.")}
            </div>
          ) : doc ? (
            <div className="chat-md">
              <Markdown remarkPlugins={[remarkGfm]} components={components}>
                {doc.markdown}
              </Markdown>
            </div>
          ) : null}
        </div>

        <div
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            gap: 10,
            padding: "10px 18px",
            borderTop: "1px solid var(--line)",
            background: "var(--surface-2)",
            flexShrink: 0,
          }}
        >
          <span className="mono" style={{ fontSize: 11.5, color: "var(--fg-dim)" }}>
            docs/{current.slug}.md{current.anchor ? `#${current.anchor}` : ""}
          </span>
          <button type="button" className="btn sm" onClick={onClose}>
            Close
          </button>
        </div>
      </div>
    </ModalShell>
  );
}
