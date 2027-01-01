"""Storage, ingestion, library linking, and search/read service for dataset note attachments.

Attachments hold long-form reference material (Markdown, plain text, PDF, YAML, JSON,
CSV, TOML) that belongs either to one dataset (`dataset_id` set) or to the app-wide
shared library (`dataset_id` NULL) and can be live-linked into any number of datasets.

`NoteAttachment.content` is a deferred column: listing paths never load it, and every
read/search/edit path that touches `content` passes `undefer(NoteAttachment.content)`.
"""
from __future__ import annotations

import asyncio
import io
import re
import unicodedata
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

from fastapi import HTTPException, UploadFile
from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from backend.database import utcnow
from backend.models import Dataset
from backend.models.note_attachments import DatasetLibraryAttachment, NoteAttachment
from backend.services import doc_text
from backend.services.analyst_context.contracts import base_name
from backend.services.note_attachments_query import (
    read_payload_sync,
    resolve_target_attachment,
    search_payloads_sync,
)

MAX_UPLOAD_BYTES = 25 * 1024 * 1024
_UPLOAD_CHUNK_BYTES = 64 * 1024

ALLOWED_EXTENSIONS: dict[str, str] = {
    ".md": "md",
    ".markdown": "md",
    ".txt": "txt",
    ".pdf": "pdf",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".json": "json",
    ".csv": "csv",
    ".toml": "toml",
}
ALLOWED_FORMATS: frozenset[str] = frozenset(ALLOWED_EXTENSIONS.values())
PASTE_FORMATS: frozenset[str] = frozenset({"md", "txt", "yaml", "json", "csv", "toml"})

TITLE_MAX_LEN = 200
SUMMARY_MAX_LEN = 300
FILENAME_MAX_LEN = 255
SLUG_MAX_LEN = 80

AttachmentScope = Literal["dataset", "library"]


@dataclass(frozen=True)
class AttachmentSummary:
    id: str
    dataset_id: str | None
    scope: AttachmentScope
    slug: str
    effective_slug: str
    title: str
    filename: str | None
    format: str
    summary: str
    char_count: int
    linked_dataset_count: int
    linked: bool
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class AttachmentDetail(AttachmentSummary):
    content: str


@dataclass(frozen=True)
class AttachmentSearchResult:
    ok: bool
    hits: list[doc_text.ChunkSearchHit]
    error: str | None = None


class _PdfExtractionError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _sanitize_filename(raw: str | None) -> str | None:
    if not raw:
        return None
    cleaned = base_name(raw).replace("\x00", "").strip()
    if not cleaned:
        return None
    if len(cleaned) <= FILENAME_MAX_LEN:
        return cleaned
    p = Path(cleaned)
    suffix = p.suffix[:32]
    return f"{p.stem[: max(1, FILENAME_MAX_LEN - len(suffix))]}{suffix}"


def _derive_slug_base(title: str) -> str:
    norm = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode("ascii").lower()
    collapsed = re.sub(r"[\s_-]+", "-", re.sub(r"[^a-z0-9\s-]", "", norm)).strip("-")
    return collapsed[: SLUG_MAX_LEN - 8].rstrip("-") or "doc"


def _dedupe_slug(base: str, used: set[str], *, prefix: str = "") -> str:
    root = f"{prefix}{base}" if prefix else base
    if len(root) > SLUG_MAX_LEN:
        root = root[:SLUG_MAX_LEN].rstrip("-") or "doc"
    if root not in used:
        used.add(root)
        return root
    n = 2
    while True:
        suffix = f"-{n}"
        cand = f"{root[: SLUG_MAX_LEN - len(suffix)].rstrip('-') or 'doc'}{suffix}"
        if cand not in used:
            used.add(cand)
            return cand
        n += 1


async def _unique_scope_slug(
    db: AsyncSession, title: str, *, dataset_id: str | None, exclude_id: str | None = None,
) -> str:
    q = select(NoteAttachment.slug).where(
        NoteAttachment.dataset_id.is_(None) if dataset_id is None else NoteAttachment.dataset_id == dataset_id
    )
    if exclude_id is not None:
        q = q.where(NoteAttachment.id != exclude_id)
    existing = set((await db.execute(q)).scalars().all())
    return _dedupe_slug(_derive_slug_base(title), existing)


