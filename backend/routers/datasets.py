from collections import defaultdict
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query
from backend.utils import InsufficientDiskSpaceError, normalize_subfolder, require_free_space
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.config import settings
from backend.database import get_db
from backend.licenses import PROVENANCE_FIELDS
from backend.models import BackgroundJob, Dataset, Image
from backend.schemas.dataset import CaptionImportRequest, DatasetCreate, DatasetDuplicateRequest, DatasetImportWithOptions, DatasetOut, DatasetRescanRequest, DatasetStats, DatasetUpdate, LicenseUsage, SubfolderCreate, SubfolderInfo, SubfolderRepath, SubfolderRepathResult, TagCooccurrence
from backend.services import chat_runner
from backend.services.dataset_busy import ensure_not_busy
from backend.services.dataset_service import (
    create_dataset,
    declare_subfolder,
    delete_subfolder,
    duplicate_dataset,
    get_dataset_stats,
    get_licenses_in_use,
    get_score_values,
    get_tag_cooccurrence,
    import_captions_from_folder,
    import_images_from_folder,
    list_subfolders,
    refresh_stats,
    remove_dataset_dir,
    rename_dataset,
    repath_subfolder,
    rescan_dataset,
)
from backend.workers.job_queue import job_queue

router = APIRouter(prefix="/datasets", tags=["datasets"])


def _apply_goal_fields(ds: Dataset, body: DatasetUpdate) -> None:
    """Apply the analyst's goal fields from a PATCH body.

    `goal`: None leaves it alone, "" clears it. `target_resolution` and
    `caption_token_limit` are read through `model_fields_set`, since None has to mean
    "clear" when it was sent and "leave it" when it was not.
    """
    if body.goal is not None:
        # Stripped, so a goal of spaces is stored as none rather than as a goal the
        # health report then calls missing.
        ds.goal = body.goal.strip()
    if "target_resolution" in body.model_fields_set:
        ds.target_resolution = body.target_resolution
    if "caption_token_limit" in body.model_fields_set:
        ds.caption_token_limit = body.caption_token_limit


def _apply_provenance_defaults(ds: Dataset, body: DatasetUpdate) -> None:
    """Apply the dataset-level provenance defaults from a PATCH body.

    None leaves a field alone; "" clears it. Editing these retroactively changes
    every image that has not overridden the field — that is the intended
    inheritance behaviour, not a bug.
    """
    # `license` arrives normalized + length-checked by the schema validator.
    for field in PROVENANCE_FIELDS:
        value = getattr(body, field)
        if value is not None:
            setattr(ds, field, value)


@router.get("/", response_model=list[DatasetOut])
async def list_datasets(
    skip: int = Query(0, ge=0),
    limit: int = Query(0, ge=0, description="Maximum number of datasets to return; 0 means no limit"),
    db: AsyncSession = Depends(get_db),
):
    q = select(Dataset).order_by(Dataset.created_at.desc())
    if limit > 0:
        q = q.offset(skip).limit(limit)
    result = await db.execute(q)
    datasets = result.scalars().all()

    previews: defaultdict[str, list[str]] = defaultdict(list)
    if datasets:
        ds_ids = [ds.id for ds in datasets]
        # Window function: rank images within each dataset by created_at and keep only
        # the first 8 per dataset, so cost is O(datasets) instead of O(total library).
        rn = func.row_number().over(
            partition_by=Image.dataset_id, order_by=Image.created_at
        ).label("rn")
        ranked = (
            select(Image.dataset_id, Image.id, rn)
            .where(Image.dataset_id.in_(ds_ids))
            .subquery()
        )
        rows = (await db.execute(
            select(ranked.c.dataset_id, ranked.c.id)
            .where(ranked.c.rn <= 8)
            .order_by(ranked.c.dataset_id, ranked.c.rn)
        )).all()
        for row in rows:
            previews[row[0]].append(row[1])

    return [
        DatasetOut(
            id=ds.id,
            name=ds.name,
            description=ds.description,
            category=ds.category,
            folder_path=ds.folder_path,
            created_at=ds.created_at,
            updated_at=ds.updated_at,
            image_count=ds.image_count,
            captioned_count=ds.captioned_count,
            total_size_bytes=ds.total_size_bytes,
            # Counted apart from image_count/total_size_bytes, and listed here
            # explicitly because this response is hand-built field by field: both
            # video columns default to 0 on DatasetOut, so omitting them reported
            # every dataset as video-free rather than failing.
            video_count=ds.video_count,
            video_size_bytes=ds.video_size_bytes,
            preview_image_ids=previews[ds.id],
            current_branch_id=ds.current_branch_id,
            source_name=ds.source_name,
            source_url=ds.source_url,
            license=ds.license,
            attribution=ds.attribution,
            goal=ds.goal,
            target_resolution=ds.target_resolution,
            caption_token_limit=ds.caption_token_limit,
            health_summary=ds.health_summary,
        )
        for ds in datasets
    ]


