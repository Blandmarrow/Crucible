"""Sampling, counting, and vision image-viewing tools (`sample_captions`,
`count_images`, `view_images`)."""
import json
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import Field, ValidationError, ValidationInfo, model_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import Dataset, Image
from backend.schemas.health import FilterSpec
from backend.services import analyst_refs
from backend.services.analyst_context import (
    TOOL_LOOP_LIMIT_MAX,
    ContextItem,
    ImageItem,
    base_name,
)
from backend.services.analyst_images import VIEW_PER_CALL, VIEW_PER_REPLY
from backend.services.analyst_tools.contracts import (
    ANALYST_SORT_FIELDS,
    IMAGE_NUMBER_MAX,
    SAMPLE_MAX,
    _SCORE_COLUMNS,
    Outcome,
    ToolCtx,
    _Args,
    _effective_sort_order,
    _fail,
    _sort_privacy_refusal,
    _unscored_note,
)
from backend.services.analyst_tools.filter_models import (
    ToolFilter,
    _merge_filters,
    _validation_message,
)
from backend.services.analyst_tools.filter_resolve import (
    _filter_params,
    _filter_refusal,
    _finding_spec,
    _load_stored_filter,
    _stored_refusal,
    resolve_filter,
    stratified_page,
)

PAGES_MAX = 1_000


class SampleCaptionsArgs(_Args):
    finding_id: str | None = Field(default=None, min_length=1, max_length=64)
    filter_number: int | None = Field(default=None, ge=1, le=IMAGE_NUMBER_MAX)
    limit: int = Field(default=SAMPLE_MAX, ge=1, le=SAMPLE_MAX)
    page: int = Field(default=1, ge=1, le=PAGES_MAX)

    @model_validator(mode="after")
    def _one_scope(self):
        if self.finding_id is not None and self.filter_number is not None:
            raise ValueError("give at most one of finding_id or filter_number")
        return self


@dataclass(frozen=True)
class _Page:
    total: int  # how many images match
    pages: int
    ids: list[str]  # the page's image ids, shortest caption first or rank-ordered
    order_note: str = "spread across caption lengths"
    unscored: int = 0


async def _sample_page(
    db: AsyncSession, ds: Dataset, spec: FilterSpec | None, scope: str, limit: int, page: int,
    *, sort_by: str | None = None, sort_order: str | None = None,
) -> "_Page | Outcome":
    """One page of images `spec` selects: ordered via `_apply_image_ordering` when
    `sort_by` is given, ordered by `content_group_rank` when `spec` carries `content_group`
    (most typical first by default, least typical first when `content_typical == 'least'`),
    ordered by set rank when `spec` carries `image_set`, or a fixed stratified sample across
    caption lengths otherwise. Returns `_Page` or an `Outcome` (no match, page past end,
    refused filter)."""
    from fastapi import HTTPException
    from sqlalchemy import literal_column

    from backend.services import content_groups_service
    from backend.services.image_filters import _apply_image_filters, _apply_image_ordering

    params, spec_values = await _filter_params(ds, spec)
    if params is None:
        return _fail(spec_values)
    try:
        if sort_by is not None and sort_by in _SCORE_COLUMNS:
            cnt_row = (await db.execute(
                _apply_image_filters(
                    select(func.count(), func.count(getattr(Image, sort_by))).select_from(Image),
                    params,
                )
            )).one()
            n, scored = int(cnt_row[0] or 0), int(cnt_row[1] or 0)
            unscored = n - scored
        else:
            n = int(await db.scalar(_apply_image_filters(select(func.count()).select_from(Image), params)) or 0)
            unscored = 0
        if not n:
            return Outcome([ContextItem("numbers", f"No images match {scope}.", own=True)])
        k = min(limit, n)
        if sort_by is not None:
            pages = (n + k - 1) // k
            if page > pages:
                return _fail(f"{n} images match {scope}, {pages} page{'s' if pages != 1 else ''} of {k}; "
                             f"page {page} is past the end.")
            eff_order = _effective_sort_order(sort_by, sort_order)
            q = (
                _apply_image_ordering(
                    _apply_image_filters(select(Image.id), params), sort_by, eff_order, nulls_last=True,
                )
                .offset((page - 1) * k)
                .limit(k)
            )
            ids = list((await db.scalars(q)).all())
            return _Page(
                total=n, pages=pages, ids=ids, order_note=f"ordered by {sort_by} ({eff_order})", unscored=unscored,
            )
        if spec is not None and spec.content_group:
            pages = (n + k - 1) // k
            if page > pages:
                return _fail(f"{n} images match {scope}, {pages} page{'s' if pages != 1 else ''} of {k}; "
                             f"page {page} is past the end.")
            descending = spec.content_typical == "least"
            rank_col = content_groups_service.rank_subquery(spec.content_group)
            rowid_col = literal_column("images.rowid")
            direction = rank_col.desc() if descending else rank_col.asc()
            tie = rowid_col.desc() if descending else rowid_col.asc()
            q = (
                _apply_image_filters(select(Image.id), params)
                .order_by(direction.nulls_last(), tie)
                .offset((page - 1) * k)
                .limit(k)
            )
            ids = list((await db.scalars(q)).all())
            note = "ordered least typical first" if descending else "ordered most typical first"
            return _Page(total=n, pages=pages, ids=ids, order_note=note)
        if spec is not None and spec.image_set:
            from backend.services import image_set_service

            pages = (n + k - 1) // k
            if page > pages:
                return _fail(f"{n} images match {scope}, {pages} page{'s' if pages != 1 else ''} of {k}; "
                             f"page {page} is past the end.")
            rank_col = image_set_service.rank_subquery(spec.image_set, dataset_id=ds.id)
            rowid_col = literal_column("images.rowid")
            q = (
                _apply_image_filters(select(Image.id), params)
                .order_by(rank_col.asc().nulls_last(), rowid_col.asc())
                .offset((page - 1) * k)
                .limit(k)
            )
            ids = list((await db.scalars(q)).all())
            return _Page(total=n, pages=pages, ids=ids, order_note="ordered by set rank")
        # `k` is in the seed, as the strata depend on it: a page is the same page only
        # for the same limit, which the tool's description asks the model to keep.
        picks, pages = stratified_page(n, k, page, f"{ds.id}:{k}:{json.dumps(spec_values, sort_keys=True)}")
        if not picks:
            return _fail(f"{n} images match {scope}, {pages} page{'s' if pages != 1 else ''} of {k}; "
                         f"page {page} is past the end.")
        tokens = func.coalesce(Image.caption_token_count, 0)
        ranked = _apply_image_filters(
            select(Image.id, func.row_number().over(order_by=(tokens, Image.id)).label("rn")), params
        ).subquery()
    except HTTPException as exc:
        return _fail(f"The filter was refused: {exc.detail}")
    order = {
        row_id: rn for row_id, rn in (await db.execute(
            select(ranked.c.id, ranked.c.rn).where(ranked.c.rn.in_(picks)))).all()
    }
    return _Page(total=n, pages=pages, ids=sorted(order, key=lambda i: order[i]))


