"""Pure, filesystem-free document parsing, search ranking, outline, and paging engine.

Shared by `user_docs_service.py` (`docs/*.md`) and `note_attachments_service.py`
(dataset-private and shared library attachments). Headings inside fenced code blocks
(`` ``` `` / ``~~~``) are never parsed as sections. Heading-free docs (`.txt`, `.pdf`,
`.yaml`, etc., or heading-free `.md`) exceeding `min(budget, FULL_DOC_AUTO_LIMIT)` page
directly by `offset` even with `section=None`.
"""
from __future__ import annotations

import difflib
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass

_FENCE_RE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_TOKEN_RE = re.compile(r"[a-z0-9]+")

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

_OUTLINE_OMITTED = "- (additional sections omitted to fit size cap)"

_STOPWORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "been", "being", "but", "by",
    "can", "could", "did", "do", "does", "for", "from", "had", "has", "have",
    "here", "how", "i", "if", "in", "into", "is", "it", "its", "may", "me",
    "might", "must", "my", "of", "on", "or", "our", "should", "that", "the",
    "their", "them", "there", "these", "they", "this", "those", "to", "was",
    "we", "were", "what", "when", "where", "which", "who", "why", "will",
    "with", "would", "you", "your",
})

RefBuilder = Callable[[str, str | None], str]


def default_doc_ref(slug: str, anchor: str | None = None) -> str:
    return f"[[doc:{slug}#{anchor}]]" if anchor else f"[[doc:{slug}]]"


@dataclass(frozen=True)
class DocSection:
    doc_slug: str
    doc_title: str
    level: int
    heading: str
    anchor: str
    parent_anchor: str | None
    text: str
    body_text: str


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
    mode: str = ""  # "full" | "outline" | "section" | "paged" | "error"
    offset: int = 0
    next_offset: int | None = None
    total_chars: int = 0
    is_intro: bool = False
    content: str = ""
    error: str | None = None
    suggestions: tuple[str, ...] = ()


def _strip_md_inline(text: str) -> str:
    s = _MD_LINK_RE.sub(r"\1", text)
    s = _MD_CODE_RE.sub(r"\1", s)
    s = _MD_BOLD_STAR_RE.sub(r"\1", s)
    s = _MD_BOLD_UNDER_RE.sub(r"\1", s)
    return _MD_ITALIC_STAR_RE.sub(r"\1", s).strip()


def _github_anchor(heading: str, seen: dict[str, int]) -> str:
    cleaned = _ANCHOR_STRIP_RE.sub("", _strip_md_inline(heading).lower())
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


def parse_doc(
    slug: str,
    markdown: str,
    *,
    title: str | None = None,
    parse_headings: bool = True,
) -> DocEntry:
    """Parse a document into a `DocEntry`. Pass `parse_headings=False` for non-Markdown."""
    if not parse_headings:
        return DocEntry(
            slug=slug,
            title=title or slug.replace("-", " ").title(),
            intro=markdown.strip(),
            markdown=markdown,
            sections=(),
            sections_by_anchor={},
        )

    parsed_title: str | None = None
    intro_lines: list[str] = []
    raw_sections: list[tuple[int, str, str, str | None, list[str]]] = []
    in_fence, fence_char, fence_len = False, "", 0
    seen_anchors: dict[str, int] = {}
    current_h2: str | None = None

    for line in markdown.splitlines():
        target_lines = raw_sections[-1][4] if raw_sections else intro_lines
        if not in_fence:
            m_fence = _FENCE_RE.match(line)
            if m_fence:
                in_fence = True
                fence_char, fence_len = m_fence.group(1)[0], len(m_fence.group(1))
                target_lines.append(line)
                continue
        else:
            target_lines.append(line)
            if _is_fence_close(line, fence_char, fence_len):
                in_fence, fence_char, fence_len = False, "", 0
            continue

        m_head = _HEADING_RE.match(line)
        if m_head:
            level, raw_heading = len(m_head.group(1)), m_head.group(2)
            clean_heading = _strip_md_inline(raw_heading)
            if level == 1 and title is None and parsed_title is None and not raw_sections:
                parsed_title = clean_heading
                continue
            if level in (2, 3):
                anchor = _github_anchor(raw_heading, seen_anchors)
                parent_anchor = None if level == 2 else current_h2
                if level == 2:
                    current_h2 = anchor
                raw_sections.append((level, clean_heading, anchor, parent_anchor, [line]))
                continue

        target_lines.append(line)

    resolved_title = title or parsed_title or slug.replace("-", " ").title()
    sections = tuple(
        DocSection(
            doc_slug=slug,
            doc_title=resolved_title,
            level=lvl,
            heading=hd,
            anchor=anc,
            parent_anchor=par,
            text="\n".join(sl).strip(),
            body_text="\n".join(sl[1:]).strip(),
        )
        for lvl, hd, anc, par, sl in raw_sections
    )
    by_anchor = {s.anchor: s for s in sections}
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
        intro="\n".join(intro_lines).strip(),
        markdown=markdown,
        sections=sections,
        sections_by_anchor=by_anchor,
        intro_anchor=intro_anchor,
    )


