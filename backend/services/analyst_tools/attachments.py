"""Read-only analyst tools for dataset note attachments and linked library docs
(`search_attachments`, `read_attachment`)."""
from pydantic import Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import Dataset
from backend.services.analyst_context import ContextItem, tool_result_budget
from backend.services.analyst_context.contracts import TOOL_ITEM_MAX_CHARS, _clean
from backend.services.analyst_tools.contracts import Outcome, ToolCtx, _Args, _fail

_SEARCH_HIT_MAX_CHARS = 400
_OUTER_HEADER_RESERVE = 150
_META_LINE_MAX_CHARS = 220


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
    section: str | None = Field(default=None, min_length=1, max_length=500)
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

    res = await note_attachments_service.search_dataset_attachments(
        db, ds.id, args.query, doc=args.doc, limit=args.limit,
    )
    if not res.ok:
        return _fail(res.error or "Unknown attachment.")

    hits = res.hits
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
        if hit.anchor:
            label = f"[{ref}] — {title} · {heading}"
        elif hit.offset is not None:
            loc = f" · {heading}" if heading and heading != title else ""
            label = f"[{ref}] (offset={hit.offset}) — {title}{loc}"
        else:
            label = f"[{ref}] — {title}"
        line = f"{label}: {excerpt}" if excerpt else label
        items.append(ContextItem(
            "notes", line, prefix="- ", multiline=True, max_chars=_SEARCH_HIT_MAX_CHARS,
        ))
    items.append(ContextItem(
        "notes",
        'Call read_attachment(doc="<slug>", section="<anchor>"), '
        'read_attachment(doc="<slug>", offset=<offset>), or '
        'read_attachment(doc="<slug>") to read a match in full.',
    ))
    return Outcome(items)


async def _read_attachment(
    db: AsyncSession, ds: Dataset, args: ReadAttachmentArgs, ctx: ToolCtx,
) -> Outcome:
    from backend.services import doc_text, note_attachments_service

    def _fact_header_for(res: doc_text.DocReadResult) -> str:
        range_note = (
            f" (chars {res.offset}–{res.next_offset or res.total_chars} of {res.total_chars})"
            if (res.offset > 0 or res.next_offset is not None)
            else ""
        )
        if res.mode == "outline":
            return f"Attachment outline: [{res.doc_slug}]{range_note}"
        if res.mode == "section":
            return f"Attachment section: [{res.doc_slug}]{range_note}"
        if res.mode == "paged":
            return f"Attachment page: [{res.doc_slug}]{range_note}"
        return f"Attachment: [{res.doc_slug}]"

    def _data_meta_for(res: doc_text.DocReadResult) -> str:
        if res.mode == "section":
            if res.is_intro:
                return f"[{res.doc_slug}] — {res.doc_title} · Intro"
            return f"[{res.doc_slug}#{res.anchor}] — {res.doc_title} · {res.heading}"
        return f"[{res.doc_slug}] — {res.doc_title}"

    budget = tool_result_budget("Result of read_attachment", ctx.max_chars)
    content_budget = max(
        400, min(doc_text.DEFAULT_READ_MAX_CHARS, budget - _OUTER_HEADER_RESERVE - _META_LINE_MAX_CHARS - 8),
    )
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

    header = _fact_header_for(res)
    header_len = len(_clean(header, TOOL_ITEM_MAX_CHARS)) + 3  # "- " + cleaned + "\n"
    body_cap = max(200, budget - header_len - 1)
    # Content was cleaned before slicing, so `len(res.content)` equals its rendered length.
    # Place doc title and section heading inside `<dataset-data>` without trimming `res.content`.
    meta_room = min(_META_LINE_MAX_CHARS, body_cap - len(res.content) - 1)
    if meta_room >= 20:
        meta_line = _clean(_data_meta_for(res), meta_room)
        payload = f"{meta_line}\n{res.content}" if res.content else meta_line
    else:
        payload = res.content
    return Outcome([
        ContextItem("notes", header),
        ContextItem("notes", payload, multiline=True, max_chars=body_cap),
    ])
