"""Read-only CLIP visual search tool (`search_visual`)."""
from typing import Annotated, Literal

from pydantic import Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import Dataset, Image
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

SEARCH_VISUAL_PHRASES_MAX = 20
SEARCH_VISUAL_PHRASE_CHARS = 120
SEARCH_VISUAL_EXAMPLES_MAX = 20
SEARCH_VISUAL_LIMIT_MAX = 30
SEARCH_VISUAL_BORDERLINE_MAX = 4


def _clean_search_phrases(raw: list[str], field_name: str) -> list[str]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for p in raw:
        s = p.strip()
        if not s:
            raise ValueError(f"{field_name} cannot contain blank phrases")
        if len(s) > SEARCH_VISUAL_PHRASE_CHARS:
            raise ValueError(f"{field_name} items must be at most {SEARCH_VISUAL_PHRASE_CHARS} characters")
        if s not in seen:
            seen.add(s)
            cleaned.append(s)
    return cleaned


class SearchVisualArgs(_Args):
    phrases: list[Annotated[str, Field(min_length=1, max_length=SEARCH_VISUAL_PHRASE_CHARS)]] = Field(
        default_factory=list, max_length=SEARCH_VISUAL_PHRASES_MAX)
    exclude_phrases: list[Annotated[str, Field(min_length=1, max_length=SEARCH_VISUAL_PHRASE_CHARS)]] = Field(
        default_factory=list, max_length=SEARCH_VISUAL_PHRASES_MAX)
    example_images: list[Annotated[int, Field(ge=1, le=IMAGE_NUMBER_MAX)]] = Field(
        default_factory=list, max_length=SEARCH_VISUAL_EXAMPLES_MAX)
    strictness: Literal["loose", "balanced", "strict"] = "balanced"
    filter_number: int | None = Field(default=None, ge=1, le=IMAGE_NUMBER_MAX)
    limit: int = Field(default=12, ge=1, le=SEARCH_VISUAL_LIMIT_MAX)

    @model_validator(mode="after")
    def _validate_query(self):
        self.phrases = _clean_search_phrases(self.phrases, "phrases")
        self.exclude_phrases = _clean_search_phrases(self.exclude_phrases, "exclude_phrases")
        self.example_images = list(dict.fromkeys(self.example_images))
        if not self.phrases and not self.example_images:
            raise ValueError("provide at least one phrase or example_images number")
        return self


