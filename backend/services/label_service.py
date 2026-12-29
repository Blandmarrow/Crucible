"""Non-CRUD label logic, shared by the router, the image filters, export and versioning.

CRUD stays inline in `routers/labels.py` (following `routers/providers.py`, the
closest precedent for a small global vocabulary table). What lives here is
everything with more than one call site — above all `label_filter_clause`, so the
gallery filter and the export filter cannot drift into meaning different things.
"""
from dataclasses import dataclass, field

from fastapi import HTTPException
from sqlalchemy import delete, exists, func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models.image import Image
from backend.models.label import ImageLabel, Label

# 3 bind parameters per inserted row against SQLite's 32,766 ceiling. Chunking is
# on the **row** count (images x labels), not the image count: 20,000 images x 3
# labels is 60,000 rows from a request the cap lets through.
ROWS_PER_STATEMENT = 8_000


def label_filter_clause(
    label_ids: list[str] | None,
    match: str,
    missing: bool | None,
) -> list:
    """Build the WHERE clauses for a label filter.

    **Subqueries only, never a join.** `GET /images/count` runs the shared filter
    builder over `select(func.count())` and `GET /images/` pages by the ids it
    returns, so a join to `image_labels` would count a two-label image twice and
    take two places on a page for it. `missing` uses correlated `EXISTS` on
    `ix_image_labels_image_id`, while `label_ids` uses uncorrelated
    `Image.id IN (SELECT ...)` on `ix_image_labels_label_id`.

    `match` is checked rather than falling through to "any", so a direct service
    call with a typo raises instead of quietly answering the wrong question. HTTP
    callers never reach it — `utils.validate_label_filter_params` turns the same
    mistake into a 400 in the request path.
    """
    if match not in ("any", "all"):
        raise ValueError(f"label match must be 'any' or 'all', got {match!r}")
    clauses: list = []
    any_label = exists().where(ImageLabel.image_id == Image.id)

    if missing is True:
        clauses.append(~any_label)
    elif missing is False:
        clauses.append(any_label)

    if label_ids:
        if match == "all":
            # One uncorrelated `Image.id IN (SELECT image_id FROM image_labels WHERE label_id = ?)`
            # per id: never mutates the outer FROM clause (so `/count` still counts each image
            # once), and lets SQLite drive from selective `ix_image_labels_label_id` entries
            # instead of scanning the whole dataset.
            for lid in label_ids:
                clauses.append(
                    Image.id.in_(select(ImageLabel.image_id).where(ImageLabel.label_id == lid))
                )
        else:
            clauses.append(
                Image.id.in_(
                    select(ImageLabel.image_id).where(ImageLabel.label_id.in_(label_ids))
                )
            )
    return clauses


async def labels_by_image(db: AsyncSession, image_ids: list[str]) -> dict[str, list[str]]:
    """`{image_id: sorted label ids}` for the given images, in one query.

    Sorted because `VersionImageState.label_ids` is diffed with `!=` — an
    unsorted list would report a reorder as a change.
    """
    if not image_ids:
        return {}
    out: dict[str, list[str]] = {}
    ids = list(image_ids)
    for start in range(0, len(ids), ROWS_PER_STATEMENT):
        chunk = ids[start:start + ROWS_PER_STATEMENT]
        rows = (await db.execute(
            select(ImageLabel.image_id, ImageLabel.label_id).where(ImageLabel.image_id.in_(chunk))
        )).all()
        for image_id, label_id in rows:
            out.setdefault(image_id, []).append(label_id)
    for v in out.values():
        v.sort()
    return out


async def live_label_ids(db: AsyncSession, candidate_ids) -> set[str]:
    """Which of `candidate_ids` still name a row in `labels`.

    There is no FK from `VersionImageState.label_ids` (it is a JSON blob on a
    snapshot, which must survive the deletion of what it names), so every restore
    path resolves through here rather than trusting the mirror.
    """
    ids = list({c for c in candidate_ids if c})
    if not ids:
        return set()
    live: set[str] = set()
    for start in range(0, len(ids), ROWS_PER_STATEMENT):
        chunk = ids[start:start + ROWS_PER_STATEMENT]
        rows = (await db.execute(select(Label.id).where(Label.id.in_(chunk)))).scalars().all()
        live.update(rows)
    return live


