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
from sqlalchemy import String, and_, func, or_, select, text, type_coerce
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import Dataset, Detection, Image, ImageLabel, Label, Video
from backend.services.analyst_context import ContextItem, base_name
from backend.services.dataset_service import _image_validator, _stats_cache_get, _stats_cache_put

VIEWS = ("subfolder", "label", "detection_class", "edits", "captioned_by", "video_frames", "generated")

_SUMMARY_SLOT = "analyst_summary_generated"

# `routers/images.py::_HAS_GENERATION_METADATA`, the gallery's own test: a JSON null or an
# empty object stored by an earlier import is no metadata. Kept here so a service does not
# import a router at load.
_HAS_METADATA = and_(
    Image.generation_metadata.isnot(None),
    type_coerce(Image.generation_metadata, String).notin_(["null", "{}"]),
)


def _ranked(rows, limit: int) -> tuple[list, list]:
    """(the first `limit`, the rest), most images first, ties by name."""
    rows = sorted(rows, key=lambda r: (-r[1], str(r[0])))
    return rows[:limit], rows[limit:]


def _tail(rest: list, noun: str) -> list[ContextItem]:
    if not rest:
        return []
    return [ContextItem("numbers", f"{len(rest)} more {noun} covering {sum(c for _, c in rest)} images.", own=True)]


def _synthetic(ds: Dataset):
    """An image whose effective licence is `synthetic`: its own, or its dataset's where it
    has none, the coalesce `licenses.resolve_provenance` applies (ComfyUI's synthetic
    stamp, `docs/dev/provenance.md`)."""
    return func.coalesce(func.nullif(Image.license, ""), ds.license or "", "") == "synthetic"


async def _count(db: AsyncSession, *where) -> int:
    return int(await db.scalar(select(func.count(Image.id)).where(*where)) or 0)


async def breakdown(db: AsyncSession, ds: Dataset, by: str, limit: int) -> list[ContextItem]:
    in_ds = Image.dataset_id == ds.id
    total = await _count(db, in_ds)
    items = [ContextItem("numbers", f"{total} images in the dataset; images under rejects/ are counted.", own=True)]
    if not total:
        return items

    if by == "subfolder":
        rows = (await db.execute(select(Image.subfolder, func.count(Image.id))
                                 .where(in_ds).group_by(Image.subfolder))).all()
        folders = [(f, c) for f, c in rows if f]
        top = next((c for f, c in rows if not f), 0)
        shown, rest = _ranked(folders, limit)
        items.append(ContextItem("numbers", (
            f"{len(folders)} subfolders; {top} images sit in the top-level folder. Each count is the "
            "images directly in that folder, not those in folders below it."), own=True))
        items += [ContextItem("file_names", f, prefix="Subfolder: ", suffix=f" ({c} images)") for f, c in shown]
        return items + _tail(rest, "subfolders")

    if by == "label":
        rows = (await db.execute(
            select(Label.name, func.count(ImageLabel.image_id))
            .join(ImageLabel, ImageLabel.label_id == Label.id).join(Image, Image.id == ImageLabel.image_id)
            .where(in_ds).group_by(Label.id, Label.name))).all()
        labelled = int(await db.scalar(
            select(func.count(func.distinct(ImageLabel.image_id))).join(Image, Image.id == ImageLabel.image_id)
            .where(in_ds)) or 0)
        shown, rest = _ranked(rows, limit)
        items.append(ContextItem("numbers", (
            f"{len(rows)} labels in use; {labelled} images carry at least one, {total - labelled} none. "
            "An image can carry several labels."), own=True))
        items += [ContextItem("tags", name, prefix="Label: ", suffix=f" ({c} images)") for name, c in shown]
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
            f"{len(rows)} detection classes; {detected} images have at least one detection, "
            f"{total - detected} none. Counts are images, not detections."), own=True))
        items += [ContextItem("tags", label or "(unnamed)", prefix="Detected: ", suffix=f" ({c} images)")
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
            f"{edited} images have been edited in place (cropped, resized, upscaled and so on), "
            f"{total - edited} not. An image's scores and caption check may predate its edits."), own=True))
        for op, n, imgs in sorted(rows, key=lambda r: (-r[2], str(r[0])))[:limit]:
            # The op names are Crucible's, but read back from the database: cleaned.
            items.append(ContextItem("numbers", str(op or "unknown"), prefix="Edit: ",
                                     suffix=f" ({imgs} images, {n} times)"))
        return items

    if by == "captioned_by":
        captioned = Image.caption_text != ""
        rows = (await db.execute(select(Image.captioned_by, func.count(Image.id))
                                 .where(in_ds, captioned).group_by(Image.captioned_by))).all()
        recorded = [(m, c) for m, c in rows if m]
        unknown = sum(c for m, c in rows if not m)
        shown, rest = _ranked(recorded, limit)
        items.append(ContextItem("numbers", (
            f"{sum(c for _, c in rows)} images are captioned: {len(recorded)} models named, and {unknown} "
            "captions with no model recorded (typed by hand, imported, or edited since)."), own=True))
        # A model name from the user's own settings: cleaned, not Crucible's words.
        items += [ContextItem("numbers", m, prefix="Captioned by: ", suffix=f" ({c} images)") for m, c in shown]
        return items + _tail(rest, "models")

    if by == "video_frames":
        rows = (await db.execute(
            select(Video.filename, func.count(Image.id)).join(Video, Video.id == Image.source_video_id)
            .where(in_ds).group_by(Video.id, Video.filename))).all()
        orphans = await _count(db, in_ds, Image.source_video_id.is_(None), Image.source_timestamp_ms.isnot(None))
        frames = sum(c for _, c in rows) + orphans
        shown, rest = _ranked([(base_name(f or ""), c) for f, c in rows], limit)
        lost = f", and {orphans} from videos deleted since" if orphans else ""
        items.append(ContextItem("numbers", (
            f"{frames} images are frames taken from videos: from {len(rows)} videos still here{lost}. "
            f"{total - frames} images are not frames."), own=True))
        items += [ContextItem("file_names", name, prefix="Video: ", suffix=f" ({c} frames)") for name, c in shown]
        return items + _tail(rest, "videos")

    if by == "generated":
        meta = await _count(db, in_ds, _HAS_METADATA)
        stamped = await _count(db, in_ds, _synthetic(ds))
        either = await _count(db, in_ds, or_(_HAS_METADATA, _synthetic(ds)))
        flagged = await _count(db, in_ds, func.json_extract(Image.quality_flags, "$.has_ai_artifacts") == 1)
        items += [
            ContextItem("numbers", (
                f"At least {either} images show they were generated: {meta} carry generation metadata in the "
                f"file, and {stamped} are licensed as synthetic (ComfyUI's stamp, or the dataset's default)."),
                own=True),
            ContextItem("numbers", (
                f"{flagged} images are flagged has_ai_artifacts: the artifact scorer's guess, not a sign, so "
                "not counted above."), own=True),
            ContextItem("numbers", (
                "An image with no sign is not proof it is real: metadata is often stripped when an image is "
                "saved or shared."), own=True),
        ]
        return items

    raise ValueError(f"unknown view {by!r}")


