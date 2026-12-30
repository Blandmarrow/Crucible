"""Read-only CPU CLIP near-duplicate grouping tool (`find_near_duplicates`)."""
from typing import Literal

from pydantic import ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import Dataset
from backend.schemas.health import FilterSpec
from backend.services import analyst_refs
from backend.services.analyst_context import ContextItem, base_name
from backend.services.analyst_tools.contracts import (
    IMAGE_NUMBER_MAX,
    Outcome,
    ToolCtx,
    _Args,
    _fail,
)
from backend.services.analyst_tools.filter_resolve import (
    _filter_params,
    _load_stored_filter,
)

NEAR_DUPES_SAMPLE_GROUPS = 5
NEAR_DUPES_SAMPLE_EXTRAS = 4
_KEEP_BY_NOTES = {
    "blur_score": "sharpest (blur_score)",
    "aesthetic_score": "highest aesthetic_score",
    "resolution": "highest resolution",
    "earliest": "earliest frame/image",
}


class FindNearDuplicatesArgs(_Args):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    filter_number: int | None = Field(default=None, ge=1, le=IMAGE_NUMBER_MAX)
    similarity_min: float = Field(default=0.96, ge=0.50, le=1.0)
    include_flagged: bool = False
    across_videos: bool = False
    keep_by: Literal["blur_score", "aesthetic_score", "resolution", "earliest"] = "blur_score"


def _near_dup_metric(m, keep_by: str) -> str:
    if keep_by == "aesthetic_score":
        return f"aesthetic {m.aesthetic_score:.2f}" if m.aesthetic_score is not None else "aesthetic n/a"
    if keep_by == "resolution":
        return f"{m.width}×{m.height}" if m.width and m.height else "size n/a"
    if keep_by == "earliest":
        if m.source_timestamp_ms is not None:
            return f"{m.source_timestamp_ms / 1000:.1f}s"
        if m.created_at is not None:
            return f"added {m.created_at:%Y-%m-%d %H:%M}"
        return "no timestamp"
    return f"blur {m.blur_score:.1f}" if m.blur_score is not None else "blur n/a"


def _missing_vector_note(count: int) -> str:
    if count == 1:
        return (
            "1 image in scope had no stored CLIP vector and was skipped; "
            "compute CLIP embeddings on Quality to cover it."
        )
    return (
        f"{count} images in scope had no stored CLIP vector and were skipped; "
        "compute CLIP embeddings on Quality to cover them."
    )


def _near_dup_keep_note(res) -> str:
    """Describe what actually decided the `keep` image across `res.groups`.

    When the requested score is missing on some or all groups, `_keep_sort_key`
    falls back (`blur_score` -> earliest; `aesthetic_score`/`resolution` ->
    `blur_score` -> earliest). Report the fallback honestly rather than claiming
    an unused score."""
    keep_by = res.keep_by
    base = _KEEP_BY_NOTES.get(keep_by, keep_by)
    groups = res.groups
    if not groups or keep_by == "earliest":
        return base

    def _has_primary(m) -> bool:
        if keep_by == "aesthetic_score":
            return m.aesthetic_score is not None
        if keep_by == "resolution":
            return bool(m.width and m.height and m.width > 0 and m.height > 0)
        return m.blur_score is not None

    missing_groups = [g for g in groups if not _has_primary(g.keep)]
    if not missing_groups:
        return base

    total = len(groups)
    missing_n = len(missing_groups)
    metric_label = (
        "aesthetic_score" if keep_by == "aesthetic_score"
        else "dimensions" if keep_by == "resolution"
        else "blur_score"
    )

    if keep_by == "blur_score":
        if missing_n == total:
            return "earliest (no blur_score stored)"
        return f"sharpest (blur_score; {missing_n} of {total} groups lacked blur_score and kept earliest)"

    fb_blur = sum(1 for g in missing_groups if g.keep.blur_score is not None)
    fb_early = missing_n - fb_blur
    if missing_n == total:
        if fb_blur == total:
            return f"sharpest (blur_score; no {metric_label} stored)"
        if fb_early == total:
            return f"earliest (no {metric_label} or blur_score stored)"
        return (
            f"sharpest/earliest ({fb_blur} by blur_score, {fb_early} by earliest; "
            f"no {metric_label} stored)"
        )
    if fb_blur and fb_early:
        fb_desc = f"{fb_blur} by blur_score, {fb_early} by earliest"
    elif fb_blur:
        fb_desc = "blur_score"
    else:
        fb_desc = "earliest"
    return f"{base} ({missing_n} of {total} groups lacked {metric_label}, fell back to {fb_desc})"


