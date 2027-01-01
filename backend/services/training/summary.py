"""Frozen dataset statistics snapshots (`dataset_summary_json`) for training runs.

Scope precedence mirrors M14-02: linked `DatasetExport.image_ids` -> linked
`DatasetVersion` present `VersionImageState` rows -> live `Image` rows. Never
stores host filesystem paths (`folder_path`, `output_dir`).
"""
from __future__ import annotations

import statistics
from collections import defaultdict
from collections.abc import Sequence
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import (
    AttributeAxis,
    Dataset,
    DatasetExport,
    DatasetVersion,
    Image,
    ImageAttribute,
    VersionImageState,
)
from backend.utils import chunked

_SCORE_FIELDS: tuple[tuple[str, str], ...] = (
    ("aesthetic", "aesthetic_score"),
    ("blur", "blur_score"),
    ("noise", "noise_score"),
    ("uniformity", "uniformity_score"),
    ("watermark", "watermark_score"),
    ("nsfw", "nsfw_score"),
    ("style_similarity", "style_similarity_score"),
)
_SUMMARY_COL_NAMES: tuple[str, ...] = (
    "width",
    "height",
    "caption_text",
    "aesthetic_model",
    *(col for _, col in _SCORE_FIELDS),
)


def _aggregate_rows(
    rows: Sequence[Any],
) -> tuple[int, int, dict[str, Any], dict[str, float], dict[str, int], str | None, dict[str, int]]:
    """Aggregate counts, resolution summary, score means, and aesthetic model breakdown."""
    captioned_count = 0
    short_sides: list[int] = []
    long_sides: list[int] = []
    aspect_buckets = {"portrait": 0, "square": 0, "landscape": 0}
    score_sums: dict[str, float] = {k: 0.0 for k, _ in _SCORE_FIELDS}
    score_counts: dict[str, int] = {k: 0 for k, _ in _SCORE_FIELDS}
    aesthetic_model_counts: dict[str, int] = {}
    unknown_aesthetic_count = 0

    for row in rows:
        if (row.caption_text or "").strip():
            captioned_count += 1
        w, h = row.width, row.height
        if w and h and w > 0 and h > 0:
            short_sides.append(min(w, h))
            long_sides.append(max(w, h))
            if abs(w - h) / max(w, h) <= 0.05:
                aspect_buckets["square"] += 1
            elif h > w:
                aspect_buckets["portrait"] += 1
            else:
                aspect_buckets["landscape"] += 1
        for key, col_name in _SCORE_FIELDS:
            val = getattr(row, col_name, None)
            if val is not None:
                score_sums[key] += float(val)
                score_counts[key] += 1
        if getattr(row, "aesthetic_score", None) is not None:
            raw_model = getattr(row, "aesthetic_model", None)
            model_name = raw_model.strip() if isinstance(raw_model, str) and raw_model.strip() else None
            if model_name is not None:
                aesthetic_model_counts[model_name] = aesthetic_model_counts.get(model_name, 0) + 1
            else:
                unknown_aesthetic_count += 1

    resolution: dict[str, Any] = {
        "min_short_side": min(short_sides) if short_sides else None,
        "median_short_side": int(statistics.median(short_sides)) if short_sides else None,
        "max_short_side": max(short_sides) if short_sides else None,
        "min_long_side": min(long_sides) if long_sides else None,
        "median_long_side": int(statistics.median(long_sides)) if long_sides else None,
        "max_long_side": max(long_sides) if long_sides else None,
        "aspect_buckets": aspect_buckets,
    }
    score_means = {
        key: round(score_sums[key] / score_counts[key], 4)
        for key, _ in _SCORE_FIELDS
        if score_counts[key] > 0
    }
    score_coverage = {key: score_counts[key] for key, _ in _SCORE_FIELDS if score_counts[key] > 0}
    ordered_model_counts = dict(sorted(aesthetic_model_counts.items()))
    if not ordered_model_counts:
        aesthetic_model: str | None = None
    elif len(ordered_model_counts) == 1 and unknown_aesthetic_count == 0:
        aesthetic_model = next(iter(ordered_model_counts))
    else:
        aesthetic_model = "mixed"
    return (
        len(rows),
        captioned_count,
        resolution,
        score_means,
        score_coverage,
        aesthetic_model,
        ordered_model_counts,
    )


async def _load_live_attribute_counts(
    db: AsyncSession,
    dataset_id: str,
    image_ids: Sequence[str] | None = None,
) -> tuple[dict[str, dict[str, int]], int]:
    """Return `({axis_key: {value_key: count}}, axis_count)` for a dataset or id subset."""
    axes = (
        await db.execute(
            select(AttributeAxis.id, AttributeAxis.key)
            .where(AttributeAxis.dataset_id == dataset_id)
            .order_by(AttributeAxis.sort_order, AttributeAxis.key)
        )
    ).all()
    if not axes:
        return {}, 0

    axis_key_by_id = {row.id: row.key for row in axes}
    axis_ids = list(axis_key_by_id)
    counts: dict[str, dict[str, int]] = defaultdict(dict)
    batches: list[Sequence[str] | None] = (
        [None] if image_ids is None else list(chunked(list(dict.fromkeys(image_ids))))
    )

    for id_batch in batches:
        stmt = (
            select(ImageAttribute.axis_id, ImageAttribute.value_key, func.count(ImageAttribute.id))
            .where(ImageAttribute.axis_id.in_(axis_ids))
            .group_by(ImageAttribute.axis_id, ImageAttribute.value_key)
        )
        if id_batch is not None:
            stmt = stmt.where(ImageAttribute.image_id.in_(id_batch))
        for axis_id, value_key, cnt in (await db.execute(stmt)).all():
            axis_key = axis_key_by_id.get(axis_id)
            if axis_key is not None:
                counts[axis_key][value_key] = counts[axis_key].get(value_key, 0) + int(cnt)

    ordered = {k: dict(sorted(v.items())) for k, v in sorted(counts.items()) if v}
    return ordered, len(axes)


