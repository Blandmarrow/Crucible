"""First-class dataset attributes service (M13 Phase 3).

Owns axis CRUD, rubric hashing, manual assignment, SQL filter/staleness clauses,
snapshot serialization/restore, PM-029 multi-source cross-dataset merges, and
same-dataset derivative propagation. Pure DB / SQLAlchemy — no router imports.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
import hashlib
import json
import logging
import re
from typing import Any, Literal
from uuid import uuid4

from sqlalchemy import and_, case, delete, func, insert, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import utcnow
from backend.models.attributes import (
    ATTRIBUTE_KINDS,
    ATTRIBUTE_SOURCES,
    AttributeAxis,
    ImageAttribute,
)
from backend.models.image import Image
from backend.utils import chunked

logger = logging.getLogger(__name__)

MAX_AXES_PER_DATASET = 50
MAX_VALUES_PER_AXIS = 64
MAX_KEY_LEN = 64
MAX_DISPLAY_NAME_LEN = 128
MAX_VALUE_LABEL_LEN = 128
MAX_VALUE_DESC_LEN = 500
MAX_RUBRIC_LEN = 4000

_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
# Reserved JSON key used by vision batching for the optional `include_uncertain` flag.
RESERVED_AXIS_KEYS = frozenset({"uncertain"})
_INSERT_CHUNK = 500


# ── Normalization & rubric hashing ────────────────────────────────────────────


def normalize_slug_key(raw: str, *, field_name: str = "key") -> str:
    """Validate and normalize an axis or value key (`^[a-z][a-z0-9_]{0,63}$`)."""
    s = (raw or "").strip().lower()
    if not s or not _KEY_RE.match(s):
        raise ValueError(
            f"{field_name} must start with a letter and contain only lowercase letters, "
            "digits, and underscores (max 64 chars)"
        )
    return s


def normalize_allowed_values(values: Sequence[dict[str, Any]]) -> list[dict[str, str]]:
    """Validate and normalize an axis's `allowed_values` list."""
    if not values:
        raise ValueError("allowed_values must contain at least one entry")
    if len(values) > MAX_VALUES_PER_AXIS:
        raise ValueError(f"allowed_values accepts at most {MAX_VALUES_PER_AXIS} entries")
    seen: set[str] = set()
    out: list[dict[str, str]] = []
    for idx, entry in enumerate(values):
        if not isinstance(entry, dict):
            raise ValueError(f"allowed_values[{idx}] must be an object")
        key = normalize_slug_key(str(entry.get("key", "")), field_name=f"allowed_values[{idx}].key")
        if key in seen:
            raise ValueError(f"Duplicate value key {key!r} in allowed_values")
        seen.add(key)
        label_raw = str(entry.get("label") or "").strip()
        label = (label_raw or key.replace("_", " ").title())[:MAX_VALUE_LABEL_LEN]
        desc = str(entry.get("desc") or "").strip()[:MAX_VALUE_DESC_LEN]
        out.append({"key": key, "label": label, "desc": desc})
    return out


