"""Content groups (M12 batch H, H2a): the dataset's images grouped by what they show, for the
Health page's Content section and the gallery's Typical filter.

- **One grouping per dataset, replaced by Regroup** (batch H's ruling 6). `regroup` reads
  every stored CLIP vector of the dataset, groups them with `content_grouping.group_by_count`
  (k by the count rule, ruling 17) on the default CPU pool, never the GPU thread nor the
  job queue (ruling 5), and swaps the old grouping for the new one in one commit.
- **Images without a vector are left out and counted** (ruling 3): nothing here embeds an
  image. Under `MIN_VECTORS` vectors there is no grouping.
- **The grouping pins its images**: `summary` reads the members still in the dataset and
  counts what changed since rather than regrouping.
- **The filter** (`group_filter`) is a correlated EXISTS tied to the image's dataset, as
  look-for's is, with the Typical quarters cut from the stored size and ranks.
- **Nothing here reaches the chat** (ruling 16): no finding, no breakdown view, and
  `ToolFilter` refuses the filter's keys.

See docs/dev/analyst/content-groups.md.
"""
import asyncio
import time

import numpy as np
from fastapi import HTTPException
from sqlalchemy import and_, case, delete, func, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import indexed_by
from backend.models import ContentGroup, ContentGroupMember, ContentGrouping, Dataset, Image
from backend.schemas.content_groups import (
    ContentChangedOut,
    ContentGroupingOut,
    ContentGroupOut,
    ContentGroupRefOut,
    ContentSummaryOut,
    ContentTermOut,
)
from backend.services import content_grouping
from backend.services.dataset_service import STATS_SCAN_INDEX

PAGE_SIZE = 2000
_INSERT_ROWS = 2000
# How many thumbnails the open row shows from each end of a group.
SHOWN = 12
TYPICAL = ("most", "least")

_HAS_VECTOR = and_(Image.clip_embedding.is_not(None),
                   func.length(Image.clip_embedding) == content_grouping.VECTOR_BYTES)

# One regroup per dataset at a time in this process; the unique index on
# `content_groupings.dataset_id` is the backstop.
_locks: dict[str, asyncio.Lock] = {}


async def _require_dataset(db: AsyncSession, dataset_id: str) -> None:
    if await db.get(Dataset, dataset_id) is None:
        raise HTTPException(status_code=404, detail="Dataset not found")


