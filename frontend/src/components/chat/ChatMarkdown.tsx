import { memo, useMemo } from "react";
import Markdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { BookOpen } from "lucide-react";
import type { RefsCeiling } from "../../api/chats";
import { useUserDocsIndex, type UserDocSection, type UserDocSummary } from "../../api/docs";
import type { Finding } from "../../api/health";
import { SEVERITY_CLASS } from "../health/severity";
import { useChatRefs } from "./chatRefIndex";
import { FilterRefChip, ImageRefChip } from "./chatRefs";

/** `[[finding:id]]` in a reply, as `backend/services/chat_runner.py::FINDING_REF_RE`. */
const FINDING_REF = /\[\[finding:([a-z0-9_]+)\]\]/g;
const FINDING_HREF = "#crucible-finding-";
/** `[[image:N]]` and `[[filter:N]]`: numbers a tool gave (docs/dev/analyst/refs.md). */
const NUMBER_REF = /\[\[(image|filter):(\d{1,7})\]\]/g;
const IMAGE_HREF = "#crucible-image-";
const FILTER_HREF = "#crucible-filter-";
/** `[[doc:slug]]` or `[[doc:slug#anchor]]`: built-in Crucible user guides. */
const DOC_REF = /\[\[doc:([a-z0-9-]+)(?:#([a-z0-9-]+))?\]\]/g;
const DOC_HREF = "#crucible-doc-";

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
    () => text
      .replace(FINDING_REF, (whole, id: string) => (findings.has(id) ? `[${id}](${FINDING_HREF}${id})` : whole))
      .replace(NUMBER_REF, (whole, kind: string, n: string) => {
        const num = +n;
        const isImg = kind === "image";
        const allowed = refsCeiling == null || num <= (isImg ? refsCeiling.image : refsCeiling.filter);
        const known = allowed && (isImg ? refs?.images.has(num) : refs?.filters.has(num));
        return known ? `[${kind} ${n}](${isImg ? IMAGE_HREF : FILTER_HREF}${n})` : whole;
      })
      .replace(DOC_REF, (whole, slug: string, anchor: string | undefined) => {
        const hit = resolveDocRef(docsIndex, slug, anchor);
        if (!hit) return whole;
        const key = anchor ? `${slug}/${anchor}` : slug;
        return `[${slug}](${DOC_HREF}${key})`;
      }),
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