async def copy_labels(db: AsyncSession, id_map: dict[str, str]) -> int:
    """Attach the source images' labels to their copies. Returns the row count.

    ORM `add_all`, not a Core insert: SQLAlchemy's unit of work orders inserts by
    table dependency, so the pending `images` rows land before these join rows
    without an explicit flush. A brand-new image cannot already carry the
    assignment, so `ON CONFLICT` would buy nothing.

    Labels travel on a cross-dataset copy while **detections deliberately do
    not** — "this image is a reject" is a fact about the image, and the global
    vocabulary means the destination dataset needs no name remapping. Surprising
    enough that someone will otherwise "fix" it.
    """
    if not id_map:
        return 0
    by_source = await labels_by_image(db, list(id_map.keys()))
    rows = [
        ImageLabel(image_id=id_map[src], label_id=lid)
        for src, lids in by_source.items()
        for lid in lids
    ]
    db.add_all(rows)
    return len(rows)


async def set_labels(db: AsyncSession, wanted: dict[str, list[str]]) -> int:
    """Authoritative replace: each image in `wanted` ends up with exactly those labels.

    Replace, not merge — a restore means "the dataset looked like this", so a
    label added after the snapshot disappears, exactly as a caption edit does. It
    deletes only for image ids present in `wanted`, so `handle_extra_images="keep"`
    images keep theirs.

    Callers resolve the ids through `live_label_ids` first; this function does not
    (there is no FK to fall back on, and an unknown id would be an IntegrityError).
    """
    image_ids = list(wanted.keys())
    if not image_ids:
        return 0
    for start in range(0, len(image_ids), ROWS_PER_STATEMENT):
        chunk = image_ids[start:start + ROWS_PER_STATEMENT]
        await db.execute(delete(ImageLabel).where(ImageLabel.image_id.in_(chunk)))
    rows = [
        ImageLabel(image_id=iid, label_id=lid)
        for iid, lids in wanted.items()
        for lid in lids
    ]
    db.add_all(rows)
    return len(rows)


# --- Writers shared by `routers/labels.py` and the analyst's label actions -----------------
# The route and `analyst_actions`' `add_label`/`remove_label` call the same code, so the
# chat can never label an image in a way the gallery could not (decision 21's batch D
# amendment, ruling 3).

NAME_MAX = 64
DEFAULT_COLOR = "#6b7280"


def clean_label_name(value: str) -> str:
    name = (value or "").strip()
    if not name:
        raise HTTPException(400, "Label name cannot be blank")
    if len(name) > NAME_MAX:
        raise HTTPException(400, f"Label name cannot exceed {NAME_MAX} characters")
    return name


async def label_by_name(db: AsyncSession, name: str) -> Label | None:
    """The label with this name, matched case-insensitively as the uniqueness rule is.

    Folded in Python (`casefold`), never by SQLite's `lower()`, which folds ASCII only:
    "Überprüfen" stayed as written in SQL while Python lowered the name asked for, so the
    label never matched itself. The analyst's `add_label` then offered to create it and
    every Confirm answered 409, and `remove_label` was dropped (the final review of
    2026-12-16). The vocabulary is app-wide and small, so reading it whole costs nothing;
    `analyst_tools.resolve_filter` folds the same way."""
    wanted = name.strip().casefold()
    for label in (await db.execute(select(Label).order_by(Label.sort_order, Label.id))).scalars():
        if label.name.casefold() == wanted:
            return label
    return None


async def assert_label_name_free(db: AsyncSession, name: str, exclude_id: str | None = None) -> None:
    """Case-insensitive uniqueness — SQLite's default collation is case-sensitive,
    so the column's `unique=True` alone would let "Reject" and "reject" coexist."""
    # Folded in Python, as `label_by_name` is: SQLite's `lower()` let "Über" and "über"
    # both in.
    wanted = name.casefold()
    rows = (await db.execute(select(Label.id, Label.name))).all()
    if any(other.casefold() == wanted and label_id != exclude_id for label_id, other in rows):
        raise HTTPException(409, f"A label named '{name}' already exists")


async def create_label_row(db: AsyncSession, name: str, *, color: str = DEFAULT_COLOR,
                           hotkey: str | None = None) -> Label:
    """Add a label at the end of the order and flush, without committing: the route
    commits through its `_commit_unique`, and the analyst's `add_label` commits it with
    the assignment and the action's record, all or nothing. `name` is already cleaned;
    a hotkey, when given, is checked by the caller."""
    await assert_label_name_free(db, name)
    next_order = ((await db.execute(select(func.max(Label.sort_order)))).scalar_one_or_none() or 0)
    row = Label(name=name, color=color, hotkey=hotkey, sort_order=next_order + 1)
    db.add(row)
    try:
        await db.flush()
    except IntegrityError:
        # A lost race with another create: the same 409 the pre-check gives.
        await db.rollback()
        detail = f"A label named '{name}' already exists"
        if hotkey:
            detail += f", or hotkey '{hotkey}' is already taken"
        raise HTTPException(409, detail)
    return row


