"""Content groups (M12 batch H, Decision 22): automatic k-means grouping and user-chosen
custom groups over stored CLIP vectors, for both the Gallery filter and Health overview.

- **One grouping per dataset, replaced by Regroup** (batch H's ruling 6). Auto `regroup`
  uses `content_grouping.group_by_count` (k by the count rule, ruling 17) on the default
  CPU pool. Custom `regroup_custom` uses `content_grouping.group_custom` (50/50 global-z
  blend of match phrases and example images + scale-free `Other / Unmatched` cutoff),
  encoding phrases in one batched GPU call (`ml/clip_text.py::encode_texts`) only when
  phrases are needed (example-only runs use zero GPU).
- **Saved custom config survives switching back to Auto** (`content_custom_configs`).
- **Images without a vector are left out and counted** (ruling 3): Auto needs at least 30
  vectors; Custom works from 1 vector upwards.
- **The grouping pins its images**: `summary` reads the members still in the dataset and
  counts what changed since rather than regrouping.
- **The filter** (`group_filter`) emits an uncorrelated `Image.id IN (SELECT ...)` when
  `dataset_id` is passed (falling back to a correlated `EXISTS` otherwise), tied to the
  image's dataset as look-for's is, with the Typical quarters cut from the stored size and ranks.
- **Chat access (Decisions 23 and 24)**: both Auto and Custom groupings (plus saved/paused
  custom definitions under `identity` privacy) are readable by the analyst via
  `breakdown(by="content")`, a compact `numbers`-only base-context cue, `ToolFilter`
  content-group filtering, read-only `search_visual` queries, and user-attached gallery
  filters (framed as CLIP-estimated, with Health findings still off).

See docs/dev/analyst/content-groups.md.
"""
import asyncio
import contextlib
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import uuid4

import numpy as np
from fastapi import HTTPException
from sqlalchemy import and_, case, delete, func, literal_column, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import indexed_by
from backend.ml import clip_text
from backend.models import (
    ContentCustomConfig,
    ContentGroup,
    ContentGroupMember,
    ContentGrouping,
    Dataset,
    Image,
)
from backend.schemas.content_groups import (
    ContentCandidateItem,
    ContentCandidatesOut,
    ContentChangedOut,
    ContentCustomConfigIn,
    ContentCustomConfigOut,
    ContentCustomRunRequest,
    ContentGroupingOut,
    ContentGroupOut,
    ContentGroupRefOut,
    ContentSummaryOut,
    ContentTermOut,
    CustomGroupSpec,
    ExampleState,
    Strictness,
)
from backend.services import content_grouping, look_for_service
from backend.services.dataset_service import STATS_SCAN_INDEX

logger = logging.getLogger(__name__)
from backend.utils import sql_subtree

PAGE_SIZE = 2000
_INSERT_ROWS = 50_000
_STATS_GROUP_CHUNK = 10
_INSERT_MEMBER_SQL = (
    "INSERT INTO content_group_members (group_id, image_id, cosine, rank) VALUES (?, ?, ?, ?)"
)
# How many thumbnails the open row shows from each end of a group.
SHOWN = 12
TYPICAL = ("most", "least")

_HAS_VECTOR = and_(Image.clip_embedding.is_not(None),
                   func.length(Image.clip_embedding) == content_grouping.VECTOR_BYTES)
_DATASET_VECTOR_FLAGS_SQL = (
    "SELECT id, CASE WHEN clip_embedding IS NOT NULL AND length(clip_embedding) = ? "
    f"THEN 1 ELSE 0 END FROM images INDEXED BY {STATS_SCAN_INDEX} WHERE dataset_id = ?"
)


def _grouping_members_sql(group_count: int) -> str:
    """Covering-index scan of `(group_id, image_id)` over `content_group_members` with no
    join to `images`."""
    placeholders = ",".join("?" for _ in range(group_count))
    return (
        "SELECT group_id, image_id FROM content_group_members "
        f"WHERE group_id IN ({placeholders})"
    )

# One regroup per dataset at a time in this process; the unique index on
# `content_groupings.dataset_id` is the backstop.
_locks: dict[str, asyncio.Lock] = {}


def dataset_lock(dataset_id: str) -> asyncio.Lock:
    """Per-dataset lock serializing custom-config writes and regroups in this process."""
    return _locks.setdefault(dataset_id, asyncio.Lock())


def _lock_ctx(dataset_id: str, locked: bool):
    return contextlib.nullcontext() if locked else dataset_lock(dataset_id)


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _default_strictness(group_count: int, independent: bool = False) -> Strictness:
    return "balanced" if (independent or group_count == 1) else "loose"


def _resolve_strictness(
    group_count: int, requested: Strictness | None, independent: bool = False
) -> Strictness:
    strictness: Strictness = requested or _default_strictness(group_count, independent)
    if strictness == "off":
        if independent:
            raise HTTPException(
                status_code=400,
                detail="Strictness 'off' cannot be used in independent mode.",
            )
        if group_count == 1:
            raise HTTPException(
                status_code=400,
                detail="Strictness 'off' cannot be used with a single custom group.",
            )
    return strictness


async def _require_dataset(db: AsyncSession, dataset_id: str) -> None:
    if await db.get(Dataset, dataset_id) is None:
        raise HTTPException(status_code=404, detail="Dataset not found")


def _decode_blobs(blobs: list[bytes]) -> np.ndarray:
    n = len(blobs)
    dim = content_grouping.VECTOR_BYTES // 2
    x = np.empty((n, dim), np.float32)
    step = 4096
    for start in range(0, n, step):
        end = min(start + step, n)
        raw = b"".join(blobs[start:end])
        x[start:end] = np.frombuffer(raw, np.float16).reshape(end - start, dim)
        # Drop references to decoded slices so peak RAM does not hold both raw blobs and float32.
        blobs[start:end] = [b""] * (end - start)
    blobs.clear()
    return x


