"""The analyst's small views: image counts and summaries by subfolder, label, detection class,
in-place edit, captioning model, source video, signs of being generated, content groups,
look-for runs, score spread, and duplicate groups (M12 follow-up batch B3 + analyst expansion;
rulings in decision 21's batch B amendment and decision 23).

One tool, `breakdown(by=…)`, rather than eleven, since a small model handles fewer tools
better. Each view returns `ContextItem`s for `analyst_context.render_tool_result`: counts
as `numbers`, and any name in its own category (a subfolder, video file name or duplicate
member file name under `file_names`, a label or class under `tags`, custom content groups or
gallery/other-chat look-for phrases under `identity`), left out and counted when that is off.
`summary_line` is the one line the context carries, so a model knows a breakdown is worth
calling. See docs/dev/analyst/tool-catalog.md.
"""
from datetime import datetime

from sqlalchemy import case, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import indexed_by
from backend.models import (
    AttributeAxis,
    ChatAction,
    ChatMessage,
    ContentGroup,
    ContentGroupMember,
    ContentGrouping,
    Dataset,
    Detection,
    Image,
    ImageAttribute,
    ImageLabel,
    Label,
    LookForResult,
    LookForRun,
    StyleSimilarityRun,
    Video,
)
from backend.schemas.image import ImageFilterParams
from backend.services.analyst_context import ContextItem, base_name
from backend.services.dataset_service import (
    STATS_SCAN_INDEX,
    _SPREAD_SCORE_FIELDS,
    _image_validator,
    _stats_cache_get,
    _stats_cache_put,
    _stats_scan,
    compute_score_spread,
    get_dataset_stats,
)
from backend.services.image_filters import _apply_image_filters
from backend.utils import chunked

VIEWS = (
    "subfolder", "label", "detection_class", "edits", "captioned_by",
    "video_frames", "generated", "content",
    "look_for", "scores", "duplicates", "attributes",
)

DUPLICATE_GROUPS_DEFAULT = 10
DUPLICATE_GROUPS_MAX = 20
DUPLICATE_MEMBERS_SHOWN = 6
LOOK_FOR_BREAKDOWN_MAX = 20

_SCORE_LABELS: dict[str, str] = {
    "aesthetic_score": "Aesthetic",
    "blur_score": "Blur",
    "noise_score": "Noise",
    "uniformity_score": "Uniformity",
    "watermark_score": "Watermark",
    "color_score": "Colorfulness",
    "saturation_score": "Saturation",
    "luminance_score": "Brightness (luminance)",
    "style_similarity_score": "Style similarity",
    "nsfw_score": "NSFW",
}

_SUMMARY_SLOT = "analyst_summary"

# A file's generation metadata as evidence it was generated: what a generator writes (an
# A1111-style parameters block or a ComfyUI workflow), or a prompt. Narrower than the
# gallery's "has metadata" (`routers/images.py::_HAS_GENERATION_METADATA`): a PNG comment
# or an EXIF UserComment is stored as `source: unknown`, and cameras and editors write
# those, so it is no sign at all.
_GENERATOR_METADATA = (
    Image.generation_metadata.isnot(None)
    & or_(
        func.json_extract(Image.generation_metadata, "$.source").in_(("a1111", "comfyui")),
        func.json_extract(Image.generation_metadata, "$.prompt").isnot(None),
    )
)

# `captioned_by` values that are not a model: a caption typed or edited by hand, read from
# a sidecar, or written by a ComfyUI run (`caption_service.set_caption`, the import paths,
# `routers/comfy.py`).
_NOT_MODELS = {"manual": "typed or edited by hand", "import": "imported from a caption file",
               "comfyui": "written by a ComfyUI run"}


def _n(count: int, noun: str, plural: str | None = None) -> str:
    return f"{count} {noun if count == 1 else (plural or noun + 's')}"


def _ranked(rows, limit: int) -> tuple[list, list]:
    """(the first `limit`, the rest), most images first, ties by name."""
    rows = sorted(rows, key=lambda r: (-r[1], str(r[0])))
    return rows[:limit], rows[limit:]


def _ranked_filtered(rows, limit: int) -> tuple[list, list]:
    """(the first `limit`, the rest) for `(name, match_count, total_count, ...)` rows:
    most matching images first, ties by total count desc then name."""
    rows = sorted(rows, key=lambda r: (-r[1], -r[2], str(r[0])))
    return rows[:limit], rows[limit:]


def _tail(rest: list, noun: str) -> list[ContextItem]:
    if not rest:
        return []
    return [ContextItem("numbers", f"{len(rest)} more {noun} covering {_n(sum(c for _, c in rest), 'image')}.",
                        own=True)]


def _tail_filtered(rest: list, noun: str, *, unit: str = "image") -> list[ContextItem]:
    if not rest:
        return []
    m_sum = sum(r[1] for r in rest)
    t_sum = sum(r[2] for r in rest)
    return [ContextItem("numbers", f"{len(rest)} more {noun} covering {m_sum} of {_n(t_sum, unit)}.",
                        own=True)]


def _synthetic(ds: Dataset):
    """An image whose effective licence is `synthetic`: its own, or its dataset's where it
    has none, the coalesce `licenses.resolve_provenance` applies (ComfyUI's synthetic
    stamp, `docs/dev/provenance.md`). Case and spaces ignored, as `source_stats` reads a
    legacy spelling through `normalize_license`."""
    effective = func.coalesce(func.nullif(Image.license, ""), ds.license or "", "")
    return func.lower(func.trim(effective)) == "synthetic"


def _frame():
    """A frame taken from a video: its video, or the timestamp a frame keeps when its
    video was deleted or it was copied or moved here from another dataset."""
    return or_(Image.source_video_id.isnot(None), Image.source_timestamp_ms.isnot(None))


async def _count(db: AsyncSession, ds: Dataset, *where) -> int:
    if not where:
        # Covering index scan (`count(*)` without touching table rows).
        return int(await db.scalar(
            select(func.count()).select_from(Image).where(Image.dataset_id == ds.id)
        ) or 0)
    return int(await db.scalar(_stats_scan(select(func.count(Image.id)), ds.id, None).where(*where)) or 0)


def _duplicate_flagged_stmt(dataset_id: str, subfolder: str | None = None):
    """Flagged duplicate copies for `breakdown(by="duplicates")`, pinned via `_stats_scan`."""
    return _stats_scan(
        select(Image.id, Image.filename, Image.quality_flags, Image.created_at),
        dataset_id, subfolder,
    ).where(Image.quality_flags["is_duplicate"].as_boolean() == True)  # noqa: E712


def _video_frames_counts_stmt(dataset_id: str, subfolder: str | None = None):
    """Frame counts per `source_video_id` (plus `None` for detached frames with a
    timestamp), pinned via `_stats_scan` so `breakdown(by="video_frames")` reads
    `images` once in table order instead of an O(videos * images) LEFT JOIN scan."""
    return _stats_scan(
        select(Image.source_video_id, func.count(Image.id)),
        dataset_id, subfolder,
    ).where(_frame()).group_by(Image.source_video_id)


_SOURCE_VIDEO_INDEX = "ix_images_source_video_id"


def _filtered_scan(stmt, filter_params: ImageFilterParams):
    """Pin a filtered `breakdown` scan over `images` to the best table-order or video index.

    - When `source_video_id` is set, pin `ix_images_source_video_id`: without `ANALYZE`,
      SQLite otherwise breaks the tie between `dataset_id = ?` and `source_video_id = ?`
      in favor of `ix_images_dataset_similarity` or `ix_images_dataset_updated_at`.
    - Otherwise pin `ix_images_dataset_id` so dataset-wide filtered scans read in
      sequential table (`rowid`) order rather than random I/O."""
    if filter_params.source_video_id:
        return indexed_by(stmt, Image, _SOURCE_VIDEO_INDEX)
    return indexed_by(stmt, Image, STATS_SCAN_INDEX)


def _filtered_total_stmt(filter_params: ImageFilterParams):
    return _filtered_scan(
        _apply_image_filters(select(func.count(Image.id)).select_from(Image), filter_params),
        filter_params,
    )


def _filtered_subfolder_stmt(filter_params: ImageFilterParams):
    return _filtered_scan(
        _apply_image_filters(select(Image.subfolder, func.count(Image.id)).select_from(Image), filter_params)
        .group_by(Image.subfolder),
        filter_params,
    )