def _paged(page: int, pages: int) -> str:
    return (f" Page {page} of {min(pages, PAGES_MAX)}; a later page with the same limit shows others."
            if pages > 1 else "")


async def _sample_captions(db: AsyncSession, ds: Dataset, args: SampleCaptionsArgs, ctx: ToolCtx) -> Outcome:
    scope = "the whole dataset"
    spec: FilterSpec | None = None
    if args.finding_id is not None:
        spec, scope, instead = await _finding_spec(db, ds, args.finding_id)
        if instead is not None:
            return instead
    elif args.filter_number is not None:
        stored, instead = await _load_stored_filter(db, ds.id, ctx.chat_id, args.filter_number, ctx.privacy)
        if instead is not None:
            return instead
        assert stored is not None
        spec = FilterSpec(**stored)
        scope = f"[[filter:{args.filter_number}]]"
    got = await _sample_page(db, ds, spec, scope, args.limit, args.page)
    if isinstance(got, Outcome):
        return got
    order = {image_id: i for i, image_id in enumerate(got.ids)}
    found = sorted((await db.execute(
        select(Image.id, Image.filename, Image.caption_text).where(Image.id.in_(got.ids)))).all(),
        key=lambda r: order[r[0]])
    numbers = await analyst_refs.number_images(db, ctx.chat_id, [r[0] for r in found])
    items = [ContextItem(
        "numbers", f"{got.total} images match {scope}; {len(found)} sampled, {got.order_note}."
                   f"{_paged(args.page, got.pages)}",
        own=True)]
    for image_id, filename, caption in found:
        items.append(ContextItem("captions", (caption or "").strip() or "(no caption)",
                                 label=base_name(filename or ""), label_category="file_names",
                                 prefix=f"[[image:{numbers[image_id]}]] "))
    return Outcome(items)


class CountImagesArgs(_Args):
    filter: ToolFilter | None = None
    filter_number: int | None = Field(default=None, ge=1, le=IMAGE_NUMBER_MAX)

    @model_validator(mode="after")
    def _need_scope(self):
        if self.filter is None and self.filter_number is None:
            raise ValueError("give filter, or filter_number with filter")
        return self