@router.post("/", response_model=DatasetOut, status_code=201)
async def create(body: DatasetCreate, db: AsyncSession = Depends(get_db)):
    existing = await db.execute(select(Dataset).where(Dataset.name == body.name))
    if existing.scalar():
        raise HTTPException(400, f"Dataset '{body.name}' already exists")
    # Provenance goes in with the row, not in a second commit — see create_dataset.
    return await create_dataset(
        db, body.name, body.description, body.category,
        provenance={
            "source_name": body.source_name,
            "source_url": body.source_url,
            "license": body.license,  # already normalized by the schema validator
            "attribution": body.attribution,
        },
        goal=body.goal.strip(),
        target_resolution=body.target_resolution,
        caption_token_limit=body.caption_token_limit,
    )


@router.get("/{dataset_id}", response_model=DatasetOut)
async def get_dataset(dataset_id: str, db: AsyncSession = Depends(get_db)):
    ds = await db.get(Dataset, dataset_id)
    if not ds:
        raise HTTPException(404, "Dataset not found")
    return ds


@router.patch("/{dataset_id}", response_model=DatasetOut)
async def update_dataset(dataset_id: str, body: DatasetUpdate, db: AsyncSession = Depends(get_db)):
    ds = await db.get(Dataset, dataset_id)
    if not ds:
        raise HTTPException(404, "Dataset not found")

    if body.name is not None and body.name != ds.name:
        # A rename moves the folder and rebases every stored path under it, so it
        # must not land mid-restore (GPT-015). Category/provenance-only PATCHes
        # (DatasetsPage's bulk category edits) stay unguarded on purpose.
        ensure_not_busy(dataset_id)
        conflict = await db.execute(select(Dataset).where(Dataset.name == body.name))
        if conflict.scalar():
            raise HTTPException(400, f"Dataset '{body.name}' already exists")
        ds = await rename_dataset(db, ds, body.name, body.description)
        # Apply category, goal + provenance updates after rename (rename already committed)
        if body.category is not None:
            ds.category = body.category
        _apply_goal_fields(ds, body)
        _apply_provenance_defaults(ds, body)
        await db.commit()
        await db.refresh(ds)
        return ds

    if body.description is not None:
        ds.description = body.description
    if body.category is not None:
        ds.category = body.category
    _apply_goal_fields(ds, body)
    _apply_provenance_defaults(ds, body)
    await db.commit()
    await db.refresh(ds)
    return ds


@router.delete("/{dataset_id}", status_code=204)
async def delete_dataset(dataset_id: str, db: AsyncSession = Depends(get_db)):
    ds = await db.get(Dataset, dataset_id)
    if not ds:
        raise HTTPException(404, "Dataset not found")
    # Deleting a dataset under a running versioning job would pull its rows and
    # folder out from under the job (GPT-015).
    ensure_not_busy(dataset_id)
    # An analyst reply still streaming would write to chat rows the cascade removes.
    from backend.services import analyst_plan_service

    async with chat_runner.deleting(dataset_id=dataset_id):
        # Again: stopping a reply can wait on a send that is still starting, and a
        # versioning job may have taken the dataset meanwhile.
        ensure_not_busy(dataset_id)
        plan_cleanup = await analyst_plan_service.collect_dataset_plan_cleanup(db, dataset_id)
        folder = Path(ds.folder_path)
        await db.delete(ds)
        await db.commit()
        analyst_plan_service.finish_plan_cleanup(plan_cleanup)
    remove_dataset_dir(folder)


