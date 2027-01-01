"""Pure resolution, parsing, and sync search/read helpers for `note_attachments_service.py`."""
from __future__ import annotations

import difflib

from backend.models.note_attachments import NoteAttachment
from backend.services import doc_text
from backend.services.analyst_context.contracts import clean_multiline_text


def attachment_ref(slug: str, anchor: str | None = None) -> str:
    return f"{slug}#{anchor}" if anchor else slug


def resolve_target_attachment(
    items: list[tuple[NoteAttachment, str, int, bool]], raw_doc: str,
) -> tuple[tuple[NoteAttachment, str, int, bool] | None, str | None, tuple[str, ...]]:
    q = raw_doc.strip()
    if not q:
        return None, "Attachment name cannot be blank.", ()
    q_lower, q_fold = q.lower(), q.casefold()

    for item in items:
        if item[1].lower() == q_lower or item[0].id == q:
            return item, None, ()

    for label, matches in (
        ("title", [i for i in items if i[0].title.casefold() == q_fold]),
        ("filename", [i for i in items if i[0].filename and i[0].filename.casefold() == q_fold]),
        ("slug", [i for i in items if i[0].slug.lower() == q_lower]),
    ):
        if len(matches) == 1:
            return matches[0], None, ()
        if len(matches) > 1:
            opts = ", ".join(i[1] for i in matches)
            return None, f"Attachment {label} {raw_doc!r} is ambiguous. Use slug: {opts}.", ()

    slugs = [i[1] for i in items]
    close = tuple(difflib.get_close_matches(q_lower, slugs, n=4, cutoff=0.4))
    if not close and items:
        alt_map = {i[0].title.lower(): i[1] for i in items}
        for i in items:
            if i[0].filename:
                alt_map.setdefault(i[0].filename.lower(), i[1])
        close = tuple(dict.fromkeys(
            alt_map[k] for k in difflib.get_close_matches(q_lower, list(alt_map), n=4, cutoff=0.4)
        ))
    if not items:
        hint = " This dataset has no attached documents."
    elif close:
        hint = f" Close matches: {', '.join(close)}."
    else:
        hint = f" Available attachments: {', '.join(slugs[:10])}."
    return None, f"Unknown attachment {raw_doc!r}.{hint}", close


def build_doc_entry_fields(effective_slug: str, title: str, fmt: str, content: str) -> doc_text.DocEntry:
    is_md = fmt == "md"
    clean_title = " ".join(clean_multiline_text(title).split())
    return doc_text.parse_doc(
        effective_slug,
        clean_multiline_text(content),
        title=clean_title or effective_slug,
        parse_headings=is_md,
        include_h1_sections=is_md,
        preserve_leading_indent=True,
    )


def search_payloads_sync(
    payloads: list[tuple[str, str, str, str]], query: str, limit: int,
) -> list[doc_text.ChunkSearchHit]:
    entries = [build_doc_entry_fields(eff, title, fmt, content) for eff, title, fmt, content in payloads]
    return doc_text.search_entries_chunked(entries, query, limit=limit, ref_builder=attachment_ref)


def read_payload_sync(
    effective_slug: str,
    title: str,
    fmt: str,
    content: str,
    *,
    section: str | None,
    offset: int,
    max_chars: int,
    tool_name: str,
) -> doc_text.DocReadResult:
    entry = build_doc_entry_fields(effective_slug, title, fmt, content)
    return doc_text.read_entry(
        entry,
        section=section,
        offset=offset,
        max_chars=max_chars,
        tool_name=tool_name,
        ref_builder=attachment_ref,
        page_outline=True,
        min_line_break_fraction=0.5,
        preserve_leading_indent=True,
    )
