"""Dataset overview, snapshot, finding, tag, source, and breakdown tools."""
from typing import Literal

from pydantic import Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import licenses
from backend.models import Dataset, Image
from backend.models.versioning import DatasetBranch, DatasetVersion
from backend.schemas.health import FilterSpec
from backend.services import analyst_refs, health_service, version_service
from backend.services.analyst_breakdown import VIEWS as _VIEWS
from backend.services.analyst_context import (
    ContextItem,
    base_name,
    finding_line,
    summary_changes,
    summary_of,
)
from backend.services.analyst_tools.contracts import (
    DIFF_EXAMPLES,
    IMAGE_NUMBER_MAX,
    SNAPSHOTS_MAX,
    SOURCES_MAX,
    TAGS_MAX,
    Outcome,
    ToolCtx,
    _Args,
    _fail,
    finding_key,
)
from backend.services.analyst_tools.filter_resolve import (
    _filter_params,
    _load_stored_filter,
)
from backend.services.dataset_service import _stats_scan, get_dataset_stats

class ListSnapshotsArgs(_Args):
    limit: int = Field(default=10, ge=1, le=SNAPSHOTS_MAX)


async def _list_snapshots(db: AsyncSession, ds: Dataset, args: ListSnapshotsArgs, ctx: ToolCtx) -> Outcome:
    branches = (await db.execute(
        select(DatasetBranch).where(DatasetBranch.dataset_id == ds.id)
        .order_by(DatasetBranch.created_at, DatasetBranch.id)
    )).scalars().all()
    branch_by_id = {b.id: b for b in branches}
    head_ids = {b.head_version_id for b in branches if b.head_version_id}
    active_branch = branch_by_id.get(ds.current_branch_id) if ds.current_branch_id else None

    total = int(await db.scalar(
        select(func.count(DatasetVersion.id)).where(DatasetVersion.dataset_id == ds.id)) or 0)
    if not total:
        items = [ContextItem("numbers", "No snapshots yet.", own=True)]
        if branches:
            items.append(ContextItem(
                "numbers", f"{len(branches)} branch{'es' if len(branches) != 1 else ''}:", own=True))
            if active_branch is not None:
                items.append(ContextItem("identity", active_branch.name, prefix="Active branch: "))
            for b in branches:
                b_facts = ["active"] if (active_branch is not None and b.id == active_branch.id) else []
                b_facts.append("no snapshots yet")
                items.append(ContextItem(
                    "numbers", " · ".join(b_facts), own=True,
                    label=b.name, label_category="identity", prefix="Branch: ",
                ))
        return Outcome(items)

    rows = (await db.execute(
        select(DatasetVersion).where(DatasetVersion.dataset_id == ds.id)
        .order_by(DatasetVersion.created_at.desc(), DatasetVersion.id).limit(args.limit)
    )).scalars().all()
    _head, head_id = await health_service._baseline(db, ds)
    across = f" across {len(branches)} branch{'es' if len(branches) != 1 else ''}" if branches else ""
    items = [ContextItem("numbers", f"{total} snapshots in all{across}; the newest {len(rows)}, newest first.",
                         own=True)]
    if active_branch is not None:
        items.append(ContextItem("identity", active_branch.name, prefix="Active branch: "))
    for b in branches:
        b_facts = []
        if active_branch is not None and b.id == active_branch.id:
            b_facts.append("active")
        b_facts.append(f"head {b.head_version_id}" if b.head_version_id else "no snapshots yet")
        items.append(ContextItem(
            "numbers", " · ".join(b_facts), own=True,
            label=b.name, label_category="identity", prefix="Branch: ",
        ))
    for v in rows:
        facts = [f"id {v.id}", f"{v.created_at:%Y-%m-%d %H:%M}", f"{v.image_count} images", v.source]
        if v.is_pinned:
            facts.append("pinned")
        if v.id == head_id:
            facts.append("the latest on the current branch")
        elif v.id in head_ids:
            facts.append("branch head")
        facts.append("findings recorded" if v.findings_summary is not None else "no findings recorded")
        b_name = branch_by_id[v.branch_id].name if v.branch_id in branch_by_id else ""
        if v.name and b_name:
            snap_label = f"{v.name[:138]} [branch: {b_name[:50]}]"
        elif b_name:
            snap_label = f"branch: {b_name[:180]}"
        else:
            snap_label = v.name or ""
        items.append(ContextItem("numbers", " · ".join(facts), own=True, label=snap_label,
                                 label_category="identity"))
        if (v.description or "").strip():
            items.append(ContextItem("identity", v.description, prefix=f"description of {v.id}: "))
    return Outcome(items)