@router.post("/{dataset_id}/duplicate")
async def duplicate_dataset_endpoint(
    dataset_id: str, body: DatasetDuplicateRequest, db: AsyncSession = Depends(get_db)
):
    ds = await db.get(Dataset, dataset_id)
    if not ds:
        raise HTTPException(404, "Dataset not found")
    conflict = await db.execute(select(Dataset).where(Dataset.name == body.new_name))
    if conflict.scalar():
        raise HTTPException(400, f"Dataset '{body.new_name}' already exists")

    if body.source_version_id is not None:
        from backend.models.versioning import DatasetVersion, VersionImageState
        ver = await db.get(DatasetVersion, body.source_version_id)
        if not ver or ver.dataset_id != dataset_id:
            raise HTTPException(404, "Snapshot not found for this dataset")
        if body.include_videos:
            # A version snapshots images only, so there is no historical video
            # state to duplicate — carrying the live ones would pair a
            # historical image set with present-day sources.
            raise HTTPException(400, "Snapshots do not capture videos; duplicate the current state to include them")
        total = ver.image_count
        needed = (await db.execute(
            select(func.sum(VersionImageState.file_size_bytes)).where(
                VersionImageState.version_id == body.source_version_id,
                VersionImageState.is_present.is_(True),
            )
        )).scalar() or 0
    else:
        total = ds.image_count
        # Maintained by refresh_stats, so this costs no traversal. Videos are
        # counted apart, hence the explicit add — and this is also the first
        # preflight duplicate has ever had, which is why it covers the image
        # bytes whether or not the toggle is on.
        needed = ds.total_size_bytes + (ds.video_size_bytes if body.include_videos else 0)

    # Request-path, so a full disk answers before a dataset row or a job id
    # exists — the handler enqueues and returns, and an HTTPException raised in
    # the job coroutine would fail the job instead of reaching the client.
    try:
        require_free_space(settings.datasets_dir, needed)
    except InsufficientDiskSpaceError as e:
        raise HTTPException(status_code=507, detail=str(e))

    total_items = total + (ds.video_count if body.include_videos else 0)

    job = BackgroundJob(
        job_type="duplicate",
        label=f"Duplicate - {body.new_name}",
        dataset_id=dataset_id,
        total_items=total_items,
        config=body.model_dump(),
    )
    db.add(job)
    await db.commit()

    async def _run(job_id: str) -> None:
        from backend.database import AsyncSessionLocal
        async with AsyncSessionLocal() as session:
            src = await session.get(Dataset, dataset_id)
            if src is None:
                return  # dataset deleted after job was enqueued
            summary = await duplicate_dataset(
                session, src, body.new_name, job_id,
                source_version_id=body.source_version_id,
                include_videos=body.include_videos,
            )
            job_row = await session.get(BackgroundJob, job_id)
            if job_row:
                job_row.result_data = summary
                await session.commit()

    await job_queue.enqueue(job, _run)
    return {"job_id": job.id}


@router.post("/{dataset_id}/import")
async def import_folder(dataset_id: str, body: DatasetImportWithOptions, db: AsyncSession = Depends(get_db)):
    ds = await db.get(Dataset, dataset_id)
    if not ds:
        raise HTTPException(404, "Dataset not found")

    # Normalized before the job row records it, so a `..` is a 400 here rather than
    # a failed job, and the folder the images land in is the one the gallery lists.
    body.subfolder = normalize_subfolder(body.subfolder)

    from pathlib import Path as _Path
    job = BackgroundJob(
        job_type="import",
        label=f"Import - {_Path(body.folder_path).name}",
        dataset_id=dataset_id,
        total_items=0,
        config=body.model_dump(),
    )
    db.add(job)
    await db.commit()

    async def _run(job_id: str) -> None:
        from backend.database import AsyncSessionLocal
        async with AsyncSessionLocal() as session:
            ds2 = await session.get(Dataset, dataset_id)
            summary = await import_images_from_folder(
                session, ds2, body.folder_path,
                job_id=job_id,
                subfolder=body.subfolder,
                preserve_structure=body.preserve_structure,
                import_captions=body.import_captions,
                include_videos=body.include_videos,
                provenance={
                    "source_name": body.source_name,
                    "source_url": body.source_url,
                    "license": body.license,  # normalized by the schema validator
                    "attribution": body.attribution,
                },
            )
            job_row = await session.get(BackgroundJob, job_id)
            if job_row:
                job_row.result_data = summary
                await session.commit()

    await job_queue.enqueue(job, _run)
    return {"job_id": job.id}


