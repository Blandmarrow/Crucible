import { memo, useMemo } from "react";
import Markdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { BookOpen } from "lucide-react";
import type { RefsCeiling } from "../../api/chats";
import { parseDocHref, useUserDocsIndex, type UserDocSection, type UserDocSummary } from "../../api/docs";
import type { Finding } from "../../api/health";
import { SEVERITY_CLASS } from "../health/severity";
import { useChatRefs } from "./chatRefIndex";
import { FilterRefChip, ImageRefChip } from "./chatRefs";

/** `[[finding:id]]` in a reply, as `backend/services/chat_runner/state.py::FINDING_REF_RE`. */
const FINDING_REF = /\[\[finding:([a-z0-9_]+)\]\]/g;
const FINDING_HREF = "#crucible-finding-";
/** `[[image:N]]` and `[[filter:N]]`: numbers a tool gave (docs/dev/analyst/refs.md). */
const NUMBER_REF = /\[\[(image|filter):(\d{1,7})\]\]/g;
const IMAGE_HREF = "#crucible-image-";
const FILTER_HREF = "#crucible-filter-";
/** `[[doc:slug]]` or `[[doc:slug#anchor]]`: built-in Crucible user guides. */
const DOC_REF = /\[\[doc:([a-z0-9-]+(?:\.md)?)(?:#([a-z0-9-]+))?\]\]/gi;
const DOC_HREF = "#crucible-doc-";

/** Linear-time transform of text outside CommonMark inline code spans. */
function replaceOutsideInlineCode(text: string, transform: (plain: string) => string): string {
  if (!text.includes("`")) return transform(text);

  const runs: Array<{ start: number; len: number }> = [];
  const byLen = new Map<number, number[]>();
  let i = 0;
  while (i < text.length) {
    if (text.charCodeAt(i) !== 96 /* ` */) {
      i += 1;
      continue;
    }
    const start = i;
    while (i < text.length && text.charCodeAt(i) === 96) i += 1;
    const len = i - start;
    const idx = runs.length;
    runs.push({ start, len });
    const list = byLen.get(len);
    if (list) list.push(idx);
    else byLen.set(len, [idx]);
  }

  const cursor = new Map<number, number>();
  const out: string[] = [];
  let pos = 0;
  let r = 0;
  while (r < runs.length) {
    const open = runs[r];
    const list = byLen.get(open.len)!;
    let c = cursor.get(open.len) ?? 0;
    while (c < list.length && list[c] <= r) c += 1;
    cursor.set(open.len, c);
    if (c < list.length) {
      const closeIdx = list[c];
      const close = runs[closeIdx];
      if (open.start > pos) out.push(transform(text.slice(pos, open.start)));
      const spanEnd = close.start + close.len;
      out.push(text.slice(open.start, spanEnd));
      pos = spanEnd;
      cursor.set(open.len, c + 1);
      r = closeIdx + 1;
    } else {
      // Unclosed backtick run: CommonMark treats it as literal text.
      r += 1;
    }
  }
  if (pos < text.length) out.push(transform(text.slice(pos)));
  return out.join("");
}

/** Apply `transform` only outside fenced code blocks (` ``` ` / `~~~`) and CommonMark
 *  inline code spans, in linear time. */
function replaceOutsideCode(markdown: string, transform: (plain: string) => string): string {
  const out: string[] = [];
  const plainBuf: string[] = [];
  let fenceChar = "";
  let fenceLen = 0;

  const flushPlain = () => {
    if (plainBuf.length === 0) return;
    out.push(replaceOutsideInlineCode(plainBuf.join(""), transform));
    plainBuf.length = 0;
  };

  let i = 0;
  while (i < markdown.length) {
    const nl = markdown.indexOf("\n", i);
    const lineEnd = nl === -1 ? markdown.length : nl + 1;
    const rawLine = markdown.slice(i, lineEnd);
    const line = rawLine.replace(/\r?\n$/, "");
    i = lineEnd;

    if (fenceChar) {
      out.push(rawLine);
      const closeMatch = /^ {0,3}(`{3,}|~{3,})[ \t]*$/.exec(line);
      if (closeMatch && closeMatch[1][0] === fenceChar && closeMatch[1].length >= fenceLen) {
        fenceChar = "";
        fenceLen = 0;
      }
      continue;
    }

    const openMatch = /^ {0,3}(`{3,}|~{3,})(.*)$/.exec(line);
    if (openMatch && (openMatch[1][0] === "~" || !openMatch[2].includes("`"))) {
      flushPlain();
      fenceChar = openMatch[1][0];
      fenceLen = openMatch[1].length;
      out.push(rawLine);
      continue;
    }

    // Inline code spans cannot cross blank lines (paragraph boundaries) in CommonMark.
    if (/^[ \t]*$/.test(line)) {
      flushPlain();
      out.push(rawLine);
      continue;
    }

    plainBuf.push(rawLine);
  }

  flushPlain();
  return out.join("");
}

function isRelativeMdHref(href: string): boolean {
  if (href.startsWith("#") || href.startsWith("//") || /^[a-z][a-z0-9+.-]*:/i.test(href)) {
    return false;
  }
  const hash = href.indexOf("#");
  const rawPath = hash >= 0 ? href.slice(0, hash) : href;
  return rawPath.toLowerCase().endsWith(".md");
}

function resolveDocRef(
  docsIndex: Map<string, UserDocSummary>,
  slug: string,
  anchor?: string,
): { doc: UserDocSummary; section?: UserDocSection } | null {
  const doc = docsIndex.get(slug);
  if (!doc) return null;
  if (!anchor) return { doc };
  const section = doc.sections.find((s) => s.anchor === anchor);
  return section ? { doc, section } : null;
}

/** A reply's text as markdown. Raw HTML is never rendered (react-markdown escapes it
 *  unless a raw plugin is added, and none is), and an image is never loaded: a reply
 *  can quote captions, which are untrusted, and an image URL is a way to send data
 *  out. A `[[finding:id]]` naming a known finding becomes a chip built from
 *  Crucible's own data; an unknown id stays plain text, so the model cannot invent
 *  one. `[[image:N]]` and `[[filter:N]]` work the same way, against the numbers the
 *  chat gave out (`ChatRefsProvider`), bounded by `refsCeiling` (the highest number
 *  issued when this reply finished) so a made-up number never binds retroactively
 *  once a later turn issues it. `[[doc:slug]]` and `[[doc:slug#anchor]]` become
 *  clickable guide chips only when they match the indexed `docs/*.md` allowlist.
 *  See docs/dev/analyst/chat-ui.md § Rendering a reply. */
function ChatMarkdown({ text, findings, refsCeiling }: {
  text: string;
  findings: Map<string, Finding>;
  refsCeiling?: RefsCeiling | null;
}) {
  const refs = useChatRefs();
  const docsIndex = useUserDocsIndex();
  const source = useMemo(
    () => replaceOutsideCode(text, (plain) => plain
      .replace(FINDING_REF, (whole, id: string) => (findings.has(id) ? `[${id}](${FINDING_HREF}${id})` : whole))
      .replace(NUMBER_REF, (whole, kind: string, n: string) => {
        const num = +n;
        const isImg = kind === "image";
        const allowed = refsCeiling == null || num <= (isImg ? refsCeiling.image : refsCeiling.filter);
        const known = allowed && (isImg ? refs?.images.has(num) : refs?.filters.has(num));
        return known ? `[${kind} ${n}](${isImg ? IMAGE_HREF : FILTER_HREF}${n})` : whole;
      })
      .replace(DOC_REF, (whole, rawSlug: string, rawAnchor: string | undefined) => {
        const slug = rawSlug.toLowerCase().replace(/\.md$/, "");
        const anchor = rawAnchor?.toLowerCase();
        const hit = resolveDocRef(docsIndex, slug, anchor);
        if (!hit) return whole;
        const key = anchor ? `${slug}/${anchor}` : slug;
        return `[${slug}](${DOC_HREF}${key})`;
      })),
    [text, findings, refs, refsCeiling, docsIndex],
  );

  const components = useMemo<Components>(() => ({
    a: ({ href, children }) => {
      if (href?.startsWith(FINDING_HREF)) {
        const f = findings.get(href.slice(FINDING_HREF.length));
        if (f) return <FindingChip finding={f} />;
        return <>{children}</>;
      }
      if (href?.startsWith(IMAGE_HREF)) {
        const num = +href.slice(IMAGE_HREF.length);
        const allowed = refsCeiling == null || num <= refsCeiling.image;
        const image = allowed ? refs?.images.get(num) : undefined;
        return image && refs ? <ImageRefChip image={image} datasetId={refs.datasetId} /> : <>{children}</>;
      }
      if (href?.startsWith(FILTER_HREF)) {
        const num = +href.slice(FILTER_HREF.length);
        const allowed = refsCeiling == null || num <= refsCeiling.filter;
        const filter = allowed ? refs?.filters.get(num) : undefined;
        return filter && refs ? <FilterRefChip filter={filter} datasetId={refs.datasetId} /> : <>{children}</>;
      }
      if (href?.startsWith(DOC_HREF)) {
        const rest = href.slice(DOC_HREF.length);
        const slash = rest.indexOf("/");
        const slug = slash >= 0 ? rest.slice(0, slash) : rest;
        const anchor = slash >= 0 ? rest.slice(slash + 1) : undefined;
        const hit = resolveDocRef(docsIndex, slug, anchor);
        if (hit) return <DocRefChip doc={hit.doc} section={hit.section} onOpen={refs?.onOpenDoc} />;
        return <>{children}</>;
      }
      if (href) {
        const target = parseDocHref(href, docsIndex);
        if (target && refs?.onOpenDoc) {
          return (
            <a
              href={`#doc-${target.slug}${target.anchor ? `-${target.anchor}` : ""}`}
              onClick={(e) => {
                e.preventDefault();
                refs.onOpenDoc?.(target.slug, target.anchor);
              }}
            >
              {children}
            </a>
          );
        }
        if (isRelativeMdHref(href)) {
          return <span>{children}</span>;
        }
      }
      return <a href={href} target="_blank" rel="noreferrer noopener">{children}</a>;
    },
    img: ({ alt, src }) => (
      <span style={{ color: "var(--fg-dim)" }} title={typeof src === "string" ? src : undefined}>
        [image not loaded{alt ? `: ${alt}` : ""}]
      </span>
    ),
  }), [findings, refs, refsCeiling, docsIndex]);

  return (
    <div className="chat-md">
      <Markdown remarkPlugins={[remarkGfm]} components={components}>{source}</Markdown>
    </div>
  );
}

export default memo(ChatMarkdown);

function FindingChip({ finding: f }: { finding: Finding }) {
  return (
    <span
      className={`badge dot ${SEVERITY_CLASS[f.severity]}`}
      data-testid={`finding-ref-${f.id}`}
      title={`${f.title}: ${f.count.toLocaleString()} of ${f.total.toLocaleString()}`}
      style={{ verticalAlign: "baseline" }}
    >
      {f.title} · {f.count.toLocaleString()}
    </span>
  );
}

function DocRefChip({
  doc,
  section,
  onOpen,
}: {
  doc: UserDocSummary;
  section?: UserDocSection;
  onOpen?: (slug: string, anchor?: string) => void;
}) {
  const label = section ? `${doc.title} · ${section.heading}` : doc.title;
  return (
    <button
      type="button"
      className="badge chat-ref"
      data-testid={section ? `doc-ref-${doc.slug}--${section.anchor}` : `doc-ref-${doc.slug}`}
      title={`Open guide: ${label}`}
      onClick={() => onOpen?.(doc.slug, section?.anchor)}
    >
      <BookOpen size={12} aria-hidden="true" style={{ color: "var(--accent-text)", flexShrink: 0 }} />
      {label}
    </button>
  );
}
