"""Read-only indexer and section reader for Crucible's user documentation (`docs/*.md`).

Strict containment & allowlist:
- Only direct top-level `docs/*.md` files are scanned; subdirectories (notably
  `docs/dev/`) and symlinks escaping `DOCS_DIR` are never read or exposed.
- Parsed sections are cached in memory keyed on `(resolved_dir, fingerprint)` where
  `fingerprint` is the sorted `(name, mtime_ns, size)` tuple of `docs/*.md`, so
  lookups take ~1–4 ms and pick up doc edits automatically in dev mode.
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
    intro_anchor: str = "intro"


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
    offset: int = 0
    next_offset: int | None = None
    total_chars: int = 0
    is_intro: bool = False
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

    intro_anchor = "intro"
    if intro_anchor in by_anchor:
        intro_anchor = "doc-intro"
        n = 1
        while intro_anchor in by_anchor:
            intro_anchor = f"doc-intro-{n}"
            n += 1

    return DocEntry(
        slug=slug,
        title=resolved_title,
        intro=intro,
        markdown=markdown,
        sections=tuple(sections),
        sections_by_anchor=by_anchor,
        intro_anchor=intro_anchor,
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


_STOPWORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "been", "being", "but", "by",
    "can", "could", "did", "do", "does", "for", "from", "had", "has", "have",
    "here", "how", "i", "if", "in", "into", "is", "it", "its", "may", "me",
    "might", "must", "my", "of", "on", "or", "our", "should", "that", "the",
    "their", "them", "there", "these", "they", "this", "those", "to", "was",
    "we", "were", "what", "when", "where", "which", "who", "why", "will",
    "with", "would", "you", "your",
})


def _terms(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


def _singular_stem(word: str) -> str:
    """Fold simple English plurals (`captions` -> `caption`, `categories` -> `category`,
    `boxes` -> `box`) without altering words ending in `-ss`, `-us`, or `-is`."""
    if len(word) >= 4:
        if word.endswith("ies"):
            return word[:-3] + "y"
        if word.endswith(("ses", "xes", "zes", "ches", "shes")):
            return word[:-2]
        if word.endswith("s") and not word.endswith(("ss", "us", "is")):
            return word[:-1]
    return word


def _term_match_strength(term: str, words: list[str]) -> tuple[float, int]:
    """Return `(best_match_strength, count)` for `term` against `words`.
    Exact match scores 1.0; singular/plural match scores 0.9; prefix match scores 0.75."""
    best = 0.0
    count = 0
    term_stem = _singular_stem(term)
    allow_prefix = len(term) >= 3
    allow_stem_prefix = len(term_stem) >= 4
    for w in words:
        if w == term:
            best = 1.0
            count += 1
        elif _singular_stem(w) == term_stem:
            if best < 0.9:
                best = 0.9
            count += 1
        elif (allow_prefix and w.startswith(term)) or (allow_stem_prefix and w.startswith(term_stem)):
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
            if idx < 0:
                stem = _singular_stem(term)
                if stem != term and len(stem) >= 3:
                    idx = lower.find(stem)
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
    filtered = [t for t in raw_terms if t not in _STOPWORDS]
    active_terms = filtered if filtered else raw_terms
    terms = list(dict.fromkeys(active_terms))
    phrase = " ".join(active_terms) if len(active_terms) >= 2 else ""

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


def _fence_spans(text: str) -> list[tuple[int, int]]:
    """Return `(start, end)` character offsets of every fenced code block in `text`."""
    spans: list[tuple[int, int]] = []
    in_fence = False
    fence_char = ""
    fence_len = 0
    fence_start = 0
    pos = 0
    for line in text.splitlines(keepends=True):
        stripped_nl = line.rstrip("\r\n")
        line_end = pos + len(line)
        if not in_fence:
            m = _FENCE_RE.match(stripped_nl)
            if m:
                in_fence = True
                fence_char = m.group(1)[0]
                fence_len = len(m.group(1))
                fence_start = pos
        else:
            if _is_fence_close(stripped_nl, fence_char, fence_len):
                spans.append((fence_start, line_end))
                in_fence = False
                fence_char = ""
                fence_len = 0
        pos = line_end
    if in_fence:
        spans.append((fence_start, len(text)))
    return spans


def _inside_fence(pos: int, spans: list[tuple[int, int]]) -> bool:
    for start, end in spans:
        if start < pos < end:
            return True
        if start >= pos:
            break
    return False


def _slice_markdown(
    text: str,
    offset: int,
    max_chars: int,
    *,
    footer_reserve: int = 160,
) -> tuple[str, int | None]:
    """Return `(chunk, next_offset)` starting at `offset` within `text` so consecutive
    calls with varying `max_chars` never skip or duplicate text.

    Prefers a paragraph boundary (`\\n\\n`) outside fenced code blocks when it uses at
    least half the budget; otherwise falls back to a line boundary (`\\n`) outside fences
    (preventing near-empty first chunks ahead of long lists/tables while keeping normal
    fenced code blocks intact), then any line boundary (for a single fence larger than
    the budget), then a space or hard cut."""
    total = len(text)
    if offset == 0 and total <= max_chars:
        return text, None

    limit = max(200, max_chars - footer_reserve)
    if total - offset <= limit:
        return text[offset:], None

    spans = _fence_spans(text)
    window_end = min(total, offset + limit)

    # 1. Paragraph break outside fenced code blocks (when >= 50% of budget).
    min_para_end = offset + (limit // 2)
    search_end = window_end
    while search_end > offset:
        idx = text.rfind("\n\n", offset, search_end)
        if idx < 0:
            break
        cand = idx + 2
        if cand <= window_end and cand > offset and not _inside_fence(cand, spans):
            if cand >= min_para_end:
                return text[offset:cand], cand
            break
        search_end = idx

    # 2. Line break outside fenced code blocks (packs long lists/tables cleanly without
    # splitting any fenced block that fits within `limit`).
    search_end = window_end
    while search_end > offset:
        idx = text.rfind("\n", offset, search_end)
        if idx < 0:
            break
        cand = idx + 1
        if cand <= window_end and cand > offset and not _inside_fence(cand, spans):
            return text[offset:cand], cand
        search_end = idx

    # 3. Line break anywhere (only reached when a single fenced block exceeds `limit`).
    idx = text.rfind("\n", offset, window_end)
    if idx >= offset:
        cand = idx + 1
        if cand > offset:
            return text[offset:cand], cand

    # 4. Space boundary or hard cut (single line exceeding `limit`).
    idx = text.rfind(" ", offset, window_end)
    if idx > offset + (limit // 2):
        cand = idx + 1
        return text[offset:cand], cand
    return text[offset:window_end], window_end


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
    intro_truncated = False
    if entry.intro:
        intro_cap = max(160, min(1000, max_chars // 3))
        intro = entry.intro
        if len(intro) > intro_cap:
            intro_truncated = True
            note = (
                f'… (intro truncated — call read_doc(doc="{entry.slug}", '
                f'section="{entry.intro_anchor}") for all {len(entry.intro):,} chars)'
            )
            snippet_cap = max(40, intro_cap - len(note) - 1)
            intro = f"{entry.intro[:snippet_cap].rstrip()}\n{note}"
        lines.append("")
        lines.append(intro)

    outline_lines: list[str] = []
    if entry.intro:
        trunc_note = " (truncated above)" if intro_truncated else ""
        outline_lines.append(
            f"- {entry.intro_anchor} — Introduction (~{len(entry.intro):,} chars){trunc_note}"
        )
    for sec in entry.sections:
        indent = "  " if sec.level == 3 else ""
        outline_lines.append(f"{indent}- {sec.anchor} — {sec.heading} (~{len(sec.text):,} chars)")

    if outline_lines:
        header_line = f'Sections (call read_doc(doc="{entry.slug}", section="<anchor>")):'
        cur_len = len("\n".join(lines))
        if cur_len + 2 + len(header_line) <= max_chars:
            lines.append("")
            lines.append(header_line)
            cur_len += 2 + len(header_line)
            total = len(outline_lines)
            for idx, entry_line in enumerate(outline_lines):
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


def _intro_section(entry: DocEntry) -> DocSection:
    return DocSection(
        doc_slug=entry.slug,
        doc_title=entry.title,
        level=1,
        heading="Introduction",
        anchor=entry.intro_anchor,
        parent_anchor=None,
        text=f"# {entry.title}\n\n{entry.intro}",
        body_text=entry.intro,
    )


def _resolve_section(entry: DocEntry, raw_section: str) -> tuple[DocSection | None, bool, str | None]:
    q = raw_section.strip().lstrip("#").strip()
    if not q:
        return None, False, f'Section name cannot be blank for doc "{entry.slug}".'
    q_lower = q.lower()

    # 1. Exact real-section anchor match
    if q_lower in entry.sections_by_anchor:
        return entry.sections_by_anchor[q_lower], False, None

    # 2. Virtual intro section (when the guide has intro text above the first `##`)
    if q_lower == entry.intro_anchor or (q_lower == "introduction" and entry.intro_anchor == "intro"):
        if entry.intro:
            return _intro_section(entry), True, None
        return None, False, f'Doc "{entry.slug}" has no intro section above its first heading.'

    # 3. Exact case-insensitive heading match
    exact_heading = [s for s in entry.sections if s.heading.casefold() == q.casefold()]
    if len(exact_heading) == 1:
        return exact_heading[0], False, None

    # 4. Unique substring match on anchor or heading
    sub_matches = [
        s for s in entry.sections
        if q_lower in s.anchor or q.casefold() in s.heading.casefold()
    ]
    if len(sub_matches) == 1:
        return sub_matches[0], False, None
    if len(sub_matches) > 1:
        opts = ", ".join(s.anchor for s in sub_matches[:8])
        return None, False, (
            f'Section {raw_section!r} is ambiguous in "{entry.slug}". '
            f"Matching section anchors: {opts}."
        )

    anchors = ([entry.intro_anchor] if entry.intro else []) + [s.anchor for s in entry.sections]
    close = difflib.get_close_matches(q_lower, anchors, n=4, cutoff=0.5)
    hint = f" Close anchors: {', '.join(close)}." if close else (
        f" Available anchors: {', '.join(anchors[:10])}." if anchors else " This doc has no subsections."
    )
    return None, False, f'No section {raw_section!r} in doc "{entry.slug}".{hint}'


def read_doc(
    doc: str,
    section: str | None = None,
    offset: int = 0,
    max_chars: int = DEFAULT_READ_MAX_CHARS,
    *,
    docs_dir: Path | None = None,
) -> DocReadResult:
    """Read a doc (full if short, else outline) or a specific section with offset paging."""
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
        if offset != 0:
            intro_hint = f' (or section="{entry.intro_anchor}")' if entry.intro else ""
            return DocReadResult(
                ok=False,
                doc_slug=entry.slug,
                doc_title=entry.title,
                mode="error",
                error=f'Offset requires a section; pass section="<anchor>"{intro_hint} for "{entry.slug}".',
            )
        if len(entry.markdown) <= min(budget, FULL_DOC_AUTO_LIMIT):
            body = entry.markdown.strip()
            return DocReadResult(
                ok=True,
                doc_slug=entry.slug,
                doc_title=entry.title,
                ref=f"[[doc:{entry.slug}]]",
                mode="full",
                offset=0,
                next_offset=None,
                total_chars=len(body),
                content=body,
            )
        outline = _format_outline(entry, budget)
        return DocReadResult(
            ok=True,
            doc_slug=entry.slug,
            doc_title=entry.title,
            ref=f"[[doc:{entry.slug}]]",
            mode="outline",
            offset=0,
            next_offset=None,
            total_chars=len(outline),
            content=outline,
        )

    target, is_intro, err = _resolve_section(entry, section)
    if target is None:
        return DocReadResult(
            ok=False,
            doc_slug=entry.slug,
            doc_title=entry.title,
            mode="error",
            error=err,
        )

    body = target.text
    if not is_intro and target.level == 2:
        children = [s for s in entry.sections if s.parent_anchor == target.anchor]
        if children:
            combined = "\n\n".join([target.text, *(c.text for c in children)])
            # Only bundle children when reading from offset 0 and the entire bundle fits
            # in one call, so continuation calls (`offset > 0`) always see the exact same
            # `body` even if `max_chars` changes between calls.
            if offset == 0 and len(combined) <= budget:
                body = combined
            else:
                child_lines = "\n".join(
                    f"- {c.anchor} — {c.heading} (~{len(c.text):,} chars)" for c in children
                )
                body = f"{target.text}\n\nSubsections (call read_doc with section=...):\n{child_lines}"

    body = body.strip()
    total = len(body)
    sec_label = f"{entry.slug} ({target.anchor})" if is_intro else f"{entry.slug}#{target.anchor}"
    if offset < 0 or offset >= total:
        return DocReadResult(
            ok=False,
            doc_slug=entry.slug,
            doc_title=entry.title,
            anchor=None if is_intro else target.anchor,
            heading=target.heading,
            is_intro=is_intro,
            mode="error",
            error=f'Offset {offset} is out of range for "{sec_label}" (length {total} chars).',
        )

    footer_sample = (
        f'\n\nChars {total}–{total} of {total}. Next: offset={total} — call '
        f'read_doc(doc="{entry.slug}", section="{target.anchor}", offset={total}) for more.'
    )
    chunk, next_offset = _slice_markdown(body, offset, budget, footer_reserve=len(footer_sample) + 4)

    if next_offset is not None:
        display = chunk.rstrip("\n")
        content = (
            f"{display}\n\n"
            f"Chars {offset}–{next_offset} of {total}. Next: offset={next_offset} — call "
            f'read_doc(doc="{entry.slug}", section="{target.anchor}", offset={next_offset}) for more.'
        )
    elif offset > 0:
        display = chunk.rstrip("\n")
        content = f"{display}\n\nChars {offset}–{total} of {total} (end of section)."
    else:
        content = chunk

    return DocReadResult(
        ok=True,
        doc_slug=entry.slug,
        doc_title=entry.title,
        anchor=None if is_intro else target.anchor,
        heading=target.heading,
        ref=f"[[doc:{entry.slug}]]" if is_intro else f"[[doc:{entry.slug}#{target.anchor}]]",
        mode="section",
        offset=offset,
        next_offset=next_offset,
        total_chars=total,
        is_intro=is_intro,
        content=content,
    )


def resolve_doc_ref(
    slug: str,
    anchor: str | None = None,
    *,
    docs_dir: Path | None = None,
    index: DocsIndex | None = None,
) -> tuple[DocEntry, DocSection | None] | None:
    """Validate a `[[doc:slug]]` or `[[doc:slug#anchor]]` reference against the allowlisted index."""
    if not slug or not _SLUG_RE.fullmatch(slug):
        return None
    resolved_index = index if index is not None else get_index(docs_dir)
    entry = resolved_index.docs.get(slug)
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
