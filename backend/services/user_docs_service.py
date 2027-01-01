"""Read-only indexer and section reader for Crucible's user documentation (`docs/*.md`).

Strict containment & allowlist:
- Only direct top-level `docs/*.md` files are scanned; subdirectories (notably
  `docs/dev/`) and symlinks escaping `DOCS_DIR` are never read or exposed.
- Parsed sections are cached in memory keyed on `(resolved_dir, fingerprint)` where
  `fingerprint` is the sorted `(name, mtime_ns, size)` tuple of `docs/*.md`, so
  lookups take ~1–4 ms and pick up doc edits automatically in dev mode.
- Headings inside fenced code blocks (` ``` ` / `~~~`) are never parsed as sections.

All pure Markdown parsing, search ranking, outline formatting, and fence-aware slicing
live in `backend/services/doc_text.py` so dataset note attachments share the same engine.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from pathlib import Path

from backend.services.doc_text import (
    DEFAULT_READ_MAX_CHARS,
    DEFAULT_SEARCH_LIMIT,
    EXCERPT_CHARS,
    FULL_DOC_AUTO_LIMIT,
    DocEntry,
    DocReadResult,
    DocSearchHit,
    DocSection,
    default_doc_ref,
    parse_doc,
    read_entry,
    search_entries,
    slice_markdown as _slice_markdown,
)

__all__ = [
    "DOCS_DIR",
    "DEFAULT_SEARCH_LIMIT",
    "DEFAULT_READ_MAX_CHARS",
    "FULL_DOC_AUTO_LIMIT",
    "EXCERPT_CHARS",
    "DocSection",
    "DocEntry",
    "DocsIndex",
    "DocSearchHit",
    "DocReadResult",
    "_slice_markdown",
    "get_index",
    "search_docs",
    "read_doc",
    "resolve_doc_ref",
    "list_docs",
    "get_doc",
]

DOCS_DIR = Path(__file__).resolve().parent.parent.parent / "docs"

_SLUG_RE = re.compile(r"^[a-z0-9-]+$")


@dataclass(frozen=True)
class DocsIndex:
    docs: dict[str, DocEntry]


_CACHE: tuple[Path, tuple[tuple[str, int, int], ...], DocsIndex] | None = None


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
        docs[slug] = parse_doc(slug, content)

    index = DocsIndex(docs=docs)
    _CACHE = (root, fingerprint, index)
    return index


def _normalize_doc_slug(raw: str) -> str:
    s = raw.strip().lower()
    if s.startswith("./"):
        s = s[2:]
    if s.startswith("docs/"):
        s = s[5:]
    if s.endswith(".md"):
        s = s[:-3]
    return s.strip()


def search_docs(
    query: str,
    limit: int = DEFAULT_SEARCH_LIMIT,
    *,
    docs_dir: Path | None = None,
) -> list[DocSearchHit]:
    """Rank top-level user-doc sections for `query`."""
    index = get_index(docs_dir)
    return search_entries(index.docs.values(), query, limit=limit, ref_builder=default_doc_ref)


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
        hint = (
            f" Close matches: {', '.join(close)}."
            if close
            else " Call search_docs(query=...) to find doc slugs."
        )
        return DocReadResult(
            ok=False,
            mode="error",
            error=f"Unknown documentation page {doc!r}.{hint}",
            suggestions=close,
        )

    return read_entry(
        index.docs[slug],
        section=section,
        offset=offset,
        max_chars=max_chars,
        tool_name="read_doc",
        ref_builder=default_doc_ref,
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