async def _count_images(db: AsyncSession, ds: Dataset, args: CountImagesArgs, ctx: ToolCtx) -> Outcome:
    from fastapi import HTTPException

    from backend.services.image_filters import _apply_image_filters

    base: dict = {}
    if args.filter_number is not None:
        stored, instead = await _load_stored_filter(db, ds.id, ctx.chat_id, args.filter_number, ctx.privacy)
        if instead is not None:
            return instead
        assert stored is not None
        base = stored

    added: dict = {}
    if args.filter is not None:
        refusal = _filter_refusal(args.filter, ctx.privacy)
        if refusal:
            return _fail(refusal)
        resolved, instead = await resolve_filter(
            db, args.filter, dataset_id=ds.id, chat_id=ctx.chat_id, privacy=ctx.privacy
        )
        if instead is not None:
            return instead
        if resolved is not None:
            added = resolved.model_dump(exclude_none=True)

    merged, merge_err = _merge_filters(base, added)
    if merge_err is not None or merged is None:
        return _fail(merge_err or "Cannot combine filters.")
    refusal = await _stored_refusal(db, ds.id, merged, ctx.privacy)
    if refusal:
        return _fail(refusal)
    try:
        spec = FilterSpec(**merged)
    except ValidationError as exc:
        return _fail("Cannot combine filters: " + _validation_message(exc))

    params, spec_values = await _filter_params(ds, spec)
    if params is None:
        return _fail(spec_values)
    try:
        n = int(await db.scalar(_apply_image_filters(select(func.count()).select_from(Image), params)) or 0)
    except HTTPException as exc:
        return _fail(f"The filter was refused: {exc.detail}")
    k = await analyst_refs.number_filter(db, ctx.chat_id, spec_values)
    desc = await analyst_refs.describe_filter_for_model(db, ctx.chat_id, ds.id, spec_values, ctx.privacy)
    if spec_values.get("image_set"):
        if any(key not in ("image_set", "image_set_part") for key in spec_values):
            kind_note = (
                f"Live filter over a fixed set (the set stays fixed; extra conditions update live): "
                f"write [[filter:{k}]] in your reply; "
                "Crucible shows it as a link that opens these images in the gallery."
            )
        else:
            kind_note = (
                f"Fixed set (its members do not update live): write [[filter:{k}]] in your reply; "
                "Crucible shows it as a link that opens these images in the gallery."
            )
    else:
        kind_note = (
            f"Live filter: write [[filter:{k}]] in your reply; "
            "Crucible shows it as a link that opens these images in the gallery."
        )
    return Outcome([
        ContextItem("numbers", f"{n} images match [[filter:{k}]].", own=True),
        # Not `own`: a `search` or visual-search phrase in it is model text, so it is cleaned.
        # Dataset names stay out, so the line carries no tags or file names.
        ContextItem("numbers", desc, prefix="The filter: "),
        ContextItem("numbers", kind_note, own=True),
    ])


class ViewImagesArgs(_Args):
    images: list[Annotated[int, Field(ge=1, le=IMAGE_NUMBER_MAX)]] | None = Field(
        default=None, min_length=1, max_length=TOOL_LOOP_LIMIT_MAX)
    filter_number: int | None = Field(default=None, ge=1, le=IMAGE_NUMBER_MAX)
    finding_id: str | None = Field(default=None, min_length=1, max_length=64)
    sort_by: Literal[ANALYST_SORT_FIELDS] | None = None  # type: ignore[valid-type]
    sort_order: Literal["asc", "desc"] | None = None
    limit: int | None = Field(default=None, ge=1, le=TOOL_LOOP_LIMIT_MAX)
    page: int = Field(default=1, ge=1, le=PAGES_MAX)

    @model_validator(mode="after")
    def _one_scope(self, info: ValidationInfo):
        given = [k for k in ("images", "filter_number", "finding_id") if getattr(self, k) is not None]
        if len(given) > 1:
            raise ValueError("give one of images, filter_number and finding_id, or none for the whole dataset")
        if self.sort_order is not None and self.sort_by is None:
            raise ValueError("sort_order requires sort_by")
        if self.images is not None and self.sort_by is not None:
            raise ValueError("sort_by applies to a filter, finding, or the whole dataset, not an explicit images list")
        cap = (info.context or {}).get("max_images", VIEW_PER_REPLY)
        if self.images is not None and len(self.images) > cap:
            raise ValueError(f"images: list should have at most {cap} item{'s' if cap != 1 else ''}")
        if self.limit is not None and self.limit > cap:
            raise ValueError(f"limit: input should be less than or equal to {cap}")
        if self.limit is None:
            self.limit = min(VIEW_PER_CALL, cap)
        return self