def _normalize_content(text: str) -> str:
    if "\x00" in text:
        raise HTTPException(400, "Attachment text cannot contain NUL bytes.")
    # Drop any unpaired UTF-16 surrogates (e.g. broken PDF font maps) so UTF-8/SQLite never 500s.
    text = text.encode("utf-8", errors="ignore").decode("utf-8")
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    normalized = "\n".join(lines)
    if not normalized.strip():
        raise HTTPException(422, "Attachment content cannot be empty.")
    return normalized


def _validate_title(raw: str) -> str:
    title = raw.strip()
    if not title:
        raise HTTPException(422, "Attachment title cannot be empty.")
    if len(title) > TITLE_MAX_LEN:
        raise HTTPException(422, f"Attachment title cannot exceed {TITLE_MAX_LEN} characters.")
    return title


def _validate_summary(raw: str) -> str:
    summary = raw.strip()
    if len(summary) > SUMMARY_MAX_LEN:
        raise HTTPException(422, f"Attachment summary cannot exceed {SUMMARY_MAX_LEN} characters.")
    return summary


async def _require_dataset(db: AsyncSession, dataset_id: str) -> None:
    if await db.get(Dataset, dataset_id) is None:
        raise HTTPException(404, "Dataset not found")


async def _read_upload_bytes(upload: UploadFile) -> bytes:
    limit = MAX_UPLOAD_BYTES
    buf = bytearray()
    while True:
        chunk = await upload.read(_UPLOAD_CHUNK_BYTES)
        if not chunk:
            break
        if len(buf) + len(chunk) > limit:
            mb = limit / (1024 * 1024)
            cap_label = f"{int(mb)} MB" if mb >= 1 and mb.is_integer() else f"{limit:,} bytes"
            raise HTTPException(413, f"Uploaded file exceeds the {cap_label} size limit.")
        buf.extend(chunk)
    return bytes(buf)


def _decode_text_bytes(raw: bytes) -> str:
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")) and not raw.startswith(b"\xff\xfe\x00\x00"):
        try:
            decoded = raw.decode("utf-16")
        except UnicodeDecodeError:
            raise HTTPException(400, "Could not decode UTF-16 text file.") from None
        if "\x00" in decoded:
            raise HTTPException(400, "File contains binary NUL bytes and cannot be imported as text.")
        return decoded
    if b"\x00" in raw:
        raise HTTPException(400, "File contains binary NUL bytes and cannot be imported as text.")
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise HTTPException(400, "Could not decode file as UTF-8 or Windows-1252 text.")


def _extract_pdf_text_sync(raw: bytes) -> str:
    from pypdf import PdfReader
    from pypdf.errors import DependencyError

    if not raw:
        raise _PdfExtractionError(422, "Uploaded PDF file is empty.")
    aes_msg = (
        "This PDF uses AES encryption and cannot be opened without the cryptography "
        "package; install cryptography or remove encryption before uploading."
    )
    try:
        reader = PdfReader(io.BytesIO(raw))
        if reader.is_encrypted:
            if not reader.decrypt(""):
                raise _PdfExtractionError(
                    422, "Encrypted PDFs are not supported; remove password protection before uploading.",
                )
    except _PdfExtractionError:
        raise
    except DependencyError as exc:
        raise _PdfExtractionError(422, aes_msg) from exc
    except Exception as exc:
        raise _PdfExtractionError(400, f"Could not read PDF file: {exc}") from exc

    pages: list[str] = []
    try:
        total_pages = len(reader.pages)
        for idx, page in enumerate(reader.pages, start=1):
            raw_text = (page.extract_text() or "").replace("\x00", "")
            # Drop unpaired UTF-16 surrogates from broken PDF font maps.
            clean_page = raw_text.encode("utf-8", errors="ignore").decode("utf-8").strip()
            if clean_page:
                pages.append(f"--- Page {idx} ---\n{clean_page}" if total_pages > 1 else clean_page)
    except DependencyError as exc:
        raise _PdfExtractionError(422, aes_msg) from exc
    except Exception as exc:
        raise _PdfExtractionError(400, f"Failed to extract text from PDF: {exc}") from exc

    if not pages:
        raise _PdfExtractionError(
            422, "PDF contains no selectable text (it may be scanned or image-only).",
        )
    return "\n\n".join(pages)