def _filtered_ids_subq(filter_params: ImageFilterParams):
    """Matching `Image.id` subquery pinned via `_filtered_scan` and isolated from any
    outer table (`correlate(None)`), so filters with `EXISTS`/scalar subqueries over
    `detections` or `image_labels` never auto-correlate away their own FROM clause."""
    return _filtered_scan(
        _apply_image_filters(select(Image.id).select_from(Image), filter_params),
        filter_params,
    ).correlate(None)


def _filtered_label_stmt(filter_params: ImageFilterParams):
    return (
        select(ImageLabel.label_id, func.count(func.distinct(ImageLabel.image_id)))
        .where(ImageLabel.image_id.in_(_filtered_ids_subq(filter_params)))
        .group_by(ImageLabel.label_id)
    )


def _filtered_labelled_count_stmt(filter_params: ImageFilterParams):
    return (
        select(func.count(func.distinct(ImageLabel.image_id)))
        .where(ImageLabel.image_id.in_(_filtered_ids_subq(filter_params)))
    )


def _filtered_detection_class_stmt(filter_params: ImageFilterParams):
    return (
        select(Detection.label, func.count(func.distinct(Detection.image_id)))
        .where(Detection.image_id.in_(_filtered_ids_subq(filter_params)))
        .group_by(Detection.label)
    )


def _filtered_detected_count_stmt(filter_params: ImageFilterParams):
    return (
        select(func.count(func.distinct(Detection.image_id)))
        .where(Detection.image_id.in_(_filtered_ids_subq(filter_params)))
    )


def _filtered_edits_stmt(filter_params: ImageFilterParams):
    return _filtered_scan(
        _apply_image_filters(
            select(Image.id, Image.processing_history).select_from(Image),
            filter_params,
        ).where(Image.processing_history.isnot(None)),
        filter_params,
    )


def _filtered_captioned_by_stmt(filter_params: ImageFilterParams):
    return _filtered_scan(
        _apply_image_filters(
            select(Image.captioned_by, func.count(Image.id)).select_from(Image),
            filter_params,
        ).where(Image.caption_text != "").group_by(Image.captioned_by),
        filter_params,
    )


def _filtered_video_frames_stmt(filter_params: ImageFilterParams):
    return _filtered_scan(
        _apply_image_filters(
            select(Image.source_video_id, func.count(Image.id)).select_from(Image),
            filter_params,
        ).where(_frame()).group_by(Image.source_video_id),
        filter_params,
    )


def _filtered_generated_stmt(ds: Dataset, filter_params: ImageFilterParams):
    syn = _synthetic(ds)
    return _filtered_scan(
        _apply_image_filters(
            select(
                func.coalesce(func.sum(case((_GENERATOR_METADATA, 1), else_=0)), 0),
                func.coalesce(func.sum(case((syn, 1), else_=0)), 0),
                func.coalesce(func.sum(case((or_(_GENERATOR_METADATA, syn), 1), else_=0)), 0),
            ).select_from(Image),
            filter_params,
        ),
        filter_params,
    )


def _filtered_content_stmt(grouping_id: str, filter_params: ImageFilterParams):
    return _filtered_scan(
        _apply_image_filters(
            select(ContentGroupMember.group_id, func.count(func.distinct(ContentGroupMember.image_id)))
            .select_from(Image)
            .join(ContentGroupMember, ContentGroupMember.image_id == Image.id)
            .join(ContentGroup, ContentGroup.id == ContentGroupMember.group_id)
            .where(ContentGroup.grouping_id == grouping_id),
            filter_params,
        ).group_by(ContentGroupMember.group_id),
        filter_params,
    )


def _filtered_look_for_stmt(run_ids: list[str], filter_params: ImageFilterParams):
    """Unpinned on purpose: SQLite drives from `ix_look_for_results_run_answer_rank (run_id=?)`
    and probes `images` by primary key without a full-dataset scan or TEMP B-TREE."""
    return _apply_image_filters(
        select(LookForResult.run_id, LookForResult.answer, func.count(LookForResult.image_id))
        .select_from(Image)
        .join(LookForResult, LookForResult.image_id == Image.id)
        .where(LookForResult.run_id.in_(run_ids)),
        filter_params,
    ).group_by(LookForResult.run_id, LookForResult.answer)


def _filtered_scores_stmt(filter_params: ImageFilterParams):
    cols = [getattr(Image, f) for f in _SPREAD_SCORE_FIELDS]
    return _filtered_scan(
        _apply_image_filters(select(*cols, Image.aesthetic_model).select_from(Image), filter_params),
        filter_params,
    )


def _fmt_score(value: float) -> str:
    return f"{value:.4g}"


def _format_custom_detail(g: dict) -> str:
    parts: list[str] = []
    phrases = g.get("phrases") or []
    excludes = g.get("exclude_phrases") or []
    ex_count = int(g.get("example_count") or 0)
    if phrases:
        parts.append("phrases: " + "; ".join(phrases))
    if excludes:
        parts.append("exclude: " + "; ".join(excludes))
    if ex_count:
        parts.append(_n(ex_count, "example"))
    if not parts:
        parts.append("uses group name as phrase")
    return " | ".join(parts)


def _format_custom_spec(g: dict) -> str:
    raw_name = g.get("name") or "(unnamed)"
    name = raw_name[:60] + ("…" if len(raw_name) > 60 else "")
    paused = " [paused]" if not g.get("enabled", True) else ""
    return f"{name}{paused} — {_format_custom_detail(g)}"


