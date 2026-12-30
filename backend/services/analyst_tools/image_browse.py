"""Single-image inspection and compact ordered listing tools (`get_image`, `list_images`)."""
from types import SimpleNamespace
from typing import Literal

from pydantic import Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import licenses
from backend.models import Dataset, Image
from backend.schemas.health import FilterSpec
from backend.services import analyst_refs
from backend.services.analyst_context import (
    TOOL_RESULT_MAX_CHARS,
    ContextItem,
    base_name,
    format_tool_item,
    tool_result_budget,
)
from backend.services.analyst_tools.contracts import (
    ANALYST_SORT_FIELDS,
    IMAGE_NUMBER_MAX,
    LIST_IMAGES_DEFAULT,
    LIST_IMAGES_MAX,
    LIST_OFFSET_MAX,
    _SCORE_COLUMNS,
    Outcome,
    ToolCtx,
    _Args,
    _effective_sort_order,
    _fail,
    _fmt_score,
    _sort_privacy_refusal,
    _unscored_note,
)
from backend.services.analyst_tools.filter_resolve import (
    _filter_params,
    _finding_spec,
    _load_stored_filter,
)
from backend.services.image_filters import _ALLOWED_SORT_FIELDS
from backend.utils import ALLOWED_FLAG_KEYS

_PROMPT_KEYS = (("prompt", "Prompt"), ("negative_prompt", "Negative prompt"))


class GetImageArgs(_Args):
    image: int | None = Field(default=None, ge=1, le=IMAGE_NUMBER_MAX)
    file_name: str | None = Field(default=None, min_length=1, max_length=255)

    @model_validator(mode="after")
    def _one_image(self):
        if (self.image is None) == (self.file_name is None):
            raise ValueError("give image or file_name, one of them")
        return self


def _size(n: int | None) -> str:
    if not n:
        return "size unknown"
    return f"{n / 1_048_576:.1f} MB" if n >= 1_048_576 else f"{max(1, round(n / 1024))} KB"


def _edits(history: list | None) -> str | None:
    ops = [str(e.get("op")) for e in history or [] if isinstance(e, dict) and e.get("op")]
    if not ops:
        return None
    counts: dict[str, int] = {}
    for op in ops:
        counts[op] = counts.get(op, 0) + 1
    return ", ".join(f"{op} ×{c}" if c > 1 else op for op, c in counts.items())