async def _linked_counts(db: AsyncSession, attachment_ids: list[str]) -> dict[str, int]:
    if not attachment_ids:
        return {}
    stmt = (
        select(DatasetLibraryAttachment.attachment_id, func.count())
        .where(DatasetLibraryAttachment.attachment_id.in_(attachment_ids))
        .group_by(DatasetLibraryAttachment.attachment_id)
    )
    return {aid: int(cnt) for aid, cnt in (await db.execute(stmt)).all()}


def _to_summary(
    row: NoteAttachment, *, effective_slug: str, linked_dataset_count: int, linked: bool,
) -> AttachmentSummary:
    return AttachmentSummary(
        id=row.id,
        dataset_id=row.dataset_id,
        scope="library" if row.dataset_id is None else "dataset",
        slug=row.slug,
        effective_slug=effective_slug,
        title=row.title,
        filename=row.filename,
        format=row.format,
        summary=row.summary,
        char_count=row.char_count,
        linked_dataset_count=linked_dataset_count,
        linked=linked,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _to_detail(summary: AttachmentSummary, content: str) -> AttachmentDetail:
    return AttachmentDetail(**asdict(summary), content=content)


def _order_cols():
    return (func.lower(NoteAttachment.title), NoteAttachment.created_at, NoteAttachment.id)


async def _load_dataset_rows(
    db: AsyncSession, dataset_id: str, *, with_content: bool = False,
) -> list[tuple[NoteAttachment, str, int, bool]]:
    """Return `(row, effective_slug, linked_dataset_count, linked)`: private docs first,
    then linked shared library docs, each ordered by `(lower(title), created_at, id)`."""
    opts = [undefer(NoteAttachment.content)] if with_content else []
    order = _order_cols()

    private_rows = list((await db.execute(
        select(NoteAttachment).options(*opts).where(NoteAttachment.dataset_id == dataset_id).order_by(*order)
    )).scalars().all())
    linked_rows = list((await db.execute(
        select(NoteAttachment)
        .options(*opts)
        .join(DatasetLibraryAttachment, DatasetLibraryAttachment.attachment_id == NoteAttachment.id)
        .where(DatasetLibraryAttachment.dataset_id == dataset_id, NoteAttachment.dataset_id.is_(None))
        .order_by(*order)
    )).scalars().all())
    counts = await _linked_counts(db, [r.id for r in linked_rows])

    used_slugs: set[str] = set()
    result: list[tuple[NoteAttachment, str, int, bool]] = []
    for row in private_rows:
        result.append((row, _dedupe_slug(row.slug, used_slugs), 0, False))
    for row in linked_rows:
        if row.slug not in used_slugs:
            used_slugs.add(row.slug)
            eff = row.slug
        else:
            eff = _dedupe_slug(row.slug, used_slugs, prefix="lib-")
        result.append((row, eff, counts.get(row.id, 0), True))
    return result


async def list_dataset_attachments(db: AsyncSession, dataset_id: str) -> list[AttachmentSummary]:
    """List dataset-private and linked shared library docs in deterministic order."""
    rows = await _load_dataset_rows(db, dataset_id, with_content=False)
    return [_to_summary(r, effective_slug=eff, linked_dataset_count=cnt, linked=lnk) for r, eff, cnt, lnk in rows]


async def has_dataset_attachments(db: AsyncSession, dataset_id: str) -> bool:
    """Fast EXISTS check for whether `dataset_id` has any private or linked attachments."""
    priv = select(1).where(NoteAttachment.dataset_id == dataset_id).exists()
    lnk = select(1).where(DatasetLibraryAttachment.dataset_id == dataset_id).exists()
    return bool(await db.scalar(select(or_(priv, lnk))))


async def list_library_attachments(
    db: AsyncSession, dataset_id: str | None = None,
) -> list[AttachmentSummary]:
    """List all shared library documents with `linked_dataset_count` and per-dataset `linked` flag."""
    rows = list((await db.execute(
        select(NoteAttachment).where(NoteAttachment.dataset_id.is_(None)).order_by(*_order_cols())
    )).scalars().all())
    counts = await _linked_counts(db, [r.id for r in rows])
    linked_ids: set[str] = set()
    if dataset_id is not None and rows:
        linked_ids = set((await db.execute(
            select(DatasetLibraryAttachment.attachment_id).where(
                DatasetLibraryAttachment.dataset_id == dataset_id
            )
        )).scalars().all())
    return [
        _to_summary(r, effective_slug=r.slug, linked_dataset_count=counts.get(r.id, 0), linked=r.id in linked_ids)
        for r in rows
    ]


async def _create_attachment_row(
    db: AsyncSession,
    *,
    dataset_id: str | None,
    title: str,
    content: str,
    fmt: str,
    summary: str,
    filename: str | None,
) -> AttachmentDetail:
    if dataset_id is not None:
        await _require_dataset(db, dataset_id)
    clean_title = _validate_title(title)
    clean_summary = _validate_summary(summary)
    normalized = _normalize_content(content)
    slug = await _unique_scope_slug(db, clean_title, dataset_id=dataset_id)

    row = NoteAttachment(
        dataset_id=dataset_id, slug=slug, title=clean_title, filename=filename,
        format=fmt, summary=clean_summary, char_count=len(normalized), content=normalized,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row, attribute_names=["id", "created_at", "updated_at"])
    return _to_detail(
        _to_summary(row, effective_slug=row.slug, linked_dataset_count=0, linked=False), normalized,
    )


async def create_pasted_attachment(
    db: AsyncSession,
    *,
    dataset_id: str | None,
    title: str,
    content: str,
    format: str = "md",
    summary: str = "",
) -> AttachmentDetail:
    fmt = format.strip().lower()
    if fmt not in PASTE_FORMATS:
        raise HTTPException(422, f"Unsupported paste format {format!r}. Allowed: {', '.join(sorted(PASTE_FORMATS))}.")
    if len(content.encode("utf-8")) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "Attachment content exceeds the maximum size limit.")
    return await _create_attachment_row(
        db, dataset_id=dataset_id, title=title, content=content, fmt=fmt, summary=summary, filename=None,
    )