class GetFindingArgs(_Args):
    finding_id: str = Field(min_length=1, max_length=64)


async def _get_finding(db: AsyncSession, ds: Dataset, args: GetFindingArgs, ctx: ToolCtx) -> Outcome:
    f = await health_service.find(db, ds.id, finding_key(args.finding_id))
    if f is None:
        return _fail(f"No finding has the id {args.finding_id!r}. The ids are the ones in [[finding:…]].")
    items = [ContextItem("numbers", finding_line(f).removeprefix("- "), own=True)]
    if f.was is not None:
        items.append(ContextItem("numbers", f"At the latest snapshot: {f.was}.", own=True))
    if f.dismissal is not None:
        d = f.dismissal
        when = f"{d.dismissed_at:%Y-%m-%d}"
        then = f", when it counted {d.count_then}" if d.count_then is not None else ""
        items.append(ContextItem(
            "numbers", f"Dismissed on {when}{then}{' for good' if d.permanent else ''}.", own=True))
        if d.reason.strip():
            items.append(ContextItem("notes", d.reason, prefix="The user's reason for dismissing it: "))
    for entry in f.numbers.get("tags") or []:
        if isinstance(entry, dict) and entry.get("tag"):
            items.append(ContextItem("tags", str(entry["tag"]), suffix=f" ({int(entry.get('count') or 0)})"))
    for tag in f.numbers.get("examples") or []:
        if isinstance(tag, str) and tag:
            items.append(ContextItem("tags", tag, suffix=" (used once)"))
    if f.filter_spec is not None:
        items.append(ContextItem(
            "numbers", f"Its images can be sampled with sample_captions(finding_id={f.id!r}).", own=True))
    return Outcome(items)


class TagStatsArgs(_Args):
    contains: str | None = Field(default=None, min_length=1, max_length=80)
    limit: int = Field(default=30, ge=1, le=TAGS_MAX)


async def _tag_stats(db: AsyncSession, ds: Dataset, args: TagStatsArgs, ctx: ToolCtx) -> Outcome:
    summary = await health_service.caption_summary(db, ds.id)
    ranked = summary.get("ranked") or []
    items = [ContextItem("numbers", (
        f"{summary['tag_like']} tag-style captions, {summary['distinct_tags']} distinct tags, "
        f"{summary['singleton_tags']} used only once. {summary['prose']} prose captions are not counted."),
        own=True)]
    if args.contains is not None:
        needle = args.contains.casefold()
        ranked = [t for t in ranked if needle in t["tag"].casefold()]
        searched = (f"; only the {health_service.TAG_STATS_MAX} most used are searched"
                    if summary["distinct_tags"] > health_service.TAG_STATS_MAX else "")
        items.append(ContextItem("numbers", f"{len(ranked)} tags contain the text asked for{searched}.", own=True))
    if not ranked:
        return Outcome(items)
    items.append(ContextItem("numbers", f"Counts are images whose caption has the tag; the top {min(args.limit, len(ranked))}:",
                             own=True))
    items += [ContextItem("tags", t["tag"], suffix=f" ({t['count']})") for t in ranked[:args.limit]]
    return Outcome(items)