def compute_rubric_hash(kind: str, allowed_values: Sequence[dict[str, Any]], rubric: str) -> str:
    """Stable SHA-256[:16] over `(kind, allowed_values, rubric)`.

    Editing `display_name` or `sort_order` does not affect this hash, so cosmetic axis
    edits never mark existing model-written tags stale.
    """
    payload = {
        "kind": kind,
        "allowed_values": [
            {"key": v["key"], "label": v.get("label", ""), "desc": v.get("desc", "")}
            for v in allowed_values
        ],
        "rubric": (rubric or "").strip(),
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def row_stale_reason(
    row_pixel_tag: str | None,
    img_pixel_tag: str | None,
    source: str,
    row_rubric_hash: str | None,
    axis_rubric_hash: str,
) -> Literal["pixel_edited", "rubric_changed", "both"] | None:
    """Explain why an `ImageAttribute` row is stale, or return None if fresh."""
    pixel_stale = (row_pixel_tag or "") != (img_pixel_tag or "")
    rubric_stale = source == "model" and (row_rubric_hash or "") != (axis_rubric_hash or "")
    if pixel_stale and rubric_stale:
        return "both"
    if pixel_stale:
        return "pixel_edited"
    if rubric_stale:
        return "rubric_changed"
    return None


def is_row_stale(
    row_pixel_tag: str | None,
    img_pixel_tag: str | None,
    source: str,
    row_rubric_hash: str | None,
    axis_rubric_hash: str,
) -> bool:
    """Python counterpart of `is_stale_attr_expr()`."""
    return row_stale_reason(
        row_pixel_tag, img_pixel_tag, source, row_rubric_hash, axis_rubric_hash
    ) is not None


def _pixel_stale_expr():
    return func.coalesce(ImageAttribute.pixel_tag, "") != func.coalesce(Image.pixel_tag, "")


def _rubric_stale_expr():
    return and_(
        ImageAttribute.source == "model",
        func.coalesce(ImageAttribute.rubric_hash, "") != AttributeAxis.rubric_hash,
    )


def is_stale_attr_expr():
    """SQL predicate for a stale `ImageAttribute` row (requires `Image`, `ImageAttribute`,
    and `AttributeAxis` in the statement)."""
    return or_(_pixel_stale_expr(), _rubric_stale_expr())


async def stale_attribute_breakdown(db: AsyncSession, dataset_id: str) -> tuple[int, int, int]:
    """Return `(total_stale_images, pixel_edited_images, rubric_changed_images)`.

    Fast-paths to `(0, 0, 0)` on datasets without axes and starts `FROM image_attributes`
    so the Health report adds zero `FROM images` scans (`test_stats_plan.py`).
    """
    has_axis = await db.scalar(
        select(AttributeAxis.id).where(AttributeAxis.dataset_id == dataset_id).limit(1)
    )
    if has_axis is None:
        return 0, 0, 0
    pixel_expr = _pixel_stale_expr()
    rubric_expr = _rubric_stale_expr()
    row = (await db.execute(
        select(
            func.count(func.distinct(case((or_(pixel_expr, rubric_expr), ImageAttribute.image_id)))),
            func.count(func.distinct(case((pixel_expr, ImageAttribute.image_id)))),
            func.count(func.distinct(case((rubric_expr, ImageAttribute.image_id)))),
        )
        .select_from(ImageAttribute)
        .join(AttributeAxis, AttributeAxis.id == ImageAttribute.axis_id)
        .join(Image, Image.id == ImageAttribute.image_id)
        .where(
            AttributeAxis.dataset_id == dataset_id,
            Image.dataset_id == dataset_id,
            or_(pixel_expr, rubric_expr),
        )
    )).one()
    return int(row[0] or 0), int(row[1] or 0), int(row[2] or 0)


async def attribute_validator(db: AsyncSession, dataset_id: str) -> tuple:
    """Cheap validator tuple for caching reports that depend on axes or assignments."""
    axis_row = (await db.execute(
        select(func.count(AttributeAxis.id), func.max(AttributeAxis.updated_at))
        .where(AttributeAxis.dataset_id == dataset_id)
    )).one()
    axis_count = int(axis_row[0] or 0)
    if axis_count == 0:
        return (0, None, 0, None)
    attr_row = (await db.execute(
        select(func.count(ImageAttribute.id), func.max(ImageAttribute.updated_at))
        .select_from(ImageAttribute)
        .join(AttributeAxis, AttributeAxis.id == ImageAttribute.axis_id)
        .where(AttributeAxis.dataset_id == dataset_id)
    )).one()
    return (axis_count, axis_row[1], int(attr_row[0] or 0), attr_row[1])


# ── Gallery / Export SQL filter clauses ───────────────────────────────────────


def attr_filter_clauses(dataset_id: str, clauses: Sequence[dict]) -> list:
    """Build SQL WHERE clauses for validated `attr_filter` entries.

    Never joins `image_attributes` onto the outer query so `SELECT count(*)` never
    double-counts multi-valued images.
    """
    sql_clauses = []
    for clause in clauses:
        axis_key = clause["axis"]
        op = clause["op"]
        vals = clause.get("values") or []
        if op == "in":
            subq = (
                select(ImageAttribute.image_id)
                .join(AttributeAxis, AttributeAxis.id == ImageAttribute.axis_id)
                .where(
                    AttributeAxis.dataset_id == dataset_id,
                    AttributeAxis.key == axis_key,
                    ImageAttribute.value_key.in_(vals),
                )
            )
            sql_clauses.append(Image.id.in_(subq))
        elif op == "all":
            unique_vals = list(dict.fromkeys(vals))
            subq = (
                select(ImageAttribute.image_id)
                .join(AttributeAxis, AttributeAxis.id == ImageAttribute.axis_id)
                .where(
                    AttributeAxis.dataset_id == dataset_id,
                    AttributeAxis.key == axis_key,
                    ImageAttribute.value_key.in_(unique_vals),
                )
                .group_by(ImageAttribute.image_id)
                .having(func.count() == len(unique_vals))
            )
            sql_clauses.append(Image.id.in_(subq))
        elif op == "not_in":
            ex = (
                select(ImageAttribute.id)
                .join(AttributeAxis, AttributeAxis.id == ImageAttribute.axis_id)
                .where(
                    ImageAttribute.image_id == Image.id,
                    AttributeAxis.dataset_id == dataset_id,
                    AttributeAxis.key == axis_key,
                    ImageAttribute.value_key.in_(vals),
                )
                .exists()
            )
            sql_clauses.append(~ex)
        elif op == "present":
            subq = (
                select(ImageAttribute.image_id)
                .join(AttributeAxis, AttributeAxis.id == ImageAttribute.axis_id)
                .where(
                    AttributeAxis.dataset_id == dataset_id,
                    AttributeAxis.key == axis_key,
                )
            )
            sql_clauses.append(Image.id.in_(subq))
        elif op == "missing":
            ex = (
                select(ImageAttribute.id)
                .join(AttributeAxis, AttributeAxis.id == ImageAttribute.axis_id)
                .where(
                    ImageAttribute.image_id == Image.id,
                    AttributeAxis.dataset_id == dataset_id,
                    AttributeAxis.key == axis_key,
                )
                .exists()
            )
            sql_clauses.append(~ex)
        else:
            raise ValueError(f"Unsupported attr_filter op: {op!r}")
    return sql_clauses


def attr_stale_clause(dataset_id: str, stale: bool):
    """Filter images carrying at least one stale attribute row (`stale=True`) or none (`stale=False`)."""
    ex = (
        select(ImageAttribute.id)
        .join(AttributeAxis, AttributeAxis.id == ImageAttribute.axis_id)
        .where(
            ImageAttribute.image_id == Image.id,
            AttributeAxis.dataset_id == dataset_id,
            is_stale_attr_expr(),
        )
        .exists()
    )
    return ex if stale else ~ex


async def validate_attr_filter_for_dataset(
    db: AsyncSession,
    dataset_id: str,
    clauses: Sequence[dict],
) -> None:
    """Verify every axis and value named in `clauses` exists on `dataset_id`.

    Raises `ValueError` on unknown axis or value keys so Export rejects typos and
    deleted axes with HTTP 400 rather than letting `not_in`/`missing` silently exclude
    nothing. Gallery routes stay lenient and do not call this helper.
    """
    if not clauses:
        return
    axes = {a.key: a for a in await list_axes(db, dataset_id)}
    for clause in clauses:
        axis_key = clause["axis"]
        axis = axes.get(axis_key)
        if axis is None:
            raise ValueError(f"Unknown attribute axis {axis_key!r} for this dataset")
        valid_keys = {
            v["key"] for v in (axis.allowed_values or [])
            if isinstance(v, dict) and v.get("key")
        }
        unknown_vals = [v for v in (clause.get("values") or []) if v not in valid_keys]
        if unknown_vals:
            raise ValueError(
                f"Unknown value(s) for attribute axis {axis_key!r}: {', '.join(unknown_vals)}"
            )


# ── Axis CRUD & dataset summary ───────────────────────────────────────────────


async def list_axes(db: AsyncSession, dataset_id: str) -> list[AttributeAxis]:
    return list((await db.execute(
        select(AttributeAxis)
        .where(AttributeAxis.dataset_id == dataset_id)
        .order_by(AttributeAxis.sort_order, AttributeAxis.created_at, AttributeAxis.id)
    )).scalars().all())


def _serialize_axis_stats(
    axis: AttributeAxis,
    *,
    total_images: int,
    value_counts: dict[str, int],
    tagged_count: int,
    stale_count: int,
) -> dict:
    return {
        "id": axis.id,
        "dataset_id": axis.dataset_id,
        "key": axis.key,
        "display_name": axis.display_name,
        "kind": axis.kind,
        "allowed_values": list(axis.allowed_values or []),
        "rubric": axis.rubric or "",
        "rubric_hash": axis.rubric_hash,
        "sort_order": axis.sort_order,
        "created_at": axis.created_at,
        "updated_at": axis.updated_at,
        "value_counts": dict(value_counts),
        "tagged_count": tagged_count,
        "untagged_count": max(0, total_images - tagged_count),
        "stale_count": stale_count,
    }


async def _load_axes_stats(
    db: AsyncSession,
    dataset_id: str,
    axis_ids: Sequence[str],
) -> tuple[dict[str, dict[str, int]], dict[str, int], dict[str, int]]:
    if not axis_ids:
        return {}, {}, {}
    axis_filter = (
        ImageAttribute.axis_id == axis_ids[0]
        if len(axis_ids) == 1
        else ImageAttribute.axis_id.in_(axis_ids)
    )

    # Per-(axis, value_key) distinct image counts.
    val_rows = (await db.execute(
        select(
            ImageAttribute.axis_id,
            ImageAttribute.value_key,
            func.count(func.distinct(ImageAttribute.image_id)),
        )
        .join(Image, Image.id == ImageAttribute.image_id)
        .where(Image.dataset_id == dataset_id, axis_filter)
        .group_by(ImageAttribute.axis_id, ImageAttribute.value_key)
    )).all()
    counts_by_axis: dict[str, dict[str, int]] = defaultdict(dict)
    for aid, vkey, cnt in val_rows:
        counts_by_axis[aid][vkey] = int(cnt)

    # Per-axis tagged image counts (distinct images with >=1 row on that axis).
    tagged_rows = (await db.execute(
        select(
            ImageAttribute.axis_id,
            func.count(func.distinct(ImageAttribute.image_id)),
        )
        .join(Image, Image.id == ImageAttribute.image_id)
        .where(Image.dataset_id == dataset_id, axis_filter)
        .group_by(ImageAttribute.axis_id)
    )).all()
    tagged_by_axis = {aid: int(cnt) for aid, cnt in tagged_rows}

    # Per-axis stale image counts.
    stale_rows = (await db.execute(
        select(
            ImageAttribute.axis_id,
            func.count(func.distinct(ImageAttribute.image_id)),
        )
        .join(Image, Image.id == ImageAttribute.image_id)
        .join(AttributeAxis, AttributeAxis.id == ImageAttribute.axis_id)
        .where(
            Image.dataset_id == dataset_id,
            axis_filter,
            is_stale_attr_expr(),
        )
        .group_by(ImageAttribute.axis_id)
    )).all()
    stale_by_axis = {aid: int(cnt) for aid, cnt in stale_rows}

    return counts_by_axis, tagged_by_axis, stale_by_axis


async def list_axes_with_stats(db: AsyncSession, dataset_id: str) -> tuple[list[dict], int]:
    """Return `(axis_dicts_with_stats, total_images)` for `dataset_id`."""
    axes = await list_axes(db, dataset_id)
    total_images = int(await db.scalar(
        select(func.count()).select_from(Image).where(Image.dataset_id == dataset_id)
    ) or 0)
    if not axes:
        return [], total_images

    counts_by_axis, tagged_by_axis, stale_by_axis = await _load_axes_stats(
        db, dataset_id, [a.id for a in axes]
    )
    out = [
        _serialize_axis_stats(
            axis,
            total_images=total_images,
            value_counts=counts_by_axis.get(axis.id, {}),
            tagged_count=tagged_by_axis.get(axis.id, 0),
            stale_count=stale_by_axis.get(axis.id, 0),
        )
        for axis in axes
    ]
    return out, total_images


async def get_axis_with_stats(
    db: AsyncSession,
    dataset_id: str,
    axis: AttributeAxis,
    *,
    is_new: bool = False,
) -> dict:
    """Return the stats-enriched dict for a single `AttributeAxis`.

    When `is_new=True` (freshly created axis with zero assignments), runs only the
    single `SELECT count(*) FROM images` query. Otherwise scopes the three
    `ImageAttribute` aggregations strictly to `axis.id`.
    """
    total_images = int(await db.scalar(
        select(func.count()).select_from(Image).where(Image.dataset_id == dataset_id)
    ) or 0)
    if is_new:
        return _serialize_axis_stats(
            axis,
            total_images=total_images,
            value_counts={},
            tagged_count=0,
            stale_count=0,
        )
    counts_by_axis, tagged_by_axis, stale_by_axis = await _load_axes_stats(
        db, dataset_id, [axis.id]
    )
    return _serialize_axis_stats(
        axis,
        total_images=total_images,
        value_counts=counts_by_axis.get(axis.id, {}),
        tagged_count=tagged_by_axis.get(axis.id, 0),
        stale_count=stale_by_axis.get(axis.id, 0),
    )


async def create_axis(
    db: AsyncSession,
    dataset_id: str,
    *,
    key: str,
    display_name: str,
    kind: str,
    allowed_values: Sequence[dict[str, Any]],
    rubric: str = "",
    sort_order: int | None = None,
) -> AttributeAxis:
    norm_key = normalize_slug_key(key, field_name="key")
    if norm_key in RESERVED_AXIS_KEYS:
        raise ValueError(f"Axis key {norm_key!r} is reserved and cannot be used as an attribute axis key")
    if kind not in ATTRIBUTE_KINDS:
        raise ValueError(f"kind must be one of {ATTRIBUTE_KINDS}")
    norm_name = (display_name or "").strip()[:MAX_DISPLAY_NAME_LEN]
    if not norm_name:
        raise ValueError("display_name is required")
    norm_vals = normalize_allowed_values(allowed_values)
    norm_rubric = (rubric or "").strip()[:MAX_RUBRIC_LEN]

    existing_count = int(await db.scalar(
        select(func.count(AttributeAxis.id)).where(AttributeAxis.dataset_id == dataset_id)
    ) or 0)
    if existing_count >= MAX_AXES_PER_DATASET:
        raise ValueError(f"A dataset can have at most {MAX_AXES_PER_DATASET} attribute axes")

    dup = await db.scalar(
        select(AttributeAxis.id).where(
            AttributeAxis.dataset_id == dataset_id,
            AttributeAxis.key == norm_key,
        )
    )
    if dup is not None:
        raise FileExistsError(f"An attribute axis with key {norm_key!r} already exists in this dataset")

    if sort_order is None:
        max_order = await db.scalar(
            select(func.max(AttributeAxis.sort_order)).where(AttributeAxis.dataset_id == dataset_id)
        )
        sort_order = (int(max_order) + 1) if max_order is not None else 0

    axis = AttributeAxis(
        id=str(uuid4()),
        dataset_id=dataset_id,
        key=norm_key,
        display_name=norm_name,
        kind=kind,
        allowed_values=norm_vals,
        rubric=norm_rubric,
        rubric_hash=compute_rubric_hash(kind, norm_vals, norm_rubric),
        sort_order=sort_order,
    )
    db.add(axis)
    await db.flush()
    return axis


async def update_axis(
    db: AsyncSession,
    dataset_id: str,
    axis_id: str,
    *,
    display_name: str | None = None,
    allowed_values: Sequence[dict[str, Any]] | None = None,
    rubric: str | None = None,
    sort_order: int | None = None,
    prune_removed: bool = False,
) -> tuple[AttributeAxis | None, int]:
    axis = await db.get(AttributeAxis, axis_id)
    if axis is None or axis.dataset_id != dataset_id:
        return None, 0

    pruned = 0
    if display_name is not None:
        norm_name = display_name.strip()[:MAX_DISPLAY_NAME_LEN]
        if not norm_name:
            raise ValueError("display_name cannot be empty")
        axis.display_name = norm_name

    rubric_changed = False
    if allowed_values is not None:
        norm_vals = normalize_allowed_values(allowed_values)
        new_keys = {v["key"] for v in norm_vals}
        old_keys = {v["key"] for v in (axis.allowed_values or []) if isinstance(v, dict) and v.get("key")}
        removed_keys = old_keys - new_keys
        if removed_keys:
            in_use_rows = (await db.execute(
                select(ImageAttribute.value_key, func.count(ImageAttribute.id))
                .where(
                    ImageAttribute.axis_id == axis.id,
                    ImageAttribute.value_key.in_(sorted(removed_keys)),
                )
                .group_by(ImageAttribute.value_key)
            )).all()
            if in_use_rows:
                if not prune_removed:
                    used = ", ".join(f"{k} ({int(c)})" for k, c in in_use_rows)
                    raise FileExistsError(
                        f"Cannot remove values currently assigned to images: {used}. "
                        "Pass prune_removed=true to clear those assignments."
                    )
                res = await db.execute(
                    delete(ImageAttribute).where(
                        ImageAttribute.axis_id == axis.id,
                        ImageAttribute.value_key.in_(sorted(removed_keys)),
                    )
                )
                pruned = int(res.rowcount or 0)
        if norm_vals != list(axis.allowed_values or []):
            axis.allowed_values = norm_vals
            rubric_changed = True

    if rubric is not None:
        norm_rubric = rubric.strip()[:MAX_RUBRIC_LEN]
        if norm_rubric != (axis.rubric or ""):
            axis.rubric = norm_rubric
            rubric_changed = True

    if sort_order is not None:
        axis.sort_order = int(sort_order)

    if rubric_changed:
        axis.rubric_hash = compute_rubric_hash(axis.kind, axis.allowed_values, axis.rubric)

    axis.updated_at = utcnow()
    await db.flush()
    return axis, pruned


async def delete_axis(db: AsyncSession, dataset_id: str, axis_id: str) -> bool:
    axis = await db.get(AttributeAxis, axis_id)
    if axis is None or axis.dataset_id != dataset_id:
        return False
    # Explicit child delete for connections where PRAGMA foreign_keys may be off.
    await db.execute(delete(ImageAttribute).where(ImageAttribute.axis_id == axis.id))
    await db.delete(axis)
    await db.flush()
    return True


async def dataset_crosstab(
    db: AsyncSession,
    dataset_id: str,
    axis_a_key: str,
    axis_b_key: str,
) -> dict:
    """Compute a 2-axis cross-tab matrix of distinct image counts for `(axis_a_key, axis_b_key)`."""
    axis_a_key = (axis_a_key or "").strip().lower()
    axis_b_key = (axis_b_key or "").strip().lower()
    axes = {
        a.key: a for a in (await db.execute(
            select(AttributeAxis).where(
                AttributeAxis.dataset_id == dataset_id,
                AttributeAxis.key.in_([axis_a_key, axis_b_key]),
            )
        )).scalars().all()
    }
    ax_a = axes.get(axis_a_key)
    ax_b = axes.get(axis_b_key)
    if ax_a is None or ax_b is None:
        missing = [k for k in (axis_a_key, axis_b_key) if k not in axes]
        raise KeyError(f"Unknown attribute axis: {', '.join(missing)}")

    # Fetch all image ids in dataset and assignments on both axes in two simple queries.
    all_img_ids = set((await db.scalars(
        select(Image.id).where(Image.dataset_id == dataset_id)
    )).all())
    rows_a = (await db.execute(
        select(ImageAttribute.image_id, ImageAttribute.value_key)
        .where(ImageAttribute.axis_id == ax_a.id)
    )).all()
    rows_b = (await db.execute(
        select(ImageAttribute.image_id, ImageAttribute.value_key)
        .where(ImageAttribute.axis_id == ax_b.id)
    )).all()

    vals_a: dict[str, list[str]] = defaultdict(list)
    for iid, vk in rows_a:
        if iid in all_img_ids:
            vals_a[iid].append(vk)
    vals_b: dict[str, list[str]] = defaultdict(list)
    for iid, vk in rows_b:
        if iid in all_img_ids:
            vals_b[iid].append(vk)

    a_keys = [v["key"] for v in (ax_a.allowed_values or [])]
    b_keys = [v["key"] for v in (ax_b.allowed_values or [])]
    counts: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for iid in all_img_ids:
        la = vals_a.get(iid) or ["__untagged__"]
        lb = vals_b.get(iid) or ["__untagged__"]
        for va in la:
            for vb in lb:
                counts[va][vb] += 1

    row_keys = [*a_keys, *(["__untagged__"] if "__untagged__" in counts else [])]
    col_keys = [*b_keys, *(["__untagged__"] if any("__untagged__" in r for r in counts.values()) else [])]
    matrix = {rk: {ck: int(counts[rk].get(ck, 0)) for ck in col_keys} for rk in row_keys}
    return {
        "axis_a": ax_a.key,
        "axis_b": ax_b.key,
        "row_keys": row_keys,
        "col_keys": col_keys,
        "matrix": matrix,
        "total_images": len(all_img_ids),
    }


# ── Per-image reads & manual assignment ───────────────────────────────────────


async def image_attributes_detail(
    db: AsyncSession,
    dataset_id: str,
    image_id: str,
    image_pixel_tag: str | None,
) -> dict[str, list[dict]]:
    """Return `{axis_key: [{"value_key", "source", "confidence", "model", "stale", "updated_at"}]}`."""
    rows = (await db.execute(
        select(
            AttributeAxis.key,
            AttributeAxis.rubric_hash,
            ImageAttribute.value_key,
            ImageAttribute.source,
            ImageAttribute.confidence,
            ImageAttribute.model,
            ImageAttribute.rubric_hash.label("row_rubric_hash"),
            ImageAttribute.pixel_tag,
            ImageAttribute.updated_at,
        )
        .join(AttributeAxis, AttributeAxis.id == ImageAttribute.axis_id)
        .where(
            AttributeAxis.dataset_id == dataset_id,
            ImageAttribute.image_id == image_id,
        )
        .order_by(AttributeAxis.sort_order, AttributeAxis.key, ImageAttribute.value_key)
    )).all()
    out: dict[str, list[dict]] = {}
    for r in rows:
        reason = row_stale_reason(r.pixel_tag, image_pixel_tag, r.source, r.row_rubric_hash, r.rubric_hash)
        out.setdefault(r.key, []).append({
            "value_key": r.value_key,
            "source": r.source,
            "confidence": r.confidence,
            "model": r.model,
            "stale": reason is not None,
            "stale_reason": reason,
            "updated_at": r.updated_at,
        })
    return out


async def image_attributes_summary_and_stale_bulk(
    db: AsyncSession,
    dataset_id: str,
    image_ids: Sequence[str],
) -> tuple[dict[str, dict[str, list[str]]], set[str]]:
    """Return `({image_id: {axis_key: [value_keys]}}, stale_image_ids)` in one chunked query.

    Orders axes by `(AttributeAxis.sort_order, AttributeAxis.key, ImageAttribute.value_key)`
    so gallery cards surface the user's first axes. Short-circuits immediately after one
    `LIMIT 1` axis check on datasets without attributes.
    """
    ids = list(dict.fromkeys(image_ids))
    if not ids:
        return {}, set()
    has_axis = await db.scalar(
        select(AttributeAxis.id).where(AttributeAxis.dataset_id == dataset_id).limit(1)
    )
    if has_axis is None:
        return {}, set()
    out: dict[str, dict[str, list[str]]] = {}
    stale_ids: set[str] = set()
    for chunk in chunked(ids):
        rows = (await db.execute(
            select(
                ImageAttribute.image_id,
                AttributeAxis.key,
                ImageAttribute.value_key,
                ImageAttribute.source,
                ImageAttribute.pixel_tag,
                ImageAttribute.rubric_hash,
                AttributeAxis.rubric_hash.label("axis_rubric_hash"),
                Image.pixel_tag.label("img_pixel_tag"),
            )
            .join(AttributeAxis, AttributeAxis.id == ImageAttribute.axis_id)
            .join(Image, Image.id == ImageAttribute.image_id)
            .where(
                AttributeAxis.dataset_id == dataset_id,
                Image.dataset_id == dataset_id,
                ImageAttribute.image_id.in_(chunk),
            )
            .order_by(AttributeAxis.sort_order, AttributeAxis.key, ImageAttribute.value_key)
        )).all()
        for r in rows:
            out.setdefault(r.image_id, {}).setdefault(r.key, []).append(r.value_key)
            if is_row_stale(
                r.pixel_tag, r.img_pixel_tag, r.source, r.rubric_hash, r.axis_rubric_hash
            ):
                stale_ids.add(r.image_id)
    return out, stale_ids


async def image_attributes_summary_bulk(
    db: AsyncSession,
    dataset_id: str,
    image_ids: Sequence[str],
) -> dict[str, dict[str, list[str]]]:
    """Return `{image_id: {axis_key: [sorted value_keys]}}` in one chunked query."""
    attrs_by_id, _ = await image_attributes_summary_and_stale_bulk(db, dataset_id, image_ids)
    return attrs_by_id


async def verify_image_attributes(
    db: AsyncSession,
    dataset_id: str,
    image_ids: Sequence[str],
    *,
    axis_id: str | None = None,
) -> dict[str, int]:
    """Mark existing attribute rows on `image_ids` as human-verified (`source='manual'`),
    stamping each image's current `pixel_tag` and clearing model rubric/confidence fields."""
    if axis_id is not None:
        axis = await db.get(AttributeAxis, axis_id)
        if axis is None or axis.dataset_id != dataset_id:
            raise KeyError("Attribute axis not found in this dataset")

    unique_ids = list(dict.fromkeys(i for i in image_ids if i))
    if not unique_ids:
        return {"verified_images": 0, "verified_rows": 0}

    now = utcnow()
    verified_image_ids: set[str] = set()
    verified_rows = 0

    for chunk in chunked(unique_ids):
        stmt = (
            select(ImageAttribute, Image.pixel_tag)
            .join(AttributeAxis, AttributeAxis.id == ImageAttribute.axis_id)
            .join(Image, Image.id == ImageAttribute.image_id)
            .where(
                AttributeAxis.dataset_id == dataset_id,
                Image.dataset_id == dataset_id,
                ImageAttribute.image_id.in_(chunk),
            )
        )
        if axis_id is not None:
            stmt = stmt.where(ImageAttribute.axis_id == axis_id)
        rows = (await db.execute(stmt)).all()
        for row, img_pixel_tag in rows:
            row.source = "manual"
            row.pixel_tag = img_pixel_tag
            row.rubric_hash = None
            row.confidence = None
            row.model = None
            row.tag_run_id = None
            row.updated_at = now
            verified_image_ids.add(row.image_id)
            verified_rows += 1

    return {"verified_images": len(verified_image_ids), "verified_rows": verified_rows}


async def assign_attributes(
    db: AsyncSession,
    dataset_id: str,
    image_ids: Sequence[str],
    *,
    axis_id: str,
    set_values: Sequence[str] | None = None,
    add: Sequence[str] | None = None,
    remove: Sequence[str] | None = None,
    clear: bool = False,
) -> dict:
    """Manually assign, add, remove, or clear attribute values on `image_ids` for one axis."""
    axis = await db.get(AttributeAxis, axis_id)
    if axis is None or axis.dataset_id != dataset_id:
        raise KeyError("Attribute axis not found in this dataset")

    valid_keys = {v["key"] for v in (axis.allowed_values or []) if isinstance(v, dict) and v.get("key")}

    def _check_vals(vals: Sequence[str] | None, name: str) -> list[str]:
        if vals is None:
            return []
        cleaned: list[str] = []
        seen: set[str] = set()
        for v in vals:
            k = (v or "").strip().lower()
            if k not in valid_keys:
                raise ValueError(f"Unknown value {v!r} for axis {axis.key!r} ({name})")
            if k not in seen:
                seen.add(k)
                cleaned.append(k)
        return cleaned

    if clear and (set_values is not None or add or remove):
        raise ValueError("clear cannot be combined with set_values, add, or remove")
    if set_values is not None and (add or remove):
        raise ValueError("set_values cannot be combined with add or remove")

    set_clean = _check_vals(set_values, "set_values") if set_values is not None else None
    add_clean = _check_vals(add, "add")
    rem_clean = _check_vals(remove, "remove")

    if not clear and set_clean is None and not add_clean and not rem_clean:
        raise ValueError("Provide clear=true, set_values, add, or remove")
    if add_clean and rem_clean:
        if axis.kind == "single":
            raise ValueError(f"Axis {axis.key!r} is single-valued; cannot combine add and remove")
        overlap = sorted(set(add_clean) & set(rem_clean))
        if overlap:
            raise ValueError(f"Values cannot appear in both add and remove: {', '.join(overlap)}")

    if axis.kind == "single":
        if set_clean is not None and len(set_clean) > 1:
            raise ValueError(f"Axis {axis.key!r} is single-valued; provide at most one value")
        if len(add_clean) > 1:
            raise ValueError(f"Axis {axis.key!r} is single-valued; cannot add multiple values")

    unique_ids = list(dict.fromkeys(i for i in image_ids if i))
    if not unique_ids:
        return {"updated": 0}

    # Resolve live images in this dataset + their current pixel_tag.
    pixel_tags: dict[str, str | None] = {}
    for chunk in chunked(unique_ids):
        rows = (await db.execute(
            select(Image.id, Image.pixel_tag)
            .where(Image.dataset_id == dataset_id, Image.id.in_(chunk))
        )).all()
        for iid, ptag in rows:
            pixel_tags[iid] = ptag
    live_ids = [i for i in unique_ids if i in pixel_tags]
    if not live_ids:
        return {"updated": 0}

    now = utcnow()

    if clear or set_clean is not None or (axis.kind == "single" and add_clean):
        new_vals = [] if clear else (set_clean if set_clean is not None else add_clean)
        for chunk in chunked(live_ids):
            await db.execute(
                delete(ImageAttribute).where(
                    ImageAttribute.axis_id == axis.id,
                    ImageAttribute.image_id.in_(chunk),
                )
            )
        if new_vals:
            payload = [
                {
                    "image_id": iid,
                    "axis_id": axis.id,
                    "value_key": vk,
                    "source": "manual",
                    "confidence": None,
                    "model": None,
                    "rubric_hash": None,
                    "pixel_tag": pixel_tags[iid],
                    "tag_run_id": None,
                    "updated_at": now,
                }
                for iid in live_ids
                for vk in new_vals
            ]
            for start in range(0, len(payload), _INSERT_CHUNK):
                await db.execute(insert(ImageAttribute), payload[start:start + _INSERT_CHUNK])
    else:
        # Multi-axis incremental add/remove (or single-axis remove).
        if rem_clean:
            for chunk in chunked(live_ids):
                await db.execute(
                    delete(ImageAttribute).where(
                        ImageAttribute.axis_id == axis.id,
                        ImageAttribute.image_id.in_(chunk),
                        ImageAttribute.value_key.in_(rem_clean),
                    )
                )
        if add_clean:
            # Chunked DELETE + bulk INSERT replaces any existing rows for `(live_ids, add_clean)`
            # in O(chunks) statements instead of an N+1 per-row UPDATE loop.
            for chunk in chunked(live_ids):
                await db.execute(
                    delete(ImageAttribute).where(
                        ImageAttribute.axis_id == axis.id,
                        ImageAttribute.image_id.in_(chunk),
                        ImageAttribute.value_key.in_(add_clean),
                    )
                )
            to_insert = [
                {
                    "image_id": iid,
                    "axis_id": axis.id,
                    "value_key": vk,
                    "source": "manual",
                    "confidence": None,
                    "model": None,
                    "rubric_hash": None,
                    "pixel_tag": pixel_tags[iid],
                    "tag_run_id": None,
                    "updated_at": now,
                }
                for iid in live_ids
                for vk in add_clean
            ]
            for start in range(0, len(to_insert), _INSERT_CHUNK):
                await db.execute(insert(ImageAttribute), to_insert[start:start + _INSERT_CHUNK])

    await db.flush()
    return {"updated": len(live_ids)}


# ── Snapshot mirror & diff helpers ────────────────────────────────────────────


def serialize_attr_row(row: Any) -> dict:
    """Serialize one `ImageAttribute` row for `VersionImageState.attributes`."""
    return {
        "value_key": str(row.value_key),
        "source": str(row.source or "manual"),
        "confidence": float(row.confidence) if row.confidence is not None else None,
        "model": row.model,
        "rubric_hash": row.rubric_hash,
        "pixel_tag": row.pixel_tag,
    }


def canonical_attributes(raw: dict | None) -> dict[str, list[dict]]:
    """Return a canonical `{axis_key: [sorted serialized items]}` mapping."""
    if not raw or not isinstance(raw, dict):
        return {}
    out: dict[str, list[dict]] = {}
    for axis_key in sorted(raw):
        items = raw[axis_key]
        if not isinstance(items, list):
            continue
        cleaned = []
        for it in items:
            if not isinstance(it, dict) or not it.get("value_key"):
                continue
            cleaned.append({
                "value_key": str(it["value_key"]),
                "source": str(it.get("source") or "manual"),
                "confidence": float(it["confidence"]) if it.get("confidence") is not None else None,
                "model": it.get("model"),
                "rubric_hash": it.get("rubric_hash"),
                "pixel_tag": it.get("pixel_tag"),
            })
        if cleaned:
            cleaned.sort(key=lambda d: d["value_key"])
            out[str(axis_key)] = cleaned
    return out


def attributes_diff_signature(raw: dict | None) -> dict[str, list[str]]:
    """Extract `{axis_key: sorted_value_keys}` for snapshot diff comparison."""
    canon = canonical_attributes(raw)
    return {k: [it["value_key"] for it in items] for k, items in canon.items()}


def attributes_summary(raw: dict | None) -> str:
    """Human summary string for `DiffModal` (`"camera_angle: low_angle; subject_type: character"`)."""
    sig = attributes_diff_signature(raw)
    if not sig:
        return "none"
    return "; ".join(f"{k}: {', '.join(vals)}" for k, vals in sorted(sig.items()))


async def attributes_by_image(
    db: AsyncSession,
    dataset_id: str,
    image_ids: Sequence[str],
) -> dict[str, dict[str, list[dict]]]:
    """Chunk-load serialized attributes keyed by `image_id` for snapshot creation & restore."""
    ids = list(dict.fromkeys(image_ids))
    if not ids:
        return {}
    grouped: dict[str, dict[str, list[dict]]] = {}
    for chunk in chunked(ids):
        rows = (await db.execute(
            select(
                ImageAttribute.image_id,
                AttributeAxis.key.label("axis_key"),
                ImageAttribute.value_key,
                ImageAttribute.source,
                ImageAttribute.confidence,
                ImageAttribute.model,
                ImageAttribute.rubric_hash,
                ImageAttribute.pixel_tag,
            )
            .join(AttributeAxis, AttributeAxis.id == ImageAttribute.axis_id)
            .where(
                AttributeAxis.dataset_id == dataset_id,
                ImageAttribute.image_id.in_(chunk),
            )
        )).all()
        for r in rows:
            grouped.setdefault(r.image_id, {}).setdefault(r.axis_key, []).append(serialize_attr_row(r))
    return {iid: canonical_attributes(m) for iid, m in grouped.items()}


async def dataset_attributes_by_image(
    db: AsyncSession,
    dataset_id: str,
    *,
    page_size: int = 2000,
) -> dict[str, dict[str, list[dict]]]:
    """Stream all live attributes for `dataset_id` (used by `diff_version_to_live`)."""
    grouped: dict[str, dict[str, list[dict]]] = {}
    stmt = (
        select(
            ImageAttribute.image_id,
            AttributeAxis.key.label("axis_key"),
            ImageAttribute.value_key,
            ImageAttribute.source,
            ImageAttribute.confidence,
            ImageAttribute.model,
            ImageAttribute.rubric_hash,
            ImageAttribute.pixel_tag,
        )
        .join(AttributeAxis, AttributeAxis.id == ImageAttribute.axis_id)
        .join(Image, Image.id == ImageAttribute.image_id)
        .where(
            AttributeAxis.dataset_id == dataset_id,
            Image.dataset_id == dataset_id,
        )
    )
    result = await db.stream(stmt)
    async for part in result.partitions(page_size):
        for r in part:
            grouped.setdefault(r.image_id, {}).setdefault(r.axis_key, []).append(serialize_attr_row(r))
    return {iid: canonical_attributes(m) for iid, m in grouped.items()}


async def set_attributes_from_snapshot(
    db: AsyncSession,
    dataset_id: str,
    wanted_by_image_id: dict[str, dict],
) -> int:
    """Authoritative replace of `image_attributes` for the named `image_id`s from snapshot
    mirror dicts. Resolves `axis_key` and `value_key` against live `AttributeAxis` rows of
    `dataset_id`, dropping assignments for deleted axes or values removed since the
    snapshot (and any excess values if an axis is single-valued) with aggregate warnings.

    Returns the total number of dropped attribute assignments.
    """
    if not wanted_by_image_id:
        return 0
    live_axes = {a.key: a for a in await list_axes(db, dataset_id)}
    image_ids = list(wanted_by_image_id.keys())
    for chunk in chunked(image_ids):
        await db.execute(delete(ImageAttribute).where(ImageAttribute.image_id.in_(chunk)))

    now = utcnow()
    to_insert: list[dict] = []
    dropped_axes: set[str] = set()
    dropped_axis_rows = 0
    dropped_values: dict[str, set[str]] = defaultdict(set)
    dropped_value_rows = 0

    for iid, raw_map in wanted_by_image_id.items():
        canon = canonical_attributes(raw_map)
        for axis_key, items in canon.items():
            axis = live_axes.get(axis_key)
            if axis is None:
                dropped_axes.add(axis_key)
                dropped_axis_rows += len(items)
                continue
            valid_keys = {v["key"] for v in (axis.allowed_values or []) if isinstance(v, dict) and v.get("key")}
            kept: list[dict] = []
            for it in items:
                if it["value_key"] in valid_keys:
                    kept.append(it)
                else:
                    dropped_values[axis_key].add(it["value_key"])
                    dropped_value_rows += 1
            if axis.kind == "single" and len(kept) > 1:
                for extra_it in kept[1:]:
                    dropped_values[axis_key].add(extra_it["value_key"])
                    dropped_value_rows += 1
                kept = kept[:1]
            for it in kept:
                src = it["source"] if it["source"] in ATTRIBUTE_SOURCES else "manual"
                to_insert.append({
                    "image_id": iid,
                    "axis_id": axis.id,
                    "value_key": it["value_key"],
                    "source": src,
                    "confidence": it["confidence"],
                    "model": it["model"],
                    "rubric_hash": it["rubric_hash"],
                    "pixel_tag": it["pixel_tag"],
                    "tag_run_id": None,
                    "updated_at": now,
                })

    if dropped_axes:
        logger.warning(
            "restore: %d snapshotted attribute assignment(s) name %d deleted axis/axes (%s); dropping them",
            dropped_axis_rows,
            len(dropped_axes),
            ", ".join(sorted(dropped_axes)[:5]),
        )
    if dropped_values:
        summary = ", ".join(
            f"{ak}: {', '.join(sorted(vs)[:3])}"
            for ak, vs in sorted(dropped_values.items())[:5]
        )
        logger.warning(
            "restore: %d snapshotted attribute assignment(s) name value(s) no longer allowed on their axis (%s); dropping them",
            dropped_value_rows,
            summary,
        )

    for start in range(0, len(to_insert), _INSERT_CHUNK):
        await db.execute(insert(ImageAttribute), to_insert[start:start + _INSERT_CHUNK])
    await db.flush()
    return dropped_axis_rows + dropped_value_rows


# ── Cross-dataset merge/copy/clone & same-dataset derivatives ─────────────────


@dataclass(frozen=True)
class _AxisMergeResult:
    axis_map: dict[str, str]
    allowed_by_target_axis: dict[str, set[str]]
    conflicts: list[str]


async def _merge_axes_into_target(
    db: AsyncSession,
    source_axes: Sequence[AttributeAxis],
    target_dataset_id: str,
) -> _AxisMergeResult:
    """Merge `source_axes` into `target_dataset_id` by `key`.

    Returns `_AxisMergeResult(axis_map, allowed_by_target_axis, conflicts)`:
    - Missing axis in target -> creates a matching copy in target.
    - Existing axis with same `kind` -> appends any missing `allowed_values` entries
      up to `MAX_VALUES_PER_AXIS` (64).
    - Existing axis with conflicting `kind` (`single` vs `multi`) -> skips that axis and
      appends a human-readable warning to `conflicts`.
    - `allowed_by_target_axis` holds the final allowed `value_key` set on each mapped
      target axis so callers drop/skip any assignment whose value did not fit.
    """
    if not source_axes:
        return _AxisMergeResult({}, {}, [])
    target_axes = {a.key: a for a in await list_axes(db, target_dataset_id)}
    max_order = max((a.sort_order for a in target_axes.values()), default=-1)
    axis_map: dict[str, str] = {}
    conflicts: list[str] = []
    seen_conflict_keys: set[str] = set()

    for src in source_axes:
        dst = target_axes.get(src.key)
        if dst is None:
            max_order += 1
            cloned = AttributeAxis(
                id=str(uuid4()),
                dataset_id=target_dataset_id,
                key=src.key,
                display_name=src.display_name,
                kind=src.kind,
                allowed_values=[dict(v) for v in (src.allowed_values or []) if isinstance(v, dict)],
                rubric=src.rubric or "",
                rubric_hash=src.rubric_hash,
                sort_order=max_order,
            )
            db.add(cloned)
            target_axes[src.key] = cloned
            axis_map[src.id] = cloned.id
        elif dst.kind != src.kind:
            if src.key not in seen_conflict_keys:
                seen_conflict_keys.add(src.key)
                conflicts.append(
                    f"Attribute axis '{src.key}' could not be transferred: source is {src.kind!r}, "
                    f"target is {dst.kind!r}."
                )
        else:
            existing_list = [dict(v) for v in (dst.allowed_values or []) if isinstance(v, dict)]
            existing_keys = {v["key"] for v in existing_list if v.get("key")}
            extras = [
                dict(v) for v in (src.allowed_values or [])
                if isinstance(v, dict) and v.get("key") and v["key"] not in existing_keys
            ]
            if extras:
                room = max(0, MAX_VALUES_PER_AXIS - len(existing_list))
                to_add = extras[:room]
                if len(extras) > room:
                    conflicts.append(
                        f"Attribute axis '{src.key}' reached the {MAX_VALUES_PER_AXIS}-value limit; "
                        f"{len(extras) - room} value(s) could not be merged."
                    )
                if to_add:
                    dst.allowed_values = existing_list + to_add
                    dst.rubric_hash = compute_rubric_hash(dst.kind, dst.allowed_values, dst.rubric or "")
                    dst.updated_at = utcnow()
            axis_map[src.id] = dst.id

    target_by_id = {a.id: a for a in target_axes.values()}
    allowed_by_target_axis = {
        new_aid: {
            v["key"] for v in (target_by_id[new_aid].allowed_values or [])
            if isinstance(v, dict) and v.get("key")
        }
        for new_aid in set(axis_map.values())
        if new_aid in target_by_id
    }

    await db.flush()
    return _AxisMergeResult(axis_map, allowed_by_target_axis, conflicts)


async def merge_and_remap_attributes_for_move(
    db: AsyncSession,
    moved_image_ids: Sequence[str],
    target_dataset_id: str,
) -> list[str]:
    """Remap `ImageAttribute.axis_id` on cross-dataset move (PM-029 multi-source safe).

    Because `batch_move_dataset` UPDATEs `Image.dataset_id` in place without changing
    `Image.id`, any `ImageAttribute` rows on those images must be remapped to axes owned
    by `target_dataset_id` (or deleted on a `kind` conflict or when a value could not be
    merged past `MAX_VALUES_PER_AXIS` so no row ever points at a foreign or undefined
    target axis value).
    """
    ids = list(dict.fromkeys(moved_image_ids))
    if not ids:
        return []
    src_axis_ids: set[str] = set()
    for chunk in chunked(ids):
        found = (await db.scalars(
            select(ImageAttribute.axis_id)
            .where(ImageAttribute.image_id.in_(chunk))
            .distinct()
        )).all()
        src_axis_ids.update(found)
    if not src_axis_ids:
        return []

    source_axes = list((await db.execute(
        select(AttributeAxis)
        .where(AttributeAxis.id.in_(sorted(src_axis_ids)))
        .order_by(AttributeAxis.sort_order, AttributeAxis.created_at, AttributeAxis.id)
    )).scalars().all())
    merged = await _merge_axes_into_target(db, source_axes, target_dataset_id)

    for old_aid, new_aid in merged.axis_map.items():
        allowed_keys = sorted(merged.allowed_by_target_axis.get(new_aid, set()))
        for chunk in chunked(ids):
            if allowed_keys:
                await db.execute(
                    delete(ImageAttribute).where(
                        ImageAttribute.image_id.in_(chunk),
                        ImageAttribute.axis_id == old_aid,
                        ImageAttribute.value_key.notin_(allowed_keys),
                    )
                )
            else:
                await db.execute(
                    delete(ImageAttribute).where(
                        ImageAttribute.image_id.in_(chunk),
                        ImageAttribute.axis_id == old_aid,
                    )
                )
            if old_aid != new_aid and allowed_keys:
                await db.execute(
                    update(ImageAttribute)
                    .where(
                        ImageAttribute.image_id.in_(chunk),
                        ImageAttribute.axis_id == old_aid,
                    )
                    .values(axis_id=new_aid)
                )

    dropped_axis_ids = [a.id for a in source_axes if a.id not in merged.axis_map]
    if dropped_axis_ids:
        for chunk in chunked(ids):
            await db.execute(
                delete(ImageAttribute).where(
                    ImageAttribute.image_id.in_(chunk),
                    ImageAttribute.axis_id.in_(dropped_axis_ids),
                )
            )
    await db.flush()
    return merged.conflicts


async def copy_attributes_cross_dataset(
    db: AsyncSession,
    id_map: dict[str, str],
    target_dataset_id: str,
) -> list[str]:
    """Copy `ImageAttribute` rows across datasets (PM-029 multi-source safe), merging
    axes into `target_dataset_id` by `key`, preserving `pixel_tag`, and skipping any
    values that could not be merged past `MAX_VALUES_PER_AXIS`."""
    if not id_map:
        return []
    src_ids = list(id_map.keys())
    attr_rows = []
    for chunk in chunked(src_ids):
        attr_rows.extend((await db.execute(
            select(ImageAttribute).where(ImageAttribute.image_id.in_(chunk))
        )).scalars().all())
    if not attr_rows:
        return []

    src_axis_ids = sorted({r.axis_id for r in attr_rows})
    source_axes = list((await db.execute(
        select(AttributeAxis)
        .where(AttributeAxis.id.in_(src_axis_ids))
        .order_by(AttributeAxis.sort_order, AttributeAxis.created_at, AttributeAxis.id)
    )).scalars().all())
    merged = await _merge_axes_into_target(db, source_axes, target_dataset_id)

    now = utcnow()
    payload = [
        {
            "image_id": id_map[r.image_id],
            "axis_id": merged.axis_map[r.axis_id],
            "value_key": r.value_key,
            "source": r.source,
            "confidence": r.confidence,
            "model": r.model,
            "rubric_hash": r.rubric_hash,
            "pixel_tag": r.pixel_tag,
            "tag_run_id": None,
            "updated_at": now,
        }
        for r in attr_rows
        if (
            r.axis_id in merged.axis_map
            and r.image_id in id_map
            and r.value_key in merged.allowed_by_target_axis.get(merged.axis_map[r.axis_id], set())
        )
    ]
    for start in range(0, len(payload), _INSERT_CHUNK):
        await db.execute(insert(ImageAttribute), payload[start:start + _INSERT_CHUNK])
    await db.flush()
    return merged.conflicts


async def clone_dataset_axes_and_attributes(
    db: AsyncSession,
    src_dataset_id: str,
    dst_dataset_id: str,
    image_id_map: dict[str, str],
) -> dict[str, str]:
    """Clone all axes and copied images' attributes for `duplicate_dataset` Step 2A."""
    src_axes = await list_axes(db, src_dataset_id)
    if not src_axes:
        return {}
    merged = await _merge_axes_into_target(db, src_axes, dst_dataset_id)
    axis_map = merged.axis_map
    if not image_id_map:
        return axis_map

    now = utcnow()
    payload: list[dict] = []
    for chunk in chunked(list(image_id_map.keys())):
        rows = (await db.execute(
            select(ImageAttribute).where(ImageAttribute.image_id.in_(chunk))
        )).scalars().all()
        for r in rows:
            new_aid = axis_map.get(r.axis_id)
            new_iid = image_id_map.get(r.image_id)
            if new_aid and new_iid:
                payload.append({
                    "image_id": new_iid,
                    "axis_id": new_aid,
                    "value_key": r.value_key,
                    "source": r.source,
                    "confidence": r.confidence,
                    "model": r.model,
                    "rubric_hash": r.rubric_hash,
                    "pixel_tag": r.pixel_tag,
                    "tag_run_id": None,
                    "updated_at": now,
                })
    for start in range(0, len(payload), _INSERT_CHUNK):
        await db.execute(insert(ImageAttribute), payload[start:start + _INSERT_CHUNK])
    await db.flush()
    return axis_map


async def clone_axes_and_restore_snapshot_attributes(
    db: AsyncSession,
    src_dataset_id: str,
    dst_dataset_id: str,
    attrs_by_new_image_id: dict[str, dict],
) -> None:
    """Clone live axes from `src_dataset_id` to `dst_dataset_id` and populate attributes
    from snapshot mirrors for `duplicate_dataset` Step 2B."""
    src_axes = await list_axes(db, src_dataset_id)
    if not src_axes:
        return
    await _merge_axes_into_target(db, src_axes, dst_dataset_id)
    if attrs_by_new_image_id:
        await set_attributes_from_snapshot(db, dst_dataset_id, attrs_by_new_image_id)


async def copy_attributes_to_derivatives(
    db: AsyncSession,
    parent_to_child_ids: dict[str, str],
) -> None:
    """Copy `ImageAttribute` rows from same-dataset parents to copy-mode derivatives.

    Keeps the parent's `pixel_tag` on each copied attribute row while the new derivative
    `Image` carries a fresh `Image.pixel_tag` (its column default), so copied attributes
    travel with the image AND surface as stale (`attr_stale=true`) until reviewed or
    re-tagged.
    """
    if not parent_to_child_ids:
        return
    now = utcnow()
    payload: list[dict] = []
    for chunk in chunked(list(parent_to_child_ids.keys())):
        rows = (await db.execute(
            select(ImageAttribute).where(ImageAttribute.image_id.in_(chunk))
        )).scalars().all()
        for r in rows:
            child_id = parent_to_child_ids.get(r.image_id)
            if child_id:
                payload.append({
                    "image_id": child_id,
                    "axis_id": r.axis_id,
                    "value_key": r.value_key,
                    "source": r.source,
                    "confidence": r.confidence,
                    "model": r.model,
                    "rubric_hash": r.rubric_hash,
                    "pixel_tag": r.pixel_tag,
                    "tag_run_id": None,
                    "updated_at": now,
                })
    for start in range(0, len(payload), _INSERT_CHUNK):
        await db.execute(insert(ImageAttribute), payload[start:start + _INSERT_CHUNK])
    await db.flush()
