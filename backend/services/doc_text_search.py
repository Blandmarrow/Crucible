"""Document search ranking, windowed chunking, and excerpt placement.

Holds both the classic section search (`DocSearchHit`, `search_entries`) shared by
`user_docs_service.py` (byte-identical contract for Crucible's built-in docs) and
`search_entries_chunked` (`ChunkSearchHit`) for note attachments, which windows long
heading-free docs (PDFs with `--- Page N ---` markers, long `.txt`/`.yaml`/`.json`)
and places excerpts around the densest cluster of query words.
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from backend.services.doc_text import (
    DEFAULT_SEARCH_LIMIT,
    EXCERPT_CHARS,
    DocEntry,
    RefBuilder,
    _trim_blank_lines,
    default_doc_ref,
)

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_PAGE_MARKER_RE = re.compile(r"^--- Page (\d+) ---$", re.MULTILINE)
DEFAULT_WINDOW_CHARS = 2_000
DEFAULT_WINDOW_OVERLAP = 200

_STOPWORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "been", "being", "but", "by",
    "can", "could", "did", "do", "does", "for", "from", "had", "has", "have",
    "here", "how", "i", "if", "in", "into", "is", "it", "its", "may", "me",
    "might", "must", "my", "of", "on", "or", "our", "should", "that", "the",
    "their", "them", "there", "these", "they", "this", "those", "to", "was",
    "we", "were", "what", "when", "where", "which", "who", "why", "will",
    "with", "would", "you", "your",
})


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
class ChunkSearchHit:
    doc_slug: str
    doc_title: str
    anchor: str | None
    heading: str
    ref: str
    excerpt: str
    score: float
    offset: int | None = None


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


def _make_best_excerpt(
    text: str, terms: list[str], phrase: str, max_chars: int = EXCERPT_CHARS,
) -> str:
    """Place a `max_chars` excerpt around the exact phrase or densest cluster of query terms."""
    flat = " ".join(text.split())
    if not flat or len(flat) <= max_chars:
        return flat
    lower = flat.lower()
    focus_start, focus_end = -1, -1

    if len(terms) >= 2 and phrase:
        idx = lower.find(phrase)
        if idx >= 0:
            focus_start, focus_end = idx, idx + len(phrase)

    if focus_start < 0:
        info = [(t, s := _singular_stem(t), len(t) >= 3, len(s) >= 4) for t in terms]
        occ: list[tuple[int, int, int]] = []
        for m in _TOKEN_RE.finditer(lower):
            w = m.group(0)
            w_stem = _singular_stem(w)
            for t_idx, (term, t_stem, allow_pre, allow_stem_pre) in enumerate(info):
                if (
                    w == term
                    or w_stem == t_stem
                    or (allow_pre and w.startswith(term))
                    or (allow_stem_pre and w.startswith(t_stem))
                ):
                    occ.append((m.start(), m.end(), t_idx))
                    break
        if occ:
            counts: dict[int, int] = {}
            left = 0
            best_key = (-1, -1, 0, 0)
            for right, (_rs, re_pos, r_idx) in enumerate(occ):
                counts[r_idx] = counts.get(r_idx, 0) + 1
                while left < right and re_pos - occ[left][0] > max_chars:
                    l_idx = occ[left][2]
                    counts[l_idx] -= 1
                    if counts[l_idx] == 0:
                        del counts[l_idx]
                    left += 1
                span = re_pos - occ[left][0]
                key = (len(counts), right - left + 1, -span, -occ[left][0])
                if key > best_key:
                    best_key = key
                    focus_start, focus_end = occ[left][0], re_pos

    if focus_start < 0:
        return flat[: max_chars - 3].rstrip() + "..."

    span_len = focus_end - focus_start
    pad = max(0, (max_chars - span_len) // 2)
    start = max(0, focus_start - pad)
    if start > 0:
        space = flat.find(" ", start)
        if 0 < space < focus_start:
            start = space + 1
    if start + max_chars >= len(flat):
        start = max(0, len(flat) - max_chars)
        snippet = flat[start:].lstrip()
        return ("..." + snippet) if start > 0 else snippet
    snippet = flat[start : start + max_chars].rstrip()
    last_space = snippet.rfind(" ")
    if last_space > max_chars // 2:
        snippet = snippet[:last_space].rstrip()
    return f"{'...' if start > 0 else ''}{snippet}..."


def _score_candidate(
    terms: list[str],
    phrase: str,
    st_words: list[str],
    st_norm: str,
    hd_words: list[str],
    hd_norm: str,
    bd_words: list[str],
    *,
    is_intro: bool,
) -> float | None:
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
        return None
    if phrase:
        if phrase in hd_norm:
            score += 8.0
        elif is_intro and phrase in st_norm:
            score += 7.0
        if phrase in bd_norm:
            score += 4.0
    if len(terms) >= 2:
        score += (matched / len(terms)) * 4.0 + (3.0 if matched == len(terms) else 0.0)
    return score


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
            sc = _score_candidate(terms, phrase, st_words, st_norm, hd_words, hd_norm, bd_words, is_intro=is_intro)
            if sc is None:
                continue
            hits.append(DocSearchHit(
                doc_slug=doc.slug, doc_title=doc.title, anchor=anchor, heading=heading,
                ref=ref, excerpt=_make_excerpt(body_text or doc.intro, terms, phrase), score=sc,
            ))

    hits.sort(key=lambda h: (-h.score, h.doc_slug, h.anchor or ""))
    return hits[:limit]


def _sub_windows(
    text: str, base_offset: int, label: str, window_chars: int, overlap_chars: int,
) -> list[tuple[int, str, str]]:
    total = len(text)
    if total <= window_chars:
        return [(base_offset, label, text)]
    windows: list[tuple[int, str, str]] = []
    pos = 0
    while pos < total:
        end = min(total, pos + window_chars)
        if end < total:
            cut = text.rfind("\n\n", pos + window_chars // 2, end)
            if cut < 0:
                cut = text.rfind("\n", pos + window_chars // 2, end)
            if cut < 0:
                cut = text.rfind(" ", pos + window_chars // 2, end)
            if cut > pos:
                end = cut
        win_label = label or f"chars {base_offset + pos}–{base_offset + end}"
        windows.append((base_offset + pos, win_label, text[pos:end]))
        if end >= total:
            break
        next_pos = max(pos + 1, end - overlap_chars)
        if next_pos > pos and next_pos < total:
            nl = text.find("\n", next_pos, min(total, next_pos + 120))
            if nl >= 0 and nl + 1 < end:
                next_pos = nl + 1
            else:
                sp = text.find(" ", next_pos, min(total, next_pos + 60))
                if sp >= 0 and sp + 1 < end:
                    next_pos = sp + 1
        pos = next_pos
    return windows


def _headingless_windows(
    body: str, window_chars: int = DEFAULT_WINDOW_CHARS, overlap_chars: int = DEFAULT_WINDOW_OVERLAP,
) -> list[tuple[int, str, str]]:
    """Split a long heading-free body into `(start_offset, label, text)` windows in `body` coords."""
    markers = list(_PAGE_MARKER_RE.finditer(body))
    if len(markers) >= 2:
        windows: list[tuple[int, str, str]] = []
        if markers[0].start() > 0 and body[: markers[0].start()].strip():
            windows.extend(_sub_windows(body[: markers[0].start()], 0, "Intro", window_chars, overlap_chars))
        max_single = int(window_chars * 1.5)
        for i, m in enumerate(markers):
            p_start = m.start()
            p_end = markers[i + 1].start() if i + 1 < len(markers) else len(body)
            p_label = f"Page {m.group(1)}"
            if p_end - p_start <= max_single:
                windows.append((p_start, p_label, body[p_start:p_end]))
            else:
                windows.extend(_sub_windows(body[p_start:p_end], p_start, p_label, window_chars, overlap_chars))
        return windows
    return _sub_windows(body, 0, "", window_chars, overlap_chars)


def search_entries_chunked(
    entries: Iterable[DocEntry],
    query: str,
    limit: int = DEFAULT_SEARCH_LIMIT,
    *,
    ref_builder: RefBuilder = default_doc_ref,
) -> list[ChunkSearchHit]:
    """Rank sections (and windowed chunks of long heading-free docs) with pinpoint offsets."""
    raw_terms = _terms(query)
    if not raw_terms or limit <= 0:
        return []
    active_terms = [t for t in raw_terms if t not in _STOPWORDS] or raw_terms
    terms = list(dict.fromkeys(active_terms))
    phrase = " ".join(active_terms) if len(active_terms) >= 2 else ""
    fast_needles = tuple(dict.fromkeys(
        [t for t in terms] + [s for t in terms if len(s := _singular_stem(t)) >= 3]
    ))

    # Collect scored candidates first and build excerpts only for the top `limit` winners.
    raw_hits: list[tuple[float, str, str, str | None, str, str, str, int | None]] = []
    for doc in entries:
        st_words = _terms(f"{doc.slug.replace('-', ' ')} {doc.title}")
        st_norm = " ".join(st_words)

        if not doc.sections:
            body = _trim_blank_lines(doc.markdown)
            is_short = len(body) <= DEFAULT_WINDOW_CHARS and len(_PAGE_MARKER_RE.findall(body)) < 2
            if is_short:
                bd_words = _terms(body)
                sc = _score_candidate(terms, phrase, st_words, st_norm, [], "", bd_words, is_intro=True)
                if sc is not None:
                    raw_hits.append((
                        sc, doc.slug, doc.title, None, doc.title, ref_builder(doc.slug, None), body, None,
                    ))
                continue

            doc_hits = 0
            for win_offset, win_label, win_text in _headingless_windows(body):
                win_lower = win_text.lower()
                if not any(n in win_lower for n in fast_needles):
                    continue
                bd_words = _terms(win_text)
                sc = _score_candidate(terms, phrase, st_words, st_norm, [], "", bd_words, is_intro=False)
                if sc is None:
                    continue
                doc_hits += 1
                raw_hits.append((
                    sc, doc.slug, doc.title, None, win_label or doc.title,
                    ref_builder(doc.slug, None), win_text, win_offset,
                ))
            if doc_hits == 0:
                sc = _score_candidate(terms, phrase, st_words, st_norm, [], "", [], is_intro=True)
                if sc is not None:
                    raw_hits.append((
                        sc, doc.slug, doc.title, None, doc.title,
                        ref_builder(doc.slug, None), body[:DEFAULT_WINDOW_CHARS], 0,
                    ))
            continue

        candidates = [(None, doc.title, ref_builder(doc.slug, None), doc.intro)]
        candidates.extend(
            (s.anchor, s.heading, ref_builder(doc.slug, s.anchor), s.body_text) for s in doc.sections
        )
        for anchor, heading, ref, body_text in candidates:
            is_intro = anchor is None
            hd_words = [] if is_intro else _terms(f"{heading} {anchor.replace('-', ' ')}")
            hd_norm = " ".join(hd_words)
            bd_words = _terms(body_text)
            sc = _score_candidate(terms, phrase, st_words, st_norm, hd_words, hd_norm, bd_words, is_intro=is_intro)
            if sc is None:
                continue
            raw_hits.append((
                sc, doc.slug, doc.title, anchor, heading, ref, body_text or doc.intro, None,
            ))

    raw_hits.sort(key=lambda h: (-h[0], h[1], h[3] or "", h[7] or 0))
    return [
        ChunkSearchHit(
            doc_slug=slug, doc_title=title, anchor=anchor, heading=heading,
            ref=ref, excerpt=_make_best_excerpt(src_text, terms, phrase), score=sc, offset=off,
        )
        for sc, slug, title, anchor, heading, ref, src_text, off in raw_hits[:limit]
    ]