# --- compare_snapshot --------------------------------------------------------------


class CompareSnapshotArgs(_Args):
    version_id: str = Field(min_length=1, max_length=36)
    other_version_id: str | None = Field(default=None, min_length=1, max_length=36)


async def _append_diff_details(
    db: AsyncSession, ds: Dataset, diff: dict, ctx: ToolCtx, items: list[ContextItem],
) -> None:
    fields: dict[str, int] = {}
    for m in diff["modified"]:
        for col in m.get("changes") or {}:
            fields[col] = fields.get(col, 0) + 1
    if fields:
        items.append(ContextItem("numbers", "Changed, by column: " + ", ".join(
            f"{col} {n}" for col, n in sorted(fields.items(), key=lambda kv: (-kv[1], kv[0]))) + ".", own=True))
    # Sorted: the diff builds these from sets, whose order changes between runs.
    added = sorted(diff["added"], key=lambda r: r.get("filename") or "")[:DIFF_EXAMPLES]
    removed = sorted(diff["removed"], key=lambda r: r.get("filename") or "")[:DIFF_EXAMPLES]
    modified = sorted(diff["modified"], key=lambda r: r.get("filename") or "")[:DIFF_EXAMPLES]
    # Added and changed images still in the dataset get numbers; removed ones have no row.
    # Only while file names are shared: otherwise every line is withheld, and a number
    # nobody was shown would only make the next one guessable.
    ids = (
        list(dict.fromkeys(r["image_id"] for r in (*added, *modified) if r.get("image_id")))
        if ctx.privacy.get("file_names")
        else []
    )
    live = set((await db.execute(
        select(Image.id).where(Image.id.in_(ids), Image.dataset_id == ds.id))).scalars()) if ids else set()
    numbers = await analyst_refs.number_images(db, ctx.chat_id, [i for i in ids if i in live])
    for row in added:
        n = numbers.get(row.get("image_id"))
        items.append(ContextItem("file_names", base_name(row.get("filename") or ""),
                                 prefix=f"added: [[image:{n}]] " if n else "added: "))
    for row in removed:
        items.append(ContextItem("file_names", base_name(row.get("filename") or ""), prefix="removed: "))
    for row in modified:
        n = numbers.get(row.get("image_id"))
        cols = ", ".join(sorted(row.get("changes") or ()))
        items.append(ContextItem(
            "file_names",
            base_name(row.get("filename") or ""),
            prefix=f"changed: [[image:{n}]] " if n else "changed: ",
            suffix=f" ({cols})" if cols else "",
        ))