async def create_uploaded_attachment(
    db: AsyncSession,
    *,
    dataset_id: str | None,
    upload: UploadFile,
    title: str | None = None,
    summary: str = "",
) -> AttachmentDetail:
    if dataset_id is not None:
        await _require_dataset(db, dataset_id)
    clean_filename = _sanitize_filename(upload.filename)
    if not clean_filename:
        raise HTTPException(400, "Uploaded file must have a valid filename.")

    ext = Path(clean_filename).suffix.lower()
    fmt = ALLOWED_EXTENSIONS.get(ext)
    if fmt is None:
        allowed = ", ".join(sorted(ALLOWED_EXTENSIONS))
        raise HTTPException(400, f"Unsupported file extension {ext or '(none)'!r}. Allowed: {allowed}.")

    raw_bytes = await _read_upload_bytes(upload)
    if not raw_bytes:
        raise HTTPException(422, "Uploaded file is empty.")

    if fmt == "pdf":
        try:
            extracted = await asyncio.to_thread(_extract_pdf_text_sync, raw_bytes)
        except _PdfExtractionError as exc:
            raise HTTPException(exc.status_code, exc.detail) from None
    else:
        extracted = _decode_text_bytes(raw_bytes)

    derived_title = (title or "").strip()
    if not derived_title:
        stem = Path(clean_filename).stem.replace("_", " ").replace("-", " ").strip()
        derived_title = (stem or "Untitled")[:TITLE_MAX_LEN]

    return await _create_attachment_row(
        db, dataset_id=dataset_id, title=derived_title, content=extracted,
        fmt=fmt, summary=summary, filename=clean_filename,
    )