async def _search_visual(db: AsyncSession, ds: Dataset, args: SearchVisualArgs, ctx: ToolCtx) -> Outcome:
    """Read-only ad-hoc CLIP visual search over stored vectors (`independent=True`,
    single query) without modifying saved content groups or active groupings."""
    from fastapi import HTTPException

    from backend.services import content_groups_service, image_set_service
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

    resolved_examples: list[tuple[int, str]] = []
    missing_nums: list[int] = []
    num_by_id: dict[str, int] = {}
    if args.example_images:
        resolved_examples = await analyst_refs.resolve_images(db, ctx.chat_id, ds.id, args.example_images)
        found_nums = {n for n, _ in resolved_examples}
        missing_nums = [n for n in args.example_images if n not in found_nums]
        num_by_id = {iid: n for n, iid in resolved_examples}
        if not args.phrases and not resolved_examples:
            return _fail(
                "None of the provided example_images exist in this dataset for this chat, "
                "and no search phrases were given."
            )

    on_cpu = bool((await get_thresholds(db)).clip_text_on_cpu)
    try:
        res = await content_groups_service.search_visual(
            db,
            ds.id,
            phrases=args.phrases,
            exclude_phrases=args.exclude_phrases,
            example_image_ids=[iid for _, iid in resolved_examples],
            strictness=args.strictness,
            filter_params=filter_params,
            on_cpu=on_cpu,
        )
    except HTTPException as exc:
        return _fail(f"The filter was refused: {exc.detail}")

    if res.error:
        return _fail(res.error)

    pct = round(100 * res.with_vector / res.total_candidates) if res.total_candidates else 0
    matched_n = len(res.matches)
    skipped_set = set(res.skipped_example_ids)

    set_filter_n: int | None = None
    set_desc: str | None = None
    if matched_n > 0:
        privacy_cats = {"numbers"}
        if stored_scope is not None:
            privacy_cats |= await image_set_service.spec_query_privacy_categories(db, ds.id, stored_scope)
        recipe: dict = {"strictness": res.strictness}
        if args.phrases:
            recipe["phrases"] = list(args.phrases)
        if args.exclude_phrases:
            recipe["exclude_phrases"] = list(args.exclude_phrases)
        valid_example_nums = [n for n, eid in resolved_examples if eid not in skipped_set]
        if valid_example_nums:
            recipe["example_numbers"] = valid_example_nums
        if stored_scope is not None:
            recipe["scope_spec"] = stored_scope
        img_set = await image_set_service.create_set(
            db,
            chat_id=ctx.chat_id,
            dataset_id=ds.id,
            kind="visual_search",
            recipe=recipe,
            privacy_categories=sorted(privacy_cats),
            members=[(img_id, None, None, score, rank) for rank, (img_id, score) in enumerate(res.matches)],
        )
        set_spec = {"image_set": img_set.id}
        set_filter_n = await analyst_refs.number_filter(db, ctx.chat_id, set_spec)
        set_desc = await analyst_refs.describe_filter_for_model(db, ctx.chat_id, ds.id, set_spec, ctx.privacy)

    set_ref_part = f" -> [[filter:{set_filter_n}]] (fixed set)" if set_filter_n is not None else ""
    items: list[ContextItem] = [
        ContextItem(
            "numbers",
            f"Visual search over {scope_desc} ({res.with_vector} of {res.total_candidates} images "
            f"[{pct}%] have CLIP vectors): {matched_n} match{'es' if matched_n != 1 else ''} at "
            f"strictness={res.strictness}{set_ref_part}. CLIP-estimated visual match (approximate, not ground truth).",
            own=True,
        ),
    ]
    if set_filter_n is not None and set_desc is not None:
        items.append(ContextItem("numbers", set_desc, prefix="The filter: "))
        items.append(ContextItem(
            "numbers",
            f"Fixed set (its members do not update live): write [[filter:{set_filter_n}]] in your reply to "
            f"open all {matched_n} matches in the gallery, narrow it with count_images(filter_number={set_filter_n}, "
            f"filter=...), inspect more with view_images(filter_number={set_filter_n}), or act on it (e.g. add_label).",
            own=True,
        ))

    skipped_labels = [
        *[f"image {n}" for n in missing_nums],
        *[f"[[image:{num_by_id[eid]}]]" for eid in res.skipped_example_ids if eid in num_by_id],
    ]
    if skipped_labels:
        items.append(ContextItem(
            "numbers",
            f"Skipped example images (missing, deleted, or without CLIP vectors): {', '.join(skipped_labels)}.",
            own=True,
        ))

    if matched_n == 0:
        extra = (
            " Only 1 candidate has a CLIP vector, so z-scores are 0.0 (only strictness='loose' matches)."
            if res.with_vector == 1 and res.strictness != "loose"
            else ""
        )
        items.append(ContextItem(
            "numbers",
            f"No images passed the {res.strictness} cutoff. Try strictness='loose', broader phrases, "
            f"or different example_images.{extra}",
            own=True,
        ))
        return Outcome(items)

    top = res.matches[:args.limit]
    rest = res.matches[args.limit:]
    borderline = rest[-SEARCH_VISUAL_BORDERLINE_MAX:] if rest else []

    shown_ids = [img_id for img_id, _ in top + borderline]
    numbers = await analyst_refs.number_images(db, ctx.chat_id, shown_ids)
    names = {
        row_id: fname
        for row_id, fname in (await db.execute(
            select(Image.id, Image.filename).where(Image.id.in_(shown_ids))
        )).all()
    }

    items.append(ContextItem(
        "numbers",
        f"Top {len(top)} match{'es' if len(top) != 1 else ''} (highest CLIP z-score first; "
        "use view_images on [[image:N]] to visually verify):",
        own=True,
    ))
    for rank, (img_id, score) in enumerate(top, start=1):
        items.append(ContextItem(
            "numbers",
            f"[[image:{numbers[img_id]}]] (score {score:+.2f})",
            own=True,
            label=base_name(names.get(img_id) or ""),
            label_category="file_names",
            prefix=f"Top #{rank}: ",
        ))

    if borderline:
        start_rank = matched_n - len(borderline) + 1
        items.append(ContextItem(
            "numbers",
            f"Borderline matches (lowest {len(borderline)} scores still above {res.strictness} cutoff; "
            "inspect with view_images to check threshold accuracy):",
            own=True,
        ))
        for offset, (img_id, score) in enumerate(borderline):
            items.append(ContextItem(
                "numbers",
                f"[[image:{numbers[img_id]}]] (score {score:+.2f})",
                own=True,
                label=base_name(names.get(img_id) or ""),
                label_category="file_names",
                prefix=f"Borderline #{start_rank + offset}: ",
            ))

    return Outcome(items)