def _aggregate_snapshot_attributes(
    state_rows: Sequence[Any],
) -> tuple[dict[str, dict[str, int]], bool]:
    """Count `{axis_key: {value_key: count}}` from `VersionImageState.attributes`."""
    has_recorded = False
    counts: dict[str, dict[str, int]] = defaultdict(dict)
    for row in state_rows:
        attrs = row.attributes
        if attrs is None:
            continue
        has_recorded = True
        if not isinstance(attrs, dict):
            continue
        for axis_key, items in attrs.items():
            if not isinstance(items, list):
                continue
            for item in items:
                if isinstance(item, dict) and item.get("value_key"):
                    vkey = str(item["value_key"])
                    counts[str(axis_key)][vkey] = counts[str(axis_key)].get(vkey, 0) + 1
    ordered = {k: dict(sorted(v.items())) for k, v in sorted(counts.items()) if v}
    return ordered, has_recorded


async def build_dataset_summary(
    db: AsyncSession,
    dataset_id: str,
    *,
    export_id: str | None = None,
    version_id: str | None = None,
) -> dict[str, Any]:
    """Freeze compact dataset statistics partitioned into `numbers`, `tags`, and `identity`.

    Scope precedence mirrors M14-02: linked `export_id`'s `image_ids` -> linked
    `version_id`'s present `VersionImageState` rows -> live `Image` rows. Never stores
    host filesystem paths (`folder_path`, `output_dir`).
    """
    ds = await db.get(Dataset, dataset_id)
    if ds is None:
        return {"numbers": {"source": "live", "image_count": 0}, "tags": {}, "identity": {}}

    export_row = await db.get(DatasetExport, export_id) if export_id else None
    if export_row is not None and export_row.dataset_id != dataset_id:
        export_row = None

    effective_version_id = version_id or (export_row.version_id if export_row else None)
    version_row = await db.get(DatasetVersion, effective_version_id) if effective_version_id else None
    if version_row is not None and version_row.dataset_id != dataset_id:
        version_row = None

    image_cols = tuple(getattr(Image, name) for name in _SUMMARY_COL_NAMES)
    export_image_count: int | None = None

    if export_row is not None and export_row.image_ids:
        source = "export"
        unique_ids = list(dict.fromkeys(str(i) for i in export_row.image_ids))
        export_image_count = len(unique_ids)
        rows = []
        for id_batch in chunked(unique_ids):
            stmt = select(*image_cols).where(Image.dataset_id == dataset_id, Image.id.in_(id_batch))
            rows.extend((await db.execute(stmt)).all())
        attr_counts, axis_count = await _load_live_attribute_counts(db, dataset_id, unique_ids)
    elif version_row is not None:
        source = "version"
        state_cols = (*(getattr(VersionImageState, name) for name in _SUMMARY_COL_NAMES), VersionImageState.attributes)
        rows = (
            await db.execute(
                select(*state_cols).where(
                    VersionImageState.version_id == version_row.id,
                    VersionImageState.is_present.is_(True),
                )
            )
        ).all()
        attr_counts, has_recorded = _aggregate_snapshot_attributes(rows)
        axis_count = len(attr_counts) if has_recorded else 0
    else:
        source = "live"
        rows = (await db.execute(select(*image_cols).where(Image.dataset_id == dataset_id))).all()
        attr_counts, axis_count = await _load_live_attribute_counts(db, dataset_id)

    (
        image_count,
        captioned_count,
        resolution,
        score_means,
        score_coverage,
        aesthetic_model,
        aesthetic_model_counts,
    ) = _aggregate_rows(rows)
    numbers: dict[str, Any] = {
        "source": source,
        "image_count": image_count,
        "captioned_count": captioned_count,
        "captioned_ratio": round(captioned_count / image_count, 4) if image_count else 0.0,
        "resolution": resolution,
        "score_means": score_means,
        "score_coverage": score_coverage,
        "aesthetic_model": aesthetic_model,
        "target_resolution": ds.target_resolution,
        "caption_token_limit": ds.caption_token_limit,
        "version_dirty": export_row.version_dirty if export_row is not None else None,
        "export_kind": export_row.export_kind if export_row is not None else None,
    }
    if aesthetic_model_counts:
        numbers["aesthetic_model_counts"] = aesthetic_model_counts
    if export_image_count is not None:
        numbers["export_image_count"] = export_image_count
        missing_live = max(0, export_image_count - image_count)
        if missing_live:
            numbers["missing_live_count"] = missing_live

    identity: dict[str, Any] = {
        "dataset_id": dataset_id,
        "dataset_name": ds.name,
        "goal": ds.goal or "",
        "version_id": version_row.id if version_row else None,
        "version_name": version_row.name if version_row else None,
        "export_id": export_row.id if export_row else None,
        "export_created_at": export_row.created_at.isoformat() if export_row and export_row.created_at else None,
        "version_created_at": version_row.created_at.isoformat() if version_row and version_row.created_at else None,
    }
    return {
        "numbers": numbers,
        "tags": {"attributes": attr_counts, "axis_count": axis_count},
        "identity": identity,
    }