@router.post("/{dataset_id}/rescan")
async def rescan_folder(dataset_id: str, body: DatasetRescanRequest, db: AsyncSession = Depends(get_db)):
    ds = await db.get(Dataset, dataset_id)
    if not ds:
        raise HTTPException(404, "Dataset not found")

    # Dedupe: a rescan for this dataset already waiting or running covers this
    # request too (auto-rescan-on-open can fire on every gallery mount while a
    # long job holds the serial queue — without this, duplicates pile up).
    existing = (await db.execute(
        select(BackgroundJob.id)
        .where(
            BackgroundJob.job_type == "rescan",
            BackgroundJob.dataset_id == dataset_id,
            BackgroundJob.status.in_(("pending", "running")),
        )
        .limit(1)
    )).scalar_one_or_none()
    if existing:
        return {"job_id": existing}

    job = BackgroundJob(
        job_type="rescan",
        label=f"Rescan - {ds.name}",
        dataset_id=dataset_id,
        total_items=0,
        config=body.model_dump(),
    )
    db.add(job)
    await db.commit()

    async def _run(job_id: str) -> None:
        from backend.database import AsyncSessionLocal
        async with AsyncSessionLocal() as session:
            ds2 = await session.get(Dataset, dataset_id)
            summary = await rescan_dataset(
                session, ds2, job_id=job_id, import_captions=body.import_captions,
            )
            job_row = await session.get(BackgroundJob, job_id)
            if job_row:
                job_row.result_data = summary
                await session.commit()

    await job_queue.enqueue(job, _run)
    return {"job_id": job.id}


@router.post("/{dataset_id}/import-captions")
async def import_captions(dataset_id: str, body: CaptionImportRequest, db: AsyncSession = Depends(get_db)):
    ds = await db.get(Dataset, dataset_id)
    if not ds:
        raise HTTPException(404, "Dataset not found")

    job = BackgroundJob(
        job_type="import_captions",
        label=f"Import captions - {Path(body.folder_path).name}",
        dataset_id=dataset_id,
        total_items=0,
        config=body.model_dump(),
    )
    db.add(job)
    await db.commit()

    async def _run(job_id: str) -> None:
        from backend.database import AsyncSessionLocal
        async with AsyncSessionLocal() as session:
            ds2 = await session.get(Dataset, dataset_id)
            summary = await import_captions_from_folder(
                session, ds2, body.folder_path, job_id=job_id,
            )
            job_row = await session.get(BackgroundJob, job_id)
            if job_row:
                job_row.result_data = summary
                await session.commit()

    await job_queue.enqueue(job, _run)
    return {"job_id": job.id}


@router.get("/{dataset_id}/subfolders", response_model=list[SubfolderInfo])
async def get_subfolders(dataset_id: str, db: AsyncSession = Depends(get_db)):
    ds = await db.get(Dataset, dataset_id)
    if not ds:
        raise HTTPException(404, "Dataset not found")
    return await list_subfolders(db, dataset_id)


@router.post("/{dataset_id}/subfolders", response_model=SubfolderInfo, status_code=201)
async def create_subfolder(dataset_id: str, body: SubfolderCreate, db: AsyncSession = Depends(get_db)):
    ds = await db.get(Dataset, dataset_id)
    if not ds:
        raise HTTPException(404, "Dataset not found")
    path = normalize_subfolder(body.path)
    if not path:
        raise HTTPException(400, "Subfolder path must not be empty")
    await declare_subfolder(db, dataset_id, path)
    return {"path": path, "image_count": 0}