async def breakdown(
    db: AsyncSession,
    ds: Dataset,
    by: str,
    limit: int,
    *,
    chat_id: str | None = None,
    filter_number: int | None = None,
    filter_params: ImageFilterParams | None = None,
    filter_desc: str | None = None,
    share_file_names: bool = True,
) -> list[ContextItem]:
    in_ds = Image.dataset_id == ds.id
    total = await _count(db, ds)
    matched_total: int | None = None
    if filter_params is not None:
        matched_total = int(await db.scalar(_filtered_total_stmt(filter_params)) or 0) if total else 0
        items = [ContextItem(
            "numbers",
            f"Images in the dataset: {total} ({matched_total} match [[filter:{filter_number}]]), "
            "those under rejects/ included.",
            own=True,
        )]
        if filter_desc:
            items.append(ContextItem("numbers", filter_desc, prefix="Filter: "))
    else:
        items = [ContextItem("numbers", f"Images in the dataset: {total}, those under rejects/ included.", own=True)]
    if not total and by not in ("video_frames", "look_for", "content", "attributes"):
        return items

    if by == "subfolder":
        rows = (await db.execute(select(Image.subfolder, func.count())
                                 .where(in_ds).group_by(Image.subfolder))).all()
        if filter_params is None:
            folders = [(f, c) for f, c in rows if f]
            top = next((c for f, c in rows if not f), 0)
            shown, rest = _ranked(folders, limit)
            items.append(ContextItem("numbers", (
                f"{_n(len(folders), 'subfolder')}; {_n(top, 'image')} in the top-level folder. Each count is the "
                "images directly in that folder, not those in folders below it."), own=True))
            items += [ContextItem("file_names", f, prefix="Subfolder: ", suffix=f" ({_n(c, 'image')})") for f, c in shown]
            return items + _tail(rest, "subfolders")

        match_by_sub = (
            {f: int(c) for f, c in (await db.execute(_filtered_subfolder_stmt(filter_params))).all()}
            if matched_total else {}
        )
        folders_f = [(f, match_by_sub.get(f, 0), int(c)) for f, c in rows if f]
        top_total = next((int(c) for f, c in rows if not f), 0)
        top_match = match_by_sub.get("", 0)
        matched_folders = sum(1 for _, mc, _ in folders_f if mc > 0)
        shown_f, rest_f = _ranked_filtered(folders_f, limit)
        items.append(ContextItem("numbers", (
            f"{_n(len(folders_f), 'subfolder')} ({matched_folders} with matching images); "
            f"{top_match} of {_n(top_total, 'image')} in the top-level folder. Each count is the "
            "images directly in that folder, not those in folders below it."), own=True))
        items += [
            ContextItem("file_names", f, prefix="Subfolder: ", suffix=f" ({mc} of {_n(tc, 'image')})")
            for f, mc, tc in shown_f
        ]
        return items + _tail_filtered(rest_f, "subfolders")

    if by == "label":
        rows = (await db.execute(_stats_scan(
            select(Label.id, Label.name, func.count(func.distinct(ImageLabel.image_id)))
            .select_from(Image)
            .join(ImageLabel, ImageLabel.image_id == Image.id)
            .join(Label, Label.id == ImageLabel.label_id)
            .group_by(Label.id, Label.name),
            ds.id, None,
        ))).all()
        labelled = int(await db.scalar(_stats_scan(
            select(func.count(func.distinct(ImageLabel.image_id)))
            .select_from(Image)
            .join(ImageLabel, ImageLabel.image_id == Image.id),
            ds.id, None,
        )) or 0)
        if filter_params is None:
            shown, rest = _ranked([(name, c) for _lid, name, c in rows], limit)
            items.append(ContextItem("numbers", (
                f"{_n(len(rows), 'label')} in use. Images with at least one: {labelled}; with none: "
                f"{total - labelled}. An image can carry several labels."), own=True))
            items += [ContextItem("tags", name, prefix="Label: ", suffix=f" ({_n(c, 'image')})") for name, c in shown]
            return items + _tail(rest, "labels")

        assert matched_total is not None
        match_by_lid = (
            {lid: int(c) for lid, c in (await db.execute(_filtered_label_stmt(filter_params))).all()}
            if matched_total else {}
        )
        labelled_match = (
            int(await db.scalar(_filtered_labelled_count_stmt(filter_params)) or 0)
            if matched_total else 0
        )
        combined = [(name, match_by_lid.get(lid, 0), int(tc)) for lid, name, tc in rows]
        matched_labels = sum(1 for _, mc, _ in combined if mc > 0)
        shown_f, rest_f = _ranked_filtered(combined, limit)
        items.append(ContextItem("numbers", (
            f"{_n(len(rows), 'label')} in use ({matched_labels} with matching images). Matching images "
            f"with at least one: {labelled_match} (of {labelled} labelled); with none: "
            f"{matched_total - labelled_match} (of {total - labelled}). An image can carry several labels."),
            own=True))
        items += [
            ContextItem("tags", name, prefix="Label: ", suffix=f" ({mc} of {_n(tc, 'image')})")
            for name, mc, tc in shown_f
        ]
        return items + _tail_filtered(rest_f, "labels")

    if by == "detection_class":
        images = func.count(func.distinct(Detection.image_id))
        rows = (await db.execute(_stats_scan(
            select(Detection.label, images)
            .select_from(Image)
            .join(Detection, Detection.image_id == Image.id)
            .group_by(Detection.label),
            ds.id, None,
        ))).all()
        detected = int(await db.scalar(_stats_scan(
            select(func.count(func.distinct(Detection.image_id)))
            .select_from(Image)
            .join(Detection, Detection.image_id == Image.id),
            ds.id, None,
        )) or 0)
        if filter_params is None:
            shown, rest = _ranked(rows, limit)
            items.append(ContextItem("numbers", (
                f"{_n(len(rows), 'detection class', 'detection classes')}. Images with at least one detection: "
                f"{detected}; with none: {total - detected}. Counts are images, not detections."), own=True))
            items += [ContextItem("tags", label or "(unnamed)", prefix="Detected: ", suffix=f" ({_n(c, 'image')})")
                      for label, c in shown]
            return items + _tail(rest, "classes")

        assert matched_total is not None
        match_by_cls = (
            {lbl: int(c) for lbl, c in (await db.execute(_filtered_detection_class_stmt(filter_params))).all()}
            if matched_total else {}
        )
        detected_match = (
            int(await db.scalar(_filtered_detected_count_stmt(filter_params)) or 0)
            if matched_total else 0
        )
        combined = [(lbl or "(unnamed)", match_by_cls.get(lbl, 0), int(tc)) for lbl, tc in rows]
        matched_classes = sum(1 for _, mc, _ in combined if mc > 0)
        shown_f, rest_f = _ranked_filtered(combined, limit)
        items.append(ContextItem("numbers", (
            f"{_n(len(rows), 'detection class', 'detection classes')} ({matched_classes} with matching images). "
            f"Matching images with at least one detection: {detected_match} (of {detected}); with none: "
            f"{matched_total - detected_match} (of {total - detected}). Counts are images, not detections."),
            own=True))
        items += [
            ContextItem("tags", lbl, prefix="Detected: ", suffix=f" ({mc} of {_n(tc, 'image')})")
            for lbl, mc, tc in shown_f
        ]
        return items + _tail_filtered(rest_f, "classes")

    if by == "edits":
        # `processing_history` is a JSON list of `{op, ..., at}` (`utils.record_in_place`).
        # Pinned to `ix_images_dataset_id` (Decision 15) so SQLite reads rows in table order
        # instead of random-I/O `ix_images_dataset_updated_at`, and guarded on `IS NOT NULL`
        # so unedited rows skip `json_type`.
        rows = (await db.execute(text(
            "SELECT json_extract(e.value, '$.op') AS op, count(*) AS n, count(DISTINCT images.id) AS imgs "
            "FROM images INDEXED BY ix_images_dataset_id, json_each(images.processing_history) AS e "
            "WHERE images.dataset_id = :ds AND images.processing_history IS NOT NULL "
            "AND json_type(images.processing_history) = 'array' "
            "GROUP BY op"), {"ds": ds.id})).all()
        edited = int(await db.scalar(text(
            "SELECT count(*) FROM images INDEXED BY ix_images_dataset_id "
            "WHERE dataset_id = :ds AND processing_history IS NOT NULL "
            "AND json_type(processing_history) = 'array' AND json_array_length(processing_history) > 0"),
            {"ds": ds.id}) or 0)
        if filter_params is None:
            items.append(ContextItem("numbers", (
                f"Images edited in place (cropped, resized, upscaled and so on): {edited}; not edited: "
                f"{total - edited}. An image's scores and caption check may predate its edits."), own=True))
            ranked = sorted(rows, key=lambda r: (-r[2], str(r[0])))
            for op, n, imgs in ranked[:limit]:
                # The op names are Crucible's, but read back from the database: cleaned.
                items.append(ContextItem("numbers", str(op or "unknown"), prefix="Edit: ",
                                         suffix=f" ({_n(imgs, 'image')}, {_n(n, 'time')})"))
            return items + _tail([(r[0], r[2]) for r in ranked[limit:]], "kinds of edit")

        assert matched_total is not None
        edited_match = 0
        m_imgs_by_op: dict[str | None, int] = {}
        m_ops_by_op: dict[str | None, int] = {}
        if matched_total:
            for _img_id, hist in (await db.execute(_filtered_edits_stmt(filter_params))).all():
                if not isinstance(hist, list) or not hist:
                    continue
                edited_match += 1
                seen_ops: set[str | None] = set()
                for entry in hist:
                    op_key = entry.get("op") if isinstance(entry, dict) else None
                    m_ops_by_op[op_key] = m_ops_by_op.get(op_key, 0) + 1
                    if op_key not in seen_ops:
                        seen_ops.add(op_key)
                        m_imgs_by_op[op_key] = m_imgs_by_op.get(op_key, 0) + 1
        items.append(ContextItem("numbers", (
            f"Matching images edited in place (cropped, resized, upscaled and so on): {edited_match} of {edited}; "
            f"not edited: {matched_total - edited_match} of {total - edited}. "
            "An image's scores and caption check may predate its edits."), own=True))
        combined = [
            (str(op or "unknown"), m_imgs_by_op.get(op, 0), int(imgs), m_ops_by_op.get(op, 0), int(n))
            for op, n, imgs in rows
        ]
        shown_f, rest_f = _ranked_filtered(combined, limit)
        for op_str, m_imgs, t_imgs, m_ops, t_ops in shown_f:
            items.append(ContextItem(
                "numbers", op_str, prefix="Edit: ",
                suffix=f" ({m_imgs} of {_n(t_imgs, 'image')}, {m_ops} of {_n(t_ops, 'time')})",
            ))
        return items + _tail_filtered(rest_f, "kinds of edit")

    if by == "captioned_by":
        captioned = Image.caption_text != ""
        rows = (await db.execute(_stats_scan(
            select(Image.captioned_by, func.count(Image.id)).where(captioned).group_by(Image.captioned_by),
            ds.id, None,
        ))).all()
        models = [(m, int(c)) for m, c in rows if m and m not in _NOT_MODELS]
        others = {m: int(c) for m, c in rows if m in _NOT_MODELS}
        unknown = sum(int(c) for m, c in rows if not m)
        if filter_params is None:
            shown, rest = _ranked(models, limit)
            items.append(ContextItem("numbers", (
                f"Captioned images: {sum(c for _, c in rows)}. By a captioning model: {sum(c for _, c in models)}, "
                f"from {_n(len(models), 'model')}."), own=True))
            items += [ContextItem("numbers", f"Captions {words}: {c}.", own=True)
                      for m, words in _NOT_MODELS.items() if (c := others.get(m))]
            if unknown:
                items.append(ContextItem("numbers", f"Captions with no source recorded (older rows, or a bulk "
                                                    f"edit): {unknown}.", own=True))
            # A model name from the user's own settings: cleaned, not Crucible's words.
            items += [ContextItem("numbers", m, prefix="Captioned by: ", suffix=f" ({_n(c, 'image')})") for m, c in shown]
            return items + _tail(rest, "models")

        m_rows = (
            (await db.execute(_filtered_captioned_by_stmt(filter_params))).all()
            if matched_total else []
        )
        m_models = {m: int(c) for m, c in m_rows if m and m not in _NOT_MODELS}
        m_others = {m: int(c) for m, c in m_rows if m in _NOT_MODELS}
        m_unknown = sum(int(c) for m, c in m_rows if not m)
        t_cap = sum(int(c) for _, c in rows)
        m_cap = sum(int(c) for _, c in m_rows)
        t_mod = sum(c for _, c in models)
        m_mod = sum(m_models.values())
        combined = [(m, m_models.get(m, 0), tc) for m, tc in models]
        shown_f, rest_f = _ranked_filtered(combined, limit)
        items.append(ContextItem("numbers", (
            f"Captioned matching images: {m_cap} of {t_cap}. By a captioning model: {m_mod} of {t_mod}, "
            f"from {_n(len(models), 'model')}."), own=True))
        items += [
            ContextItem("numbers", f"Captions {words}: {m_others.get(m, 0)} of {tc}.", own=True)
            for m, words in _NOT_MODELS.items() if (tc := others.get(m))
        ]
        if unknown:
            items.append(ContextItem(
                "numbers",
                f"Captions with no source recorded (older rows, or a bulk edit): {m_unknown} of {unknown}.",
                own=True,
            ))
        items += [
            ContextItem("numbers", m, prefix="Captioned by: ", suffix=f" ({mc} of {_n(tc, 'image')})")
            for m, mc, tc in shown_f
        ]
        return items + _tail_filtered(rest_f, "models")

    if by == "video_frames":
        from backend.services import analyst_refs

        videos = (await db.execute(
            select(Video.id, Video.filename).where(Video.dataset_id == ds.id)
        )).all()
        known_vids = {vid for vid, _ in videos}
        count_rows = (
            (await db.execute(_video_frames_counts_stmt(ds.id, None))).all()
            if total else []
        )
        total_by_vid = {vid: int(c) for vid, c in count_rows if vid in known_vids}
        away = sum(int(c) for vid, c in count_rows if vid not in known_vids)
        frames = sum(total_by_vid.values()) + away
        unextracted = sum(1 for vid, _ in videos if total_by_vid.get(vid, 0) == 0)
        extracted_videos = len(videos) - unextracted
        can_link = bool(chat_id and share_file_names)

        if filter_params is None:
            v_rows = sorted(
                [(base_name(f or ""), total_by_vid.get(vid, 0), vid) for vid, f in videos],
                key=lambda r: (-r[1], r[0], r[2]),
            )
            shown_v, rest_v = v_rows[:limit], v_rows[limit:]
            elsewhere = (f", and {away} whose video is not in this dataset (deleted since, or the frame was "
                         "copied or moved here)") if away else ""
            unext = f" {_n(unextracted, 'video')} here with 0 extracted frames." if unextracted else ""
            items.append(ContextItem("numbers", (
                f"Frames taken from videos: {frames}, from {_n(extracted_videos, 'video')} here{elsewhere}. "
                f"Images that are not frames: {total - frames}.{unext}"), own=True))
            if can_link and any(c > 0 for _, c, _ in shown_v):
                items.append(ContextItem("numbers", (
                    "Each extracted video has a [[filter:N]] link. Cite it in your reply, or pass "
                    "filter_number=N to count_images, sample_captions, list_images, view_images "
                    "(with sort_by='video_order' for chronological order), or find_near_duplicates. "
                    "For make_set, put N in all_of or any_of; in an action, write filter:N."), own=True))
            for name, c, vid in shown_v:
                fref = ""
                if can_link and c > 0:
                    assert chat_id is not None
                    n = await analyst_refs.number_filter(db, chat_id, {"source_video_id": vid})
                    fref = f" [[filter:{n}]]"
                items.append(ContextItem("file_names", name, prefix="Video: ", suffix=f" ({_n(c, 'frame')}){fref}"))
            return items + _tail([(name, c) for name, c, _ in rest_v], "videos")

        assert matched_total is not None
        m_rows = (
            (await db.execute(_filtered_video_frames_stmt(filter_params))).all()
            if matched_total else []
        )
        match_by_vid = {vid: int(c) for vid, c in m_rows if vid in known_vids}
        away_match = sum(int(c) for vid, c in m_rows if vid not in known_vids)
        frames_match = sum(match_by_vid.values()) + away_match
        matched_videos = sum(1 for vid, _ in videos if match_by_vid.get(vid, 0) > 0)
        v_rows_f = sorted(
            [(base_name(f or ""), match_by_vid.get(vid, 0), total_by_vid.get(vid, 0), vid) for vid, f in videos],
            key=lambda r: (-r[1], -r[2], r[0], r[3]),
        )
        shown_vf, rest_vf = v_rows_f[:limit], v_rows_f[limit:]
        elsewhere = (
            f", and {away_match} of {away} whose video is not in this dataset (deleted since, or the frame was "
            "copied or moved here)"
        ) if away else ""
        unext = f" {_n(unextracted, 'video')} here with 0 extracted frames." if unextracted else ""
        items.append(ContextItem("numbers", (
            f"Matching frames from videos: {frames_match} of {frames} (across {matched_videos} "
            f"of {_n(extracted_videos, 'extracted video')} here{elsewhere}). "
            f"Matching images that are not frames: {matched_total - frames_match} of {total - frames}.{unext}"),
            own=True))
        if can_link and any(tc > 0 for _, _, tc, _ in shown_vf):
            items.append(ContextItem("numbers", (
                f"Each video's [[filter:N]] link selects all frames of that video; combine it with "
                f"[[filter:{filter_number}]] via make_set(all_of=[{filter_number}, N]) "
                "to open only the matching frames."), own=True))
        for name, mc, tc, vid in shown_vf:
            if can_link and tc > 0:
                assert chat_id is not None
                n = await analyst_refs.number_filter(db, chat_id, {"source_video_id": vid})
                suffix = f" ({mc} of {_n(tc, 'frame')}; video: [[filter:{n}]])"
            else:
                suffix = f" ({mc} of {_n(tc, 'frame')})"
            items.append(ContextItem("file_names", name, prefix="Video: ", suffix=suffix))
        return items + _tail_filtered(rest_vf, "videos", unit="frame")

    if by == "generated":
        syn = _synthetic(ds)
        # One pinned pass computes all three tallies instead of three separate scans
        # over 55 KB ComfyUI `generation_metadata` payloads.
        meta, stamped, either = (await db.execute(_stats_scan(
            select(
                func.coalesce(func.sum(case((_GENERATOR_METADATA, 1), else_=0)), 0),
                func.coalesce(func.sum(case((syn, 1), else_=0)), 0),
                func.coalesce(func.sum(case((or_(_GENERATOR_METADATA, syn), 1), else_=0)), 0),
            ),
            ds.id, None,
        ))).one()
        meta, stamped, either = int(meta), int(stamped), int(either)
        if filter_params is None:
            items += [
                ContextItem("numbers", (
                    f"Images that show they were generated: at least {either}. With a generator's metadata or "
                    f"prompt in the file: {meta}. Licensed as synthetic (ComfyUI's stamp, or the dataset's "
                    f"default): {stamped}."), own=True),
                ContextItem("numbers", (
                    "An image with no sign is not proof it is real: metadata is often stripped when an image is "
                    "saved or shared. The has_ai_artifacts quality flag is about the caption text (a captioner's "
                    "leftovers), not the image, so it is not counted."), own=True),
            ]
            return items

        if matched_total:
            m_meta, m_stamped, m_either = (await db.execute(_filtered_generated_stmt(ds, filter_params))).one()
            m_meta, m_stamped, m_either = int(m_meta), int(m_stamped), int(m_either)
        else:
            m_meta = m_stamped = m_either = 0
        items += [
            ContextItem("numbers", (
                f"Matching images that show they were generated: at least {m_either} of {either} in the dataset. "
                f"With a generator's metadata or prompt in the file: {m_meta} of {meta}. Licensed as synthetic "
                f"(ComfyUI's stamp, or the dataset's default): {m_stamped} of {stamped}."), own=True),
            ContextItem("numbers", (
                "An image with no sign is not proof it is real: metadata is often stripped when an image is "
                "saved or shared. The has_ai_artifacts quality flag is about the caption text (a captioner's "
                "leftovers), not the image, so it is not counted."), own=True),
        ]
        return items

    if by == "content":
        from backend.services import analyst_refs, content_groups_service

        info = await content_groups_service.summary_for_analyst(db, ds.id)
        grouping = info["grouping"]
        saved_custom = info.get("saved_custom")
        with_vec = info["with_vector"]
        img_total = info["image_total"]
        if grouping is None:
            items.append(ContextItem("numbers", (
                f"No content grouping exists yet ({with_vec} of {img_total} images have CLIP vectors). "
                "Auto or Custom content groups can be created on the Health or Gallery page, or "
                "proposed via a crucible-content-groups action when Identity is shared."), own=True))
            if saved_custom:
                sg_all = saved_custom["groups"]
                enabled_n = sum(1 for sg in sg_all if sg.get("enabled", True))
                paused_n = len(sg_all) - enabled_n
                mode_str = "independent" if saved_custom.get("independent") else "linked"
                items.append(ContextItem("numbers", (
                    f"Saved custom group draft: {_n(enabled_n, 'enabled group')}, "
                    f"{_n(paused_n, 'paused group')} (mode: {mode_str}, cutoff: {saved_custom['strictness']})."),
                    own=True))
                for sg in sg_all[:limit]:
                    items.append(ContextItem("identity", _format_custom_spec(sg), prefix="Saved group: "))
                if len(sg_all) > limit:
                    items.append(ContextItem("numbers", f"{len(sg_all) - limit} more saved custom groups.", own=True))
            return items

        mode = grouping.mode or "auto"
        pct = round(100 * with_vec / img_total) if img_total else 0
        changed = info["changed"] or {"added": 0, "removed": 0, "cleared": 0}
        stale_parts = []
        if changed["added"]:
            stale_parts.append(f"{changed['added']} added with vectors")
        if changed["removed"]:
            stale_parts.append(f"{changed['removed']} removed")
        if changed["cleared"]:
            stale_parts.append(f"{changed['cleared']} edited (vectors cleared)")
        stale_text = ("; changed since grouping: " + ", ".join(stale_parts)) if stale_parts else "; up to date since grouping"

        if mode == "custom":
            strict = grouping.strictness or "loose"
            header = (
                f"Content grouping: Custom (Match cutoff: {strict}; independent — images may appear in multiple groups), "
                if getattr(grouping, "independent", False)
                else f"Content grouping: Custom (Other cutoff: {strict}), "
            )
            items.append(ContextItem("numbers", (
                f"{header}grouped {grouping.created_at:%Y-%m-%d %H:%M}. "
                "CLIP-estimated custom groups (approximate, not ground truth)."), own=True))
        else:
            items.append(ContextItem("numbers", (
                f"Content grouping: Auto (spherical k-means), grouped {grouping.created_at:%Y-%m-%d %H:%M}. "
                "Unsupervised CLIP clusters (approximate visual guide, not ground truth — clusters may mix "
                "visual axes)."), own=True))

        groups = list(info["groups"])
        match_by_gid: dict[str, int] | None = None
        if filter_params is not None:
            match_by_gid = (
                {gid: int(c) for gid, c in (await db.execute(_filtered_content_stmt(grouping.id, filter_params))).all()}
                if matched_total else {}
            )
            groups.sort(key=lambda g: (-match_by_gid.get(g["id"], 0), -g["live_size"], g["index"]))

        items.append(ContextItem("numbers", (
            f"Coverage: {with_vec} of {img_total} images ({pct}%) have CLIP vectors; "
            f"{_n(len(groups), 'group')}{stale_text}."), own=True))
        if chat_id:
            if filter_params is None:
                items.append(ContextItem("numbers", (
                    "Each group has a [[filter:N]] link; cite it in your reply, pass filter_number=N to "
                    "sample_captions or view_images (ordered by typicality), or combine it with other filters "
                    "using content_group or content_group_filter=N (and optional content_typical) in "
                    "count_images / sample_captions."), own=True))
            else:
                items.append(ContextItem("numbers", (
                    f"Each group's [[filter:N]] link selects the whole group; combine it with "
                    f"[[filter:{filter_number}]] via count_images or make_set(all_of=[{filter_number}, N]) "
                    "to open only the matching images."), own=True))

        shown = groups[:limit]
        rest = groups[limit:]
        for g in shown:
            fref = ""
            if chat_id:
                n = await analyst_refs.number_filter(db, chat_id, {"content_group": g["id"]})
                fref = f" · group: [[filter:{n}]]" if filter_params is not None else f" [[filter:{n}]]"
            if match_by_gid is None:
                share_pct = round(g["share"] * 100, 1)
                counts_text = f"{_n(g['live_size'], 'image')} ({share_pct:g}%){fref}"
            else:
                mc = match_by_gid.get(g["id"], 0)
                group_pct = round(100 * mc / g["live_size"], 1) if g["live_size"] else 0.0
                counts_text = f"{mc} of {_n(g['live_size'], 'image')} ({group_pct:g}% of group){fref}"
            kind = g["kind"]
            gname = g["name"]
            if kind == "other":
                items.append(ContextItem("numbers", f"Other / Unmatched: {counts_text}", own=True))
            elif kind == "custom" and gname:
                items.append(ContextItem(
                    "numbers", counts_text, own=True,
                    label=gname, label_category="identity",
                    prefix=f"Group {g['index'] + 1} · ",
                ))
                items.append(ContextItem(
                    "identity", _format_custom_detail(g),
                    prefix=f"Group {g['index'] + 1} definition: ",
                ))
            elif gname:
                cat = "tags" if g["category"] == "Tags" else "captions"
                items.append(ContextItem(
                    "numbers", counts_text, own=True,
                    label=gname, label_category=cat,
                    prefix=f"Group {g['index'] + 1} · ",
                ))
            else:
                items.append(ContextItem("numbers", f"Group {g['index'] + 1}: {counts_text}", own=True))
        if rest:
            if getattr(grouping, "independent", False):
                rest_msg = f"{len(rest)} more content groups."
            elif match_by_gid is None:
                rest_msg = f"{len(rest)} more content groups covering {_n(sum(g['live_size'] for g in rest), 'image')}."
            else:
                rest_m = sum(match_by_gid.get(g["id"], 0) for g in rest)
                rest_t = sum(g["live_size"] for g in rest)
                rest_msg = f"{len(rest)} more content groups covering {rest_m} of {_n(rest_t, 'image')}."
            items.append(ContextItem("numbers", rest_msg, own=True))

        if saved_custom:
            sg_all = saved_custom["groups"]
            enabled_n = sum(1 for sg in sg_all if sg.get("enabled", True))
            paused = [sg for sg in sg_all if not sg.get("enabled", True)]
            mode_str = "independent" if saved_custom.get("independent") else "linked"
            if mode == "auto":
                items.append(ContextItem("numbers", (
                    f"Saved custom group config (inactive while Auto is active): {_n(enabled_n, 'enabled group')}, "
                    f"{_n(len(paused), 'paused group')} (mode: {mode_str}, cutoff: {saved_custom['strictness']})."),
                    own=True))
                for sg in sg_all[:limit]:
                    items.append(ContextItem("identity", _format_custom_spec(sg), prefix="Saved custom group: "))
                if len(sg_all) > limit:
                    items.append(ContextItem("numbers", f"{len(sg_all) - limit} more saved custom groups.", own=True))
            elif saved_custom.get("has_unapplied_edits"):
                items.append(ContextItem("numbers", (
                    f"Saved custom group config has unapplied edits since the last regroup "
                    f"({_n(enabled_n, 'enabled group')}, {_n(len(paused), 'paused group')}; "
                    f"mode: {mode_str}, cutoff: {saved_custom['strictness']}):"), own=True))
                for sg in sg_all[:limit]:
                    items.append(ContextItem("identity", _format_custom_spec(sg), prefix="Saved group: "))
                if len(sg_all) > limit:
                    items.append(ContextItem("numbers", f"{len(sg_all) - limit} more saved custom groups.", own=True))
            elif paused:
                items.append(ContextItem("numbers", (
                    f"Saved custom group config also has {_n(len(paused), 'paused group')}:"), own=True))
                for sg in paused[:limit]:
                    items.append(ContextItem("identity", _format_custom_spec(sg), prefix="Paused saved group: "))
                if len(paused) > limit:
                    items.append(ContextItem("numbers", f"{len(paused) - limit} more paused custom groups.", own=True))
        return items

    if by == "look_for":
        from backend.services import analyst_refs, look_for_service

        cap = min(limit, LOOK_FOR_BREAKDOWN_MAX)
        total_runs = int(await db.scalar(
            select(func.count(LookForRun.id)).where(LookForRun.dataset_id == ds.id)
        ) or 0)
        if not total_runs:
            items.append(ContextItem("numbers", "No look-for runs on this dataset yet.", own=True))
            return items

        runs = await look_for_service.list_runs(db, ds.id, limit=cap, include_sample=False)
        run_ids = [r.id for r in runs]
        action_ids = dict((await db.execute(
            select(LookForRun.id, LookForRun.chat_action_id).where(LookForRun.id.in_(run_ids))
        )).all())
        this_chat_ids: set[str] = set()
        if chat_id and run_ids:
            this_chat_ids = set((await db.execute(
                select(LookForRun.id)
                .join(ChatAction, ChatAction.id == LookForRun.chat_action_id)
                .join(ChatMessage, ChatMessage.id == ChatAction.message_id)
                .where(
                    ChatMessage.chat_id == chat_id,
                    LookForRun.dataset_id == ds.id,
                    LookForRun.id.in_(run_ids),
                    ChatAction.action == "look_for",
                    func.json_extract(ChatAction.result, "$.look_for_run_id") == LookForRun.id,
                )
            )).scalars().all())

        lf_match: dict[str, dict[str | None, int]] | None = None
        if filter_params is not None:
            lf_match = {}
            if run_ids and matched_total:
                for rid, ans, cnt in (await db.execute(_filtered_look_for_stmt(run_ids, filter_params))).all():
                    lf_match.setdefault(rid, {})[ans] = int(cnt)

        items.append(ContextItem("numbers", (
            f"{_n(total_runs, 'look-for run')} on this dataset; showing the newest {len(runs)} (newest first)."
        ), own=True))
        if filter_params is not None and chat_id:
            items.append(ContextItem("numbers", (
                f"Counts below show images matching [[filter:{filter_number}]] alongside each run's totals; "
                "yeses/noes [[filter:N]] links select the whole run."
            ), own=True))
        for out in runs:
            if out.id in this_chat_ids:
                source = "this chat"
                label_cat = "numbers"
            elif action_ids.get(out.id) is None:
                source = "gallery"
                label_cat = "identity"
            else:
                source = "another chat"
                label_cat = "identity"
            if lf_match is None:
                status_parts = [f"{out.yes} yes", f"{out.no} no of {out.total}"]
                if out.running:
                    status_parts.append("still running")
                elif out.unasked:
                    status_parts.append(f"{out.unasked} unasked")
            else:
                rc = lf_match.get(out.id, {})
                m_yes = rc.get("yes", 0)
                m_no = rc.get("no", 0)
                m_tot = sum(rc.values())
                m_unasked = m_tot - m_yes - m_no
                status_parts = [f"{m_yes} of {out.yes} yes", f"{m_no} of {out.no} no ({m_tot} of {out.total} images)"]
                if out.running:
                    status_parts.append("still running")
                elif out.unasked:
                    status_parts.append(f"{m_unasked} of {out.unasked} unasked")
            frefs: list[str] = []
            if chat_id and out.yes:
                n = await analyst_refs.number_filter(db, chat_id, {"look_for_run": out.id})
                frefs.append(f"yeses: [[filter:{n}]]")
            if chat_id and out.no:
                n = await analyst_refs.number_filter(db, chat_id, {"look_for_run": out.id, "look_for_answer": "no"})
                frefs.append(f"noes: [[filter:{n}]]")
            fref = (" · " + " · ".join(frefs)) if frefs else ""
            body = f"{', '.join(status_parts)} ({source}, {out.created_at:%Y-%m-%d %H:%M}){fref}"
            phrase_label = f'"{out.phrase}"' + (f' (not "{out.exclude}")' if out.exclude else "")
            items.append(ContextItem(
                "numbers", body, own=True,
                label=phrase_label, label_category=label_cat,
                prefix="Look-for run: ",
            ))
        if total_runs > len(runs):
            items.append(ContextItem(
                "numbers", f"{total_runs - len(runs)} older look-for runs not shown.", own=True,
            ))
        return items

    if by == "scores":
        if filter_params is None:
            stats = await get_dataset_stats(db, ds.id)
            spread = stats.get("score_spread") or {}
            if not spread:
                items.append(ContextItem("numbers", "No images have been scored yet.", own=True))
                return items
            cov = stats.get("score_coverage") or {}
            aes_models = sorted(
                (k.removeprefix("aesthetic_"), int(v))
                for k, v in cov.items() if k.startswith("aesthetic_") and v
            )
            spread_heading = "Score spread (min / p10 / median / p90 / max across scored images):"
        else:
            if not matched_total:
                items.append(ContextItem(
                    "numbers", f"No images match [[filter:{filter_number}]], so there is no score spread to show.",
                    own=True,
                ))
                return items
            score_vals: dict[str, list[float]] = {f: [] for f in _SPREAD_SCORE_FIELDS}
            aes_counts: dict[str, int] = {}
            for row in (await db.execute(_filtered_scores_stmt(filter_params))).all():
                for idx_f, field in enumerate(_SPREAD_SCORE_FIELDS):
                    val = row[idx_f]
                    if val is not None:
                        score_vals[field].append(float(val))
                aes_m = row[-1]
                if aes_m:
                    aes_counts[aes_m] = aes_counts.get(aes_m, 0) + 1
            spread = compute_score_spread(score_vals)
            if not spread:
                items.append(ContextItem(
                    "numbers", f"No images matching [[filter:{filter_number}]] have been scored yet.", own=True,
                ))
                return items
            aes_models = sorted(aes_counts.items())
            spread_heading = (
                f"Score spread across [[filter:{filter_number}]] "
                "(min / p10 / median / p90 / max across scored matching images):"
            )

        if aes_models:
            mix_note = " (mixed scales — not directly comparable)" if len(aes_models) > 1 else ""
            items.append(ContextItem("numbers", (
                "Aesthetic models: " + ", ".join(f"{m} ({n})" for m, n in aes_models) + f"{mix_note}."
            ), own=True))

        style_run = await db.scalar(
            select(StyleSimilarityRun).where(StyleSimilarityRun.dataset_id == ds.id)
        )
        if style_run is not None:
            s_parts = [style_run.embedding_type or "clip"]
            if style_run.dino_layer is not None:
                s_parts.append(f"DINO layer {style_run.dino_layer}")
            if style_run.clip_weight is not None and style_run.dino_weight is not None:
                s_parts.append(f"blend {style_run.clip_weight:.2f}/{style_run.dino_weight:.2f}")
            items.append(ContextItem("numbers", "Style similarity mode: " + ", ".join(s_parts) + ".", own=True))

        items.append(ContextItem("numbers", spread_heading, own=True))
        entries = [(f, spread[f]) for f in _SCORE_LABELS if f in spread]
        for field, s in entries[:limit]:
            label = _SCORE_LABELS[field]
            items.append(ContextItem("numbers", (
                f"{label} (n={s['n']}): min {_fmt_score(s['min'])}, p10 {_fmt_score(s['p10'])}, "
                f"median {_fmt_score(s['median'])}, p90 {_fmt_score(s['p90'])}, max {_fmt_score(s['max'])}"
            ), own=True))
        if len(entries) > limit:
            items.append(ContextItem("numbers", f"{len(entries) - limit} more score columns not shown.", own=True))
        return items

    if by == "duplicates":
        from backend.services import analyst_refs

        flagged_rows = list((await db.execute(_duplicate_flagged_stmt(ds.id, None))).all())
        if not flagged_rows:
            items.append(ContextItem("numbers", "No duplicate groups found.", own=True))
            return items

        flagged_rows.sort(key=lambda r: (r.created_at or datetime.min, r.id))
        flagged_ids = {r.id for r in flagged_rows}
        group_keys = {(r.quality_flags or {}).get("duplicate_of") or r.id for r in flagged_rows}

        roots: dict[str, tuple] = {}
        root_ids = [k for k in group_keys if k not in flagged_ids]
        for chunk in chunked(root_ids):
            res = await db.execute(
                select(Image.id, Image.filename, Image.created_at)
                .where(Image.id.in_(chunk), Image.dataset_id == ds.id)
            )
            for row in res.all():
                roots[row.id] = row

        raw_groups: dict[str, list[tuple]] = {}
        for r in flagged_rows:
            key = (r.quality_flags or {}).get("duplicate_of") or r.id
            raw_groups.setdefault(key, []).append((r.id, r.filename or "", r.created_at, False))

        groups: list[list[tuple]] = []
        for key, copies in raw_groups.items():
            root = roots.get(key)
            if root is not None:
                members = [(root.id, root.filename or "", root.created_at, True), *copies]
            elif len(copies) >= 2:
                members = copies
            else:
                continue
            groups.append(members)

        if not groups:
            items.append(ContextItem("numbers", "No duplicate groups found.", own=True))
            return items

        cap = min(limit, DUPLICATE_GROUPS_MAX)
        if filter_params is None:
            groups.sort(key=lambda g: (-len(g), g[0][2] or datetime.min, g[0][0]))
            shown_groups = groups[:cap]
            rest_groups = groups[cap:]
            total_in_groups = sum(len(g) for g in groups)
            total_copies = sum(sum(1 for m in g if not m[3]) for g in groups)

            items.append(ContextItem("numbers", (
                f"{_n(len(groups), 'duplicate group')} ({_n(total_in_groups, 'image')} total, "
                f"{_n(total_copies, 'flagged copy', 'flagged copies')}); showing the largest {len(shown_groups)}. "
                "Use view_images or get_image with [[image:N]] to inspect."
            ), own=True))

            shown_ids = [
                m[0] for g in shown_groups for m in g[:DUPLICATE_MEMBERS_SHOWN]
            ]
            numbers = await analyst_refs.number_images(db, chat_id, shown_ids) if chat_id and shown_ids else {}

            for idx, members in enumerate(shown_groups, 1):
                has_root = members[0][3]
                note = "" if has_root else " (original root deleted)"
                extra = (
                    f"; listing first {DUPLICATE_MEMBERS_SHOWN}"
                    if len(members) > DUPLICATE_MEMBERS_SHOWN else ""
                )
                items.append(ContextItem(
                    "numbers", f"Group {idx}: {_n(len(members), 'image')}{note}{extra}.", own=True,
                ))
                for img_id, fname, _ts, is_root in members[:DUPLICATE_MEMBERS_SHOWN]:
                    role = "root" if is_root else "duplicate"
                    ref = f"[[image:{numbers[img_id]}]] " if img_id in numbers else ""
                    items.append(ContextItem(
                        "numbers", f"{ref}({role})", own=True,
                        label=base_name(fname), label_category="file_names",
                        prefix=f"Group {idx}: ",
                    ))
            if rest_groups:
                items.append(ContextItem(
                    "numbers",
                    f"{len(rest_groups)} more duplicate groups covering {_n(sum(len(g) for g in rest_groups), 'image')}.",
                    own=True,
                ))
            return items

        all_member_ids = list({m[0] for g in groups for m in g})
        matching_ids: set[str] = set()
        if matched_total:
            for chunk in chunked(all_member_ids):
                matching_ids.update((await db.scalars(
                    _apply_image_filters(select(Image.id).select_from(Image), filter_params)
                    .where(Image.id.in_(chunk))
                )).all())

        matched_groups = [
            (sum(1 for m in g if m[0] in matching_ids), g)
            for g in groups
        ]
        matched_groups = [(mc, g) for mc, g in matched_groups if mc > 0]
        if not matched_groups:
            items.append(ContextItem(
                "numbers", f"No duplicate groups contain images matching [[filter:{filter_number}]].", own=True,
            ))
            return items

        matched_groups.sort(key=lambda item: (-item[0], -len(item[1]), item[1][0][2] or datetime.min, item[1][0][0]))
        shown_mg = matched_groups[:cap]
        rest_mg = matched_groups[cap:]
        total_match_in_groups = sum(mc for mc, _ in matched_groups)
        total_in_matched_groups = sum(len(g) for _, g in matched_groups)

        items.append(ContextItem("numbers", (
            f"{_n(len(matched_groups), 'duplicate group')} (of {len(groups)} in the dataset) contain images "
            f"matching [[filter:{filter_number}]] ({total_match_in_groups} of {_n(total_in_matched_groups, 'image')} "
            f"in those groups); showing top {len(shown_mg)}. "
            "Use view_images or get_image with [[image:N]] to inspect."
        ), own=True))

        ordered_shown: list[tuple[int, list[tuple], list[tuple]]] = []
        shown_ids: list[str] = []
        for mc, members in shown_mg:
            # Show matching members first (preserving root-before-copies within matching/non-matching).
            prioritized = sorted(members, key=lambda m: (0 if m[0] in matching_ids else 1, 0 if m[3] else 1))
            listed = prioritized[:DUPLICATE_MEMBERS_SHOWN]
            ordered_shown.append((mc, members, listed))
            shown_ids.extend(m[0] for m in listed)
        numbers = await analyst_refs.number_images(db, chat_id, shown_ids) if chat_id and shown_ids else {}

        for idx, (mc, members, listed) in enumerate(ordered_shown, 1):
            has_root = members[0][3]
            note = "" if has_root else " (original root deleted)"
            extra = (
                f"; listing first {DUPLICATE_MEMBERS_SHOWN}"
                if len(members) > DUPLICATE_MEMBERS_SHOWN else ""
            )
            items.append(ContextItem(
                "numbers",
                f"Group {idx}: {mc} of {_n(len(members), 'image')} match [[filter:{filter_number}]]{note}{extra}.",
                own=True,
            ))
            for img_id, fname, _ts, is_root in listed:
                base_role = "root" if is_root else "duplicate"
                role = f"{base_role}, matches" if img_id in matching_ids else base_role
                ref = f"[[image:{numbers[img_id]}]] " if img_id in numbers else ""
                items.append(ContextItem(
                    "numbers", f"{ref}({role})", own=True,
                    label=base_name(fname), label_category="file_names",
                    prefix=f"Group {idx}: ",
                ))
        if rest_mg:
            rest_m = sum(mc for mc, _ in rest_mg)
            rest_t = sum(len(g) for _, g in rest_mg)
            items.append(ContextItem(
                "numbers",
                f"{len(rest_mg)} more duplicate groups covering {rest_m} of {_n(rest_t, 'image')}.",
                own=True,
            ))
        return items

    if by == "attributes":
        from backend.services import attribute_service

        axes, ds_total = await attribute_service.list_axes_with_stats(db, ds.id)
        if not axes:
            items.append(ContextItem("numbers", "No dataset attribute axes are defined yet.", own=True))
            return items

        total_stale = sum(int(a.get("stale_count") or 0) for a in axes)
        stale_note = f"; {_n(total_stale, 'stale assignment')} across axes" if total_stale else ""
        if filter_params is None:
            items.append(ContextItem(
                "numbers",
                f"{_n(len(axes), 'attribute axis', 'attribute axes')} defined{stale_note}.",
                own=True,
            ))
            shown_axes = axes[:limit]
            for ax in shown_axes:
                vc = ax.get("value_counts") or {}
                val_bits = [
                    f"{v['key']}={int(vc.get(v['key'], 0))}"
                    for v in (ax.get("allowed_values") or [])
                    if isinstance(v, dict) and v.get("key")
                ]
                vals_str = ", ".join(val_bits) if val_bits else "(no values)"
                st = int(ax.get("stale_count") or 0)
                st_str = f", {st} stale" if st else ""
                items.append(ContextItem(
                    "identity",
                    f"{ax['key']} ({ax['display_name']}, {ax['kind']}): {vals_str}",
                    prefix="Axis: ",
                    suffix=f" — {ax['tagged_count']}/{ds_total} tagged, {ax['untagged_count']} untagged{st_str}",
                ))
            if len(axes) > limit:
                items.append(ContextItem("numbers", f"{len(axes) - limit} more attribute axes not shown.", own=True))
            return items

        # Filtered breakdown: count matching images per (axis_id, value_key).
        match_ids = (
            list((await db.scalars(_apply_image_filters(select(Image.id).select_from(Image), filter_params))).all())
            if matched_total else []
        )
        match_by_axis_val: dict[tuple[str, str], int] = {}
        match_tagged_by_axis: dict[str, set[str]] = {}
        for chunk in chunked(match_ids):
            arows = (await db.execute(
                select(ImageAttribute.axis_id, ImageAttribute.value_key, ImageAttribute.image_id)
                .where(ImageAttribute.image_id.in_(chunk))
            )).all()
            for aid, vkey, iid in arows:
                match_by_axis_val[(aid, vkey)] = match_by_axis_val.get((aid, vkey), 0) + 1
                match_tagged_by_axis.setdefault(aid, set()).add(iid)

        items.append(ContextItem(
            "numbers",
            f"{_n(len(axes), 'attribute axis', 'attribute axes')} defined "
            f"(counting matches within [[filter:{filter_number}]] alongside totals){stale_note}.",
            own=True,
        ))
        shown_axes = axes[:limit]
        for ax in shown_axes:
            aid = ax["id"]
            vc = ax.get("value_counts") or {}
            val_bits = [
                f"{v['key']}={match_by_axis_val.get((aid, v['key']), 0)}/{int(vc.get(v['key'], 0))}"
                for v in (ax.get("allowed_values") or [])
                if isinstance(v, dict) and v.get("key")
            ]
            vals_str = ", ".join(val_bits) if val_bits else "(no values)"
            mt = len(match_tagged_by_axis.get(aid, ()))
            items.append(ContextItem(
                "identity",
                f"{ax['key']} ({ax['display_name']}, {ax['kind']}): {vals_str}",
                prefix="Axis: ",
                suffix=f" — {mt}/{matched_total} matching tagged ({ax['tagged_count']}/{ds_total} overall)",
            ))
        if len(axes) > limit:
            items.append(ContextItem("numbers", f"{len(axes) - limit} more attribute axes not shown.", own=True))
        return items

    raise ValueError(f"unknown view {by!r}")