def _compute(ids: list[str], blobs: list[bytes], captions: list[str | None]) -> dict:
    """Decode, group and name: CPU-bound, run on the default pool. The vectors are decoded
    into one preallocated array and `blobs` is cleared before k-means runs."""
    x = _decode_blobs(blobs)
    return content_grouping.group_by_count(ids, x, captions)


def _compute_custom(
    ids: list[str],
    blobs: list[bytes],
    specs: list[dict],
    phrase_vecs: dict[str, np.ndarray],
    strictness: str,
    independent: bool = False,
) -> dict:
    """Decode and assign custom groups: pure numpy, CPU-bound, run on the default pool."""
    x = _decode_blobs(blobs)
    return content_grouping.group_custom(ids, x, specs, phrase_vecs, strictness, independent=independent)


def _is_finite_blob(blob: bytes | None) -> bool:
    if blob is None or len(blob) != content_grouping.VECTOR_BYTES:
        return False
    return bool(np.isfinite(np.frombuffer(blob, np.float16)).all())


async def _read_vectors(
    db: AsyncSession, dataset_id: str, *, include_captions: bool = True,
) -> tuple[list[str], list[bytes], list[str | None], int]:
    """The dataset's images with a usable, finite vector, ordered by id as the H1 harness
    read them (the seeded grouping depends on the order), and the image count. One pinned
    streamed pass, sorted here: an `ORDER BY` would sort rows that carry the blobs.
    `include_captions=False` skips reading `caption_text` past overflow blobs for custom runs."""
    total = 0
    if include_captions:
        rows: list[tuple[str, bytes, str | None]] = []
        result = await db.stream(indexed_by(
            select(Image.id, Image.clip_embedding, Image.caption_text).where(Image.dataset_id == dataset_id),
            Image, STATS_SCAN_INDEX,
        ))
        async for part in result.partitions(PAGE_SIZE):
            total += len(part)
            rows.extend((r.id, r.clip_embedding, r.caption_text) for r in part
                        if _is_finite_blob(r.clip_embedding))
        rows.sort(key=lambda r: r[0])
        ids = [r[0] for r in rows]
        blobs = [r[1] for r in rows]
        captions = [r[2] for r in rows]
        del rows
        return ids, blobs, captions, total

    rows_nc: list[tuple[str, bytes]] = []
    result = await db.stream(indexed_by(
        select(Image.id, Image.clip_embedding).where(Image.dataset_id == dataset_id),
        Image, STATS_SCAN_INDEX,
    ))
    async for part in result.partitions(PAGE_SIZE):
        total += len(part)
        rows_nc.extend((r.id, r.clip_embedding) for r in part if _is_finite_blob(r.clip_embedding))
    rows_nc.sort(key=lambda r: r[0])
    ids = [r[0] for r in rows_nc]
    blobs = [r[1] for r in rows_nc]
    del rows_nc
    return ids, blobs, [], total


async def _write_grouping(
    db: AsyncSession,
    *,
    dataset_id: str,
    mode: str,
    strictness: str | None,
    grouped: dict,
    image_total: int,
    vector_count: int,
    seconds: float,
    independent: bool = False,
) -> None:
    """Replace the dataset's grouping, groups, and members in the active transaction."""
    await db.execute(delete(ContentGrouping).where(ContentGrouping.dataset_id == dataset_id))
    grouping = ContentGrouping(
        dataset_id=dataset_id,
        mode=mode,
        strictness=strictness,
        independent=bool(independent),
        k=grouped["k"],
        image_total=image_total,
        vector_count=vector_count,
        seconds=round(seconds, 3),
    )
    db.add(grouping)
    await db.flush()

    group_pairs: list[tuple[str, list]] = []
    group_objs: list[ContentGroup] = []
    for g in grouped["groups"]:
        gid = str(uuid4())
        group_objs.append(ContentGroup(
            id=gid,
            grouping_id=grouping.id,
            index=g["index"],
            kind=g.get("kind", "auto"),
            size=g["size"],
            name=g["name"],
            category=g["category"],
            terms=g["terms"],
            phrases=list(g.get("phrases") or []),
            exclude_phrases=list(g.get("exclude_phrases") or []),
            example_image_ids=list(g.get("example_image_ids") or []),
        ))
        group_pairs.append((gid, g["members"]))

    if group_objs:
        db.add_all(group_objs)
        await db.flush()

    # Driver-level executemany inside the session's active transaction: skips Core dict
    # compilation for 300k+ independent-mode rows while keeping delete + insert atomic.
    conn = await db.connection()
    batch: list[tuple[str, str, float, int]] = []
    for gid, members in group_pairs:
        for rank, (image_id, cos) in enumerate(members):
            batch.append((gid, image_id, cos, rank))
            if len(batch) >= _INSERT_ROWS:
                await conn.exec_driver_sql(_INSERT_MEMBER_SQL, batch)
                batch.clear()
    if batch:
        await conn.exec_driver_sql(_INSERT_MEMBER_SQL, batch)


async def regroup(db: AsyncSession, dataset_id: str, *, _locked: bool = False) -> ContentSummaryOut:
    """Auto-group the dataset's images afresh, replacing its grouping (never touches saved
    custom config). A 409 under `MIN_VECTORS` vectors leaves any old grouping as it was."""
    await _require_dataset(db, dataset_id)
    async with _lock_ctx(dataset_id, _locked):
        ids, blobs, captions, total = await _read_vectors(db, dataset_id)
        if len(ids) < content_grouping.MIN_VECTORS:
            raise HTTPException(status_code=409, detail=(
                f"Only {len(ids)} of {total} images have a CLIP vector, and automatic grouping needs at "
                f"least {content_grouping.MIN_VECTORS}. The Quality page's CLIP embeddings "
                "check adds them."))
        started = time.perf_counter()
        grouped = await asyncio.get_running_loop().run_in_executor(None, _compute, ids, blobs, captions)
        seconds = time.perf_counter() - started
        del blobs

        await _write_grouping(
            db,
            dataset_id=dataset_id,
            mode="auto",
            strictness=None,
            grouped=grouped,
            image_total=total,
            vector_count=len(ids),
            seconds=seconds,
            independent=False,
        )
        await db.commit()
    return await summary(db, dataset_id)