async def get_attachment_detail(
    db: AsyncSession, attachment_id: str, *, dataset_id: str | None = None,
) -> AttachmentDetail:
    """Return detail with `content` for a dataset-private/linked doc or a library doc."""
    if dataset_id is not None:
        await _require_dataset(db, dataset_id)
        rows = await _load_dataset_rows(db, dataset_id, with_content=False)
        match = next(((r, eff, cnt, lnk) for r, eff, cnt, lnk in rows if r.id == attachment_id), None)
        if match is None:
            raise HTTPException(404, "Attachment not found")
        _meta, eff, cnt, linked = match
        loaded = await db.scalar(
            select(NoteAttachment).options(undefer(NoteAttachment.content)).where(NoteAttachment.id == attachment_id)
        )
        if loaded is None:
            raise HTTPException(404, "Attachment not found")
        return _to_detail(_to_summary(loaded, effective_slug=eff, linked_dataset_count=cnt, linked=linked), loaded.content)

    loaded = await db.scalar(
        select(NoteAttachment)
        .options(undefer(NoteAttachment.content))
        .where(NoteAttachment.id == attachment_id, NoteAttachment.dataset_id.is_(None))
    )
    if loaded is None:
        raise HTTPException(404, "Library attachment not found")
    cnt = (await _linked_counts(db, [loaded.id])).get(loaded.id, 0)
    return _to_detail(_to_summary(loaded, effective_slug=loaded.slug, linked_dataset_count=cnt, linked=False), loaded.content)


async def update_attachment(
    db: AsyncSession,
    attachment_id: str,
    *,
    dataset_id: str | None,
    title: str | None = None,
    summary: str | None = None,
    content: str | None = None,
) -> AttachmentDetail:
    """Update title, summary, and/or content of a dataset-private or library attachment."""
    q = select(NoteAttachment).options(undefer(NoteAttachment.content)).where(NoteAttachment.id == attachment_id)
    if dataset_id is None:
        q = q.where(NoteAttachment.dataset_id.is_(None))
    else:
        await _require_dataset(db, dataset_id)
        q = q.where(NoteAttachment.dataset_id == dataset_id)

    row = await db.scalar(q)
    if row is None:
        raise HTTPException(404, "Attachment not found")

    changed = False
    if title is not None:
        clean_title = _validate_title(title)
        if clean_title != row.title:
            row.title = clean_title
            row.slug = await _unique_scope_slug(db, clean_title, dataset_id=row.dataset_id, exclude_id=row.id)
            changed = True
    if summary is not None:
        clean_summary = _validate_summary(summary)
        if clean_summary != row.summary:
            row.summary = clean_summary
            changed = True
    if content is not None:
        if len(content.encode("utf-8")) > MAX_UPLOAD_BYTES:
            raise HTTPException(413, "Attachment content exceeds the maximum size limit.")
        normalized = _normalize_content(content)
        if normalized != row.content:
            row.content = normalized
            row.char_count = len(normalized)
            changed = True

    final_content = row.content
    if changed:
        row.updated_at = utcnow()
        await db.commit()
        await db.refresh(row, attribute_names=["updated_at"])

    cnt = (await _linked_counts(db, [row.id])).get(row.id, 0) if row.dataset_id is None else 0
    return _to_detail(_to_summary(row, effective_slug=row.slug, linked_dataset_count=cnt, linked=False), final_content)


async def delete_attachment(db: AsyncSession, attachment_id: str, *, dataset_id: str | None) -> None:
    """Delete a dataset-private or shared library attachment (library delete cascades links)."""
    q = select(NoteAttachment).where(NoteAttachment.id == attachment_id)
    if dataset_id is None:
        q = q.where(NoteAttachment.dataset_id.is_(None))
    else:
        await _require_dataset(db, dataset_id)
        q = q.where(NoteAttachment.dataset_id == dataset_id)

    row = await db.scalar(q)
    if row is None:
        raise HTTPException(404, "Attachment not found")
    await db.delete(row)
    await db.commit()