async def usage_count(db: AsyncSession, label_id: str) -> int:
    """How many images carry the label, across every dataset."""
    return int(await db.scalar(select(func.count()).select_from(ImageLabel).where(ImageLabel.label_id == label_id)) or 0)


@dataclass
class AssignResult:
    images: list[str]
    added: int
    removed: int
    # With `record`: exactly which (image, label) pairs this call added and removed.
    added_pairs: list[tuple[str, str]] = field(default_factory=list)
    removed_pairs: list[tuple[str, str]] = field(default_factory=list)


async def _pairs(db: AsyncSession, image_ids: list[str], label_ids: list[str]) -> set[tuple[str, str]]:
    out: set[tuple[str, str]] = set()
    per = max(1, ROWS_PER_STATEMENT - len(label_ids))
    for start in range(0, len(image_ids), per):
        chunk = image_ids[start:start + per]
        out.update((iid, lid) for iid, lid in (await db.execute(
            select(ImageLabel.image_id, ImageLabel.label_id)
            .where(ImageLabel.image_id.in_(chunk), ImageLabel.label_id.in_(label_ids))
        )).all())
    return out


async def assign(db: AsyncSession, image_ids: list[str], add: list[str], remove: list[str], *,
                 record: bool = False) -> AssignResult:
    """Attach and/or detach labels across images: `POST /labels/assign`'s work once its
    request checks pass, shared with the analyst's label actions. Does not commit.

    Unknown label ids are a 400 (FK enforcement is on, so an unchecked one would be an
    IntegrityError and a 500). Unknown *image* ids are skipped and `images` lists what
    matched: a selection is a client-side set that can go stale. Every dataset the live
    images touch must be idle (`guard_batch_datasets`): a restore's Pass 2c is an
    authoritative replace, so an assign landing mid-restore would be lost without a word.

    `add` and `remove` are de-duped before anything else, and that is execution-critical:
    the chunk size is `ROWS_PER_STATEMENT // len(add)`, so a list repeating one id 20,000
    times would build one INSERT past the 32,766 binds a stock Windows sqlite3.dll allows.
    Idempotency comes from the `uq_image_label` constraint via `ON CONFLICT DO NOTHING`,
    not a read-then-write. `record` reads the pairs first, for a caller that must undo
    exactly what it changed."""
    from backend.routers import images as images_router

    add = list(dict.fromkeys(add))
    remove = list(dict.fromkeys(remove))
    wanted = list(dict.fromkeys([*add, *remove]))
    if wanted:
        known = set((await db.execute(select(Label.id).where(Label.id.in_(wanted)))).scalars().all())
        missing = [lid for lid in wanted if lid not in known]
        if missing:
            raise HTTPException(400, f"Unknown label ids: {missing}")

    image_ids = list(dict.fromkeys(image_ids))
    live: list[str] = []
    for start in range(0, len(image_ids), ROWS_PER_STATEMENT):
        chunk = image_ids[start:start + ROWS_PER_STATEMENT]
        live.extend((await db.execute(select(Image.id).where(Image.id.in_(chunk)))).scalars().all())
    await images_router.guard_batch_datasets(db, live)

    result = AssignResult(images=live, added=0, removed=0)
    if not live:
        return result
    before = await _pairs(db, live, wanted) if record else set()
    # Chunk on the **row** count (images x labels), not the image count.
    if remove:
        per_stmt = max(1, ROWS_PER_STATEMENT // len(remove))
        for start in range(0, len(live), per_stmt):
            chunk = live[start:start + per_stmt]
            res = await db.execute(
                delete(ImageLabel).where(ImageLabel.image_id.in_(chunk), ImageLabel.label_id.in_(remove))
            )
            result.removed += res.rowcount or 0
    if add:
        per_stmt = max(1, ROWS_PER_STATEMENT // len(add))
        for start in range(0, len(live), per_stmt):
            chunk = live[start:start + per_stmt]
            values = [{"image_id": iid, "label_id": lid} for iid in chunk for lid in add]
            res = await db.execute(
                sqlite_insert(ImageLabel).values(values)
                .on_conflict_do_nothing(index_elements=["image_id", "label_id"])
            )
            result.added += res.rowcount or 0
    if record:
        removing = set(remove)
        result.removed_pairs = sorted(p for p in before if p[1] in removing)
        result.added_pairs = [(i, lid) for i in live for lid in add if (i, lid) not in before]
    return result
