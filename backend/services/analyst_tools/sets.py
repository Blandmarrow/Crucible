"""Boolean filter combination, ranking, and per-group slicing tool (`make_set`)."""
import json
from typing import Annotated, Literal

from pydantic import ConfigDict, Field, ValidationError, model_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import Dataset, Image
from backend.schemas.health import SCORE_FIELDS, FilterSpec
from backend.services import analyst_refs
from backend.services.analyst_context import ContextItem
from backend.services.analyst_tools.contracts import (
    IMAGE_NUMBER_MAX,
    Outcome,
    ToolCtx,
    _Args,
    _fail,
)
from backend.services.analyst_tools.filter_models import (
    _DETECTION_EXISTS_KEYS,
    _merge_filters,
)
from backend.services.analyst_tools.filter_resolve import (
    _filter_params,
    _load_stored_filter,
    _stored_refusal,
)

_MAKE_SET_FILTER_MAX = 20
_MAKE_SET_RANK_MAX = 3
_MAKE_SET_TAKE_MAX = 100_000
_PER_NOUNS = {
    "folder": ("folder", "folders"),
    "video": ("source video", "source videos"),
    "label": ("label", "labels"),
    "content_group": ("content group", "content groups"),
}


class RankTerm(_Args):
    """One score column in `make_set.rank_by`."""
    field: Literal[SCORE_FIELDS]  # type: ignore[valid-type]
    direction: Literal["desc", "asc"] = "desc"


class MakeSetArgs(_Args):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    all_of: list[Annotated[int, Field(ge=1, le=IMAGE_NUMBER_MAX)]] | None = Field(
        default=None, min_length=1, max_length=_MAKE_SET_FILTER_MAX)
    any_of: list[Annotated[int, Field(ge=1, le=IMAGE_NUMBER_MAX)]] | None = Field(
        default=None, min_length=1, max_length=_MAKE_SET_FILTER_MAX)
    none_of: list[Annotated[int, Field(ge=1, le=IMAGE_NUMBER_MAX)]] | None = Field(
        default=None, min_length=1, max_length=_MAKE_SET_FILTER_MAX)
    rank_by: list[RankTerm] | None = Field(default=None, min_length=1, max_length=_MAKE_SET_RANK_MAX)
    random: bool = False
    take: int | None = Field(default=None, ge=1, le=_MAKE_SET_TAKE_MAX)
    take_percent: float | None = Field(default=None, gt=0, le=100)
    per: Literal["folder", "video", "label", "content_group"] | None = None

    @model_validator(mode="after")
    def _check_make_set(self):
        if self.all_of is not None:
            self.all_of = list(dict.fromkeys(self.all_of))
        if self.any_of is not None:
            self.any_of = list(dict.fromkeys(self.any_of))
        if self.none_of is not None:
            self.none_of = list(dict.fromkeys(self.none_of))
        if self.rank_by is not None and self.random:
            raise ValueError("give rank_by or random=true, not both")
        if self.rank_by is not None:
            seen_fields: set[str] = set()
            for term in self.rank_by:
                if term.field in seen_fields:
                    raise ValueError(f"duplicate score column in rank_by: {term.field}")
                seen_fields.add(term.field)
        if self.take is not None and self.take_percent is not None:
            raise ValueError("give take or take_percent, not both")
        if self.per is not None and self.take is None and self.take_percent is None:
            raise ValueError("per requires take or take_percent")
        if (
            self.all_of is None
            and self.any_of is None
            and self.none_of is None
            and self.rank_by is None
            and not self.random
            and self.take is None
            and self.take_percent is None
        ):
            raise ValueError(
                "give at least one of all_of, any_of, none_of, rank_by, random=true, take, or take_percent"
            )
        return self