async def link_library_attachment(
    db: AsyncSession, dataset_id: str, attachment_id: str,
) -> AttachmentSummary:
    """Idempotently link a shared library attachment to a dataset."""
    await _require_dataset(db, dataset_id)
    att = await db.get(NoteAttachment, attachment_id)
    if att is None:
        raise HTTPException(404, "Library attachment not found")
    if att.dataset_id is not None:
        raise HTTPException(400, "Only shared library attachments can be linked to datasets.")

    if await db.get(DatasetLibraryAttachment, (dataset_id, attachment_id)) is None:
        db.add(DatasetLibraryAttachment(dataset_id=dataset_id, attachment_id=attachment_id))
        await db.commit()

    for row, eff, cnt, linked in await _load_dataset_rows(db, dataset_id, with_content=False):
        if row.id == attachment_id:
            return _to_summary(row, effective_slug=eff, linked_dataset_count=cnt, linked=linked)
    raise HTTPException(404, "Library attachment not found")


async def unlink_library_attachment(db: AsyncSession, dataset_id: str, attachment_id: str) -> None:
    """Idempotently unlink a shared library attachment from a dataset."""
    await _require_dataset(db, dataset_id)
    await db.execute(
        delete(DatasetLibraryAttachment).where(
            DatasetLibraryAttachment.dataset_id == dataset_id,
            DatasetLibraryAttachment.attachment_id == attachment_id,
        )
    )
    await db.commit()


# --- Analyst search & read helpers -------------------------------------------


async def search_dataset_attachments(
    db: AsyncSession,
    dataset_id: str,
    query: str,
    *,
    doc: str | None = None,
    limit: int = doc_text.DEFAULT_SEARCH_LIMIT,
) -> AttachmentSearchResult:
    """Search across all dataset-private and linked library attachments (or one named `doc`)."""
    if doc is not None and doc.strip():
        meta_rows = await _load_dataset_rows(db, dataset_id, with_content=False)
        matched, err, _sug = resolve_target_attachment(meta_rows, doc)
        if matched is None:
            return AttachmentSearchResult(ok=False, hits=[], error=err or f"Unknown attachment {doc!r}.")
        meta_row, eff_slug, _cnt, _lnk = matched
        loaded = await db.scalar(
            select(NoteAttachment).options(undefer(NoteAttachment.content)).where(NoteAttachment.id == meta_row.id)
        )
        if loaded is None:
            return AttachmentSearchResult(ok=False, hits=[], error=f"Attachment {doc!r} is no longer available.")
        payloads = [(eff_slug, loaded.title, loaded.format, loaded.content)]
    else:
        rows = await _load_dataset_rows(db, dataset_id, with_content=True)
        if not rows:
            return AttachmentSearchResult(ok=True, hits=[])
        payloads = [(eff, row.title, row.format, row.content) for row, eff, _cnt, _lnk in rows]

    hits = await asyncio.to_thread(search_payloads_sync, payloads, query, limit)
    return AttachmentSearchResult(ok=True, hits=hits)


async def read_dataset_attachment(
    db: AsyncSession,
    dataset_id: str,
    doc: str,
    *,
    section: str | None = None,
    offset: int = 0,
    max_chars: int = doc_text.DEFAULT_READ_MAX_CHARS,
    tool_name: str = "read_attachment",
) -> doc_text.DocReadResult:
    """Read an attachment (short full doc, Markdown outline/section, or heading-free offset paging)."""
    rows = await _load_dataset_rows(db, dataset_id, with_content=False)
    matched, err, suggestions = resolve_target_attachment(rows, doc)
    if matched is None:
        return doc_text.DocReadResult(
            ok=False, mode="error", error=err or f"Unknown attachment {doc!r}.", suggestions=suggestions,
        )

    meta_row, eff_slug, _cnt, _lnk = matched
    loaded = await db.scalar(
        select(NoteAttachment).options(undefer(NoteAttachment.content)).where(NoteAttachment.id == meta_row.id)
    )
    if loaded is None:
        return doc_text.DocReadResult(ok=False, mode="error", error=f"Attachment {doc!r} is no longer available.")

    return await asyncio.to_thread(
        read_payload_sync,
        eff_slug,
        loaded.title,
        loaded.format,
        loaded.content,
        section=section,
        offset=offset,
        max_chars=max_chars,
        tool_name=tool_name,
    )