async def summary_line(db: AsyncSession, ds: Dataset) -> str | None:
    """"Also here: 3 subfolders, 5 labels in use, …", the parts that are not zero, or
    None. Numbers only, never a name. The label, detection and folder counts are cheap
    and read fresh, since adding a label or a detection does not touch the image rows.
    The generated count reads every row's metadata, so it is cached on the image
    validator: any change to an image's metadata or licence bumps its `updated_at`."""
    in_ds = Image.dataset_id == ds.id
    folders = int(await db.scalar(select(func.count(func.distinct(Image.subfolder))).where(
        in_ds, Image.subfolder != "")) or 0)
    labels = int(await db.scalar(
        select(func.count(func.distinct(ImageLabel.label_id))).join(Image, Image.id == ImageLabel.image_id)
        .where(in_ds)) or 0)
    detected = int(await db.scalar(
        select(func.count(func.distinct(Detection.image_id))).join(Image, Image.id == Detection.image_id)
        .where(in_ds)) or 0)
    frame_row = (await db.execute(select(
        func.count(Image.id), func.count(func.distinct(Image.source_video_id)),
    ).where(in_ds, Image.source_video_id.isnot(None)))).one()

    validator = await _image_validator(db, ds.id, None)
    key = (ds.id, None, f"{_SUMMARY_SLOT}:{ds.license or ''}")
    cached = _stats_cache_get(key, validator)
    if cached is None:
        cached = {"n": await _count(db, in_ds, or_(_HAS_METADATA, _synthetic(ds)))}
        _stats_cache_put(key, validator, cached)
    generated = int(cached["n"])

    parts = []
    if folders:
        parts.append(f"{folders} subfolder{'s' if folders != 1 else ''}")
    if labels:
        parts.append(f"{labels} label{'s' if labels != 1 else ''} in use")
    if detected:
        parts.append(f"{detected} images with detections")
    if frame_row[0]:
        parts.append(f"{frame_row[0]} frames from {frame_row[1]} video{'s' if frame_row[1] != 1 else ''}")
    if generated:
        parts.append(f"at least {generated} generated images")
    return ("Also here: " + ", ".join(parts) + ".") if parts else None