async def _summary_validator(db: AsyncSession, ds: Dataset) -> tuple:
    """What the summary's counts depend on: the image rows (`_image_validator`, which any
    change to an image's licence, metadata, folder or lineage bumps), the dataset's
    default licence, the active content grouping, and the label, detection and video
    tables, whose rows do not touch the image rows. Each of those is a count and a max
    over its own primary key."""
    labels = (await db.execute(select(func.count(ImageLabel.id), func.max(ImageLabel.id)))).one()
    detections = (await db.execute(select(func.count(Detection.id), func.max(Detection.id)))).one()
    videos = (await db.execute(select(func.count(Video.id), func.max(Video.updated_at))
                               .where(Video.dataset_id == ds.id))).one()
    grouping = (await db.execute(
        select(ContentGrouping.id, ContentGrouping.created_at)
        .where(ContentGrouping.dataset_id == ds.id)
    )).one_or_none()
    attr_axes = (await db.execute(
        select(func.count(AttributeAxis.id), func.max(AttributeAxis.updated_at))
        .where(AttributeAxis.dataset_id == ds.id)
    )).one()
    return (await _image_validator(db, ds.id, None), ds.license or "", tuple(labels), tuple(detections),
            (videos[0], str(videos[1])), (grouping[0], str(grouping[1])) if grouping else None,
            (attr_axes[0], str(attr_axes[1])))