async def _example_states(
    db: AsyncSession, dataset_id: str, groups: list[CustomGroupSpec]
) -> dict[str, ExampleState]:
    all_ids = list(dict.fromkeys(eid for g in groups for eid in g.example_image_ids))
    if not all_ids:
        return {}
    # Query by PK `Image.id IN (...)` alone and filter `dataset_id` in Python: adding
    # `dataset_id = ?` alongside `id IN (...)` makes SQLite's planner (without ANALYZE)
    # scan the whole dataset via `ix_images_dataset_updated_at` instead of probing PKs.
    rows = (await db.execute(
        select(Image.id, Image.dataset_id, case((_HAS_VECTOR, 1), else_=0))
        .where(Image.id.in_(all_ids))
    )).all()
    found = {img_id: bool(has_vec) for img_id, ds_id, has_vec in rows if ds_id == dataset_id}
    return {
        eid: ("ok" if found[eid] else "no_vector") if eid in found else "missing"
        for eid in all_ids
    }


async def _refuse_foreign_examples(db: AsyncSession, dataset_id: str, groups: list[dict]) -> None:
    """400 when an example id names an image of another dataset. Such an id could never
    contribute (grouping reads only this dataset's vectors) yet would count toward the
    per-group example cap. An id that names no image at all is kept: it is shown as
    `missing`, and a version restore can bring the image back."""
    all_ids = list(dict.fromkeys(eid for g in groups for eid in (g.get("example_image_ids") or [])))
    if not all_ids:
        return
    from backend.utils import chunked

    foreign = 0
    for batch in chunked(all_ids, 900):
        rows = (await db.execute(
            select(Image.dataset_id).where(Image.id.in_(batch))
        )).scalars().all()
        foreign += sum(1 for ds_id in rows if ds_id != dataset_id)
    if foreign:
        raise HTTPException(status_code=400, detail=(
            f"{foreign} example {'image belongs' if foreign == 1 else 'images belong'} to another "
            "dataset. Examples must come from this dataset."))


async def _upsert_custom_config(
    db: AsyncSession,
    dataset_id: str,
    groups: list[dict],
    strictness: Strictness,
    independent: bool = False,
) -> ContentCustomConfig:
    cfg = (await db.execute(
        select(ContentCustomConfig)
        .where(ContentCustomConfig.dataset_id == dataset_id)
        .execution_options(populate_existing=True)
    )).scalar_one_or_none()
    payload = [
        {
            "name": g["name"],
            "phrases": list(g.get("phrases") or []),
            "exclude_phrases": list(g.get("exclude_phrases") or []),
            "example_image_ids": list(g.get("example_image_ids") or []),
            "enabled": bool(g.get("enabled", True)),
        }
        for g in groups
    ]
    now = _now()
    if cfg is None:
        cfg = ContentCustomConfig(
            dataset_id=dataset_id,
            groups=payload,
            strictness=strictness,
            independent=bool(independent),
            updated_at=now,
        )
        db.add(cfg)
    else:
        # Always assign a fresh list so SQLAlchemy detects JSON mutation.
        cfg.groups = payload
        cfg.strictness = strictness
        cfg.independent = bool(independent)
        cfg.updated_at = now
    await db.flush()
    return cfg


async def get_custom_config(db: AsyncSession, dataset_id: str) -> ContentCustomConfigOut:
    await _require_dataset(db, dataset_id)
    cfg = (await db.execute(
        select(ContentCustomConfig).where(ContentCustomConfig.dataset_id == dataset_id)
    )).scalar_one_or_none()
    if cfg is None:
        return ContentCustomConfigOut(
            dataset_id=dataset_id,
            groups=[],
            strictness="loose",
            independent=False,
            example_states={},
            updated_at=None,
        )
    parsed = [CustomGroupSpec.model_validate(g) for g in (cfg.groups or [])]
    independent = bool(cfg.independent)
    enabled_count = sum(1 for g in parsed if g.enabled)
    strictness: Strictness = (
        cfg.strictness
        if cfg.strictness in content_grouping.STRICTNESS_VALUES
        else _default_strictness(enabled_count, independent)
    )
    if strictness == "off" and (independent or enabled_count == 1):
        strictness = "balanced"
    states = await _example_states(db, dataset_id, parsed)
    return ContentCustomConfigOut(
        dataset_id=dataset_id,
        groups=parsed,
        strictness=strictness,
        independent=independent,
        example_states=states,
        updated_at=cfg.updated_at,
    )


async def save_custom_config(
    db: AsyncSession, body: ContentCustomConfigIn, *, _locked: bool = False
) -> ContentCustomConfigOut:
    await _require_dataset(db, body.dataset_id)
    enabled_count = sum(1 for g in body.groups if g.enabled)
    strictness = _resolve_strictness(enabled_count, body.strictness, body.independent)
    groups_dicts = [g.model_dump() for g in body.groups]
    await _refuse_foreign_examples(db, body.dataset_id, groups_dicts)
    async with _lock_ctx(body.dataset_id, _locked):
        await _upsert_custom_config(
            db, body.dataset_id, groups_dicts, strictness, independent=body.independent
        )
        if len(groups_dicts) == 0:
            # Clearing all saved custom groups also clears an active custom grouping so no
            # zombie group remains visible (while leaving an active Auto grouping untouched).
            await db.execute(
                delete(ContentGrouping).where(
                    ContentGrouping.dataset_id == body.dataset_id,
                    ContentGrouping.mode == "custom",
                )
            )
        await db.commit()
    return await get_custom_config(db, body.dataset_id)


async def clear_grouping(
    db: AsyncSession, dataset_id: str, *, clear_saved: bool = False, _locked: bool = False
) -> ContentSummaryOut:
    """Delete the dataset's active grouping (and optionally its saved custom config)."""
    await _require_dataset(db, dataset_id)
    async with _lock_ctx(dataset_id, _locked):
        await db.execute(delete(ContentGrouping).where(ContentGrouping.dataset_id == dataset_id))
        if clear_saved:
            await db.execute(
                delete(ContentCustomConfig).where(ContentCustomConfig.dataset_id == dataset_id)
            )
        await db.commit()
    return await summary(db, dataset_id)