def _terms(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


def _singular_stem(word: str) -> str:
    if len(word) >= 4:
        if word.endswith("ies"):
            return word[:-3] + "y"
        if word.endswith(("ses", "xes", "zes", "ches", "shes")):
            return word[:-2]
        if word.endswith("s") and not word.endswith(("ss", "us", "is")):
            return word[:-1]
    return word


def _term_match_strength(term: str, words: list[str]) -> tuple[float, int]:
    best, count = 0.0, 0
    term_stem = _singular_stem(term)
    allow_prefix, allow_stem_prefix = len(term) >= 3, len(term_stem) >= 4
    for w in words:
        if w == term:
            best = 1.0
            count += 1
        elif _singular_stem(w) == term_stem:
            best = max(best, 0.9)
            count += 1
        elif (allow_prefix and w.startswith(term)) or (allow_stem_prefix and w.startswith(term_stem)):
            best = max(best, 0.75)
            count += 1
    return best, count


def _make_excerpt(text: str, terms: list[str], phrase: str, max_chars: int = EXCERPT_CHARS) -> str:
    flat = " ".join(text.split())
    if not flat or len(flat) <= max_chars:
        return flat
    lower = flat.lower()
    pos = lower.find(phrase) if (len(terms) >= 2 and phrase) else -1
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
    start = max(0, pos - max_chars // 3)
    if start > 0:
        space = flat.find(" ", start)
        if 0 < space < pos:
            start = space + 1
    if start + max_chars >= len(flat):
        start = max(0, len(flat) - max_chars)
        snippet = flat[start:].lstrip()
        return ("…" + snippet) if start > 0 else snippet
    snippet = flat[start : start + max_chars].rstrip()
    last_space = snippet.rfind(" ")
    if last_space > max_chars // 2:
        snippet = snippet[:last_space].rstrip()
    return f"{'…' if start > 0 else ''}{snippet}…"


def search_entries(
    entries: Iterable[DocEntry],
    query: str,
    limit: int = DEFAULT_SEARCH_LIMIT,
    *,
    ref_builder: RefBuilder = default_doc_ref,
) -> list[DocSearchHit]:
    """Rank sections (and intros / heading-free bodies) across `entries` for `query`."""
    raw_terms = _terms(query)
    if not raw_terms or limit <= 0:
        return []
    active_terms = [t for t in raw_terms if t not in _STOPWORDS] or raw_terms
    terms = list(dict.fromkeys(active_terms))
    phrase = " ".join(active_terms) if len(active_terms) >= 2 else ""

    hits: list[DocSearchHit] = []
    for doc in entries:
        st_words = _terms(f"{doc.slug.replace('-', ' ')} {doc.title}")
        st_norm = " ".join(st_words)
        candidates = [(None, doc.title, ref_builder(doc.slug, None), doc.intro)]
        candidates.extend(
            (s.anchor, s.heading, ref_builder(doc.slug, s.anchor), s.body_text) for s in doc.sections
        )

        for anchor, heading, ref, body_text in candidates:
            is_intro = anchor is None
            hd_words = [] if is_intro else _terms(f"{heading} {anchor.replace('-', ' ')}")
            hd_norm = " ".join(hd_words)
            bd_words = _terms(body_text)
            bd_norm = " ".join(bd_words)

            score, matched, body_or_hd = 0.0, 0, False
            for term in terms:
                st_s, _ = _term_match_strength(term, st_words)
                hd_s, _ = _term_match_strength(term, hd_words)
                bd_s, bd_c = _term_match_strength(term, bd_words)
                if st_s or hd_s or bd_s:
                    matched += 1
                if hd_s or bd_s:
                    body_or_hd = True
                if is_intro:
                    score += st_s * 5.0
                elif hd_s or bd_s:
                    score += st_s * 2.5
                score += hd_s * 5.5
                if bd_s:
                    score += bd_s * 1.5 + min(bd_c, 5) * 0.25

            if matched == 0 or (not is_intro and not body_or_hd):
                continue
            if phrase:
                if phrase in hd_norm:
                    score += 8.0
                elif is_intro and phrase in st_norm:
                    score += 7.0
                if phrase in bd_norm:
                    score += 4.0
            if len(terms) >= 2:
                score += (matched / len(terms)) * 4.0 + (3.0 if matched == len(terms) else 0.0)

            hits.append(DocSearchHit(
                doc_slug=doc.slug, doc_title=doc.title, anchor=anchor, heading=heading,
                ref=ref, excerpt=_make_excerpt(body_text or doc.intro, terms, phrase), score=score,
            ))

    hits.sort(key=lambda h: (-h.score, h.doc_slug, h.anchor or ""))
    return hits[:limit]


def _fence_spans(text: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    in_fence, fence_char, fence_len, fence_start, pos = False, "", 0, 0, 0
    for line in text.splitlines(keepends=True):
        stripped_nl = line.rstrip("\r\n")
        line_end = pos + len(line)
        if not in_fence:
            m = _FENCE_RE.match(stripped_nl)
            if m:
                in_fence, fence_char, fence_len, fence_start = True, m.group(1)[0], len(m.group(1)), pos
        elif _is_fence_close(stripped_nl, fence_char, fence_len):
            spans.append((fence_start, line_end))
            in_fence, fence_char, fence_len = False, "", 0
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


def _rfind_outside_fence(
    text: str, needle: str, offset: int, window_end: int, spans: list[tuple[int, int]], min_pos: int = 0,
) -> int | None:
    search_end = window_end
    nlen = len(needle)
    while search_end > offset:
        idx = text.rfind(needle, offset, search_end)
        if idx < 0:
            return None
        cand = idx + nlen
        if offset < cand <= window_end and not _inside_fence(cand, spans):
            return cand if cand >= min_pos else None
        search_end = idx
    return None


def slice_markdown(
    text: str, offset: int, max_chars: int, *, footer_reserve: int = 160,
) -> tuple[str, int | None]:
    """Return `(chunk, next_offset)` starting at `offset` within `text`."""
    total = len(text)
    if offset == 0 and total <= max_chars:
        return text, None
    limit = max(200, max_chars - footer_reserve)
    if total - offset <= limit:
        return text[offset:], None

    spans = _fence_spans(text)
    window_end = min(total, offset + limit)

    # 1. Paragraph break outside fences (>= 50% budget), then 2. line break outside fences.
    for needle, min_pos in (("\n\n", offset + limit // 2), ("\n", 0)):
        cand = _rfind_outside_fence(text, needle, offset, window_end, spans, min_pos)
        if cand is not None:
            return text[offset:cand], cand

    # 3. Line break anywhere (single fence > limit), then 4. space or hard cut.
    idx = text.rfind("\n", offset, window_end)
    if idx >= offset and idx + 1 > offset:
        return text[offset : idx + 1], idx + 1
    idx = text.rfind(" ", offset, window_end)
    if idx > offset + limit // 2:
        return text[offset : idx + 1], idx + 1
    return text[offset:window_end], window_end


def format_outline(entry: DocEntry, max_chars: int, *, tool_name: str = "read_doc") -> str:
    lines: list[str] = [f"# {entry.title}"]
    intro_truncated = False
    if entry.intro:
        intro_cap = max(160, min(1000, max_chars // 3))
        intro = entry.intro
        if len(intro) > intro_cap:
            intro_truncated = True
            note = (
                f'… (intro truncated — call {tool_name}(doc="{entry.slug}", '
                f'section="{entry.intro_anchor}") for all {len(entry.intro):,} chars)'
            )
            intro = f"{entry.intro[: max(40, intro_cap - len(note) - 1)].rstrip()}\n{note}"
        lines.extend(["", intro])

    outline_lines: list[str] = []
    if entry.intro:
        suffix = " (truncated above)" if intro_truncated else ""
        outline_lines.append(f"- {entry.intro_anchor} — Introduction (~{len(entry.intro):,} chars){suffix}")
    for sec in entry.sections:
        indent = "  " if sec.level == 3 else ""
        outline_lines.append(f"{indent}- {sec.anchor} — {sec.heading} (~{len(sec.text):,} chars)")

    if outline_lines:
        header_line = f'Sections (call {tool_name}(doc="{entry.slug}", section="<anchor>")):'
        cur_len = len("\n".join(lines))
        if cur_len + 2 + len(header_line) <= max_chars:
            lines.extend(["", header_line])
            cur_len += 2 + len(header_line)
            for idx, entry_line in enumerate(outline_lines):
                reserve = 0 if idx == len(outline_lines) - 1 else (1 + len(_OUTLINE_OMITTED))
                if cur_len + 1 + len(entry_line) + reserve > max_chars:
                    if cur_len + 1 + len(_OUTLINE_OMITTED) <= max_chars:
                        lines.append(_OUTLINE_OMITTED)
                    break
                lines.append(entry_line)
                cur_len += 1 + len(entry_line)
    out = "\n".join(lines)
    return out if len(out) <= max_chars else out[: max(0, max_chars - 1)].rstrip() + "…"


def resolve_section(entry: DocEntry, raw_section: str) -> tuple[DocSection | None, bool, str | None]:
    q = raw_section.strip().lstrip("#").strip()
    if not q:
        return None, False, f'Section name cannot be blank for doc "{entry.slug}".'
    q_lower = q.lower()

    if q_lower in entry.sections_by_anchor:
        return entry.sections_by_anchor[q_lower], False, None
    if q_lower == entry.intro_anchor or (q_lower == "introduction" and entry.intro_anchor == "intro"):
        if entry.intro:
            sec = DocSection(
                entry.slug, entry.title, 1, "Introduction", entry.intro_anchor,
                None, f"# {entry.title}\n\n{entry.intro}", entry.intro,
            )
            return sec, True, None
        return None, False, f'Doc "{entry.slug}" has no intro section above its first heading.'

    exact = [s for s in entry.sections if s.heading.casefold() == q.casefold()]
    if len(exact) == 1:
        return exact[0], False, None

    subs = [s for s in entry.sections if q_lower in s.anchor or q.casefold() in s.heading.casefold()]
    if len(subs) == 1:
        return subs[0], False, None
    if len(subs) > 1:
        opts = ", ".join(s.anchor for s in subs[:8])
        return None, False, f'Section {raw_section!r} is ambiguous in "{entry.slug}". Matching section anchors: {opts}.'

    anchors = ([entry.intro_anchor] if entry.intro else []) + [s.anchor for s in entry.sections]
    close = difflib.get_close_matches(q_lower, anchors, n=4, cutoff=0.5)
    hint = f" Close anchors: {', '.join(close)}." if close else (
        f" Available anchors: {', '.join(anchors[:10])}." if anchors else " This doc has no subsections."
    )
    return None, False, f'No section {raw_section!r} in doc "{entry.slug}".{hint}'


def _page_body(
    entry: DocEntry,
    body: str,
    *,
    offset: int,
    budget: int,
    tool_name: str,
    ref: str,
    label: str,
    end_noun: str,
    section_arg: str | None = None,
    anchor: str | None = None,
    heading: str | None = None,
    is_intro: bool = False,
) -> DocReadResult:
    """Slice `body` at `offset` within `budget` and attach paging footers."""
    total = len(body)
    if total == 0 and offset == 0:
        return DocReadResult(
            ok=True, doc_slug=entry.slug, doc_title=entry.title, anchor=anchor, heading=heading,
            ref=ref, mode="section" if section_arg else "full", offset=0, total_chars=0,
            is_intro=is_intro, content="",
        )
    if offset < 0 or offset >= total:
        return DocReadResult(
            ok=False, doc_slug=entry.slug, doc_title=entry.title, anchor=anchor, heading=heading,
            is_intro=is_intro, mode="error",
            error=f'Offset {offset} is out of range for "{label}" (length {total} chars).',
        )

    sec_part = f', section="{section_arg}"' if section_arg else ""
    footer_sample = (
        f'\n\nChars {total}–{total} of {total}. Next: offset={total} — call '
        f'{tool_name}(doc="{entry.slug}"{sec_part}, offset={total}) for more.'
    )
    chunk, next_offset = slice_markdown(body, offset, budget, footer_reserve=len(footer_sample) + 4)

    if next_offset is not None:
        content = (
            f"{chunk.rstrip(chr(10))}\n\n"
            f"Chars {offset}–{next_offset} of {total}. Next: offset={next_offset} — call "
            f'{tool_name}(doc="{entry.slug}"{sec_part}, offset={next_offset}) for more.'
        )
    elif offset > 0:
        content = f"{chunk.rstrip(chr(10))}\n\nChars {offset}–{total} of {total} (end of {end_noun})."
    else:
        content = chunk

    mode = "section" if section_arg else ("paged" if (next_offset is not None or offset > 0) else "full")
    return DocReadResult(
        ok=True, doc_slug=entry.slug, doc_title=entry.title, anchor=anchor, heading=heading,
        ref=ref, mode=mode, offset=offset, next_offset=next_offset, total_chars=total,
        is_intro=is_intro, content=content,
    )


def read_entry(
    entry: DocEntry,
    *,
    section: str | None = None,
    offset: int = 0,
    max_chars: int = DEFAULT_READ_MAX_CHARS,
    tool_name: str = "read_doc",
    ref_builder: RefBuilder = default_doc_ref,
) -> DocReadResult:
    """Read a parsed `DocEntry` (full, outline, heading-free offset paging, or section paging)."""
    budget = max(400, int(max_chars))

    if section is None or not section.strip():
        doc_ref = ref_builder(entry.slug, None)
        if not entry.sections:
            body = entry.markdown.strip()
            if offset == 0 and len(body) <= min(budget, FULL_DOC_AUTO_LIMIT):
                return DocReadResult(
                    ok=True, doc_slug=entry.slug, doc_title=entry.title, ref=doc_ref,
                    mode="full", offset=0, total_chars=len(body), content=body,
                )
            return _page_body(
                entry, body, offset=offset, budget=budget, tool_name=tool_name,
                ref=doc_ref, label=entry.slug, end_noun="document",
            )

        if offset != 0:
            intro_hint = f' (or section="{entry.intro_anchor}")' if entry.intro else ""
            return DocReadResult(
                ok=False, doc_slug=entry.slug, doc_title=entry.title, mode="error",
                error=f'Offset requires a section; pass section="<anchor>"{intro_hint} for "{entry.slug}".',
            )
        if len(entry.markdown) <= min(budget, FULL_DOC_AUTO_LIMIT):
            body = entry.markdown.strip()
            return DocReadResult(
                ok=True, doc_slug=entry.slug, doc_title=entry.title, ref=doc_ref,
                mode="full", offset=0, total_chars=len(body), content=body,
            )
        outline = format_outline(entry, budget, tool_name=tool_name)
        return DocReadResult(
            ok=True, doc_slug=entry.slug, doc_title=entry.title, ref=doc_ref,
            mode="outline", offset=0, total_chars=len(outline), content=outline,
        )

    target, is_intro, err = resolve_section(entry, section)
    if target is None:
        return DocReadResult(ok=False, doc_slug=entry.slug, doc_title=entry.title, mode="error", error=err)

    body = target.text
    if not is_intro and target.level == 2:
        children = [s for s in entry.sections if s.parent_anchor == target.anchor]
        if children:
            combined = "\n\n".join([target.text, *(c.text for c in children)])
            # Only bundle children at offset 0 when the whole bundle fits in one call, so
            # continuations (`offset > 0`) always see the exact same `body` across budgets.
            if offset == 0 and len(combined) <= budget:
                body = combined
            else:
                child_lines = "\n".join(
                    f"- {c.anchor} — {c.heading} (~{len(c.text):,} chars)" for c in children
                )
                body = f"{target.text}\n\nSubsections (call {tool_name} with section=...):\n{child_lines}"

    sec_label = f"{entry.slug} ({target.anchor})" if is_intro else f"{entry.slug}#{target.anchor}"
    return _page_body(
        entry,
        body.strip(),
        offset=offset,
        budget=budget,
        tool_name=tool_name,
        ref=ref_builder(entry.slug, None if is_intro else target.anchor),
        label=sec_label,
        end_noun="section",
        section_arg=target.anchor,
        anchor=None if is_intro else target.anchor,
        heading=target.heading,
        is_intro=is_intro,
    )