async def summary_line(db: AsyncSession, ds: Dataset) -> str | None:
    """"Also here: 3 subfolders, 5 labels in use, …", the parts that are not zero, or
    None. Numbers only, never a name. It runs on every context build (each send and each
    preview), so it is cached whole on `_summary_validator`; a miss scans through the Stats
    index pin (`_stats_scan`)."""
    validator = await _summary_validator(db, ds)
    key = (ds.id, None, _SUMMARY_SLOT)
    cached = _stats_cache_get(key, validator)
    if cached is not None:
        return cached["line"]

    # Covering index scan on `ix_images_dataset_subfolder` (not pinned to `ix_images_dataset_id`,
    # which would have to visit every table row to read `subfolder`).
    folders = int(await db.scalar(
        select(func.count(func.distinct(Image.subfolder)))
        .where(Image.dataset_id == ds.id, Image.subfolder != "")
    ) or 0)
    labels = int(await db.scalar(_stats_scan(
        select(func.count(func.distinct(ImageLabel.label_id))).select_from(Image)
        .join(ImageLabel, ImageLabel.image_id == Image.id),
        ds.id, None)) or 0)
    detected = int(await db.scalar(_stats_scan(
        select(func.count(func.distinct(Detection.image_id))).select_from(Image)
        .join(Detection, Detection.image_id == Image.id),
        ds.id, None)) or 0)
    frames = await _count(db, ds, _frame())
    total_videos = int(await db.scalar(
        select(func.count(Video.id)).where(Video.dataset_id == ds.id)
    ) or 0)
    has_frame = select(Image.id).where(
        Image.source_video_id == Video.id, Image.dataset_id == ds.id,
    ).exists()
    unextracted_videos = int(await db.scalar(
        select(func.count(Video.id)).where(Video.dataset_id == ds.id, ~has_frame)
    ) or 0) if total_videos else 0
    generated = await _count(db, ds, or_(_GENERATOR_METADATA, _synthetic(ds)))

    parts = []
    if folders:
        parts.append(_n(folders, "subfolder"))
    if labels:
        parts.append(_n(labels, "label") + " in use")
    if detected:
        parts.append(_n(detected, "image") + " with detections")
    if total_videos:
        v_part = _n(total_videos, "video")
        if unextracted_videos:
            v_part += f" ({unextracted_videos} unextracted)"
        parts.append(v_part)
    if frames:
        parts.append(_n(frames, "video frame"))
    if generated:
        parts.append(f"at least {_n(generated, 'generated image')}")
    if validator[-2] is not None:
        from backend.services import content_groups_service

        cg = await content_groups_service.summary_for_analyst(db, ds.id)
        if cg["grouping"] is not None:
            mode = cg["grouping"].mode or "auto"
            ng = len(cg["groups"])
            pct = round(100 * cg["with_vector"] / cg["image_total"]) if cg["image_total"] else 0
            ch = cg["changed"] or {"added": 0, "removed": 0, "cleared": 0}
            ch_total = ch["added"] + ch["removed"] + ch["cleared"]
            cg_parts = [mode, _n(ng, "group"), f"{pct}% covered"]
            if ch_total:
                cg_parts.append(f"{ch_total} changed since")
            parts.append(f"content groups ({', '.join(cg_parts)})")
    if validator[-1][0]:
        parts.append(_n(int(validator[-1][0]), "attribute axis", "attribute axes"))
    line = ("Also here: " + ", ".join(parts) + ".") if parts else None
    _stats_cache_put(key, validator, {"line": line})
    return line