async def delete_custom_config(
    db: AsyncSession, dataset_id: str, *, clear_active_custom: bool = False, _locked: bool = False
) -> None:
    """Delete only the dataset's saved `content_custom_configs` row (optionally clearing an
    active custom grouping, while leaving any active Auto grouping untouched)."""
    await _require_dataset(db, dataset_id)
    async with _lock_ctx(dataset_id, _locked):
        await db.execute(
            delete(ContentCustomConfig).where(ContentCustomConfig.dataset_id == dataset_id)
        )
        if clear_active_custom:
            await db.execute(
                delete(ContentGrouping).where(
                    ContentGrouping.dataset_id == dataset_id,
                    ContentGrouping.mode == "custom",
                )
            )
        await db.commit()


async def regroup_custom(
    db: AsyncSession,
    body: ContentCustomRunRequest,
    *,
    _locked: bool = False,
    _save_config: bool = True,
) -> ContentSummaryOut:
    """Group the dataset's images into user-chosen custom groups (+ optional Other).

    If `body.groups` is provided (or a new strictness / independent flag) and `_save_config`
    is True, that config is saved and committed **before** anything fallible runs, so a 409
    (no vectors) or 503 (CLIP unavailable or failing) still keeps the user's edits; the error
    says so. Pass `_save_config=False` (used by analyst Undo) to run an explicit grouping
    definition without modifying `content_custom_configs`.
    Otherwise uses the dataset's saved `content_custom_configs` row. Paused groups
    (`enabled=False`) stay saved but are excluded from scoring and CLIP text encoding.
    Example-only runs never load CLIP; phrase runs encode all unique phrases in one batched
    GPU call before touching the grouping, so a failure leaves the old grouping as it was.
    """
    await _require_dataset(db, body.dataset_id)
    async with _lock_ctx(body.dataset_id, _locked):
        save_config = False
        if body.groups is not None:
            specs = [g.model_dump() for g in body.groups]
            if body.independent is not None:
                independent = bool(body.independent)
            else:
                existing_cfg = (await db.execute(
                    select(ContentCustomConfig)
                    .where(ContentCustomConfig.dataset_id == body.dataset_id)
                    .execution_options(populate_existing=True)
                )).scalar_one_or_none()
                independent = bool(existing_cfg.independent) if existing_cfg is not None else False
            active_specs = [s for s in specs if s.get("enabled", True)]
            if not active_specs:
                raise HTTPException(
                    status_code=400,
                    detail="At least one enabled custom group is required.",
                )
            strictness = _resolve_strictness(len(active_specs), body.strictness, independent)
            await _refuse_foreign_examples(db, body.dataset_id, specs)
            save_config = _save_config
        else:
            cfg = (await db.execute(
                select(ContentCustomConfig)
                .where(ContentCustomConfig.dataset_id == body.dataset_id)
                .execution_options(populate_existing=True)
            )).scalar_one_or_none()
            if cfg is None or not cfg.groups:
                raise HTTPException(
                    status_code=400,
                    detail="No custom content groups are saved for this dataset yet.",
                )
            specs = [CustomGroupSpec.model_validate(g).model_dump() for g in cfg.groups]
            active_specs = [s for s in specs if s.get("enabled", True)]
            if not active_specs:
                raise HTTPException(
                    status_code=400,
                    detail="All saved custom content groups are paused. Enable at least one group to regroup.",
                )
            independent = bool(cfg.independent) if body.independent is None else bool(body.independent)
            requested = body.strictness or cfg.strictness
            strictness = _resolve_strictness(len(active_specs), requested, independent)
            if _save_config and (
                (body.strictness is not None and body.strictness != cfg.strictness)
                or (body.independent is not None and bool(body.independent) != bool(cfg.independent))
            ):
                save_config = True

        saved_note = ""
        if save_config:
            await _upsert_custom_config(
                db, body.dataset_id, specs, strictness, independent=independent
            )
            await db.commit()
            saved_note = " Your group settings were saved."

        ids, blobs, _, total = await _read_vectors(db, body.dataset_id, include_captions=False)
        if len(ids) < content_grouping.MIN_CUSTOM_VECTORS:
            raise HTTPException(status_code=409, detail=(
                f"None of the {total} images have a CLIP vector yet. "
                f"The Quality page's CLIP embeddings check adds them.{saved_note}"))

        started = time.perf_counter()
        resolved = content_grouping.resolve_custom_specs(ids, active_specs)
        unique_phrases = list(dict.fromkeys(
            p for s in resolved for p in (*s["phrases"], *s["exclude_phrases"])
        ))

        phrase_vecs: dict[str, np.ndarray] = {}
        if unique_phrases:
            if not look_for_service.clip_available():
                raise HTTPException(
                    status_code=503,
                    detail=(
                        "Encoding CLIP phrases requires PyTorch and open_clip. "
                        f"You can still group using example images alone.{saved_note}"
                    ),
                )
            from backend.services.threshold_service import get_thresholds

            on_cpu = bool((await get_thresholds(db)).clip_text_on_cpu)
            try:
                encoded = await clip_text.encode_texts(unique_phrases, on_cpu=on_cpu)
            except Exception as exc:
                raise HTTPException(
                    status_code=503,
                    detail=f"Failed to encode CLIP phrases ({exc}).{saved_note}",
                ) from exc
            phrase_vecs = {p: encoded[i] for i, p in enumerate(unique_phrases)}

        grouped = await asyncio.get_running_loop().run_in_executor(
            None, _compute_custom, ids, blobs, active_specs, phrase_vecs, strictness, independent
        )
        seconds = time.perf_counter() - started
        del blobs

        await _write_grouping(
            db,
            dataset_id=body.dataset_id,
            mode="custom",
            strictness=strictness,
            grouped=grouped,
            image_total=total,
            vector_count=len(ids),
            seconds=seconds,
            independent=independent,
        )
        await db.commit()
    return await summary(db, body.dataset_id)