async def _compare_snapshot(db: AsyncSession, ds: Dataset, args: CompareSnapshotArgs, ctx: ToolCtx) -> Outcome:
    v = await db.get(DatasetVersion, args.version_id)
    if v is None or v.dataset_id != ds.id:
        return _fail(f"No snapshot of this dataset has the id {args.version_id!r}. Call list_snapshots for the ids.")

    if args.other_version_id is not None:
        other = await db.get(DatasetVersion, args.other_version_id)
        if other is None or other.dataset_id != ds.id:
            return _fail(
                f"No snapshot of this dataset has the id {args.other_version_id!r}. Call list_snapshots for the ids.")
        if other.id == v.id:
            return Outcome([ContextItem(
                "numbers", f"Snapshot {v.id} compared with itself: no changes.",
                own=True, label=v.name or "", label_category="identity")])
        items = [ContextItem(
            "numbers",
            f"Snapshot {v.id} ({v.created_at:%Y-%m-%d %H:%M}, {v.image_count} images) compared with "
            f"snapshot {other.id} ({other.created_at:%Y-%m-%d %H:%M}, {other.image_count} images).",
            own=True, label=v.name or "", label_category="identity")]
        if v.findings_summary is None or other.findings_summary is None:
            items.append(ContextItem(
                "numbers", "Findings were not recorded on both snapshots, so findings cannot be compared.", own=True))
        else:
            changes = summary_changes(v.findings_summary, other.findings_summary)
            items.append(ContextItem(
                "numbers",
                ("Findings between them: " + "; ".join(changes) + ".") if changes else "No finding changed between them.",
                own=True))
        diff = await version_service.diff_versions(db, ds.id, v.id, other.id)
        s = diff["summary"]
        items.append(ContextItem("numbers", (
            f"Between snapshot {v.id} and snapshot {other.id} ({other.created_at:%Y-%m-%d %H:%M}): "
            f"{s['added']} images added, {s['removed']} removed, {s['modified']} changed, {s['unchanged']} unchanged."),
            own=True, label=other.name or "", label_category="identity"))
        await _append_diff_details(db, ds, diff, ctx, items)
        return Outcome(items)

    stats = await get_dataset_stats(db, ds.id)
    now_images = int(stats.get("image_count") or 0)
    items = [ContextItem(
        "numbers", f"Snapshot {v.id} from {v.created_at:%Y-%m-%d %H:%M} had {v.image_count} images; now {now_images}.",
        own=True, label=v.name or "", label_category="identity")]
    if v.findings_summary is None:
        items.append(ContextItem("numbers", "Its findings were not recorded, so they cannot be compared.", own=True))
    else:
        report = await health_service.get_health(db, ds.id, write_back=False)
        changes = summary_changes(v.findings_summary, summary_of(report)) if report is not None else []
        items.append(ContextItem(
            "numbers", ("Findings since then: " + "; ".join(changes) + ".") if changes else "No finding changed since then.",
            own=True))

    diff = await version_service.diff_version_to_live(db, ds.id, v.id)
    s = diff["summary"]
    items.append(ContextItem("numbers", (
        f"Between snapshot {v.id} and the live dataset: "
        f"{s['added']} images added, {s['removed']} removed, {s['modified']} changed, {s['unchanged']} unchanged. "
        "Live diff compares database state (captions, scores, flags, labels, detections, edits) without re-hashing "
        "files on disk."), own=True))
    await _append_diff_details(db, ds, diff, ctx, items)
    return Outcome(items)


# --- source_stats ------------------------------------------------------------------


class SourceStatsArgs(_Args):
    limit: int = Field(default=20, ge=1, le=SOURCES_MAX)


def _source_license_stmt(dataset_id: str, subfolder: str | None, source_default: str | None,
                         license_default: str | None):
    """Images per (resolved source, resolved license) pair, in one scan: the image's own
    value, or the dataset's default where it has none. The same coalesce as the Stats
    page's license breakdown (`dataset_service._stats_license_stmt`), which agrees with
    `licenses.resolve_provenance`: NULL and "" both inherit. Built through `_stats_scan`
    for its index pin; `test_stats_plan.py` reads its plan."""
    src = func.coalesce(func.nullif(Image.source_name, ""), source_default or "", "")
    lic = func.coalesce(func.nullif(Image.license, ""), license_default or "", "")
    return _stats_scan(
        select(src.label("src"), lic.label("lic"), func.count(Image.id).label("n")), dataset_id, subfolder,
    ).group_by(src, lic)


def _ranked(counts: dict[str, int]) -> list[tuple[str, int]]:
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))


def _tail(rows: list[tuple[str, int]], limit: int, noun: str) -> list[ContextItem]:
    rest = rows[limit:]
    if not rest:
        return []
    return [ContextItem("numbers", f"{len(rest)} more {noun} covering {sum(n for _, n in rest)} images.", own=True)]