async def _get_image(db: AsyncSession, ds: Dataset, args: GetImageArgs, ctx: ToolCtx) -> Outcome:
    from backend.models import Detection, ImageLabel, Label, Video

    if args.file_name is not None:
        # An exact name only, and only while names are shared: a model must not find
        # names one guess at a time.
        if not ctx.privacy.get("file_names"):
            return _fail("This chat does not share file names, so an image cannot be looked up by one. "
                         "Use an image number a tool gave.")
        name = base_name(args.file_name)
        img = await db.scalar(select(Image).where(Image.dataset_id == ds.id, Image.filename == name))
        if img is None:
            # Names are unique as spelt, so a case-blind match counts only when it is one.
            found = (await db.execute(select(Image).where(
                Image.dataset_id == ds.id, func.lower(Image.filename) == name.lower()).limit(2))).scalars().all()
            if len(found) != 1:
                return _fail(f"No image in this dataset is named {args.file_name!r}." if not found else
                             f"More than one image matches {args.file_name!r} ignoring case; give its exact name.")
            img = found[0]
        n = (await analyst_refs.number_images(db, ctx.chat_id, [img.id]))[img.id]
    else:
        img, why = await analyst_refs.resolve_image(db, ctx.chat_id, ds.id, args.image)
        if img is None:
            return _fail(why)
        n = args.image

    items: list[ContextItem] = []
    shape = f"{img.width}×{img.height} px" if img.width and img.height else "size in pixels unknown"
    items.append(ContextItem("numbers", f"[[image:{n}]]: {shape}, {(img.format or 'unknown format').upper()}, "
                                        f"{_size(img.file_size_bytes)}.", own=True,
                             label=base_name(img.filename or ""), label_category="file_names"))
    if img.subfolder:
        items.append(ContextItem("file_names", img.subfolder, prefix="In the subfolder: "))

    tokens = int(img.caption_token_count or 0)
    if (img.caption_text or "").strip():
        items.append(ContextItem("captions", img.caption_text.strip(), prefix="Caption: "))
        items.append(ContextItem("numbers", f"The caption: {tokens} tokens.", own=True))
        if img.caption_style:
            # Free text a caption edit can set: cleaned, never Crucible's own words.
            items.append(ContextItem("numbers", img.caption_style, prefix="Caption style: "))
        if img.captioned_by:
            # A model name from the user's own settings: cleaned, not Crucible's words.
            items.append(ContextItem("numbers", img.captioned_by, prefix="Written by: "))
        if img.caption_match_verdict:
            stale = img.caption_match_hash != img.caption_hash
            items.append(ContextItem("numbers", (
                f"The caption check said {img.caption_match_verdict}"
                + (", but the caption or image has changed since." if stale else ".")), own=True))
        else:
            items.append(ContextItem("numbers", "The caption has not been checked against the image.", own=True))
    else:
        items.append(ContextItem("numbers", "No caption.", own=True))

    scores = [f"{c.removesuffix('_score').replace('_', ' ')} {_fmt_score(getattr(img, c))}"
              for c in _SCORE_COLUMNS if getattr(img, c) is not None]
    if scores:
        model = f" (aesthetic model {img.aesthetic_model})" if img.aesthetic_model else ""
        stale = " They predate an edit to the pixels, so they may be out of date." if img.scores_stale else ""
        items.append(ContextItem("numbers", "Scores: " + ", ".join(scores) + f"{model}.{stale}", own=True))
    else:
        items.append(ContextItem("numbers", "Not scored yet.", own=True))
    flags = dict(img.quality_flags or {})
    on = sorted(k for k in ALLOWED_FLAG_KEYS if flags.get(k))
    items.append(ContextItem("numbers", ("Quality flags: " + ", ".join(on) + ".") if on else "No quality flags.",
                             own=True))
    root = flags.get("duplicate_of")
    if isinstance(root, str) and root:
        rn = await analyst_refs.number_of(db, ctx.chat_id, root)
        items.append(ContextItem("numbers", (
            f"A duplicate of [[image:{rn}]]." if rn else "A duplicate of another image in this dataset."), own=True))

    edits = _edits(img.processing_history)
    if edits:
        items.append(ContextItem("numbers", f"Edited in place: {edits}.", own=True))

    if img.source_video_id:
        video = await db.get(Video, img.source_video_id)
        when = (f" at {img.source_timestamp_ms / 1000:.1f} s" if img.source_timestamp_ms is not None else "")
        shot = f", shot {img.source_shot_index}" if img.source_shot_index is not None else ""
        items.append(ContextItem("numbers", f"A frame taken from a video{when}{shot}.", own=True))
        if video is not None:
            items.append(ContextItem("file_names", base_name(video.filename or ""), prefix="The video: "))

    labels = (await db.execute(
        select(Label.name).join(ImageLabel, ImageLabel.label_id == Label.id)
        .where(ImageLabel.image_id == img.id).order_by(Label.name))).scalars().all()
    items += [ContextItem("tags", name, prefix="Label: ") for name in labels]
    detections = (await db.execute(
        select(Detection.label, func.count(Detection.id)).where(Detection.image_id == img.id)
        .group_by(Detection.label).order_by(func.count(Detection.id).desc(), Detection.label))).all()
    items += [ContextItem("tags", label or "(unnamed)", prefix="Detected: ", suffix=f" ({c})")
              for label, c in detections]

    from backend.models import AttributeAxis, ImageAttribute
    from backend.services import attribute_service

    attr_rows = (await db.execute(
        select(ImageAttribute, AttributeAxis)
        .join(AttributeAxis, AttributeAxis.id == ImageAttribute.axis_id)
        .where(ImageAttribute.image_id == img.id)
        .order_by(AttributeAxis.sort_order, AttributeAxis.key, ImageAttribute.value_key)
    )).all()
    if attr_rows:
        by_axis: dict[str, tuple[list[str], bool]] = {}
        for row, ax in attr_rows:
            vals, any_stale = by_axis.setdefault(ax.key, ([], False))
            vals.append(row.value_key)
            if attribute_service.is_row_stale(
                row.pixel_tag, img.pixel_tag, row.source, row.rubric_hash, ax.rubric_hash
            ):
                any_stale = True
            by_axis[ax.key] = (vals, any_stale)
        for ax_key, (vals, any_stale) in by_axis.items():
            items.append(ContextItem(
                "identity",
                f"{ax_key}: {', '.join(vals)}",
                prefix="Attribute: ",
                suffix=" (stale)" if any_stale else "",
            ))

    # The four columns only: `resolve_provenance` also reads `source_meta`, which is
    # deferred, and a lazy load on an async session raises MissingGreenlet.
    prov = licenses.resolve_provenance(
        SimpleNamespace(**{f: getattr(img, f) for f in licenses.PROVENANCE_FIELDS}), ds)
    if prov.get("source_name"):
        items.append(ContextItem("sources", prov["source_name"], prefix="Source: "))
    lic = licenses.normalize_license(prov.get("license") or "")
    if not lic:
        items.append(ContextItem("numbers", "No license recorded.", own=True))
    elif lic in licenses.LICENSE_IDS:
        items.append(ContextItem("numbers", f"License: {licenses.license_label(lic)} ({lic}).", own=True))
    else:
        items.append(ContextItem("sources", lic.removeprefix(licenses.OTHER_PREFIX), prefix="Custom license: "))

    meta = img.generation_metadata if isinstance(img.generation_metadata, dict) else {}
    if meta:
        # A PNG comment or an EXIF UserComment is stored as `source: unknown`; cameras and
        # editors write those, so only a generator's own block is called one.
        made = {"a1111": "an A1111-style tool", "comfyui": "ComfyUI"}.get(str(meta.get("source")))
        items.append(ContextItem("numbers", (
            f"The file carries generation metadata from {made}." if made else
            "The file carries a text comment, which a generator, a camera or an editor may have written."),
            own=True))
        for key, words in _PROMPT_KEYS:
            text = meta.get(key)
            if isinstance(text, str) and text.strip():
                items.append(ContextItem("prompts", text.strip(), prefix=f"{words}: "))
        # Part of a ComfyUI prompt can be written at run time (an LLM node); its output is
        # not in the file. Say so, and keep the node's instruction with the other prompts.
        for key, words in (("prompt_runtime", "prompt"), ("negative_prompt_runtime", "negative prompt")):
            entries = meta.get(key)
            for entry in entries if isinstance(entries, list) else []:
                if not isinstance(entry, dict) or not isinstance(entry.get("class_type"), str):
                    continue
                # The node's class name comes from the file, so it is dataset text, not Crucible's own.
                items.append(ContextItem(
                    "prompts", entry["class_type"],
                    prefix=f"Part of the {words} was written at run time and is not in the file; the node was: "))
                instr = entry.get("instruction")
                if isinstance(instr, str) and instr.strip():
                    items.append(ContextItem("prompts", instr.strip(), prefix=f"Instruction given to that node for the {words}: "))
    return Outcome(items)