def _escape_like(text: str) -> str:
    return text.replace("/", "//").replace("%", "/%").replace("_", "/_")


async def list_candidates(
    db: AsyncSession,
    dataset_id: str,
    *,
    search: str | None = None,
    subfolder: str | None = None,
    vectors_only: bool = True,
    offset: int = 0,
    limit: int = 48,
) -> ContentCandidatesOut:
    """Paginated dataset images for the custom-groups example picker."""
    await _require_dataset(db, dataset_id)
    limit = max(1, min(limit, 100))
    offset = max(0, offset)

    q = select(Image.id, Image.filename, Image.subfolder, case((_HAS_VECTOR, 1), else_=0)).where(
        Image.dataset_id == dataset_id
    )
    count_q = select(func.count(Image.id)).where(Image.dataset_id == dataset_id)
    if subfolder is None:
        count_q = indexed_by(count_q, Image, STATS_SCAN_INDEX)

    if vectors_only:
        q = q.where(_HAS_VECTOR)
        count_q = count_q.where(_HAS_VECTOR)
    if subfolder is not None:
        sub_clause = sql_subtree(Image.subfolder, subfolder)
        q = q.where(sub_clause)
        count_q = count_q.where(sub_clause)
    if search and search.strip():
        term = f"%{_escape_like(search.strip())}%"
        search_clause = or_(
            Image.filename.ilike(term, escape="/"),
            Image.original_filename.ilike(term, escape="/"),
            Image.caption_text.ilike(term, escape="/"),
        )
        q = q.where(search_clause)
        count_q = count_q.where(search_clause)

    total = int((await db.execute(count_q)).scalar_one() or 0)
    # Same-direction rowid tiebreak avoids a TEMP B-TREE on ix_images_dataset_created_at (PM-036).
    rows = (await db.execute(
        q.order_by(Image.created_at.desc(), literal_column("images.rowid").desc()).offset(offset).limit(limit)
    )).all()
    return ContentCandidatesOut(
        items=[
            ContentCandidateItem(id=r[0], filename=r[1], subfolder=r[2] or "", has_vector=bool(r[3]))
            for r in rows
        ],
        total=total,
    )


async def _ends(db: AsyncSession, group_id: str, dataset_id: str, farthest: bool) -> list[str]:
    rank = ContentGroupMember.rank
    return list((await db.execute(
        select(ContentGroupMember.image_id)
        .join(Image, Image.id == ContentGroupMember.image_id)
        .where(ContentGroupMember.group_id == group_id, Image.dataset_id == dataset_id)
        .order_by(rank.desc() if farthest else rank).limit(SHOWN)
    )).scalars().all())


async def _grouping_stats(
    db: AsyncSession, dataset_id: str,
) -> tuple[int, int, ContentGrouping | None, list[ContentGroup], dict[str, int], dict[str, int] | None, int]:
    """Shared lightweight core for `summary` and `summary_for_analyst`:
    returns `(image_total, with_vector, grouping, groups, live_sizes, changed, live_total)`.
    Never runs `_ends()` thumbnail queries or `ContentCustomConfig` / example lookups."""
    grouping = (await db.execute(
        select(ContentGrouping).where(ContentGrouping.dataset_id == dataset_id)
    )).scalar_one_or_none()
    if grouping is None:
        total, with_vector = (await db.execute(indexed_by(
            select(func.count(Image.id), func.coalesce(func.sum(case((_HAS_VECTOR, 1), else_=0)), 0))
            .where(Image.dataset_id == dataset_id),
            Image, STATS_SCAN_INDEX,
        ))).one()
        return int(total), int(with_vector), None, [], {}, None, 0

    groups = list((await db.execute(
        select(ContentGroup).where(ContentGroup.grouping_id == grouping.id).order_by(ContentGroup.index)
    )).scalars().all())

    # One pinned pass over live images (`id -> 1 if has valid vector else 0`), then one
    # covering-index scan of `(group_id, image_id)` with zero joins to `images`. At 100
    # independent groups (300k+ member rows over 10k images), this avoids 600k+ PK probes
    # into `images` (which carries large overflow blobs) and any `TEMP B-TREE` grouping.
    conn = await db.connection()
    img_res = await conn.exec_driver_sql(
        _DATASET_VECTOR_FLAGS_SQL, (content_grouping.VECTOR_BYTES, dataset_id),
    )
    live_vec: dict[str, int] = dict(img_res.fetchall())
    total = len(live_vec)
    with_vector = sum(live_vec.values())

    group_ids = [g.id for g in groups]
    live_sizes: dict[str, int] = {gid: 0 for gid in group_ids}
    if grouping.independent:
        seen_unique: set[str] = set()
        for start in range(0, len(group_ids), _STATS_GROUP_CHUNK):
            chunk = group_ids[start:start + _STATS_GROUP_CHUNK]
            mem_res = await conn.exec_driver_sql(
                _grouping_members_sql(len(chunk)), tuple(chunk),
            )
            for gid, img_id in mem_res.fetchall():
                seen_unique.add(img_id)
                if img_id in live_vec:
                    live_sizes[gid] += 1
        stored_unique = len(seen_unique)
        live_total = 0
        live_with_vector = 0
        for img_id in seen_unique:
            has_vec = live_vec.get(img_id)
            if has_vec is not None:
                live_total += 1
                live_with_vector += has_vec
        cleared = live_total - live_with_vector
        added = max(0, with_vector - live_with_vector)
        removed = max(0, stored_unique - live_total)
        changed = {"added": added, "removed": removed, "cleared": cleared}
    else:
        live_with_vector = 0
        for start in range(0, len(group_ids), _STATS_GROUP_CHUNK):
            chunk = group_ids[start:start + _STATS_GROUP_CHUNK]
            mem_res = await conn.exec_driver_sql(
                _grouping_members_sql(len(chunk)), tuple(chunk),
            )
            for gid, img_id in mem_res.fetchall():
                has_vec = live_vec.get(img_id)
                if has_vec is not None:
                    live_sizes[gid] += 1
                    live_with_vector += has_vec
        live_total = sum(live_sizes.values())
        cleared = live_total - live_with_vector
        added = max(0, with_vector - live_with_vector)
        stored = sum(g.size for g in groups)
        changed = {"added": added, "removed": stored - live_total, "cleared": cleared}
    return total, with_vector, grouping, groups, live_sizes, changed, live_total


