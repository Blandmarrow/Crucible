"""Read-only analyst tools for dataset note attachments and linked library docs
(`search_attachments`, `read_attachment`)."""
from pydantic import Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import Dataset
from backend.services.analyst_context import ContextItem, tool_result_budget
from backend.services.analyst_context.contracts import (
    TOOL_ITEM_MAX_CHARS,
    _clean,
    _clean_multiline,
)
from backend.services.analyst_tools.contracts import Outcome, ToolCtx, _Args, _fail

_SEARCH_HIT_MAX_CHARS = 400


class SearchAttachmentsArgs(_Args):
    query: str = Field(min_length=1, max_length=200)
    doc: str | None = Field(default=None, min_length=1, max_length=200)
    limit: int = Field(default=6, ge=1, le=12)

    @model_validator(mode="after")
    def _not_blank(self):
        if not self.query.strip():
            raise ValueError("query must not be blank")
        if self.doc is not None and not self.doc.strip():
            raise ValueError("doc must not be blank")
        return self


class ReadAttachmentArgs(_Args):
    doc: str = Field(min_length=1, max_length=200)
    section: str | None = Field(default=None, min_length=1, max_length=120)
    offset: int = Field(default=0, ge=0, le=5_000_000)

    @model_validator(mode="after")
    def _not_blank(self):
        if not self.doc.strip():
            raise ValueError("doc must not be blank")
        if self.section is not None and not self.section.strip():
            raise ValueError("section must not be blank")
        return self


async def _search_attachments(
    db: AsyncSession, ds: Dataset, args: SearchAttachmentsArgs, ctx: ToolCtx,
) -> Outcome:
    from backend.services import note_attachments_service

    hits = await note_attachments_service.search_dataset_attachments(
        db, ds.id, args.query, doc=args.doc, limit=args.limit,
    )
    noun = "match" if len(hits) == 1 else "matches"
    items: list[ContextItem] = [
        ContextItem("notes", f"Attachments search: {len(hits)} {noun}."),
    ]
    if not hits:
        items.append(ContextItem(
            "notes",
            "No attachment sections matched. Try broader keywords, or call read_attachment "
            "with an attachment slug listed under Notes.",
        ))
        return Outcome(items)
    for hit in hits:
        ref = " ".join(hit.ref.split())
        title = " ".join(hit.doc_title.split())
        heading = " ".join(hit.heading.split())
        excerpt = " ".join(hit.excerpt.split())
        label = f"[{ref}] — {title} · {heading}" if hit.anchor else f"[{ref}] — {title}"
        line = f"{label}: {excerpt}" if excerpt else label
        items.append(ContextItem(
            "notes", line, prefix="- ", multiline=True, max_chars=_SEARCH_HIT_MAX_CHARS,
        ))
    items.append(ContextItem(
        "notes",
        'Call read_attachment(doc="<slug>", section="<anchor>") or '
        'read_attachment(doc="<slug>") to read a match in full.',
    ))
    return Outcome(items)


async def _read_attachment(
    db: AsyncSession, ds: Dataset, args: ReadAttachmentArgs, ctx: ToolCtx,
) -> Outcome:
    from backend.services import doc_text, note_attachments_service

    def _header_for(res: doc_text.DocReadResult) -> str:
        if res.mode == "outline":
            return f"Attachment outline: [{res.doc_slug}] — {res.doc_title}"
        if res.mode == "section":
            range_note = (
                f" (chars {res.offset}–{res.next_offset or res.total_chars} of {res.total_chars})"
                if (res.offset > 0 or res.next_offset is not None)
                else ""
            )
            if res.is_intro:
                return f"Attachment section: [{res.doc_slug}] — {res.doc_title} · Intro{range_note}"
            return (
                f"Attachment section: [{res.doc_slug}#{res.anchor}] — "
                f"{res.doc_title} · {res.heading}{range_note}"
            )
        if res.mode == "paged":
            range_note = f" (chars {res.offset}–{res.next_offset or res.total_chars} of {res.total_chars})"
            return f"Attachment page: [{res.doc_slug}] — {res.doc_title}{range_note}"
        return f"Attachment: [{res.doc_slug}] — {res.doc_title}"

    budget = tool_result_budget("Result of read_attachment", ctx.max_chars)
    content_budget = max(400, min(doc_text.DEFAULT_READ_MAX_CHARS, budget - 260))
    res = await note_attachments_service.read_dataset_attachment(
        db,
        ds.id,
        args.doc,
        section=args.section,
        offset=args.offset,
        max_chars=content_budget,
        tool_name="read_attachment",
    )
    if not res.ok:
        return _fail(res.error or "Attachment or section not found.")

    header = _header_for(res)
    header_len = len(_clean(header, TOOL_ITEM_MAX_CHARS)) + 3  # "- " + cleaned + "\n"
    cleaned_body_len = len(_clean_multiline(res.content, max(budget, len(res.content) + 64))) + 1
    if header_len + cleaned_body_len > budget:
        exact_budget = max(200, budget - header_len - 1 - 32)
        res = await note_attachments_service.read_dataset_attachment(
            db,
            ds.id,
            args.doc,
            section=args.section,
            offset=args.offset,
            max_chars=exact_budget,
            tool_name="read_attachment",
        )
        if not res.ok:
            return _fail(res.error or "Attachment or section not found.")
        header = _header_for(res)
        header_len = len(_clean(header, TOOL_ITEM_MAX_CHARS)) + 3

    body_cap = max(200, budget - header_len - 1)
    return Outcome([
        ContextItem("notes", header),
        ContextItem("notes", res.content, multiline=True, max_chars=body_cap),
    ])