class ListImagesArgs(_Args):
    filter_number: int | None = Field(default=None, ge=1, le=IMAGE_NUMBER_MAX)
    finding_id: str | None = Field(default=None, min_length=1, max_length=64)
    sort_by: Literal[ANALYST_SORT_FIELDS] | None = None  # type: ignore[valid-type]
    sort_order: Literal["asc", "desc"] | None = None
    limit: int = Field(default=LIST_IMAGES_DEFAULT, ge=1, le=LIST_IMAGES_MAX)
    offset: int = Field(default=0, ge=0, le=LIST_OFFSET_MAX)

    @model_validator(mode="after")
    def _validate(self):
        if self.filter_number is not None and self.finding_id is not None:
            raise ValueError("give at most one of filter_number or finding_id")
        if self.sort_order is not None and self.sort_by is None:
            raise ValueError("sort_order requires sort_by")
        return self


def _format_list_sort_value(sort_by: str | None, val) -> str | None:
    """Compact `numbers`-only display of the active `sort_by` value for one `list_images` row."""
    if sort_by is None or sort_by in (
        "filename", "width", "height", "video_order", "source_timestamp_ms", "source_shot_index",
    ):
        return None
    if sort_by.endswith("_score"):
        label = sort_by.removesuffix("_score").replace("_", " ")
        return f"{label} {_fmt_score(val)}" if val is not None else f"{label} —"
    if sort_by == "file_size_bytes":
        return _size(val)
    if sort_by == "caption_token_count":
        return f"{int(val or 0)} tok"
    if sort_by in ("created_at", "updated_at"):
        return f"{val:%Y-%m-%d %H:%M}" if val is not None else "date unknown"
    if sort_by == "sort_order":
        return f"order {val}" if val is not None else "unpositioned"
    if sort_by == "caption_match_logodds":
        return f"match {val:.2f}" if val is not None else "unchecked"
    return None