async def _saved_config_has_unapplied_edits(
    db: AsyncSession,
    dataset_id: str,
    saved_groups: list[dict],
    saved_strict: str,
    saved_independent: bool,
    grouping: ContentGrouping | None,
    active_groups: list[dict],
) -> bool:
    if grouping is None or (grouping.mode or "auto") != "custom":
        return False
    saved_enabled = [sg for sg in saved_groups if sg.get("enabled", True)]
    active_custom = [g for g in active_groups if g.get("kind") == "custom"]
    if saved_independent != bool(getattr(grouping, "independent", False)):
        return True
    active_strict = grouping.strictness if grouping.strictness in content_grouping.STRICTNESS_VALUES else "loose"
    if saved_strict != active_strict:
        return True
    if len(saved_enabled) != len(active_custom):
        return True
    extra_example_ids: set[str] = set()
    for sg, ag in zip(saved_enabled, active_custom):
        ag_ex = list(ag.get("example_image_ids") or [])
        sg_ex = list(sg.get("example_image_ids") or [])
        sg_phrases = tuple(sg["phrases"]) if (sg["phrases"] or ag_ex) else (sg["name"],)
        if (
            sg["name"] != (ag.get("name") or "")
            or sg_phrases != tuple(ag.get("phrases") or ())
            or tuple(sg["exclude_phrases"]) != tuple(ag.get("exclude_phrases") or ())
        ):
            return True
        ag_ex_set = set(ag_ex)
        sg_ex_set = set(sg_ex)
        # An active example was removed or swapped out of the saved config.
        if not ag_ex_set <= sg_ex_set:
            return True
        extra_example_ids |= (sg_ex_set - ag_ex_set)
    if extra_example_ids:
        # Saved examples absent from active `ContentGroup.example_image_ids` are unapplied
        # edits only when at least one of them belongs to this dataset and has a finite vector
        # (vectorless/missing saved examples were intentionally skipped by resolve_custom_specs).
        from backend.utils import chunked

        for batch in chunked(list(extra_example_ids), 900):
            rows = (await db.execute(
                select(Image.id, Image.dataset_id, Image.clip_embedding)
                .where(Image.id.in_(batch))
            )).all()
            if any(r[1] == dataset_id and _is_finite_blob(r[2]) for r in rows):
                return True
    return False


async def summary_for_analyst(db: AsyncSession, dataset_id: str) -> dict:
    """Lightweight grouping summary for the analyst (`breakdown(by="content")` and
    `summary_line`): coverage, active grouping metadata, staleness, per-group live
    counts/shares with custom definitions, and any saved `ContentCustomConfig` draft,
    without running the `2 * k` `_ends()` thumbnail queries or full example-state lookups."""
    total, with_vector, grouping, groups, live_sizes, changed, live_total = await _grouping_stats(db, dataset_id)
    group_rows = []
    for g in groups:
        n = live_sizes.get(g.id, 0)
        ex_ids = list(g.example_image_ids or [])
        group_rows.append({
            "id": g.id,
            "index": g.index,
            "kind": g.kind or "auto",
            "name": g.name,
            "category": g.category,
            "size": g.size,
            "live_size": n,
            "share": round(n / live_total, 4) if live_total else 0.0,
            "phrases": list(g.phrases or []),
            "exclude_phrases": list(g.exclude_phrases or []),
            "example_image_ids": ex_ids,
            "example_count": len(ex_ids),
        })
    cfg = (await db.execute(
        select(ContentCustomConfig).where(ContentCustomConfig.dataset_id == dataset_id)
    )).scalar_one_or_none()
    saved_custom: dict | None = None
    if cfg is not None and cfg.groups:
        saved_groups = []
        for raw in cfg.groups:
            if not isinstance(raw, dict):
                continue
            ex_ids = [str(eid).strip() for eid in (raw.get("example_image_ids") or []) if str(eid).strip()]
            saved_groups.append({
                "name": str(raw.get("name") or "").strip(),
                "phrases": [s for p in (raw.get("phrases") or []) if (s := str(p).strip())],
                "exclude_phrases": [s for p in (raw.get("exclude_phrases") or []) if (s := str(p).strip())],
                "example_image_ids": ex_ids,
                "example_count": len(ex_ids),
                "enabled": bool(raw.get("enabled", True)),
            })
        if saved_groups:
            saved_ind = bool(cfg.independent)
            enabled_count = sum(1 for sg in saved_groups if sg["enabled"])
            saved_strict = (
                cfg.strictness if cfg.strictness in content_grouping.STRICTNESS_VALUES else "loose"
            )
            if (saved_ind or enabled_count == 1) and saved_strict == "off":
                saved_strict = "balanced"
            has_unapplied = await _saved_config_has_unapplied_edits(
                db, dataset_id, saved_groups, saved_strict, saved_ind, grouping, group_rows,
            )
            saved_custom = {
                "strictness": saved_strict,
                "independent": saved_ind,
                "updated_at": cfg.updated_at,
                "has_unapplied_edits": has_unapplied,
                "groups": saved_groups,
            }
    return {
        "image_total": total,
        "with_vector": with_vector,
        "grouping": grouping,
        "changed": changed,
        "groups": group_rows,
        "saved_custom": saved_custom,
    }