async def _make_set(db: AsyncSession, ds: Dataset, args: MakeSetArgs, ctx: ToolCtx) -> Outcome:
    """Combine numbered filters (`all_of`, `any_of`, `none_of`), optionally rank by 1–3
    score columns (averaged by percentile) or shuffle deterministically, and optionally
    slice `take`/`take_percent` overall or `per` folder/video/label/content_group
    (Decision 25 Step 8). Returns a live gallery filter when a pure `all_of` fits in one
    `FilterSpec`; otherwise stores a fixed `ChatImageSet` (`kind='make_set'`)."""
    from fastapi import HTTPException

    from backend.services import image_set_service, make_set_service
    from backend.services.image_filters import _apply_image_filters

    # Enforce privacy on `per` grouping before reading anything.
    if args.per in ("folder", "video") and not ctx.privacy.get("file_names"):
        return _fail(
            f"per={args.per!r} needs file names, which this chat does not share. "
            "Leave per out or use per='content_group'."
        )
    if args.per == "label" and not ctx.privacy.get("tags"):
        return _fail(
            "per='label' needs tags, which this chat does not share. "
            "Leave per out or use another grouping."
        )

    # Resolve every referenced `[[filter:N]]` once (enforcing privacy + live target check).
    loaded: dict[int, dict] = {}
    for num in [*(args.all_of or ()), *(args.any_of or ()), *(args.none_of or ())]:
        if num in loaded:
            continue
        stored, instead = await _load_stored_filter(db, ds.id, ctx.chat_id, num, ctx.privacy)
        if instead is not None:
            return instead
        assert stored is not None
        loaded[num] = stored

    all_specs = [loaded[n] for n in (args.all_of or ())]
    any_specs = [loaded[n] for n in (args.any_of or ())]
    none_specs = [loaded[n] for n in (args.none_of or ())]

    # Live-filter fast path: pure `all_of` that fits in one `FilterSpec` returns a live
    # filter instead of creating a fixed set. Skip the fast path when detection-EXISTS
    # keys (`detection_label_exact` / `detection_score_*`) come from different source
    # filters, since one `FilterSpec` requires the *same* detection row to satisfy all of
    # them rather than intersecting the filters independently.
    det_subsets = {
        tuple(sorted((k, s[k]) for k in _DETECTION_EXISTS_KEYS if k in s))
        for s in all_specs
        if s.keys() & _DETECTION_EXISTS_KEYS
    }
    if (
        all_specs
        and not any_specs
        and not none_specs
        and len(det_subsets) <= 1
        and args.rank_by is None
        and not args.random
        and args.take is None
        and args.take_percent is None
        and args.per is None
    ):
        folded: dict | None = {}
        merge_err: str | None = None
        for spec_d in all_specs:
            assert folded is not None
            folded, merge_err = _merge_filters(folded, spec_d)
            if merge_err is not None or folded is None:
                break
        if merge_err is None and folded is not None:
            refusal = await _stored_refusal(db, ds.id, folded, ctx.privacy)
            if refusal:
                return _fail(refusal)
            try:
                live_spec = FilterSpec(**folded)
            except ValidationError:
                live_spec = None
            if live_spec is not None:
                params, spec_values = await _filter_params(ds, live_spec)
                if params is not None:
                    try:
                        n = int(await db.scalar(
                            _apply_image_filters(select(func.count()).select_from(Image), params)
                        ) or 0)
                    except HTTPException as exc:
                        return _fail(f"The filter was refused: {exc.detail}")
                    k = await analyst_refs.number_filter(db, ctx.chat_id, spec_values)
                    desc = await analyst_refs.describe_filter_for_model(
                        db, ctx.chat_id, ds.id, spec_values, ctx.privacy
                    )
                    if spec_values.get("image_set"):
                        if any(key not in ("image_set", "image_set_part") for key in spec_values):
                            kind_note = (
                                f"Live filter over a fixed set (no new fixed set needed): "
                                f"write [[filter:{k}]] in your reply; Crucible shows it as a link that "
                                "opens these images in the gallery."
                            )
                        else:
                            kind_note = (
                                f"Fixed set (reused existing set): write [[filter:{k}]] in your reply; "
                                "Crucible shows it as a link that opens these images in the gallery."
                            )
                    else:
                        kind_note = (
                            f"Live filter (one gallery filter holds all conditions, so no fixed set was needed): "
                            f"write [[filter:{k}]] in your reply; Crucible shows it as a link that opens "
                            "these images in the gallery."
                        )
                    return Outcome([
                        ContextItem("numbers", f"{n} images match [[filter:{k}]].", own=True),
                        ContextItem("numbers", desc, prefix="The filter: "),
                        ContextItem("numbers", kind_note, own=True),
                    ])

    rank_pairs = [(t.field, t.direction) for t in (args.rank_by or ())]
    recipe: dict = {}
    if all_specs:
        recipe["all_of_specs"] = all_specs
    if any_specs:
        recipe["any_of_specs"] = any_specs
    if none_specs:
        recipe["none_of_specs"] = none_specs
    if rank_pairs:
        recipe["rank_by"] = [{"field": f, "direction": d} for f, d in rank_pairs]
    if args.random:
        recipe["random"] = True
    if args.take is not None:
        recipe["take"] = args.take
    if args.take_percent is not None:
        recipe["take_percent"] = args.take_percent
    if args.per is not None:
        recipe["per"] = args.per

    seed = f"{ctx.chat_id}:{json.dumps(recipe, sort_keys=True, separators=(',', ':'))}"
    try:
        res = await make_set_service.build_make_set(
            db,
            ds.id,
            all_of_specs=all_specs,
            any_of_specs=any_specs,
            none_of_specs=none_specs,
            rank_by=rank_pairs,
            random_order=args.random,
            take=args.take,
            take_percent=args.take_percent,
            per=args.per,
            seed=seed,
        )
    except HTTPException as exc:
        return _fail(f"The filter was refused: {exc.detail}")

    if res.error:
        return _fail(res.error)

    def _safeguard_items() -> list[ContextItem]:
        notes: list[ContextItem] = []
        none_lf_no = [
            num for num in (args.none_of or ())
            if loaded[num].get("look_for_run") and loaded[num].get("look_for_answer") == "no"
        ]
        if none_lf_no:
            refs_text = ", ".join(f"[[filter:{n}]]" for n in none_lf_no)
            notes.append(ContextItem(
                "numbers",
                f"Note: {refs_text} in none_of is already a look-for 'no' filter, so excluding it kept "
                "only 'yes' answers. To keep images that answered no, put 'noes' filters in all_of "
                "(or put the run's 'yeses' filter in none_of).",
                own=True,
            ))
        if res.unanswered_excluded > 0:
            u = res.unanswered_excluded
            notes.append(ContextItem(
                "numbers",
                f"Left out {u} image{'s' if u != 1 else ''} with no answer on an excluded look-for run "
                "(excluding a look-for run keeps only images that answered the opposite).",
                own=True,
            ))
        if res.dropped_missing_score > 0:
            m = res.dropped_missing_score
            fields_desc = ", ".join(f"{f} ({c})" for f, c in res.missing_score_fields)
            notes.append(ContextItem(
                "numbers",
                f"Left out {m} image{'s' if m != 1 else ''} missing a required rank_by score"
                + (f" ({fields_desc})." if fields_desc else "."),
                own=True,
            ))
        if res.dropped_ungrouped > 0 and args.per is not None:
            g = res.dropped_ungrouped
            singular, _plural = _PER_NOUNS[args.per]
            notes.append(ContextItem(
                "numbers",
                f"Left out {g} image{'s' if g != 1 else ''} with no {singular}.",
                own=True,
            ))
        if res.over_cap_groups > 0 and args.per is not None:
            singular, plural = _PER_NOUNS[args.per]
            cap_str = f"{args.take}" if args.take is not None else f"{args.take_percent:g}%"
            oc = res.over_cap_groups
            notes.append(ContextItem(
                "numbers",
                f"Note: images in multiple {plural} are kept when selected by any {singular}, so "
                f"{oc} {singular if oc == 1 else plural} {'has' if oc == 1 else 'have'} more than "
                f"{cap_str} images in the combined set.",
                own=True,
            ))
        if len(res.mixed_aesthetic_models) > 1:
            models_text = ", ".join(res.mixed_aesthetic_models)
            notes.append(ContextItem(
                "numbers",
                f"Warning: aesthetic scores in this set come from multiple models ({models_text}), "
                "whose scales are not directly comparable.",
                own=True,
            ))
        return notes

    if not res.members:
        items = [ContextItem("numbers", "0 images match the combined conditions (no set created).", own=True)]
        if res.after_combine_count > 0:
            items.append(ContextItem(
                "numbers",
                f"{res.after_combine_count} image{'s' if res.after_combine_count != 1 else ''} matched "
                "after combining filters before ranking/grouping.",
                own=True,
            ))
        elif len(all_specs) >= 2:
            items.append(ContextItem(
                "numbers",
                "Hint: filters in all_of must ALL match the same image (AND). If they are mutually "
                "exclusive (such as two subfolders), pass them in any_of (OR) instead.",
                own=True,
            ))
        items.extend(_safeguard_items())
        return Outcome(items)

    privacy_cats: set[str] = {"numbers"}
    for s in (*all_specs, *any_specs, *none_specs):
        privacy_cats |= await image_set_service.spec_query_privacy_categories(db, ds.id, s)
    if args.per in ("folder", "video"):
        privacy_cats.add("file_names")
    elif args.per == "label":
        privacy_cats.add("tags")

    img_set = await image_set_service.create_set(
        db,
        chat_id=ctx.chat_id,
        dataset_id=ds.id,
        kind="make_set",
        recipe=recipe,
        privacy_categories=sorted(privacy_cats),
        members=res.members,
    )
    set_spec = {"image_set": img_set.id}
    k = await analyst_refs.number_filter(db, ctx.chat_id, set_spec)
    desc = await analyst_refs.describe_filter_for_model(db, ctx.chat_id, ds.id, set_spec, ctx.privacy)

    count = len(res.members)
    summary_bits: list[str] = []
    if res.after_combine_count != count:
        summary_bits.append(f"from {res.after_combine_count} after combining filters")
    if args.per is not None and res.group_count > 0:
        singular, plural = _PER_NOUNS[args.per]
        cap_str = f"{args.take}" if args.take is not None else f"{args.take_percent:g}%"
        group_noun = singular if res.group_count == 1 else plural
        if args.per in ("label", "content_group"):
            summary_bits.append(
                f"top {cap_str} from each {singular} across {res.group_count} {group_noun}"
            )
        else:
            summary_bits.append(
                f"up to {cap_str} per {singular} across {res.group_count} {group_noun}"
            )
    if rank_pairs or args.random or args.take is not None or args.take_percent is not None:
        summary_bits.append(res.order_note)
    detail = f" ({'; '.join(summary_bits)})" if summary_bits else ""

    items = [
        ContextItem(
            "numbers",
            f"{count} image{'s' if count != 1 else ''} in [[filter:{k}]] (fixed set){detail}.",
            own=True,
        ),
        ContextItem("numbers", desc, prefix="The set: "),
        ContextItem(
            "numbers",
            f"Fixed set (its members do not update live): write [[filter:{k}]] in your reply to open "
            f"them in the gallery, narrow with count_images(filter_number={k}, filter=...), inspect with "
            f"sample_captions or view_images(filter_number={k}), or propose an action such as add_label "
            f"on filter:{k}.",
            own=True,
        ),
    ]
    items.extend(_safeguard_items())
    return Outcome(items)