async def _list_images(db: AsyncSession, ds: Dataset, args: ListImagesArgs, ctx: ToolCtx) -> Outcome:
    """Compact, ordered, cap-aware image listing (Decision 25 Step 14).

    Measures each candidate row against the exact character budget `render_tool_result`
    uses, emits only the prefix that fits with `cut == 0`, numbers only the shown rows,
    and returns `Next: offset=<offset + shown>` so paging never skips truncated images.
    """
    from fastapi import HTTPException
    from sqlalchemy import literal_column

    from backend.services import content_groups_service, image_set_service
    from backend.services.image_filters import _apply_image_filters, _apply_image_ordering

    sort_refusal = _sort_privacy_refusal(args.sort_by, ctx.privacy)
    if sort_refusal:
        return _fail(sort_refusal)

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

    params, spec_values = await _filter_params(ds, spec)
    if params is None:
        return _fail(spec_values)
    try:
        if args.sort_by is not None and args.sort_by in _SCORE_COLUMNS:
            cnt_row = (await db.execute(
                _apply_image_filters(
                    select(func.count(), func.count(getattr(Image, args.sort_by))).select_from(Image),
                    params,
                )
            )).one()
            total, scored = int(cnt_row[0] or 0), int(cnt_row[1] or 0)
            unscored = total - scored
        else:
            total = int(await db.scalar(_apply_image_filters(select(func.count()).select_from(Image), params)) or 0)
            unscored = 0
        if not total:
            return Outcome([ContextItem("numbers", f"No images match {scope}.", own=True)])
        if args.offset >= total:
            return _fail(
                f"{total} image{'s' if total != 1 else ''} match {scope}; offset {args.offset} is past "
                f"the end (valid offsets: 0–{total - 1})."
            )

        id_q = _apply_image_filters(select(Image.id), params)
        if args.sort_by is not None:
            eff_order = _effective_sort_order(args.sort_by, args.sort_order)
            id_q = _apply_image_ordering(id_q, args.sort_by, eff_order, nulls_last=True)
            order_note = f"ordered by {args.sort_by} ({eff_order})"
        elif spec is not None and spec.content_group:
            descending = spec.content_typical == "least"
            rank_col = content_groups_service.rank_subquery(spec.content_group)
            rowid_col = literal_column("images.rowid")
            direction = rank_col.desc() if descending else rank_col.asc()
            tie = rowid_col.desc() if descending else rowid_col.asc()
            id_q = id_q.order_by(direction.nulls_last(), tie)
            order_note = "ordered least typical first" if descending else "ordered most typical first"
        elif spec is not None and spec.image_set:
            rank_col = image_set_service.rank_subquery(spec.image_set, dataset_id=ds.id)
            rowid_col = literal_column("images.rowid")
            id_q = id_q.order_by(rank_col.asc().nulls_last(), rowid_col.asc())
            order_note = "ordered by set rank"
        elif spec is not None and spec.source_video_id:
            id_q = _apply_image_ordering(id_q, "video_order", "asc")
            order_note = "ordered by video_order (asc)"
        else:
            id_q = _apply_image_ordering(id_q, "created_at", "desc")
            order_note = "ordered by created_at (desc)"

        ids = list((await db.scalars(id_q.offset(args.offset).limit(args.limit))).all())
    except HTTPException as exc:
        return _fail(f"The filter was refused: {exc.detail}")

    if not ids:
        return _fail(
            f"{total} image{'s' if total != 1 else ''} match {scope}; offset {args.offset} returned no rows."
        )

    # Fetch only lightweight metadata columns for the page's IDs (never deferred blobs,
    # `generation_metadata`, or `caption_text`).
    base_cols = [
        Image.id,
        Image.filename,
        Image.width,
        Image.height,
        Image.source_timestamp_ms,
        Image.source_shot_index,
        Image.aesthetic_score,
        Image.blur_score,
        Image.scores_stale,
    ]
    base_names = {
        "id", "filename", "width", "height", "source_timestamp_ms", "source_shot_index",
        "aesthetic_score", "blur_score", "scores_stale",
    }
    extra_col_name = args.sort_by if (args.sort_by in _ALLOWED_SORT_FIELDS and args.sort_by not in base_names) else None
    select_cols = [*base_cols, getattr(Image, extra_col_name)] if extra_col_name else base_cols
    order_pos = {iid: idx for idx, iid in enumerate(ids)}
    raw_rows = sorted(
        (await db.execute(select(*select_cols).where(Image.id.in_(ids)))).all(),
        key=lambda r: order_pos[r[0]],
    )

    # Peek exact ref numbers first so we measure true rendered line widths without writing
    # `ChatRef` rows for any image that gets trimmed by the character cap.
    peeked = await analyst_refs.peek_numbers(db, ctx.chat_id, [r[0] for r in raw_rows])
    cap = ctx.max_chars or TOOL_RESULT_MAX_CHARS
    total_budget = tool_result_budget("Result of list_images", ctx.max_chars)
    unscored_note = _unscored_note(args.sort_by, unscored, total)

    def _make_header(count: int, *, capped: bool) -> ContextItem:
        start = args.offset + 1
        end = args.offset + count
        cap_note = f" (capped to fit the {cap:,}-char tool result limit)" if capped else ""
        tail = (
            f" Next: offset={args.offset + count}."
            if args.offset + count < total
            else " End of list."
        )
        return ContextItem(
            "numbers",
            f"Showing {start}–{end} of {total} image{'s' if total != 1 else ''} matching {scope}, "
            f"{order_note}{cap_note}.{unscored_note}{tail}",
            own=True,
        )

    candidates: list[tuple[str, ContextItem, int]] = []
    for row in raw_rows:
        iid, fname, width, height, ts_ms, shot_idx, aes, blur, scores_stale = row[:9]
        if extra_col_name:
            sort_val = row[9]
        elif args.sort_by == "aesthetic_score":
            sort_val = aes
        elif args.sort_by == "blur_score":
            sort_val = blur
        else:
            sort_val = None

        bits: list[str] = [f"[[image:{peeked[iid]}]]"]
        if width and height:
            bits.append(f"{width}×{height}")
        if ts_ms is not None or shot_idx is not None:
            vparts: list[str] = []
            if ts_ms is not None:
                vparts.append(f"{ts_ms / 1000:.1f}s")
            if shot_idx is not None:
                vparts.append(f"shot {shot_idx}")
            bits.append(" ".join(vparts))
        sort_bit = _format_list_sort_value(args.sort_by, sort_val)
        if sort_bit:
            if scores_stale and args.sort_by in _SCORE_COLUMNS and sort_val is not None:
                sort_bit += " (stale)"
            bits.append(sort_bit)
        elif args.sort_by is None:
            showed_score = False
            if aes is not None:
                bits.append(f"aes {_fmt_score(aes)}")
                showed_score = True
            if blur is not None:
                bits.append(f"blur {_fmt_score(blur)}")
                showed_score = True
            if scores_stale and showed_score:
                bits.append("scores stale")

        item = ContextItem(
            "numbers",
            " · ".join(bits),
            own=True,
            label=base_name(fname or ""),
            label_category="file_names",
        )
        rendered, _, _ = format_tool_item(item, ctx.privacy)
        assert rendered is not None
        candidates.append((iid, item, len(rendered) + 1))

    # Fit the longest prefix guaranteed not to be cut by `render_tool_result`.
    kept_ids: list[str] = []
    kept_items: list[ContextItem] = []
    used_rows_chars = 0
    total_candidates = len(candidates)
    for idx, (iid, item, line_len) in enumerate(candidates, 1):
        tentative_capped = idx < total_candidates
        hdr_line, _, _ = format_tool_item(_make_header(idx, capped=tentative_capped), ctx.privacy)
        assert hdr_line is not None
        hdr_len = len(hdr_line) + 1
        if hdr_len + used_rows_chars + line_len > total_budget:
            break
        kept_ids.append(iid)
        kept_items.append(item)
        used_rows_chars += line_len

    if not kept_ids:
        return _fail(
            f"The remaining tool-result budget ({cap:,} chars) is too small to list an image; "
            "retry with fewer parallel tool calls."
        )

    # Commit ref numbers ONLY for the shown prefix (exact match to `peek_numbers`).
    await analyst_refs.number_images(db, ctx.chat_id, kept_ids)
    header_item = _make_header(len(kept_ids), capped=len(kept_ids) < total_candidates)
    return Outcome([header_item, *kept_items])