async def summary(db: AsyncSession, dataset_id: str, *, include_examples: bool = True) -> ContentSummaryOut:
    """The Content section's whole state: coverage, the grouping and what changed since,
    and each group with its live size and (when `include_examples=True`) the images at
    both of its ends."""
    await _require_dataset(db, dataset_id)
    total, with_vector, grouping, groups, live_sizes, changed, live_total = await _grouping_stats(db, dataset_id)
    cfg = (await db.execute(
        select(ContentCustomConfig).where(ContentCustomConfig.dataset_id == dataset_id)
    )).scalar_one_or_none()
    has_custom = cfg is not None and bool(cfg.groups)
    out = ContentSummaryOut(
        dataset_id=dataset_id,
        image_total=total,
        with_vector=with_vector,
        min_vectors=content_grouping.MIN_VECTORS,
        min_custom_vectors=content_grouping.MIN_CUSTOM_VECTORS,
        has_custom_config=has_custom,
        clip_text_available=look_for_service.clip_available(),
        grouping=None,
        changed=None,
        groups=[],
    )
    if grouping is None:
        return out

    out.grouping = ContentGroupingOut.model_validate(grouping, from_attributes=True)
    out.changed = ContentChangedOut(**changed)
    out.live_grouped = live_total
    live_ex_ids: set[str] = set()
    if include_examples:
        all_ex_ids = list(dict.fromkeys(eid for g in groups for eid in (g.example_image_ids or [])))
        if all_ex_ids:
            # PK-only `IN (...)` lookup filtered by `dataset_id` in Python avoids a
            # full-dataset scan via `ix_images_dataset_updated_at`.
            ex_rows = (await db.execute(
                select(Image.id, Image.dataset_id).where(Image.id.in_(all_ex_ids))
            )).all()
            live_ex_ids = {img_id for img_id, ds_id in ex_rows if ds_id == dataset_id}
    for g in groups:
        n = live_sizes.get(g.id, 0)
        most = await _ends(db, g.id, dataset_id, farthest=False) if (include_examples and n > 0) else []
        least = await _ends(db, g.id, dataset_id, farthest=True) if (include_examples and n > 0) else []
        out.groups.append(ContentGroupOut(
            id=g.id,
            index=g.index,
            kind=g.kind or "auto",
            name=g.name,
            category=g.category,
            terms=[ContentTermOut(**t) for t in g.terms or []],
            phrases=list(g.phrases or []),
            exclude_phrases=list(g.exclude_phrases or []),
            example_image_ids=[eid for eid in (g.example_image_ids or []) if eid in live_ex_ids] if include_examples else [],
            size=g.size,
            live_size=n,
            share=round(n / live_total, 4) if live_total else 0.0,
            most_typical=most,
            least_typical=least,
        ))
    return out


async def get_group(db: AsyncSession, group_id: str) -> ContentGroupRefOut:
    row = (await db.execute(
        select(ContentGroup.id, ContentGrouping.dataset_id, ContentGroup.index, ContentGroup.kind, ContentGroup.name)
        .join(ContentGrouping, ContentGrouping.id == ContentGroup.grouping_id)
        .where(ContentGroup.id == group_id)
    )).one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="This content group was replaced by a regroup.")
    return ContentGroupRefOut(id=row[0], dataset_id=row[1], index=row[2], kind=row[3] or "auto", name=row[4])


def group_filter(group_id: str, typical: str | None = None, *, dataset_id: str | None = None):
    """The gallery filter's clause: the images of one group, or with `typical` its quarter
    nearest the centre (`most`) or farthest from it (`least`), cut from the size and ranks
    stored when grouped. Never a join on the outer query, so `/images/count` counts each
    image once; a group a regroup replaced matches nothing.

    When `dataset_id` is known, emits an uncorrelated `Image.id IN (SELECT ...)` so SQLite
    drives from `content_group_members` (the group's own index) and probes `images` PK
    rather than scanning the whole dataset."""
    quarter = (ContentGroup.size + 3) // 4  # ceil(size / 4), at least 1
    if dataset_id is not None:
        q = (
            select(ContentGroupMember.image_id)
            .join(ContentGroup, ContentGroup.id == ContentGroupMember.group_id)
            .join(ContentGrouping, ContentGrouping.id == ContentGroup.grouping_id)
            .where(ContentGroupMember.group_id == group_id, ContentGrouping.dataset_id == dataset_id)
        )
        if typical == "most":
            q = q.where(ContentGroupMember.rank < quarter)
        elif typical == "least":
            q = q.where(ContentGroupMember.rank >= ContentGroup.size - quarter)
        return Image.id.in_(q)

    q = (
        select(ContentGroupMember.image_id)
        .join(ContentGroup, ContentGroup.id == ContentGroupMember.group_id)
        .join(ContentGrouping, ContentGrouping.id == ContentGroup.grouping_id)
        .where(ContentGroupMember.group_id == group_id, ContentGroupMember.image_id == Image.id,
               # Tied to the image's dataset, as every read is: an image moved to another
               # dataset since keeps its member row, but not its place in the group.
               ContentGrouping.dataset_id == Image.dataset_id)
    )
    if typical == "most":
        q = q.where(ContentGroupMember.rank < quarter)
    elif typical == "least":
        q = q.where(ContentGroupMember.rank >= ContentGroup.size - quarter)
    return q.exists()


def rank_subquery(group_id: str):
    """Correlated scalar subquery returning this image's 0-based `rank` in `group_id`
    (0 = most typical, or clearest Other). Probed via the `(group_id, image_id)` primary
    key so `_apply_image_ordering` can order by group rank without changing the FROM clause
    or duplicating rows."""
    return (
        select(ContentGroupMember.rank)
        .where(ContentGroupMember.group_id == group_id, ContentGroupMember.image_id == Image.id)
        .scalar_subquery()
    )


# ── Read-only visual search (Decision 24, Stage 3) ────────────────────────────


@dataclass(frozen=True)
class VisualSearchResult:
    total_candidates: int
    with_vector: int
    strictness: str
    matches: list[tuple[str, float]]       # (image_id, z_score), descending
    skipped_example_ids: list[str]         # resolved IDs lacking valid CLIP vectors
    error: str | None = None


def _compute_visual_search(
    ids: list[str],
    blobs: list[bytes],
    spec: dict,
    phrase_vecs: dict[str, np.ndarray],
    example_vecs: dict[str, np.ndarray],
    strictness: str,
) -> dict:
    x = _decode_blobs(blobs)
    return content_grouping.group_custom(
        ids, x, [spec], phrase_vecs, strictness,
        independent=True,
        example_vecs=example_vecs or None,
    )