async def _find_near_duplicates(
    db: AsyncSession, ds: Dataset, args: FindNearDuplicatesArgs, ctx: ToolCtx,
) -> Outcome:
    """Read-only CPU near-duplicate search over stored CLIP image vectors (Decision 25
    Step 7). Stores all grouped members in one `ChatImageSet` (`kind="near_duplicates"`,
    `part="keep"|"extra"`) and numbers both the extras and all-members fixed sets."""
    from fastapi import HTTPException

    from backend.services import image_set_service, near_duplicate_service
    from backend.services.threshold_service import get_thresholds

    filter_params = None
    stored_scope: dict | None = None
    scope_desc = "this dataset"
    if args.filter_number is not None:
        stored, instead = await _load_stored_filter(db, ds.id, ctx.chat_id, args.filter_number, ctx.privacy)
        if instead is not None:
            return instead
        assert stored is not None
        stored_scope = stored
        spec = FilterSpec(**stored)
        filter_params, err = await _filter_params(ds, spec)
        if filter_params is None:
            return _fail(err)
        scope_desc = f"[[filter:{args.filter_number}]]"

    try:
        res = await near_duplicate_service.find_near_duplicates(
            db,
            ds.id,
            similarity_min=args.similarity_min,
            include_flagged=args.include_flagged,
            across_videos=args.across_videos,
            keep_by=args.keep_by,
            filter_params=filter_params,
        )
    except HTTPException as exc:
        return _fail(f"The filter was refused: {exc.detail}")

    if res.error:
        return _fail(res.error)

    dup_thresh = (await get_thresholds(db)).duplicate_threshold
    checked = res.total_candidates - res.skipped_flagged
    pct = round(100 * res.with_vector / checked) if checked else 0
    mode_note = "across all videos and images" if res.across_videos else "within each video (and across non-video images)"
    keep_note = _near_dup_keep_note(res)

    items: list[ContextItem] = []

    if checked == 0:
        items.append(ContextItem(
            "numbers",
            f"Found 0 near-duplicate groups over {scope_desc}: all {res.total_candidates} images in scope "
            "are already flagged as duplicates (set include_flagged=true to re-check them).",
            own=True,
        ))
        items.append(ContextItem(
            "numbers",
            f"For dataset-wide perceptual-hash duplicate flags, run Technical scoring on Quality "
            f"(current duplicate_threshold < {dup_thresh} bits).",
            own=True,
        ))
        return Outcome(items)

    if not res.groups:
        items.append(ContextItem(
            "numbers",
            f"Found 0 near-duplicate groups over {scope_desc} ({res.with_vector} of {checked} images "
            f"[{pct}%] have CLIP vectors, CLIP >= {res.similarity_min:g}, {mode_note}).",
            own=True,
        ))
        if res.skipped_flagged:
            items.append(ContextItem(
                "numbers",
                f"Skipped {res.skipped_flagged} already-flagged duplicate"
                f"{'s' if res.skipped_flagged != 1 else ''} (set include_flagged=true to include them).",
                own=True,
            ))
        if res.missing_vector:
            items.append(ContextItem("numbers", _missing_vector_note(res.missing_vector), own=True))
        floor = near_duplicate_service.SIMILARITY_MIN_FLOOR
        hints: list[str] = []
        if res.similarity_min > floor:
            suggested = max(floor, round(res.similarity_min - 0.02, 2))
            if suggested >= res.similarity_min:
                suggested = floor
            hints.append(f"lower similarity_min below {res.similarity_min:g} (e.g. {suggested:g})")
        if not res.across_videos:
            hints.append("set across_videos=true to compare across different videos")
        if not res.include_flagged and res.skipped_flagged:
            hints.append("set include_flagged=true to include already-flagged duplicates")
        no_match_text = (
            "No near-duplicate pairs met the cutoff. You can " + ", or ".join(hints) + "."
            if hints
            else "No near-duplicate pairs met the cutoff."
        )
        items.append(ContextItem("numbers", no_match_text, own=True))
        items.append(ContextItem(
            "numbers",
            f"For dataset-wide perceptual-hash duplicate flags, run Technical scoring on Quality "
            f"(current duplicate_threshold < {dup_thresh} bits).",
            own=True,
        ))
        return Outcome(items)

    privacy_cats = {"numbers"}
    if stored_scope is not None:
        privacy_cats |= await image_set_service.spec_query_privacy_categories(db, ds.id, stored_scope)

    recipe: dict = {
        "similarity_min": res.similarity_min,
        "across_videos": res.across_videos,
        "keep_by": res.keep_by,
        "include_flagged": res.include_flagged,
        "group_count": len(res.groups),
        "extra_count": res.total_extras,
    }
    if stored_scope is not None:
        recipe["scope_spec"] = stored_scope

    set_members: list[tuple[str, int | None, str | None, float | None, int]] = []
    rank = 0
    for g in res.groups:
        for m in g.members:
            set_members.append((m.image_id, g.group_index, m.part, round(m.cos_to_keep, 4), rank))
            rank += 1

    img_set = await image_set_service.create_set(
        db,
        chat_id=ctx.chat_id,
        dataset_id=ds.id,
        kind="near_duplicates",
        recipe=recipe,
        privacy_categories=sorted(privacy_cats),
        members=set_members,
    )
    extras_spec = {"image_set": img_set.id, "image_set_part": "extra"}
    all_spec = {"image_set": img_set.id}
    extras_n = await analyst_refs.number_filter(db, ctx.chat_id, extras_spec)
    all_n = await analyst_refs.number_filter(db, ctx.chat_id, all_spec)
    extras_desc = await analyst_refs.describe_filter_for_model(db, ctx.chat_id, ds.id, extras_spec, ctx.privacy)

    g_count = len(res.groups)
    items.append(ContextItem(
        "numbers",
        f"Found {g_count} near-duplicate group{'s' if g_count != 1 else ''} "
        f"({res.total_extras} extra{'s' if res.total_extras != 1 else ''}, {res.total_grouped} images in all) "
        f"over {scope_desc} ({res.with_vector} of {checked} images [{pct}%] have CLIP vectors, "
        f"CLIP >= {res.similarity_min:g}, {mode_note}, keeping {keep_note}).",
        own=True,
    ))
    items.append(ContextItem(
        "numbers",
        f"Extras: [[filter:{extras_n}]] ({res.total_extras} image{'s' if res.total_extras != 1 else ''}); "
        f"all members: [[filter:{all_n}]] ({res.total_grouped} image{'s' if res.total_grouped != 1 else ''}).",
        own=True,
    ))
    items.append(ContextItem("numbers", extras_desc, prefix="Extras filter: "))
    items.append(ContextItem(
        "numbers",
        f"Both are fixed sets (their members do not update live). Write [[filter:{extras_n}]] (extras) or "
        f"[[filter:{all_n}]] (all members) in your reply to open them in the gallery, inspect with view_images, "
        f"narrow with count_images, or propose an action such as add_label on filter:{extras_n}.",
        own=True,
    ))

    if res.skipped_flagged:
        items.append(ContextItem(
            "numbers",
            f"Skipped {res.skipped_flagged} already-flagged duplicate"
            f"{'s' if res.skipped_flagged != 1 else ''} (set include_flagged=true to include them).",
            own=True,
        ))
    if res.missing_vector:
        items.append(ContextItem("numbers", _missing_vector_note(res.missing_vector), own=True))

    items.append(ContextItem(
        "numbers",
        f"Largest group: {res.largest_group_size} images "
        f"(weakest pair inside it: CLIP cos {res.largest_group_min_cos:.3f}).",
        own=True,
    ))
    if res.drifted_group_count > 0 and res.worst_drift_cos is not None:
        drift_subject = (
            "1 group contains"
            if res.drifted_group_count == 1
            else f"{res.drifted_group_count} groups contain"
        )
        items.append(ContextItem(
            "numbers",
            f"Chaining drift note: {drift_subject} pairs below {res.similarity_min:g} "
            f"(lowest end-to-end cos {res.worst_drift_cos:.3f}); inspect large groups with view_images "
            "or raise similarity_min if unrelated images were chained together.",
            own=True,
        ))
    if res.keep_by == "aesthetic_score" and len(res.mixed_aesthetic_models) > 1:
        models_text = ", ".join(res.mixed_aesthetic_models)
        items.append(ContextItem(
            "numbers",
            f"Warning: aesthetic scores in this scope come from multiple models ({models_text}), "
            "whose scales are not directly comparable.",
            own=True,
        ))
    items.append(ContextItem(
        "numbers",
        f"For dataset-wide perceptual-hash duplicate flags, run Technical scoring on Quality "
        f"(current duplicate_threshold < {dup_thresh} bits).",
        own=True,
    ))

    # Pick sample groups to show: top groups (largest first), ensuring at least one
    # drifted group is shown whenever chaining drift occurred.
    sample_groups = list(res.groups[:NEAR_DUPES_SAMPLE_GROUPS])
    if res.drifted_group_count > 0 and not any(g.drifted for g in sample_groups):
        worst_drifted = min((g for g in res.groups if g.drifted), key=lambda g: (g.min_pair_cos, -g.size))
        if len(sample_groups) >= NEAR_DUPES_SAMPLE_GROUPS:
            sample_groups[-1] = worst_drifted
        else:
            sample_groups.append(worst_drifted)

    shown_ids: list[str] = []
    for g in sample_groups:
        shown_ids.append(g.keep.image_id)
        for m in g.extras[:NEAR_DUPES_SAMPLE_EXTRAS]:
            shown_ids.append(m.image_id)
    numbers = await analyst_refs.number_images(db, ctx.chat_id, shown_ids)

    items.append(ContextItem(
        "numbers",
        f"Sample groups ({len(sample_groups)} of {g_count}, largest first; "
        "use view_images on [[image:N]] to verify):",
        own=True,
    ))
    for display_idx, g in enumerate(sample_groups, start=1):
        drift_tag = ", chained" if g.drifted else ""
        header = f"Group {display_idx} ({g.size} images, min pair cos {g.min_pair_cos:.3f}{drift_tag}):"
        keep_m = g.keep
        items.append(ContextItem(
            "numbers",
            f"keep [[image:{numbers[keep_m.image_id]}]] ({_near_dup_metric(keep_m, res.keep_by)})",
            own=True,
            label=base_name(keep_m.filename),
            label_category="file_names",
            prefix=f"{header} ",
        ))
        shown_extras = g.extras[:NEAR_DUPES_SAMPLE_EXTRAS]
        for em in shown_extras:
            phash_part = f", pHash dist {em.phash_dist}" if em.phash_dist is not None else ""
            metric_part = _near_dup_metric(em, res.keep_by)
            items.append(ContextItem(
                "numbers",
                f"extra [[image:{numbers[em.image_id]}]] (CLIP cos {em.cos_to_keep:.3f}{phash_part}, {metric_part})",
                own=True,
                label=base_name(em.filename),
                label_category="file_names",
                prefix=f"Group {display_idx}: ",
            ))
        omitted = len(g.extras) - len(shown_extras)
        if omitted > 0:
            items.append(ContextItem(
                "numbers",
                f"Group {display_idx}: +{omitted} more extra{'s' if omitted != 1 else ''} in [[filter:{extras_n}]].",
                own=True,
            ))

    return Outcome(items)
