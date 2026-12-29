"""Read-only indexer and section reader for Crucible's user documentation (`docs/*.md`).

Strict containment & allowlist:
- Only direct top-level `docs/*.md` files are scanned; subdirectories (notably
  `docs/dev/`) and symlinks escaping `DOCS_DIR` are never read or exposed.
- Parsed sections are cached in memory keyed on `(resolved_dir, fingerprint)` where
  `fingerprint` is the sorted `(name, mtime_ns, size)` tuple of `docs/*.md`, so
  lookups take ~1–2 ms and pick up doc edits automatically in dev mode.
- Headings inside fenced code blocks (` ``` ` / `~~~`) are never parsed as sections.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from pathlib import Path

DOCS_DIR = Path(__file__).resolve().parent.parent.parent / "docs"

_SLUG_RE = re.compile(r"^[a-z0-9-]+$")
_FENCE_RE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_TOKEN_RE = re.compile(r"[a-z0-9]+")

# Inline Markdown stripping for heading display labels and GFM anchor generation.
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_MD_CODE_RE = re.compile(r"`([^`]*)`")
_MD_BOLD_STAR_RE = re.compile(r"\*\*([^*]+)\*\*")
_MD_BOLD_UNDER_RE = re.compile(r"__([^_]+)__")
_MD_ITALIC_STAR_RE = re.compile(r"\*([^*]+)\*")
_ANCHOR_STRIP_RE = re.compile(r"[^\w\s-]")

DEFAULT_SEARCH_LIMIT = 6
DEFAULT_READ_MAX_CHARS = 4_500
FULL_DOC_AUTO_LIMIT = 3_500
EXCERPT_CHARS = 220


@dataclass(frozen=True)
class DocSection:
    doc_slug: str
    doc_title: str
    level: int
    heading: str
    anchor: str
    parent_anchor: str | None
    text: str       # Full section Markdown including its `##`/`###` heading line
    body_text: str  # Section body after the heading line


@dataclass(frozen=True)
class DocEntry:
    slug: str
    title: str
    intro: str
    markdown: str
    sections: tuple[DocSection, ...]
    sections_by_anchor: dict[str, DocSection]


@dataclass(frozen=True)
class DocsIndex:
    docs: dict[str, DocEntry]


@dataclass(frozen=True)
class DocSearchHit:
    doc_slug: str
    doc_title: str
    anchor: str | None
    heading: str
    ref: str
    excerpt: str
    score: float


@dataclass(frozen=True)
class DocReadResult:
    ok: bool
    doc_slug: str = ""
    doc_title: str = ""
    anchor: str | None = None
    heading: str | None = None
    ref: str = ""
    mode: str = ""  # "full" | "outline" | "section" | "error"
    page: int = 1
    total_pages: int = 1
    content: str = ""
    error: str | None = None
    suggestions: tuple[str, ...] = ()


_CACHE: tuple[Path, tuple[tuple[str, int, int], ...], DocsIndex] | None = None


def _strip_md_inline(text: str) -> str:
    s = _MD_LINK_RE.sub(r"\1", text)
    s = _MD_CODE_RE.sub(r"\1", s)
    s = _MD_BOLD_STAR_RE.sub(r"\1", s)
    s = _MD_BOLD_UNDER_RE.sub(r"\1", s)
    s = _MD_ITALIC_STAR_RE.sub(r"\1", s)
    return s.strip()


def _github_anchor(heading: str, seen: dict[str, int]) -> str:
    """GitHub-flavored Markdown heading anchor matching links across `docs/*.md`."""
    cleaned = _strip_md_inline(heading).lower()
    cleaned = _ANCHOR_STRIP_RE.sub("", cleaned)
    base = cleaned.replace(" ", "-")
    count = seen.get(base, 0)
    seen[base] = count + 1
    return base if count == 0 else f"{base}-{count}"


def _is_fence_close(line: str, fence_char: str, fence_len: int) -> bool:
    stripped = line.lstrip(" \t")
    if len(line) - len(stripped) > 3:
        return False
    stripped = stripped.rstrip(" \t")
    return len(stripped) >= fence_len and set(stripped) == {fence_char}


def _parse_doc(slug: str, markdown: str) -> DocEntry:
    lines = markdown.splitlines()
    title: str | None = None
    intro_lines: list[str] = []
    raw_sections: list[tuple[int, str, str, str | None, list[str]]] = []

    in_fence = False
    fence_char = ""
    fence_len = 0
    seen_anchors: dict[str, int] = {}
    current_h2_anchor: str | None = None

    for line in lines:
        if not in_fence:
            m_fence = _FENCE_RE.match(line)
            if m_fence:
                in_fence = True
                fence_char = m_fence.group(1)[0]
                fence_len = len(m_fence.group(1))
                if raw_sections:
                    raw_sections[-1][4].append(line)
                else:
                    intro_lines.append(line)
                continue
        else:
            if raw_sections:
                raw_sections[-1][4].append(line)
            else:
                intro_lines.append(line)
            if _is_fence_close(line, fence_char, fence_len):
                in_fence = False
                fence_char = ""
                fence_len = 0
            continue

        m_head = _HEADING_RE.match(line)
        if m_head:
            level = len(m_head.group(1))
            raw_heading = m_head.group(2)
            clean_heading = _strip_md_inline(raw_heading)
            if level == 1 and title is None and not raw_sections:
                title = clean_heading
                continue
            if level in (2, 3):
                anchor = _github_anchor(raw_heading, seen_anchors)
                if level == 2:
                    current_h2_anchor = anchor
                    parent_anchor = None
                else:
                    parent_anchor = current_h2_anchor
                raw_sections.append((level, clean_heading, anchor, parent_anchor, [line]))
                continue

        if raw_sections:
            raw_sections[-1][4].append(line)
        else:
            intro_lines.append(line)

    resolved_title = title or slug.replace("-", " ").title()
    intro = "\n".join(intro_lines).strip()

    sections: list[DocSection] = []
    by_anchor: dict[str, DocSection] = {}
    for level, heading, anchor, parent_anchor, sec_lines in raw_sections:
        full_text = "\n".join(sec_lines).strip()
        body_text = "\n".join(sec_lines[1:]).strip()
        sec = DocSection(
            doc_slug=slug,
            doc_title=resolved_title,
            level=level,
            heading=heading,
            anchor=anchor,
            parent_anchor=parent_anchor,
            text=full_text,
            body_text=body_text,
        )
        sections.append(sec)
        by_anchor[anchor] = sec

    return DocEntry(
        slug=slug,
        title=resolved_title,
        intro=intro,
        markdown=markdown,
        sections=tuple(sections),
        sections_by_anchor=by_anchor,
    )


def _scan_dir(docs_dir: Path) -> tuple[Path, list[tuple[str, Path, tuple[str, int, int]]]]:
    root = docs_dir.resolve()
    if not root.is_dir():
        return root, []
    found: list[tuple[str, Path, tuple[str, int, int]]] = []
    for p in sorted(root.glob("*.md"), key=lambda item: item.name.lower()):
        try:
            resolved = p.resolve()
        except OSError:
            continue
        if not resolved.is_relative_to(root) or resolved.parent != root or not resolved.is_file():
            continue
        slug = p.stem.lower()
        if not _SLUG_RE.fullmatch(slug):
            continue
        try:
            st = resolved.stat()
        except OSError:
            continue
        found.append((slug, resolved, (p.name, st.st_mtime_ns, st.st_size)))
    found.sort(key=lambda item: item[0])
    return root, found


def get_index(docs_dir: Path | None = None) -> DocsIndex:
    """Return the cached `DocsIndex` for direct top-level `docs/*.md` files."""
    global _CACHE
    target = docs_dir if docs_dir is not None else DOCS_DIR
    root, entries = _scan_dir(target)
    fingerprint = tuple(fp for _slug, _path, fp in entries)
    if _CACHE is not None and _CACHE[0] == root and _CACHE[1] == fingerprint:
        return _CACHE[2]

    docs: dict[str, DocEntry] = {}
    for slug, resolved, _fp in entries:
        try:
            content = resolved.read_text(encoding="utf-8")
        except OSError:
            continue
        docs[slug] = _parse_doc(slug, content)

    index = DocsIndex(docs=docs)
    _CACHE = (root, fingerprint, index)
    return index


def _terms(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


def _term_match_strength(term: str, words: list[str]) -> tuple[float, int]:
    """Return `(best_match_strength, count)` for `term` against `words`.
    Exact word match scores 1.0; prefix match (for terms >= 3 chars) scores 0.75."""
    best = 0.0
    count = 0
    allow_prefix = len(term) >= 3
    for w in words:
        if w == term:
            best = 1.0
            count += 1
        elif allow_prefix and w.startswith(term):
            if best < 0.75:
                best = 0.75
            count += 1
    return best, count


def _make_excerpt(text: str, terms: list[str], phrase: str, max_chars: int = EXCERPT_CHARS) -> str:
    flat = " ".join(text.split())
    if not flat:
        return ""
    if len(flat) <= max_chars:
        return flat
    lower = flat.lower()
    pos = -1
    if len(terms) >= 2 and phrase:
        pos = lower.find(phrase)
    if pos < 0:
        for term in terms:
            idx = lower.find(term)
            if idx >= 0 and (pos < 0 or idx < pos):
                pos = idx
    if pos < 0:
        return flat[: max_chars - 1].rstrip() + "…"
    half = max_chars // 3
    start = max(0, pos - half)
    if start > 0:
        space = flat.find(" ", start)
        if 0 < space < pos:
            start = space + 1
    end = start + max_chars
    if end >= len(flat):
        start = max(0, len(flat) - max_chars)
        snippet = flat[start:].lstrip()
        return ("…" + snippet) if start > 0 else snippet
    snippet = flat[start:end].rstrip()
    last_space = snippet.rfind(" ")
    if last_space > max_chars // 2:
        snippet = snippet[:last_space].rstrip()
    prefix = "…" if start > 0 else ""
    return f"{prefix}{snippet}…"


def search_docs(query: str, limit: int = DEFAULT_SEARCH_LIMIT, *, docs_dir: Path | None = None) -> list[DocSearchHit]:
    """Rank top-level user-doc sections for `query`."""
    raw_terms = _terms(query)
    if not raw_terms or limit <= 0:
        return []
    terms = list(dict.fromkeys(raw_terms))
    phrase = " ".join(raw_terms) if len(raw_terms) >= 2 else ""

    index = get_index(docs_dir)
    hits: list[DocSearchHit] = []

    for doc in index.docs.values():
        slug_title_words = _terms(f"{doc.slug.replace('-', ' ')} {doc.title}")
        slug_title_norm = " ".join(slug_title_words)

        candidates: list[tuple[str | None, str, str, str]] = [
            (None, doc.title, f"[[doc:{doc.slug}]]", doc.intro),
        ]
        for sec in doc.sections:
            candidates.append((sec.anchor, sec.heading, f"[[doc:{doc.slug}#{sec.anchor}]]", sec.body_text))

        for anchor, heading, ref, body_text in candidates:
            is_intro = anchor is None
            heading_words = _terms(f"{heading} {(anchor or '').replace('-', ' ')}") if not is_intro else []
            heading_norm = " ".join(heading_words)
            body_words = _terms(body_text)
            body_norm = " ".join(body_words)

            score = 0.0
            matched_terms = 0
            body_or_heading_hit = False

            for term in terms:
                st_strength, _st_count = _term_match_strength(term, slug_title_words)
                hd_strength, _hd_count = _term_match_strength(term, heading_words)
                bd_strength, bd_count = _term_match_strength(term, body_words)

                if st_strength or hd_strength or bd_strength:
                    matched_terms += 1
                if hd_strength or bd_strength:
                    body_or_heading_hit = True

                # Doc slug/title carries highest weight for doc-level matches, and gives
                # context to sections that also match in their own heading/body.
                if is_intro:
                    score += st_strength * 5.0
                elif hd_strength or bd_strength:
                    score += st_strength * 2.5
                score += hd_strength * 5.5
                if bd_strength:
                    score += bd_strength * 1.5 + min(bd_count, 5) * 0.25

            if matched_terms == 0:
                continue
            # Avoid surfacing unrelated sections of a doc solely because the doc title matched.
            if not is_intro and not body_or_heading_hit:
                continue

            if phrase:
                if phrase in heading_norm:
                    score += 8.0
                elif is_intro and phrase in slug_title_norm:
                    score += 7.0
                if phrase in body_norm:
                    score += 4.0

            if len(terms) >= 2:
                coverage = matched_terms / len(terms)
                score += coverage * 4.0
                if matched_terms == len(terms):
                    score += 3.0

            excerpt_source = body_text or doc.intro
            hits.append(
                DocSearchHit(
                    doc_slug=doc.slug,
                    doc_title=doc.title,
                    anchor=anchor,
                    heading=heading,
                    ref=ref,
                    excerpt=_make_excerpt(excerpt_source, terms, phrase),
                    score=score,
                )
            )

    hits.sort(key=lambda h: (-h.score, h.doc_slug, h.anchor or ""))
    return hits[:limit]


def _split_markdown_blocks(text: str) -> list[str]:
    """Split Markdown into paragraph/list/table/code blocks, never splitting a fenced code block."""
    blocks: list[str] = []
    cur: list[str] = []
    in_fence = False
    fence_char = ""
    fence_len = 0

    for line in text.splitlines():
        if not in_fence:
            m_fence = _FENCE_RE.match(line)
            if m_fence:
                in_fence = True
                fence_char = m_fence.group(1)[0]
                fence_len = len(m_fence.group(1))
                cur.append(line)
                continue
            if not line.strip():
                if cur:
                    blocks.append("\n".join(cur))
                    cur = []
                continue
            cur.append(line)
        else:
            cur.append(line)
            if _is_fence_close(line, fence_char, fence_len):
                in_fence = False
                fence_char = ""
                fence_len = 0

    if cur:
        blocks.append("\n".join(cur))
    return blocks


def _split_oversized_block(block: str, limit: int) -> list[str]:
    """Fallback splitter when a single block (e.g., a long bullet list or table) exceeds `limit`."""
    if len(block) <= limit:
        return [block]
    # Keep fenced code blocks atomic if possible; only split line-by-line if a single fence exceeds limit.
    chunks: list[str] = []
    cur: list[str] = []
    cur_len = 0
    for line in block.splitlines():
        if len(line) > limit:
            if cur:
                chunks.append("\n".join(cur))
                cur = []
                cur_len = 0
            start = 0
            while start < len(line):
                chunks.append(line[start : start + limit])
                start += limit
            continue
        added = len(line) + (1 if cur else 0)
        if cur and cur_len + added > limit:
            chunks.append("\n".join(cur))
            cur = [line]
            cur_len = len(line)
        else:
            cur.append(line)
            cur_len += added
    if cur:
        chunks.append("\n".join(cur))
    return chunks


def _paginate_markdown(text: str, max_chars: int, *, footer_reserve: int = 120) -> list[str]:
    """Pack Markdown blocks into pages, each <= `max_chars` (leaving room for a footer when multi-page)."""
    stripped = text.strip()
    if len(stripped) <= max_chars:
        return [stripped]

    page_limit = max(200, max_chars - footer_reserve)
    raw_blocks = _split_markdown_blocks(stripped)
    blocks: list[str] = []
    for b in raw_blocks:
        if len(b) <= page_limit:
            blocks.append(b)
        else:
            blocks.extend(_split_oversized_block(b, page_limit))

    pages: list[str] = []
    cur: list[str] = []
    cur_len = 0
    for b in blocks:
        sep = 2 if cur else 0
        if cur and cur_len + sep + len(b) > page_limit:
            pages.append("\n\n".join(cur))
            cur = [b]
            cur_len = len(b)
        else:
            cur.append(b)
            cur_len += sep + len(b)
    if cur:
        pages.append("\n\n".join(cur))
    return pages or [stripped[:page_limit]]


def _normalize_doc_slug(raw: str) -> str:
    s = raw.strip().lower()
    if s.startswith("./"):
        s = s[2:]
    if s.startswith("docs/"):
        s = s[5:]
    if s.endswith(".md"):
        s = s[:-3]
    return s.strip()


_OUTLINE_OMITTED = "- (additional sections omitted to fit size cap)"


def _format_outline(entry: DocEntry, max_chars: int) -> str:
    lines: list[str] = [f"# {entry.title}"]
    if entry.intro:
        intro_cap = max(120, min(1000, max_chars // 3))
        intro = entry.intro
        if len(intro) > intro_cap:
            intro = intro[: intro_cap - 1].rstrip() + "…"
        lines.append("")
        lines.append(intro)
    if entry.sections:
        header_line = f'Sections (call read_doc(doc="{entry.slug}", section="<anchor>")):'
        cur_len = len("\n".join(lines))
        if cur_len + 2 + len(header_line) <= max_chars:
            lines.append("")
            lines.append(header_line)
            cur_len += 2 + len(header_line)
            total = len(entry.sections)
            for idx, sec in enumerate(entry.sections):
                indent = "  " if sec.level == 3 else ""
                entry_line = f"{indent}- {sec.anchor} — {sec.heading} (~{len(sec.text):,} chars)"
                reserve = 0 if idx == total - 1 else (1 + len(_OUTLINE_OMITTED))
                if cur_len + 1 + len(entry_line) + reserve > max_chars:
                    if cur_len + 1 + len(_OUTLINE_OMITTED) <= max_chars:
                        lines.append(_OUTLINE_OMITTED)
                    break
                lines.append(entry_line)
                cur_len += 1 + len(entry_line)
    out = "\n".join(lines)
    if len(out) > max_chars:
        out = out[: max(0, max_chars - 1)].rstrip() + "…"
    return out


def _resolve_section(entry: DocEntry, raw_section: str) -> tuple[DocSection | None, str | None]:
    q = raw_section.strip().lstrip("#").strip()
    if not q:
        return None, f'Section name cannot be blank for doc "{entry.slug}".'
    q_lower = q.lower()

    # 1. Exact anchor match
    if q_lower in entry.sections_by_anchor:
        return entry.sections_by_anchor[q_lower], None

    # 2. Exact case-insensitive heading match
    exact_heading = [s for s in entry.sections if s.heading.casefold() == q.casefold()]
    if len(exact_heading) == 1:
        return exact_heading[0], None

    # 3. Unique substring match on anchor or heading
    sub_matches = [
        s for s in entry.sections
        if q_lower in s.anchor or q.casefold() in s.heading.casefold()
    ]
    if len(sub_matches) == 1:
        return sub_matches[0], None
    if len(sub_matches) > 1:
        opts = ", ".join(s.anchor for s in sub_matches[:8])
        return None, (
            f'Section {raw_section!r} is ambiguous in "{entry.slug}". '
            f"Matching section anchors: {opts}."
        )

    anchors = [s.anchor for s in entry.sections]
    close = difflib.get_close_matches(q_lower, anchors, n=4, cutoff=0.5)
    hint = f" Close anchors: {', '.join(close)}." if close else (
        f" Available anchors: {', '.join(anchors[:10])}." if anchors else " This doc has no subsections."
    )
    return None, f'No section {raw_section!r} in doc "{entry.slug}".{hint}'


def read_doc(
    doc: str,
    section: str | None = None,
    page: int = 1,
    max_chars: int = DEFAULT_READ_MAX_CHARS,
    *,
    docs_dir: Path | None = None,
) -> DocReadResult:
    """Read a doc (full if short, else outline) or a specific section with clean pagination."""
    index = get_index(docs_dir)
    slug = _normalize_doc_slug(doc)
    if not slug or not _SLUG_RE.fullmatch(slug) or slug not in index.docs:
        close = tuple(difflib.get_close_matches(slug, list(index.docs), n=4, cutoff=0.5))
        hint = f" Close matches: {', '.join(close)}." if close else " Call search_docs(query=...) to find doc slugs."
        return DocReadResult(
            ok=False,
            mode="error",
            error=f"Unknown documentation page {doc!r}.{hint}",
            suggestions=close,
        )

    entry = index.docs[slug]
    budget = max(400, int(max_chars))

    if section is None or not section.strip():
        if page != 1:
            return DocReadResult(
                ok=False,
                doc_slug=entry.slug,
                doc_title=entry.title,
                mode="error",
                error=f'Pagination requires a section; pass section="<anchor>" for "{entry.slug}".',
            )
        if len(entry.markdown) <= min(budget, FULL_DOC_AUTO_LIMIT):
            return DocReadResult(
                ok=True,
                doc_slug=entry.slug,
                doc_title=entry.title,
                ref=f"[[doc:{entry.slug}]]",
                mode="full",
                page=1,
                total_pages=1,
                content=entry.markdown.strip(),
            )
        return DocReadResult(
            ok=True,
            doc_slug=entry.slug,
            doc_title=entry.title,
            ref=f"[[doc:{entry.slug}]]",
            mode="outline",
            page=1,
            total_pages=1,
            content=_format_outline(entry, budget),
        )

    target, err = _resolve_section(entry, section)
    if target is None:
        return DocReadResult(
            ok=False,
            doc_slug=entry.slug,
            doc_title=entry.title,
            mode="error",
            error=err,
        )

    body = target.text
    if target.level == 2:
        children = [s for s in entry.sections if s.parent_anchor == target.anchor]
        if children:
            combined = "\n\n".join([target.text, *(c.text for c in children)])
            if len(combined) <= budget:
                body = combined
            else:
                child_lines = "\n".join(
                    f"- {c.anchor} — {c.heading} (~{len(c.text):,} chars)" for c in children
                )
                body = f"{target.text}\n\nSubsections (call read_doc with section=...):\n{child_lines}"

    footer_sample = (
        f'\n\nPage 99 of 99 — call read_doc(doc="{entry.slug}", section="{target.anchor}", page=99) for more.'
    )
    pages = _paginate_markdown(body, budget, footer_reserve=len(footer_sample) + 10)
    total_pages = len(pages)
    if page < 1 or page > total_pages:
        return DocReadResult(
            ok=False,
            doc_slug=entry.slug,
            doc_title=entry.title,
            anchor=target.anchor,
            heading=target.heading,
            mode="error",
            error=f'Page {page} is out of range for "{entry.slug}#{target.anchor}" ({total_pages} page(s)).',
        )

    page_text = pages[page - 1]
    if total_pages > 1:
        if page < total_pages:
            page_text += (
                f'\n\nPage {page} of {total_pages} — call '
                f'read_doc(doc="{entry.slug}", section="{target.anchor}", page={page + 1}) for more.'
            )
        else:
            page_text += f"\n\nPage {page} of {total_pages} (end of section)."

    return DocReadResult(
        ok=True,
        doc_slug=entry.slug,
        doc_title=entry.title,
        anchor=target.anchor,
        heading=target.heading,
        ref=f"[[doc:{entry.slug}#{target.anchor}]]",
        mode="section",
        page=page,
        total_pages=total_pages,
        content=page_text,
    )


def resolve_doc_ref(
    slug: str, anchor: str | None = None, *, docs_dir: Path | None = None,
) -> tuple[DocEntry, DocSection | None] | None:
    """Validate a `[[doc:slug]]` or `[[doc:slug#anchor]]` reference against the allowlisted index."""
    if not slug or not _SLUG_RE.fullmatch(slug):
        return None
    index = get_index(docs_dir)
    entry = index.docs.get(slug)
    if entry is None:
        return None
    if anchor is None:
        return entry, None
    sec = entry.sections_by_anchor.get(anchor)
    if sec is None:
        return None
    return entry, sec


def list_docs(*, docs_dir: Path | None = None) -> list[dict]:
    """Summary list of all indexed top-level user docs for `GET /api/v1/docs`."""
    index = get_index(docs_dir)
    return [
        {
            "slug": entry.slug,
            "title": entry.title,
            "sections": [
                {"anchor": s.anchor, "heading": s.heading, "level": s.level}
                for s in entry.sections
            ],
        }
        for entry in index.docs.values()
    ]


def get_doc(slug: str, *, docs_dir: Path | None = None) -> dict | None:
    """Full Markdown + section outline for one allowlisted doc slug (`GET /api/v1/docs/{slug}`)."""
    resolved = resolve_doc_ref(slug, None, docs_dir=docs_dir)
    if resolved is None:
        return None
    entry, _ = resolved
    return {
        "slug": entry.slug,
        "title": entry.title,
        "markdown": entry.markdown,
        "sections": [
            {"anchor": s.anchor, "heading": s.heading, "level": s.level}
            for s in entry.sections
        ],
    }
