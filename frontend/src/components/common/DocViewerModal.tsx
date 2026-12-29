import { isValidElement, useCallback, useEffect, useId, useMemo, useRef, useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import Markdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { ArrowLeft, BookOpen, PanelLeft, Search, X } from "lucide-react";
import ModalShell from "./ModalShell";
import {
  docsApi,
  parseDocHref,
  userDocKey,
  userDocsSearchKey,
  useUserDocsList,
  type DocViewerTarget,
  type UserDocSection,
} from "../../api/docs";
import { groupUserDocs } from "../../constants/docsCatalog";
import { useDebouncedValue } from "../../hooks/useDebouncedValue";
import { apiErrorDetail } from "../../utils/apiError";

export type { DocViewerTarget };

interface Props {
  initial: DocViewerTarget;
  onClose: () => void;
}

const NARROW_VIEWPORT_PX = 720;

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

interface NavState {
  current: DocViewerTarget;
  history: DocViewerTarget[];
  tick: number;
}

/** App-wide in-app documentation browser for Crucible's built-in guides (`docs/*.md`),
 *  opened from TopBar, `? Guide` popovers, and `[[doc:slug#anchor]]` chips in Analyst replies.
 *  Uses `ModalShell` (`closeOnBackdrop`) and safe `react-markdown` + `remark-gfm`
 *  (no `rehype-raw`, no remote images). */
export default function DocViewerModal({ initial, onClose }: Props) {
  const [nav, setNav] = useState<NavState>(() => ({ current: initial, history: [], tick: 0 }));
  const { current, history, tick: navTick } = nav;
  const [sidebarOpen, setSidebarOpen] = useState(
    () => typeof window === "undefined" || window.innerWidth >= NARROW_VIEWPORT_PX,
  );
  const [searchText, setSearchText] = useState("");
  const trimmedSearch = searchText.trim();
  const debouncedSearch = useDebouncedValue(trimmedSearch, 180);

  const sidebarId = useId();
  const scrollRef = useRef<HTMLDivElement>(null);
  const activeNavRef = useRef<HTMLButtonElement>(null);
  const searchInputRef = useRef<HTMLInputElement>(null);

  const { docsIndex, isLoading: docsListLoading, error: docsListError } = useUserDocsList();
  const navGroups = useMemo(() => groupUserDocs(docsIndex), [docsIndex]);

  const { data: doc, isLoading, error } = useQuery({
    queryKey: userDocKey(current.slug),
    queryFn: () => docsApi.get(current.slug),
    staleTime: 5 * 60_000,
  });

  const searchQuery = useQuery({
    queryKey: userDocsSearchKey(debouncedSearch),
    queryFn: () => docsApi.search(debouncedSearch, 15),
    enabled: debouncedSearch.length > 0,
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

  const navigateFromSidebar = useCallback(
    (next: DocViewerTarget) => {
      navigate(next);
      if (typeof window !== "undefined" && window.innerWidth < NARROW_VIEWPORT_PX) {
        setSidebarOpen(false);
        // Move focus into the reading pane immediately so unmounting the sidebar button
        // never drops focus to <body> while an uncached doc is loading or if it errors.
        scrollRef.current?.focus({ preventScroll: true });
      }
    },
    [navigate],
  );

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

  // Keep the active guide visible in the sidebar list when opening or switching guides.
  useEffect(() => {
    if (!sidebarOpen || trimmedSearch.length > 0) return;
    activeNavRef.current?.scrollIntoView({ block: "nearest" });
  }, [sidebarOpen, trimmedSearch, current.slug, navGroups.length]);

  // Scroll to the requested anchor once the document is rendered, and briefly highlight it.
  useEffect(() => {
    const container = scrollRef.current;
    if (!doc || !container) return;

    const dialog = container.closest('[role="dialog"]');
    const focusFellOut = () => {
      const active = document.activeElement;
      return !active || active === document.body || (dialog !== null && !dialog.contains(active));
    };

    for (const el of container.querySelectorAll<HTMLElement>(".doc-heading-highlight")) {
      el.classList.remove("doc-heading-highlight");
    }

    if (!current.anchor) {
      container.scrollTop = 0;
      if (navTick > 0 && focusFellOut()) {
        container.focus({ preventScroll: true });
      }
      return;
    }

    const targetAnchor = current.anchor;
    let highlighted: HTMLElement | null = null;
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
      if (!target) {
        container.scrollTop = 0;
        if (navTick > 0 && focusFellOut()) {
          container.focus({ preventScroll: true });
        }
        return;
      }
      const reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
      target.scrollIntoView({ behavior: reduced ? "auto" : "smooth", block: "start" });
      target.classList.add("doc-heading-highlight");
      highlighted = target;
      if (navTick > 0 && focusFellOut()) {
        target.focus({ preventScroll: true });
      }
      timer = setTimeout(() => {
        target.classList.remove("doc-heading-highlight");
        if (highlighted === target) highlighted = null;
      }, 1600);
    });

    return () => {
      cancelAnimationFrame(raf);
      if (timer !== undefined) clearTimeout(timer);
      highlighted?.classList.remove("doc-heading-highlight");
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
            tabIndex={-1}
            style={{
              fontSize: 16,
              fontWeight: 600,
              margin: "20px 0 8px",
              paddingBottom: 4,
              borderBottom: "1px solid var(--line)",
              color: "var(--fg)",
              scrollMarginTop: 12,
              outline: "none",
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
            tabIndex={-1}
            style={{
              fontSize: 14,
              fontWeight: 600,
              margin: "16px 0 6px",
              color: "var(--fg)",
              scrollMarginTop: 12,
              outline: "none",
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
          const internal = parseDocHref(href, docsIndex, current.slug);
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
  }, [current.slug, doc, docsIndex, headingAnchorByLine, navigate]);

  const title = doc?.title ?? docsIndex.get(current.slug)?.title ?? current.slug;
  const searchPending = trimmedSearch.length > 0 && (debouncedSearch !== trimmedSearch || searchQuery.isFetching);
  const searchHits = trimmedSearch.length > 0 && debouncedSearch.length > 0 ? searchQuery.data?.hits ?? [] : [];

  return (
    <ModalShell
      label={`Guide: ${title}`}
      onClose={onClose}
      closeOnBackdrop
      style={{
        width: "min(1100px, 94vw)",
        maxWidth: "94vw",
        height: "min(820px, 88vh)",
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
          <button
            type="button"
            className="icon-btn"
            onClick={() => setSidebarOpen((v) => !v)}
            aria-label={sidebarOpen ? "Hide guides list" : "Show guides list"}
            aria-expanded={sidebarOpen}
            aria-controls={sidebarId}
            title={sidebarOpen ? "Hide guides list" : "Show guides list"}
            data-testid="doc-viewer-sidebar-toggle"
            style={{ color: sidebarOpen ? "var(--accent-text)" : undefined }}
          >
            <PanelLeft size={16} />
          </button>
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

        <div style={{ display: "flex", flex: 1, minHeight: 0, overflow: "hidden" }}>
          {sidebarOpen && (
            <aside
              id={sidebarId}
              aria-label="Documentation guides"
              data-testid="doc-viewer-sidebar"
              style={{
                width: 264,
                maxWidth: "42vw",
                flexShrink: 0,
                display: "flex",
                flexDirection: "column",
                minHeight: 0,
                borderRight: "1px solid var(--line)",
                background: "var(--surface-2)",
              }}
            >
              <div style={{ padding: "10px 10px 8px", borderBottom: "1px solid var(--line)", flexShrink: 0 }}>
                <div style={{ position: "relative", display: "flex", alignItems: "center" }}>
                  <Search
                    size={14}
                    aria-hidden="true"
                    style={{
                      position: "absolute",
                      left: 9,
                      color: "var(--fg-dim)",
                      pointerEvents: "none",
                    }}
                  />
                  <input
                    ref={searchInputRef}
                    type="text"
                    className="input"
                    maxLength={200}
                    value={searchText}
                    onChange={(e) => setSearchText(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Escape" && searchText.length > 0) {
                        e.preventDefault();
                        e.stopPropagation();
                        setSearchText("");
                      }
                    }}
                    placeholder="Search docs…"
                    aria-label="Search documentation"
                    data-testid="doc-viewer-search"
                    style={{
                      width: "100%",
                      fontSize: 12.5,
                      height: 30,
                      paddingLeft: 28,
                      paddingRight: searchText ? 26 : 10,
                    }}
                  />
                  {searchText && (
                    <button
                      type="button"
                      className="icon-btn"
                      aria-label="Clear search"
                      title="Clear search"
                      onClick={() => {
                        setSearchText("");
                        searchInputRef.current?.focus();
                      }}
                      style={{
                        position: "absolute",
                        right: 3,
                        width: 22,
                        height: 22,
                      }}
                    >
                      <X size={13} />
                    </button>
                  )}
                </div>
              </div>

              <div style={{ flex: 1, minHeight: 0, overflowY: "auto", padding: "8px 8px 14px" }}>
                {trimmedSearch.length > 0 ? (
                  <div data-testid="doc-viewer-search-results" style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                    {searchQuery.error ? (
                      <div style={{ padding: "8px 6px", fontSize: 12, color: "var(--bad)" }}>
                        {apiErrorDetail(searchQuery.error, "Could not search documentation.")}
                      </div>
                    ) : searchHits.length > 0 ? (
                      searchHits.map((hit) => {
                        const isActive =
                          hit.slug === current.slug && (hit.anchor ?? undefined) === current.anchor;
                        const hitLabel = hit.anchor ? `${hit.title} · ${hit.heading}` : hit.title;
                        return (
                          <button
                            key={`${hit.slug}#${hit.anchor ?? ""}`}
                            type="button"
                            className={isActive ? "doc-search-hit active focus-inset" : "doc-search-hit focus-inset"}
                            aria-current={isActive ? "page" : undefined}
                            onClick={() =>
                              navigateFromSidebar({
                                slug: hit.slug,
                                anchor: hit.anchor ?? undefined,
                              })
                            }
                          >
                            <span className="doc-search-hit-title">{hitLabel}</span>
                            {hit.excerpt && <span className="doc-search-hit-excerpt">{hit.excerpt}</span>}
                          </button>
                        );
                      })
                    ) : searchPending ? (
                      <div style={{ padding: "8px 6px", fontSize: 12, color: "var(--fg-mute)" }}>
                        Searching…
                      </div>
                    ) : (
                      <div style={{ padding: "8px 6px", fontSize: 12, color: "var(--fg-mute)" }}>
                        No guides matched “{debouncedSearch}”.
                      </div>
                    )}
                  </div>
                ) : navGroups.length > 0 ? (
                  <nav aria-label="Guide topics" style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                    {navGroups.map((group) => (
                      <div key={group.id}>
                        <div className="doc-nav-group">{group.label}</div>
                        <div style={{ display: "flex", flexDirection: "column", gap: 1 }}>
                          {group.docs.map((item) => {
                            const isActive = item.slug === current.slug;
                            return (
                              <button
                                key={item.slug}
                                ref={isActive ? activeNavRef : undefined}
                                type="button"
                                className={isActive ? "doc-nav-item active focus-inset" : "doc-nav-item focus-inset"}
                                aria-current={isActive ? "page" : undefined}
                                data-testid={`doc-viewer-nav-${item.slug}`}
                                onClick={() => navigateFromSidebar({ slug: item.slug })}
                              >
                                {item.title}
                              </button>
                            );
                          })}
                        </div>
                      </div>
                    ))}
                  </nav>
                ) : docsListError ? (
                  <div style={{ padding: "8px 6px", fontSize: 12, color: "var(--bad)" }}>
                    {apiErrorDetail(docsListError, "Could not load guides.")}
                  </div>
                ) : docsListLoading ? (
                  <div style={{ padding: "8px 6px", fontSize: 12, color: "var(--fg-mute)" }}>
                    Loading guides…
                  </div>
                ) : (
                  <div style={{ padding: "8px 6px", fontSize: 12, color: "var(--fg-mute)" }}>
                    No guides available.
                  </div>
                )}
              </div>
            </aside>
          )}

          <div
            ref={scrollRef}
            tabIndex={-1}
            data-testid="doc-viewer-body"
            style={{
              flex: 1,
              minWidth: 0,
              minHeight: 160,
              overflowY: "auto",
              padding: "18px 24px",
              color: "var(--fg)",
              fontSize: 13.5,
              lineHeight: 1.6,
              outline: "none",
            }}
          >
            {doc ? (
              <div className="chat-md doc-viewer-md">
                <Markdown remarkPlugins={[remarkGfm]} components={components}>
                  {doc.markdown}
                </Markdown>
              </div>
            ) : isLoading ? (
              <div style={{ color: "var(--fg-mute)", fontSize: 13 }}>Loading guide…</div>
            ) : error ? (
              <div style={{ color: "var(--bad)", fontSize: 13 }}>
                {apiErrorDetail(error, "Could not load this guide.")}
              </div>
            ) : null}
          </div>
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