@router.patch("/{dataset_id}/subfolders", response_model=SubfolderRepathResult)
async def repath_subfolder_endpoint(
    dataset_id: str, body: SubfolderRepath, db: AsyncSession = Depends(get_db)
):
    """Rename or re-nest a subfolder, carrying its whole subtree with it.

    One endpoint for both: gallery subfolders are virtual, so `a/b` -> `a/c` (rename)
    and `a` -> `b/a` (move) are the same prefix rewrite over `Image.subfolder` and
    `Dataset.declared_subfolders`. Nothing on disk moves and no file is renamed.

    `new_path` is a **whole path**. Moving a folder to the top level is
    `new_path = "<basename>"`, *not* `""` — `""` is the root pseudo-folder, which
    holds images but cannot itself be renamed or re-nested.
    """
    ds = await db.get(Dataset, dataset_id)
    if not ds:
        raise HTTPException(404, "Dataset not found")
    # VersionImageState.subfolder means a snapshot restore rewrites this exact column.
    ensure_not_busy(dataset_id)

    # Normalize before any semantic check, so a '..' segment never reaches a comparison.
    src = normalize_subfolder(body.path)
    dst = normalize_subfolder(body.new_path)
    if not src:
        raise HTTPException(400, "Subfolder path must not be empty")
    if not dst:
        raise HTTPException(400, "New subfolder path must not be empty")
    if dst == src:
        raise HTTPException(400, "New path is the same as the current path")
    if dst.startswith(src + "/"):
        raise HTTPException(400, "Cannot move a subfolder into itself")

    # Existence and collision share one query — and it is the merged
    # image-derived + declared set, so a declared-but-empty folder counts.
    existing = {s["path"] for s in await list_subfolders(db, dataset_id)}
    if src not in existing:
        raise HTTPException(404, f"Subfolder not found: {src}")
    if dst in existing:
        raise HTTPException(409, f'A subfolder named "{dst}" already exists')

    updated = await repath_subfolder(db, dataset_id, src, dst)
    return {"path": dst, "previous_path": src, "images_updated": updated}


@router.delete("/{dataset_id}/subfolders")
async def remove_subfolder(
    dataset_id: str,
    path: str = Query(...),
    db: AsyncSession = Depends(get_db),
):
    ds = await db.get(Dataset, dataset_id)
    if not ds:
        raise HTTPException(404, "Dataset not found")
    # Rewrites Image.subfolder, which a snapshot restore also writes — the same
    # reason repath_subfolder_endpoint guards.
    ensure_not_busy(dataset_id)
    # Normalized like rename and move, so a padded or slash-wrapped path names the
    # folder the gallery lists (decision 12).
    path = normalize_subfolder(path)
    if not path:
        raise HTTPException(400, "Subfolder path is required")
    moved = await delete_subfolder(db, dataset_id, path)
    return {"deleted": path, "images_moved_to_root": moved}


@router.post("/{dataset_id}/refresh-stats", status_code=204)
async def do_refresh_stats(dataset_id: str, db: AsyncSession = Depends(get_db)):
    ds = await db.get(Dataset, dataset_id)
    if not ds:
        raise HTTPException(404, "Dataset not found")
    await refresh_stats(db, dataset_id)


@router.get("/{dataset_id}/stats", response_model=DatasetStats)
async def get_stats(dataset_id: str, subfolder: str | None = Query(None), db: AsyncSession = Depends(get_db)):
    stats = await get_dataset_stats(db, dataset_id, subfolder=subfolder)
    if not stats:
        raise HTTPException(404, "Dataset not found")
    return stats


@router.get("/{dataset_id}/licenses-in-use", response_model=list[LicenseUsage])
async def licenses_in_use(dataset_id: str, db: AsyncSession = Depends(get_db)):
    """The dataset's distinct effective licenses — what the license pickers offer.

    A free-text `other:` license is data, not vocabulary, so a dropdown can only
    offer one by asking for it. See `get_licenses_in_use`.
    """
    ds = await db.get(Dataset, dataset_id)
    if not ds:
        raise HTTPException(404, "Dataset not found")
    return await get_licenses_in_use(db, dataset_id)


@router.get("/{dataset_id}/score-values")
async def get_score_values_endpoint(dataset_id: str, subfolder: str | None = Query(None), db: AsyncSession = Depends(get_db)):
    ds = await db.get(Dataset, dataset_id)
    if not ds:
        raise HTTPException(404, "Dataset not found")
    return await get_score_values(db, dataset_id, subfolder=subfolder)


@router.get("/{dataset_id}/tag-cooccurrence", response_model=TagCooccurrence)
async def tag_cooccurrence(dataset_id: str, limit: int = 15, subfolder: str | None = Query(None), db: AsyncSession = Depends(get_db)):
    ds = await db.get(Dataset, dataset_id)
    if not ds:
        raise HTTPException(404, "Dataset not found")
    return await get_tag_cooccurrence(db, dataset_id, limit, subfolder=subfolder)