async def _source_stats(db: AsyncSession, ds: Dataset, args: SourceStatsArgs, ctx: ToolCtx) -> Outcome:
    by_source: dict[str, int] = {}
    by_license: dict[str, int] = {}
    for row in await db.execute(_source_license_stmt(ds.id, None, ds.source_name, ds.license)):
        n = int(row.n)
        # Normalized as the license editor stores them (`normalize_license`), so a legacy
        # "cc-by-4.0", "Other:x" or a blank value joins its canonical bucket.
        by_source[(row.src or "").strip()] = by_source.get((row.src or "").strip(), 0) + n
        lic = licenses.normalize_license(row.lic)
        by_license[lic] = by_license.get(lic, 0) + n
    sources, lics = _ranked(by_source), _ranked(by_license)
    total = sum(by_source.values())
    items = [ContextItem("numbers", (
        f"{total} images, {sum(1 for v, _ in sources if v)} distinct sources, "
        f"{sum(1 for v, _ in lics if v)} distinct licenses. An image with no source or license of its "
        "own takes its dataset's. Images filed under rejects/ are counted."), own=True)]
    if not total:
        return Outcome(items)

    # Crucible's own license vocabulary is sent as numbers; a custom license is text
    # someone typed or a sidecar carried, so it is a source, behind its own toggle.
    items.append(ContextItem("numbers", f"Licenses, most used first (top {min(args.limit, len(lics))}):", own=True))
    for v, n in lics[:args.limit]:
        if not v:
            items.append(ContextItem("numbers", f"No license recorded: {n} images", own=True))
        elif v in licenses.LICENSE_IDS:
            items.append(ContextItem("numbers", f"{licenses.license_label(v)} ({v}): {n} images", own=True))
        else:
            text = v.removeprefix(licenses.OTHER_PREFIX)
            items.append(ContextItem("sources", text, prefix="Custom license: ", suffix=f" ({n} images)"))
    items += _tail(lics, args.limit, "licenses")

    items.append(ContextItem("numbers", f"Sources, most used first (top {min(args.limit, len(sources))}):", own=True))
    for v, n in sources[:args.limit]:
        if not v:
            items.append(ContextItem("numbers", f"No source recorded: {n} images", own=True))
        else:
            items.append(ContextItem("sources", v, prefix="Source: ", suffix=f" ({n} images)"))
    items += _tail(sources, args.limit, "sources")
    return Outcome(items)


# --- breakdown ---------------------------------------------------------------------

BREAKDOWN_MAX = 50


class BreakdownArgs(_Args):
    # `Literal` over a tuple is the same as listing its values: one list, three uses.
    by: Literal[_VIEWS]  # type: ignore[valid-type]
    limit: int | None = Field(default=None, ge=1, le=BREAKDOWN_MAX)
    filter_number: int | None = Field(default=None, ge=1, le=IMAGE_NUMBER_MAX)


async def _breakdown(db: AsyncSession, ds: Dataset, args: BreakdownArgs, ctx: ToolCtx) -> Outcome:
    from fastapi import HTTPException

    from backend.services import analyst_breakdown

    default_limit = analyst_breakdown.DUPLICATE_GROUPS_DEFAULT if args.by == "duplicates" else 20
    limit = args.limit if args.limit is not None else default_limit
    filter_params = None
    filter_desc: str | None = None
    if args.filter_number is not None:
        stored, instead = await _load_stored_filter(db, ds.id, ctx.chat_id, args.filter_number, ctx.privacy)
        if instead is not None:
            return instead
        assert stored is not None
        spec = FilterSpec(**stored)
        filter_params, err = await _filter_params(ds, spec)
        if filter_params is None:
            return _fail(err)
        filter_desc = await analyst_refs.describe_filter_for_model(db, ctx.chat_id, ds.id, stored, ctx.privacy)
    try:
        items = await analyst_breakdown.breakdown(
            db,
            ds,
            args.by,
            limit,
            chat_id=ctx.chat_id,
            filter_number=args.filter_number,
            filter_params=filter_params,
            filter_desc=filter_desc,
            share_file_names=bool(ctx.privacy.get("file_names")),
        )
    except HTTPException as exc:
        return _fail(f"The filter was refused: {exc.detail}")
    return Outcome(items)
