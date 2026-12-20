"""The analyst's small views: image counts by subfolder, label, detection class, in-place
edit, captioning model, source video, and signs of being generated (M12 follow-up batch
B3; rulings in decision 21's batch B amendment).

One tool, `breakdown(by=…)`, rather than seven, since a small model handles fewer tools
better. Each view returns `ContextItem`s for `analyst_context.render_tool_result`: counts
as `numbers`, and any name in its own category (a subfolder or a video's file name under
`file_names`, a label or class under `tags`), left out and counted when that is off.
`summary_line` is the one line the context carries, so a model knows a breakdown is worth
calling. See docs/dev/analyst/tool-registry.md.
"""
from sqlalchemy import func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import ContentGrouping, Dataset, Detection, Image, ImageLabel, Label, Video
from backend.services.analyst_context import ContextItem, base_name
from backend.services.dataset_service import _image_validator, _stats_cache_get, _stats_cache_put, _stats_scan

VIEWS = ("subfolder", "label", "detection_class", "edits", "captioned_by", "video_frames", "generated", "content")

_SUMMARY_SLOT = "analyst_summary"

# A file's generation metadata as evidence it was generated: what a generator writes (an
# A1111-style parameters block or a ComfyUI workflow), or a prompt. Narrower than the
# gallery's "has metadata" (`routers/images.py::_HAS_GENERATION_METADATA`): a PNG comment
# or an EXIF UserComment is stored as `source: unknown`, and cameras and editors write
# those, so it is no sign at all.
_GENERATOR_METADATA = or_(
    func.json_extract(Image.generation_metadata, "$.source").in_(("a1111", "comfyui")),
    func.json_extract(Image.generation_metadata, "$.prompt").isnot(None),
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


def _tail(rest: list, noun: str) -> list[ContextItem]:
    if not rest:
        return []
    return [ContextItem("numbers", f"{len(rest)} more {noun} covering {_n(sum(c for _, c in rest), 'image')}.",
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
    return int(await db.scalar(_stats_scan(select(func.count(Image.id)), ds.id, None).where(*where)) or 0)


async def breakdown(
    db: AsyncSession, ds: Dataset, by: str, limit: int, *, chat_id: str | None = None,
) -> list[ContextItem]:
    in_ds = Image.dataset_id == ds.id
    total = await _count(db, ds)
    items = [ContextItem("numbers", f"Images in the dataset: {total}, those under rejects/ included.", own=True)]
    if not total:
        return items

    if by == "subfolder":
        rows = (await db.execute(select(Image.subfolder, func.count(Image.id))
                                 .where(in_ds).group_by(Image.subfolder))).all()
        folders = [(f, c) for f, c in rows if f]
        top = next((c for f, c in rows if not f), 0)
        shown, rest = _ranked(folders, limit)
        items.append(ContextItem("numbers", (
            f"{_n(len(folders), 'subfolder')}; {_n(top, 'image')} in the top-level folder. Each count is the "
            "images directly in that folder, not those in folders below it."), own=True))
        items += [ContextItem("file_names", f, prefix="Subfolder: ", suffix=f" ({_n(c, 'image')})") for f, c in shown]
        return items + _tail(rest, "subfolders")

    if by == "label":
        rows = (await db.execute(
            select(Label.name, func.count(func.distinct(ImageLabel.image_id)))
            .join(ImageLabel, ImageLabel.label_id == Label.id).join(Image, Image.id == ImageLabel.image_id)
            .where(in_ds).group_by(Label.id, Label.name))).all()
        labelled = int(await db.scalar(
            select(func.count(func.distinct(ImageLabel.image_id))).join(Image, Image.id == ImageLabel.image_id)
            .where(in_ds)) or 0)
        shown, rest = _ranked(rows, limit)
        items.append(ContextItem("numbers", (
            f"{_n(len(rows), 'label')} in use. Images with at least one: {labelled}; with none: "
            f"{total - labelled}. An image can carry several labels."), own=True))
        items += [ContextItem("tags", name, prefix="Label: ", suffix=f" ({_n(c, 'image')})") for name, c in shown]
        return items + _tail(rest, "labels")

    if by == "detection_class":
        images = func.count(func.distinct(Detection.image_id))
        rows = (await db.execute(
            select(Detection.label, images).join(Image, Image.id == Detection.image_id)
            .where(in_ds).group_by(Detection.label))).all()
        detected = int(await db.scalar(
            select(func.count(func.distinct(Detection.image_id))).join(Image, Image.id == Detection.image_id)
            .where(in_ds)) or 0)
        shown, rest = _ranked(rows, limit)
        items.append(ContextItem("numbers", (
            f"{_n(len(rows), 'detection class', 'detection classes')}. Images with at least one detection: "
            f"{detected}; with none: {total - detected}. Counts are images, not detections."), own=True))
        items += [ContextItem("tags", label or "(unnamed)", prefix="Detected: ", suffix=f" ({_n(c, 'image')})")
                  for label, c in shown]
        return items + _tail(rest, "classes")

    if by == "edits":
        # `processing_history` is a JSON list of `{op, ..., at}` (`utils.record_in_place`).
        rows = (await db.execute(text(
            "SELECT json_extract(e.value, '$.op') AS op, count(*) AS n, count(DISTINCT images.id) AS imgs "
            "FROM images, json_each(images.processing_history) AS e "
            "WHERE images.dataset_id = :ds AND json_type(images.processing_history) = 'array' "
            "GROUP BY op"), {"ds": ds.id})).all()
        edited = int(await db.scalar(text(
            "SELECT count(*) FROM images WHERE dataset_id = :ds "
            "AND json_type(processing_history) = 'array' AND json_array_length(processing_history) > 0"),
            {"ds": ds.id}) or 0)
        items.append(ContextItem("numbers", (
            f"Images edited in place (cropped, resized, upscaled and so on): {edited}; not edited: "
            f"{total - edited}. An image's scores and caption check may predate its edits."), own=True))
        ranked = sorted(rows, key=lambda r: (-r[2], str(r[0])))
        for op, n, imgs in ranked[:limit]:
            # The op names are Crucible's, but read back from the database: cleaned.
            items.append(ContextItem("numbers", str(op or "unknown"), prefix="Edit: ",
                                     suffix=f" ({_n(imgs, 'image')}, {_n(n, 'time')})"))
        return items + _tail([(r[0], r[2]) for r in ranked[limit:]], "kinds of edit")

    if by == "captioned_by":
        captioned = Image.caption_text != ""
        rows = (await db.execute(select(Image.captioned_by, func.count(Image.id))
                                 .where(in_ds, captioned).group_by(Image.captioned_by))).all()
        models = [(m, c) for m, c in rows if m and m not in _NOT_MODELS]
        others = {m: c for m, c in rows if m in _NOT_MODELS}
        unknown = sum(c for m, c in rows if not m)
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

    if by == "video_frames":
        rows = (await db.execute(
            select(Video.filename, func.count(Image.id)).join(Video, Video.id == Image.source_video_id)
            .where(in_ds).group_by(Video.id, Video.filename))).all()
        away = await _count(db, ds, Image.source_video_id.is_(None), Image.source_timestamp_ms.isnot(None))
        frames = sum(c for _, c in rows) + away
        shown, rest = _ranked([(base_name(f or ""), c) for f, c in rows], limit)
        elsewhere = (f", and {away} whose video is not in this dataset (deleted since, or the frame was "
                     "copied or moved here)") if away else ""
        items.append(ContextItem("numbers", (
            f"Frames taken from videos: {frames}, from {_n(len(rows), 'video')} here{elsewhere}. "
            f"Images that are not frames: {total - frames}."), own=True))
        items += [ContextItem("file_names", name, prefix="Video: ", suffix=f" ({_n(c, 'frame')})") for name, c in shown]
        return items + _tail(rest, "videos")

    if by == "generated":
        meta = await _count(db, ds, _GENERATOR_METADATA)
        stamped = await _count(db, ds, _synthetic(ds))
        either = await _count(db, ds, or_(_GENERATOR_METADATA, _synthetic(ds)))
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

    if by == "content":
        from backend.services import analyst_refs, content_groups_service

        info = await content_groups_service.summary_for_analyst(db, ds.id)
        grouping = info["grouping"]
        with_vec = info["with_vector"]
        img_total = info["image_total"]
        if grouping is None:
            items.append(ContextItem("numbers", (
                f"No content grouping exists yet ({with_vec} of {img_total} images have CLIP vectors). "
                "Tools are read-only; the user can create Auto or Custom content groups on the Health or "
                "Gallery page."), own=True))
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
            items.append(ContextItem("numbers", (
                f"Content grouping: Custom (Other cutoff: {strict}), grouped {grouping.created_at:%Y-%m-%d %H:%M}. "
                "CLIP-estimated custom groups (approximate, not ground truth)."), own=True))
        else:
            items.append(ContextItem("numbers", (
                f"Content grouping: Auto (spherical k-means), grouped {grouping.created_at:%Y-%m-%d %H:%M}. "
                "Unsupervised CLIP clusters (approximate visual guide, not ground truth — clusters may mix "
                "visual axes)."), own=True))

        groups = info["groups"]
        items.append(ContextItem("numbers", (
            f"Coverage: {with_vec} of {img_total} images ({pct}%) have CLIP vectors; "
            f"{_n(len(groups), 'group')}{stale_text}."), own=True))
        if chat_id:
            items.append(ContextItem("numbers", (
                "Each group has a [[filter:N]] link; cite it in your reply or pass filter_number=N to "
                "sample_captions or view_images to inspect it."), own=True))

        shown = groups[:limit]
        rest = groups[limit:]
        for g in shown:
            fref = ""
            if chat_id:
                n = await analyst_refs.number_filter(db, chat_id, {"content_group": g["id"]})
                fref = f" [[filter:{n}]]"
            share_pct = round(g["share"] * 100, 1)
            counts_text = f"{_n(g['live_size'], 'image')} ({share_pct:g}%){fref}"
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
            items.append(ContextItem(
                "numbers",
                f"{len(rest)} more content groups covering {_n(sum(g['live_size'] for g in rest), 'image')}.",
                own=True,
            ))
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
    return (await _image_validator(db, ds.id, None), ds.license or "", tuple(labels), tuple(detections),
            (videos[0], str(videos[1])), (grouping[0], str(grouping[1])) if grouping else None)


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

    folders = int(await db.scalar(_stats_scan(
        select(func.count(func.distinct(Image.subfolder))), ds.id, None).where(Image.subfolder != "")) or 0)
    labels = int(await db.scalar(_stats_scan(
        select(func.count(func.distinct(ImageLabel.label_id))).select_from(Image)
        .join(ImageLabel, ImageLabel.image_id == Image.id),
        ds.id, None)) or 0)
    detected = int(await db.scalar(_stats_scan(
        select(func.count(func.distinct(Detection.image_id))).select_from(Image)
        .join(Detection, Detection.image_id == Image.id),
        ds.id, None)) or 0)
    frames = await _count(db, ds, _frame())
    generated = await _count(db, ds, or_(_GENERATOR_METADATA, _synthetic(ds)))

    parts = []
    if folders:
        parts.append(_n(folders, "subfolder"))
    if labels:
        parts.append(_n(labels, "label") + " in use")
    if detected:
        parts.append(_n(detected, "image") + " with detections")
    if frames:
        parts.append(_n(frames, "video frame"))
    if generated:
        parts.append(f"at least {_n(generated, 'generated image')}")
    if validator[-1] is not None:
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
    line = ("Also here: " + ", ".join(parts) + ".") if parts else None
    _stats_cache_put(key, validator, {"line": line})
    return line