def _compute(ids: list[str], blobs: list[bytes], captions: list[str | None]) -> dict:
    """Decode, group and name: CPU-bound, run on the default pool. The vectors are decoded
    into one preallocated array, so a large dataset holds one float32 copy, not two."""
    x = np.empty((len(blobs), content_grouping.VECTOR_BYTES // 2), np.float32)
    for i, b in enumerate(blobs):
        x[i] = np.frombuffer(b, np.float16)
    return content_grouping.group_by_count(ids, x, captions)


async def _read_vectors(db: AsyncSession, dataset_id: str) -> tuple[list[str], list[bytes], list[str | None], int]:
    """The dataset's images with a usable vector, ordered by id as the H1 harness read them
    (the seeded grouping depends on the order), and the image count. One pinned streamed
    pass, sorted here: an `ORDER BY` would sort rows that carry the blobs."""
    rows: list[tuple[str, bytes, str | None]] = []
    total = 0
    result = await db.stream(indexed_by(
        select(Image.id, Image.clip_embedding, Image.caption_text).where(Image.dataset_id == dataset_id),
        Image, STATS_SCAN_INDEX,
    ))
    async for part in result.partitions(PAGE_SIZE):
        total += len(part)
        rows.extend((r.id, r.clip_embedding, r.caption_text) for r in part
                    if r.clip_embedding is not None and len(r.clip_embedding) == content_grouping.VECTOR_BYTES)
    rows.sort(key=lambda r: r[0])
    return [r[0] for r in rows], [r[1] for r in rows], [r[2] for r in rows], total


async def regroup(db: AsyncSession, dataset_id: str) -> ContentSummaryOut:
    """Group the dataset's images afresh, replacing its grouping. A 409 under
    `MIN_VECTORS` vectors, which leaves any old grouping as it was."""
    await _require_dataset(db, dataset_id)
    lock = _locks.setdefault(dataset_id, asyncio.Lock())
    async with lock:
        ids, blobs, captions, total = await _read_vectors(db, dataset_id)
        if len(ids) < content_grouping.MIN_VECTORS:
            raise HTTPException(status_code=409, detail=(
                f"Only {len(ids)} of {total} images have a CLIP vector, and grouping needs at "
                f"least {content_grouping.MIN_VECTORS}. The Quality page's CLIP embeddings "
                "check adds them."))
        started = time.perf_counter()
        grouped = await asyncio.get_running_loop().run_in_executor(None, _compute, ids, blobs, captions)
        seconds = time.perf_counter() - started
        del blobs

        # The old grouping's groups and members go with it (FK cascade).
        await db.execute(delete(ContentGrouping).where(ContentGrouping.dataset_id == dataset_id))
        grouping = ContentGrouping(dataset_id=dataset_id, k=grouped["k"], image_total=total,
                                   vector_count=len(ids), seconds=round(seconds, 3))
        db.add(grouping)
        await db.flush()
        for g in grouped["groups"]:
            group = ContentGroup(grouping_id=grouping.id, index=g["index"], size=g["size"],
                                 name=g["name"], category=g["category"], terms=g["terms"])
            db.add(group)
            await db.flush()
            members = g["members"]
            for start in range(0, len(members), _INSERT_ROWS):
                await db.execute(insert(ContentGroupMember), [
                    {"group_id": group.id, "image_id": image_id, "cosine": cos, "rank": start + n}
                    for n, (image_id, cos) in enumerate(members[start:start + _INSERT_ROWS])
                ])
        await db.commit()
    return await summary(db, dataset_id)


async def _ends(db: AsyncSession, group_id: str, dataset_id: str, farthest: bool) -> list[str]:
    rank = ContentGroupMember.rank
    return list((await db.execute(
        select(ContentGroupMember.image_id)
        .join(Image, Image.id == ContentGroupMember.image_id)
        .where(ContentGroupMember.group_id == group_id, Image.dataset_id == dataset_id)
        .order_by(rank.desc() if farthest else rank).limit(SHOWN)
    )).scalars().all())


async def summary(db: AsyncSession, dataset_id: str) -> ContentSummaryOut:
    """The Content section's whole state: coverage, the grouping and what changed since,
    and each group with its live size and the images at both of its ends."""
    await _require_dataset(db, dataset_id)
    total, with_vector = (await db.execute(indexed_by(
        select(func.count(Image.id), func.coalesce(func.sum(case((_HAS_VECTOR, 1), else_=0)), 0))
        .where(Image.dataset_id == dataset_id),
        Image, STATS_SCAN_INDEX,
    ))).one()
    out = ContentSummaryOut(dataset_id=dataset_id, image_total=total, with_vector=with_vector,
                            min_vectors=content_grouping.MIN_VECTORS, grouping=None,
                            changed=None, groups=[])
    grouping = (await db.execute(
        select(ContentGrouping).where(ContentGrouping.dataset_id == dataset_id)
    )).scalar_one_or_none()
    if grouping is None:
        return out

    groups = (await db.execute(
        select(ContentGroup).where(ContentGroup.grouping_id == grouping.id).order_by(ContentGroup.index)
    )).scalars().all()
    group_ids = select(ContentGroup.id).where(ContentGroup.grouping_id == grouping.id)
    # Driven from the members, each probing `images` by its key: a join from `images`
    # plans as a walk over the dataset by an unpinned index, the read the Stats scans
    # pin away (decision 15).
    in_dataset = select(Image.id).where(Image.id == ContentGroupMember.image_id,
                                        Image.dataset_id == dataset_id)
    counted = (await db.execute(
        select(ContentGroupMember.group_id,
               func.sum(case((in_dataset.exists(), 1), else_=0)),
               func.sum(case((in_dataset.where(_HAS_VECTOR).exists(), 1), else_=0)))
        .where(ContentGroupMember.group_id.in_(group_ids))
        .group_by(ContentGroupMember.group_id)
    )).all()
    live_sizes = {gid: int(live or 0) for gid, live, _ in counted}
    cleared = sum(int(live or 0) - int(vec or 0) for _, live, vec in counted)
    added = (await db.execute(indexed_by(
        select(func.count(Image.id)).where(
            Image.dataset_id == dataset_id, _HAS_VECTOR,
            ~select(ContentGroupMember.image_id)
            .where(ContentGroupMember.image_id == Image.id, ContentGroupMember.group_id.in_(group_ids))
            .exists(),
        ),
        Image, STATS_SCAN_INDEX,
    ))).scalar_one()
    stored = sum(g.size for g in groups)
    live_total = sum(live_sizes.values())

    out.grouping = ContentGroupingOut.model_validate(grouping, from_attributes=True)
    out.changed = ContentChangedOut(added=added, removed=stored - live_total, cleared=cleared)
    for g in groups:
        n = live_sizes.get(g.id, 0)
        out.groups.append(ContentGroupOut(
            id=g.id, index=g.index, name=g.name, category=g.category,
            terms=[ContentTermOut(**t) for t in g.terms or []],
            size=g.size, live_size=n, share=round(n / live_total, 4) if live_total else 0.0,
            most_typical=await _ends(db, g.id, dataset_id, farthest=False),
            least_typical=await _ends(db, g.id, dataset_id, farthest=True),
        ))
    return out


async def get_group(db: AsyncSession, group_id: str) -> ContentGroupRefOut:
    row = (await db.execute(
        select(ContentGroup.id, ContentGrouping.dataset_id, ContentGroup.index, ContentGroup.name)
        .join(ContentGrouping, ContentGrouping.id == ContentGroup.grouping_id)
        .where(ContentGroup.id == group_id)
    )).one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="This content group was replaced by a regroup.")
    return ContentGroupRefOut(id=row[0], dataset_id=row[1], index=row[2], name=row[3])


def group_filter(group_id: str, typical: str | None = None):
    """The gallery filter's clause: the images of one group, or with `typical` its quarter
    nearest the centre (`most`) or farthest from it (`least`), cut from the size and ranks
    stored when grouped. A correlated EXISTS, never a join, so `/images/count` counts each
    image once; a group a regroup replaced matches nothing."""
    q = (
        select(ContentGroupMember.image_id)
        .join(ContentGroup, ContentGroup.id == ContentGroupMember.group_id)
        .join(ContentGrouping, ContentGrouping.id == ContentGroup.grouping_id)
        .where(ContentGroupMember.group_id == group_id, ContentGroupMember.image_id == Image.id,
               # Tied to the image's dataset, as every read is: an image moved to another
               # dataset since keeps its member row, but not its place in the group.
               ContentGrouping.dataset_id == Image.dataset_id)
    )
    quarter = (ContentGroup.size + 3) // 4  # ceil(size / 4), at least 1
    if typical == "most":
        q = q.where(ContentGroupMember.rank < quarter)
    elif typical == "least":
        q = q.where(ContentGroupMember.rank >= ContentGroup.size - quarter)
    return q.exists()