async def _view_images(db: AsyncSession, ds: Dataset, args: ViewImagesArgs, ctx: ToolCtx) -> Outcome:
    """Images for the model to look at (batch F3, ruling 6; Decision 25 Steps 4 & 14):
    the ones it names by number, or a page of a filter's, a finding's or the whole
    dataset's (stratified/rank-ordered by default, or sorted by `sort_by`/`sort_order`).
    One call may use all images remaining in the reply's budget. The result names each
    image; the pixels are `ImageItem`s, which `render_tool_result` lets through only while
    every image gate is open, and the loop sends after the results."""
    if ctx.in_wakeup:
        return _fail(
            "Image viewing is not available during automatic plan wakeups; "
            "summarize from the step results."
        )
    sort_refusal = _sort_privacy_refusal(args.sort_by, ctx.privacy)
    if sort_refusal:
        return _fail(sort_refusal)
    left = ctx.images_left
    max_imgs = ctx.max_images_per_reply
    if left <= 0:
        if ctx.images_window_capped:
            return _fail(
                "The model's context window has no room left for more images in this reply. "
                "Answer from what you have; to view more images, raise the model's context "
                "window, lower Max tokens, or start a new chat."
            )
        return _fail(
            f"This reply has already been shown {max_imgs} image{'s' if max_imgs != 1 else ''}, "
            "the most one reply may see. "
            "Answer from what you saw; the user can ask you to look at more in their next message."
        )
    items: list = []
    if args.images is not None:
        wanted = list(dict.fromkeys(args.images))
        found: list[tuple[int, Image]] = []
        for n in wanted:
            img, why = await analyst_refs.resolve_image(db, ctx.chat_id, ds.id, n)
            if img is None:
                items.append(ContextItem("numbers", why, own=True))
            else:
                found.append((n, img))
        if not found:
            return _fail(" ".join(i.text for i in items))
        show, held = found[:left], found[left:]
        lead = f"Showing {len(show)} image{'s' if len(show) != 1 else ''}."
        shown = [(n, img.id, img.filename) for n, img in show]
        held_ns = [n for n, _img in held]
    else:
        scope = "the whole dataset"
        spec: FilterSpec | None = None
        if args.finding_id is not None:
            spec, scope, instead = await _finding_spec(db, ds, args.finding_id)
            if instead is not None:
                return instead
        elif args.filter_number is not None:
            # Checked again: privacy may have narrowed or the target may have been replaced/deleted.
            stored, instead = await _load_stored_filter(db, ds.id, ctx.chat_id, args.filter_number, ctx.privacy)
            if instead is not None:
                return instead
            assert stored is not None
            spec = FilterSpec(**stored)
            scope = f"[[filter:{args.filter_number}]]"
        assert args.limit is not None
        got = await _sample_page(
            db, ds, spec, scope, args.limit, args.page,
            sort_by=args.sort_by, sort_order=args.sort_order,
        )
        if isinstance(got, Outcome):
            return got
        # The page is the page at `limit`, so a later call can ask for the next one; past
        # the reply's allowance, only its first images go.
        names = {row_id: name for row_id, name in (await db.execute(
            select(Image.id, Image.filename).where(Image.id.in_(got.ids)))).all()}
        numbers = await analyst_refs.number_images(db, ctx.chat_id, got.ids[:left])
        shown = [(numbers[i], i, names.get(i)) for i in got.ids[:left]]
        held_ns = []
        lead = (f"{got.total} images match {scope}; showing {len(shown)}, {got.order_note}."
                f"{_paged(args.page, got.pages)}{_unscored_note(args.sort_by, got.unscored, got.total)}")
        if len(got.ids) > left:
            if ctx.images_window_capped:
                lead += f" This page has {len(got.ids)}, but only {left} more fit in the model's context window."
            else:
                lead += (f" This page has {len(got.ids)}, but this reply may be shown only {left} more "
                         f"(at most {max_imgs} in one reply).")
    items.insert(0, ContextItem(
        "numbers", f"{lead} They follow in the next message, each after its number.", own=True))
    for n, image_id, filename in shown:
        items.append(ContextItem("numbers", f"[[image:{n}]]", own=True,
                                 label=base_name(filename or ""), label_category="file_names"))
    if held_ns:
        why_cap = (
            "no more fit in the model's context window"
            if ctx.images_window_capped
            else f"past the most one reply may see ({max_imgs})"
        )
        items.append(ContextItem("numbers", "Not shown: " + ", ".join(f"[[image:{n}]]" for n in held_ns)
                                 + f", {why_cap}.", own=True))
    items += [ImageItem(number=n, image_id=image_id) for n, image_id, _name in shown]
    return Outcome(items)