async def _read_filtered_vectors(db: AsyncSession, filter_params) -> tuple[list[str], list[bytes], int]:
    """Stream `(id, clip_embedding)` for a filtered candidate subset without pinning
    `STATS_SCAN_INDEX` (the filter may join Dataset or use a selective index)."""
    from backend.services.image_filters import _apply_image_filters

    q = _apply_image_filters(select(Image.id, Image.clip_embedding), filter_params)
    stream = await db.stream(q.execution_options(yield_per=PAGE_SIZE))
    rows: list[tuple[str, bytes]] = []
    total = 0
    try:
        async for partition in stream.partitions(PAGE_SIZE):
            for img_id, blob in partition:
                total += 1
                if _is_finite_blob(blob):
                    rows.append((img_id, blob))
    finally:
        await stream.close()
    rows.sort(key=lambda r: r[0])
    ids = [r[0] for r in rows]
    blobs = [r[1] for r in rows]
    return ids, blobs, total


async def search_visual(
    db: AsyncSession,
    dataset_id: str,
    *,
    phrases: list[str],
    exclude_phrases: list[str],
    example_image_ids: list[str],
    strictness: str = "balanced",
    filter_params=None,
    on_cpu: bool = False,
) -> VisualSearchResult:
    """Read-only in-memory CLIP visual search over stored vectors (`independent=True`,
    single query group). Never acquires `_locks` or writes to `content_custom_configs`
    or `content_groupings`.

    Returns a `VisualSearchResult` with `error` set for user-facing failure cases (0
    vectors, missing CLIP for phrase queries, or no valid example vectors with no phrases)
    rather than raising HTTP exceptions.
    """
    if filter_params is not None:
        ids, blobs, total = await _read_filtered_vectors(db, filter_params)
    else:
        ids, blobs, _, total = await _read_vectors(db, dataset_id, include_captions=False)

    if total == 0:
        return VisualSearchResult(
            total_candidates=0,
            with_vector=0,
            strictness=strictness,
            matches=[],
            skipped_example_ids=[],
            error=(
                "No images match that filter."
                if filter_params is not None
                else "This dataset has no images yet."
            ),
        )

    if len(ids) < content_grouping.MIN_CUSTOM_VECTORS:
        scope_text = "matching that filter" if filter_params is not None else "in this dataset"
        return VisualSearchResult(
            total_candidates=total,
            with_vector=0,
            strictness=strictness,
            matches=[],
            skipped_example_ids=[],
            error=(
                f"None of the {total} images {scope_text} have a stored CLIP vector yet. "
                "The Quality page's CLIP embeddings check computes them."
            ),
        )

    cand_set = set(ids)
    dedup_examples = list(dict.fromkeys(example_image_ids))
    external_ids = [eid for eid in dedup_examples if eid not in cand_set]
    example_vecs: dict[str, np.ndarray] = {}
    valid_examples: list[str] = [eid for eid in dedup_examples if eid in cand_set]
    skipped_example_ids: list[str] = []

    if external_ids:
        ext_rows = (await db.execute(
            select(Image.id, Image.dataset_id, Image.clip_embedding).where(Image.id.in_(external_ids))
        )).all()
        by_id = {r[0]: (r[1], r[2]) for r in ext_rows}
        for eid in external_ids:
            rec = by_id.get(eid)
            if rec is not None and rec[0] == dataset_id and _is_finite_blob(rec[1]):
                vec = np.frombuffer(rec[1], dtype=np.float16).astype(np.float32)
                example_vecs[eid] = vec
                valid_examples.append(eid)
            else:
                skipped_example_ids.append(eid)

    if not phrases and not valid_examples:
        return VisualSearchResult(
            total_candidates=total,
            with_vector=len(ids),
            strictness=strictness,
            matches=[],
            skipped_example_ids=skipped_example_ids,
            error=(
                "None of the provided example images have stored CLIP vectors, and no search "
                "phrases were given. Compute CLIP embeddings on Quality or provide phrases."
            ),
        )

    unique_phrases = list(dict.fromkeys([*phrases, *exclude_phrases]))
    phrase_vecs: dict[str, np.ndarray] = {}
    if unique_phrases:
        if not look_for_service.clip_available():
            return VisualSearchResult(
                total_candidates=total,
                with_vector=len(ids),
                strictness=strictness,
                matches=[],
                skipped_example_ids=skipped_example_ids,
                error=(
                    "CLIP text encoding requires PyTorch and open_clip, which are not installed "
                    "on this server. Example-image-only searches still work without CLIP."
                ),
            )
        try:
            encoded = await clip_text.encode_texts(unique_phrases, on_cpu=on_cpu)
        except Exception as exc:  # noqa: BLE001 — logged locally, never leak raw paths to LLM
            logger.warning("Visual search: failed to encode CLIP phrases", exc_info=True)
            return VisualSearchResult(
                total_candidates=total,
                with_vector=len(ids),
                strictness=strictness,
                matches=[],
                skipped_example_ids=skipped_example_ids,
                error=f"Failed to encode CLIP search phrases ({type(exc).__name__}); see the Crucible log.",
            )
        phrase_vecs = {p: encoded[i] for i, p in enumerate(unique_phrases)}

    spec = {
        "name": "Visual search",
        "phrases": list(phrases),
        "exclude_phrases": list(exclude_phrases),
        "example_image_ids": valid_examples,
    }
    grouped = await asyncio.get_running_loop().run_in_executor(
        None, _compute_visual_search, ids, blobs, spec, phrase_vecs, example_vecs, strictness,
    )
    del blobs

    matches = [(str(img_id), float(score)) for img_id, score in grouped["groups"][0]["members"]]
    return VisualSearchResult(
        total_candidates=total,
        with_vector=len(ids),
        strictness=strictness,
        matches=matches,
        skipped_example_ids=skipped_example_ids,
    )
