"""Read-only image-set builder for the analyst `make_set` tool (Decision 25 Step 8).

Combines numbered filters (`all_of`, `any_of`, `none_of`), optionally ranks images by
1–3 score columns averaged by midrank percentile or shuffles them deterministically
(`random`), and optionally slices `take` / `take_percent` overall or `per` folder,
video, label, or active content group.

Key safeguards:
- **"Not" over a look-for run means "answered no" (and vice versa):** in `none_of`, a
  look-for filter excludes both images matching its target answer AND images that were
  never answered / failed / out-of-run, counting the unanswered exclusions separately so
  unanswered trial rows never leak into a "not X" result.
- **Missing `rank_by` scores are excluded and counted:** an image must carry non-NULL
  values for every `rank_by` column to be ranked; images missing any score are dropped
  and counted (with per-field counts).
- **Mixed aesthetic models are warned:** ranking by `aesthetic_score` across images
  scored by multiple `aesthetic_model`s reports every model name so the analyst knows
  their scales are not directly comparable.
- **Chunked DB reads:** every `IN` clause uses `utils.chunked` to stay well below
  SQLite's 32,766 bind-parameter limit on large datasets.

No router imports (`test_router_import_guard.py`). See `docs/dev/analyst/tool-catalog.md`.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math

from sqlalchemy import literal_column, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import Image, ImageLabel, LookForResult, LookForRun
from backend.models.chat import ChatImageSet, ChatImageSetMember
from backend.models.content_groups import ContentGroup, ContentGroupMember, ContentGrouping
from backend.schemas.image import ImageFilterParams
from backend.services import image_set_service
from backend.services.image_filters import _apply_image_filters
from backend.utils import chunked

__all__ = [
    "MAX_FILTER_REFS",
    "MAX_RANK_TERMS",
    "MAX_TAKE",
    "PER_OPTIONS",
    "RANK_DIRECTIONS",
    "MakeSetResult",
    "build_make_set",
]

PER_OPTIONS = ("folder", "video", "label", "content_group")
RANK_DIRECTIONS = ("desc", "asc")
MAX_RANK_TERMS = 3
MAX_FILTER_REFS = 20
MAX_TAKE = 100_000


@dataclass(frozen=True)
class MakeSetResult:
    # `(image_id, group_id, part, score, rank)` ready for `image_set_service.create_set`.
    members: tuple[tuple[str, int | None, str | None, float | None, int], ...]
    after_combine_count: int
    unanswered_excluded: int = 0
    dropped_missing_score: int = 0
    missing_score_fields: tuple[tuple[str, int], ...] = ()
    dropped_ungrouped: int = 0
    group_count: int = 0
    over_cap_groups: int = 0
    mixed_aesthetic_models: tuple[str, ...] = ()
    order_note: str = "dataset order"
    error: str | None = None


def _slice_count(n: int, take: int | None, take_percent: float | None) -> int:
    """How many items to keep out of `n` (nearest whole number, at least 1 when `n > 0`)."""
    if n <= 0:
        return 0
    if take is not None:
        return min(n, take)
    if take_percent is not None:
        # Half-up nearest integer, clamped to [1, n].
        return min(n, max(1, int(math.floor(n * take_percent / 100.0 + 0.5))))
    return n


def _midrank_percentiles(values: list[tuple[str, float]], *, descending: bool) -> dict[str, float]:
    """Map each `image_id` to its midrank percentile in `[0.0, 1.0]` where `1.0` is best.

    Equal values share the midpoint of their rank range so ties get identical percentiles.
    """
    n = len(values)
    if n == 0:
        return {}
    if n == 1:
        return {values[0][0]: 1.0}
    # Sort worst-to-best so index 0 is worst (0.0) and index n-1 is best (1.0).
    ordered = sorted(values, key=(lambda kv: kv[1]) if descending else (lambda kv: -kv[1]))
    denom = float(n - 1)
    out: dict[str, float] = {}
    i = 0
    while i < n:
        j = i
        val = ordered[i][1]
        while j + 1 < n and ordered[j + 1][1] == val:
            j += 1
        pct = ((i + j) / 2.0) / denom
        for k in range(i, j + 1):
            out[ordered[k][0]] = pct
        i = j + 1
    return out


async def _eval_spec_ids(db: AsyncSession, dataset_id: str, spec: dict) -> set[str]:
    """Return the set of `Image.id`s matching `spec` inside `dataset_id`."""
    params = ImageFilterParams(dataset_id=dataset_id, **spec)
    stmt = _apply_image_filters(select(Image.id), params)
    return set((await db.scalars(stmt)).all())


def _shuffle_key(seed: str, image_id: str) -> str:
    return hashlib.sha1(f"{seed}:{image_id}".encode()).hexdigest()


def _collect_set_look_for_specs(
    set_id: str,
    sets_by_id: dict[str, ChatImageSet],
) -> list[dict]:
    """Return every nested recipe spec carrying `look_for_run` reachable from `set_id`."""
    found: list[dict] = []
    visited: set[str] = set()
    stack = [set_id]
    while stack:
        sid = stack.pop()
        if sid in visited:
            continue
        visited.add(sid)
        row = sets_by_id.get(sid)
        if row is None:
            continue
        for sub in image_set_service.collect_recipe_specs(row):
            if sub.get("look_for_run"):
                found.append(sub)
            if sub.get("image_set"):
                stack.append(str(sub["image_set"]))
    return found


async def _fetch_look_for_answers(
    db: AsyncSession,
    dataset_id: str,
    run_id: str,
    image_ids: set[str],
) -> dict[str, str | None]:
    """Chunk-load `LookForResult.answer` for `image_ids` on `run_id` inside `dataset_id`."""
    ans_by_id: dict[str, str | None] = {}
    for chunk in chunked(list(image_ids)):
        rows = (await db.execute(
            select(LookForResult.image_id, LookForResult.answer)
            .join(LookForRun, LookForRun.id == LookForResult.run_id)
            .where(
                LookForResult.run_id == run_id,
                LookForRun.dataset_id == dataset_id,
                LookForResult.image_id.in_(chunk),
            )
        )).all()
        for iid, ans in rows:
            ans_by_id[iid] = ans
    return ans_by_id


async def build_make_set(
    db: AsyncSession,
    dataset_id: str,
    *,
    all_of_specs: list[dict],
    any_of_specs: list[dict],
    none_of_specs: list[dict],
    rank_by: list[tuple[str, str]],
    random_order: bool,
    take: int | None,
    take_percent: float | None,
    per: str | None,
    seed: str,
) -> MakeSetResult:
    """Evaluate set combination, optional ranking/shuffling, and optional per-group slicing."""
    # Check active content grouping up front when `per="content_group"` so the model gets
    # an immediate actionable error even if the candidate pool happens to be empty.
    active_grouping_id: str | None = None
    if per == "content_group":
        active_grouping_id = await db.scalar(
            select(ContentGrouping.id).where(ContentGrouping.dataset_id == dataset_id)
        )
        if active_grouping_id is None:
            return MakeSetResult(
                members=(),
                after_combine_count=0,
                error="This dataset has no active content grouping yet.",
            )

    # 1. Positive candidate pool: (∩ all_of) ∩ (∪ any_of), or whole dataset if both empty.
    candidates: set[str] | None = None
    if all_of_specs:
        for spec in all_of_specs:
            ids = await _eval_spec_ids(db, dataset_id, spec)
            candidates = ids if candidates is None else (candidates & ids)
            if not candidates:
                break
    if any_of_specs and (candidates is None or candidates):
        union_ids: set[str] = set()
        for spec in any_of_specs:
            union_ids |= await _eval_spec_ids(db, dataset_id, spec)
        candidates = union_ids if candidates is None else (candidates & union_ids)
    if candidates is None:
        candidates = set((await db.scalars(
            select(Image.id).where(Image.dataset_id == dataset_id)
        )).all())

    # 2. Exclusions (`none_of`): apply plain filters first, then look-for filters (direct
    #    or nested inside an excluded `image_set`'s recipe) with order-independent tracking
    #    of explicitly matched vs. unanswered exclusions.
    none_set_ids = {str(s["image_set"]) for s in none_of_specs if s.get("image_set")}
    none_image_sets = (
        await image_set_service.get_sets_recursive(db, dataset_id, none_set_ids)
        if none_set_ids else {}
    )
    plain_none: list[dict] = []
    lf_none: list[tuple[dict, list[dict]]] = []
    for spec in none_of_specs:
        nested_lf = (
            _collect_set_look_for_specs(str(spec["image_set"]), none_image_sets)
            if spec.get("image_set") else []
        )
        if spec.get("look_for_run") or nested_lf:
            lf_none.append((spec, nested_lf))
        else:
            plain_none.append(spec)

    for spec in plain_none:
        if not candidates:
            break
        candidates -= await _eval_spec_ids(db, dataset_id, spec)

    unanswered_excluded = 0
    if lf_none and candidates:
        matched_target_all: set[str] = set()
        unanswered_all: set[str] = set()
        for spec, nested_lf in lf_none:
            if not nested_lf:
                run_id = str(spec["look_for_run"])
                target_ans = spec.get("look_for_answer") or "yes"
                opp_ans = "no" if target_ans == "yes" else "yes"
                extra_spec = {
                    k: v for k, v in spec.items()
                    if k not in ("look_for_run", "look_for_answer")
                }
                in_extra = (
                    candidates
                    if not extra_spec
                    else (candidates & await _eval_spec_ids(db, dataset_id, extra_spec))
                )
                if not in_extra:
                    continue
                ans_by_id = await _fetch_look_for_answers(db, dataset_id, run_id, in_extra)
                for iid in in_extra:
                    ans = ans_by_id.get(iid)
                    if ans == target_ans:
                        matched_target_all.add(iid)
                    elif ans != opp_ans:
                        unanswered_all.add(iid)
                continue

            # `spec` excludes a fixed `image_set` built from one or more look-for runs
            # (and possibly also carries a top-level `look_for_run`).
            matched = candidates & await _eval_spec_ids(db, dataset_id, spec)
            matched_target_all |= matched
            rem = candidates - matched
            if not rem:
                continue
            if spec.get("look_for_run"):
                top_run_id = str(spec["look_for_run"])
                lf_extra = {
                    k: v for k, v in spec.items()
                    if k not in ("look_for_run", "look_for_answer")
                }
                in_lf = rem if not lf_extra else (rem & await _eval_spec_ids(db, dataset_id, lf_extra))
                if in_lf:
                    ans_by_id = await _fetch_look_for_answers(db, dataset_id, top_run_id, in_lf)
                    for iid in in_lf:
                        if ans_by_id.get(iid) not in ("yes", "no"):
                            unanswered_all.add(iid)
            set_extra = {
                k: v for k, v in spec.items()
                if k not in ("image_set", "image_set_part")
            }
            in_set = rem if not set_extra else (rem & await _eval_spec_ids(db, dataset_id, set_extra))
            if not in_set:
                continue
            seen_checks: set[tuple[str, str]] = set()
            for sub_spec in nested_lf:
                sub_run_id = str(sub_spec["look_for_run"])
                sub_extra = {
                    k: v for k, v in sub_spec.items()
                    if k not in ("look_for_run", "look_for_answer", "image_set", "image_set_part")
                }
                check_key = (
                    sub_run_id,
                    json.dumps(sub_extra, sort_keys=True, separators=(",", ":")),
                )
                if check_key in seen_checks:
                    continue
                seen_checks.add(check_key)
                to_check = (
                    in_set
                    if not sub_extra
                    else (in_set & await _eval_spec_ids(db, dataset_id, sub_extra))
                )
                if not to_check:
                    continue
                ans_by_id = await _fetch_look_for_answers(db, dataset_id, sub_run_id, to_check)
                for iid in to_check:
                    if ans_by_id.get(iid) not in ("yes", "no"):
                        unanswered_all.add(iid)
        # Images that matched a target answer on any excluded run are excluded for that
        # answer, not counted as unanswered.
        only_unanswered = unanswered_all - matched_target_all
        unanswered_excluded = len(only_unanswered)
        candidates -= (matched_target_all | only_unanswered)

    after_combine_count = len(candidates)
    if not candidates:
        return MakeSetResult(
            members=(),
            after_combine_count=0,
            unanswered_excluded=unanswered_excluded,
        )

    # 3. Load candidate attributes (chunked) for ordering and optional grouping.
    rank_fields = [f for f, _d in rank_by]
    need_aesthetic_model = "aesthetic_score" in rank_fields
    cols = [Image.id, literal_column("images.rowid").label("rowid")]
    for field in rank_fields:
        cols.append(getattr(Image, field).label(field))
    if need_aesthetic_model:
        cols.append(Image.aesthetic_model.label("aesthetic_model"))
    if per == "folder":
        cols.append(Image.subfolder.label("subfolder"))
    elif per == "video":
        cols.append(Image.source_video_id.label("source_video_id"))

    row_by_id: dict[str, dict] = {}
    for chunk in chunked(list(candidates)):
        rows = (await db.execute(
            select(*cols).where(Image.dataset_id == dataset_id, Image.id.in_(chunk))
        )).mappings().all()
        for row in rows:
            row_by_id[row["id"]] = dict(row)

    # 4. Ordering: rank_by (averaged midrank percentiles), random shuffle, or default order.
    dropped_missing_score = 0
    missing_score_fields: tuple[tuple[str, int], ...] = ()
    mixed_aesthetic_models: tuple[str, ...] = ()
    ordered: list[tuple[str, float | None]] = []
    order_note = "dataset order"

    if rank_by:
        missing_per_field: dict[str, int] = {f: 0 for f in rank_fields}
        scored_ids: list[str] = []
        for iid, row in row_by_id.items():
            missing = False
            for field in rank_fields:
                if row[field] is None:
                    missing_per_field[field] += 1
                    missing = True
            if missing:
                dropped_missing_score += 1
            else:
                scored_ids.append(iid)
        missing_score_fields = tuple((f, c) for f, c in missing_per_field.items() if c > 0)
        if not scored_ids:
            return MakeSetResult(
                members=(),
                after_combine_count=after_combine_count,
                unanswered_excluded=unanswered_excluded,
                dropped_missing_score=dropped_missing_score,
                missing_score_fields=missing_score_fields,
                order_note="ranked by score",
            )
        if need_aesthetic_model:
            models = sorted({
                (row_by_id[iid].get("aesthetic_model") or "").strip()
                for iid in scored_ids
                if (row_by_id[iid].get("aesthetic_model") or "").strip()
            })
            if len(models) > 1:
                mixed_aesthetic_models = tuple(models)

        term_pcts: list[dict[str, float]] = [
            _midrank_percentiles(
                [(iid, float(row_by_id[iid][field])) for iid in scored_ids],
                descending=(direction == "desc"),
            )
            for field, direction in rank_by
        ]
        k_terms = float(len(rank_by))
        composite: dict[str, float] = {
            iid: sum(p[iid] for p in term_pcts) / k_terms
            for iid in scored_ids
        }

        def _rank_key(iid: str):
            row = row_by_id[iid]
            ties = tuple(
                -float(row[f]) if d == "desc" else float(row[f])
                for f, d in rank_by
            )
            return (-composite[iid], *ties, int(row["rowid"]))

        scored_ids.sort(key=_rank_key)
        ordered = [(iid, round(composite[iid], 4)) for iid in scored_ids]
        order_note = (
            "ranked by averaged score percentiles"
            if len(rank_by) > 1
            else f"ranked by {rank_by[0][0]}"
        )
    elif random_order:
        shuffled = sorted(row_by_id.keys(), key=lambda iid: _shuffle_key(seed, iid))
        ordered = [(iid, None) for iid in shuffled]
        order_note = "random order"
    else:
        # Preserve source rank when positive filters carry exactly one image_set or content_group.
        preserved_ranks: dict[str, int] | None = None
        reverse_rank = False
        positive_specs = [*all_of_specs, *any_of_specs]
        ranked_sources = [
            s for s in positive_specs
            if s.get("image_set") or s.get("content_group")
        ]
        unique_rank_keys = {
            (
                str(s["image_set"]) if s.get("image_set") else None,
                str(s["content_group"]) if s.get("content_group") else None,
                s.get("content_typical") if s.get("content_group") else None,
            )
            for s in ranked_sources
        }
        if len(unique_rank_keys) == 1:
            sole = ranked_sources[0]
            base_order_note = "dataset order"
            if sole.get("image_set"):
                sid = str(sole["image_set"])
                preserved_ranks = {}
                for chunk in chunked(list(row_by_id)):
                    rrows = (await db.execute(
                        select(ChatImageSetMember.image_id, ChatImageSetMember.rank)
                        .join(ChatImageSet, ChatImageSet.id == ChatImageSetMember.set_id)
                        .where(
                            ChatImageSetMember.set_id == sid,
                            ChatImageSet.dataset_id == dataset_id,
                            ChatImageSetMember.image_id.in_(chunk),
                        )
                    )).all()
                    for iid, rnk in rrows:
                        preserved_ranks[iid] = int(rnk)
                base_order_note = "source set rank"
            elif sole.get("content_group"):
                gid = str(sole["content_group"])
                reverse_rank = sole.get("content_typical") == "least"
                preserved_ranks = {}
                for chunk in chunked(list(row_by_id)):
                    rrows = (await db.execute(
                        select(ContentGroupMember.image_id, ContentGroupMember.rank)
                        .join(ContentGroup, ContentGroup.id == ContentGroupMember.group_id)
                        .join(ContentGrouping, ContentGrouping.id == ContentGroup.grouping_id)
                        .where(
                            ContentGroupMember.group_id == gid,
                            ContentGrouping.dataset_id == dataset_id,
                            ContentGroupMember.image_id.in_(chunk),
                        )
                    )).all()
                    for iid, rnk in rrows:
                        preserved_ranks[iid] = int(rnk)
                base_order_note = "least typical first" if reverse_rank else "most typical first"
            if preserved_ranks is not None:
                has_unranked = any(iid not in preserved_ranks for iid in row_by_id)
                order_note = f"{base_order_note}, then dataset order" if has_unranked else base_order_note

        if preserved_ranks is not None:
            def _src_key(iid: str):
                rnk = preserved_ranks.get(iid)
                if rnk is None:
                    return (1, 0, int(row_by_id[iid]["rowid"]))
                return (0, -rnk if reverse_rank else rnk, int(row_by_id[iid]["rowid"]))

            sorted_ids = sorted(row_by_id.keys(), key=_src_key)
        else:
            sorted_ids = sorted(row_by_id.keys(), key=lambda iid: int(row_by_id[iid]["rowid"]))
        ordered = [(iid, None) for iid in sorted_ids]

    # 5. Optional grouping (`per`) and slicing (`take` / `take_percent`).
    if per is None:
        keep_n = _slice_count(len(ordered), take, take_percent)
        members = tuple(
            (iid, None, None, score, rank)
            for rank, (iid, score) in enumerate(ordered[:keep_n])
        )
        return MakeSetResult(
            members=members,
            after_combine_count=after_combine_count,
            unanswered_excluded=unanswered_excluded,
            dropped_missing_score=dropped_missing_score,
            missing_score_fields=missing_score_fields,
            mixed_aesthetic_models=mixed_aesthetic_models,
            order_note=order_note,
        )

    ordered_ids = [iid for iid, _ in ordered]
    groups_of: dict[str, list[str]] = {}
    if per == "folder":
        for iid in ordered_ids:
            groups_of[iid] = [row_by_id[iid].get("subfolder") or ""]
    elif per == "video":
        for iid in ordered_ids:
            vid = row_by_id[iid].get("source_video_id")
            if vid:
                groups_of[iid] = [str(vid)]
    elif per == "label":
        by_img: dict[str, list[str]] = {}
        for chunk in chunked(ordered_ids):
            lrows = (await db.execute(
                select(ImageLabel.image_id, ImageLabel.label_id).where(ImageLabel.image_id.in_(chunk))
            )).all()
            for iid, lid in lrows:
                by_img.setdefault(iid, []).append(str(lid))
        for iid, lids in by_img.items():
            groups_of[iid] = sorted(set(lids))
    elif per == "content_group":
        assert active_grouping_id is not None
        by_img_cg: dict[str, list[str]] = {}
        for chunk in chunked(ordered_ids):
            cgrows = (await db.execute(
                select(ContentGroupMember.image_id, ContentGroupMember.group_id)
                .join(ContentGroup, ContentGroup.id == ContentGroupMember.group_id)
                .where(
                    ContentGroup.grouping_id == active_grouping_id,
                    ContentGroupMember.image_id.in_(chunk),
                )
            )).all()
            for iid, gid in cgrows:
                by_img_cg.setdefault(iid, []).append(str(gid))
        for iid, gids in by_img_cg.items():
            groups_of[iid] = sorted(set(gids))

    by_group: dict[str, list[tuple[str, float | None, int]]] = {}
    dropped_ungrouped = 0
    for orig_rank, (iid, score) in enumerate(ordered):
        gkeys = groups_of.get(iid)
        if not gkeys:
            dropped_ungrouped += 1
            continue
        for gkey in gkeys:
            by_group.setdefault(gkey, []).append((iid, score, orig_rank))

    sorted_group_keys = sorted(by_group.keys())
    group_idx_map = {gkey: idx for idx, gkey in enumerate(sorted_group_keys)}
    # Per-group top-N union: deduplicate overlapping memberships (labels / independent
    # content groups) keeping each image's best overall rank.
    picked: dict[str, tuple[int, float | None, int | None]] = {}
    for gkey in sorted_group_keys:
        items = by_group[gkey]
        cap = _slice_count(len(items), take, take_percent)
        g_idx = group_idx_map[gkey]
        for iid, score, orig_rank in items[:cap]:
            single_gid = g_idx if len(groups_of.get(iid, ())) == 1 else None
            if iid not in picked or orig_rank < picked[iid][0]:
                picked[iid] = (orig_rank, score, single_gid)

    over_cap_groups = 0
    if per in ("label", "content_group"):
        for gkey in sorted_group_keys:
            items = by_group[gkey]
            cap = _slice_count(len(items), take, take_percent)
            if sum(1 for iid, _score, _orig_rank in items if iid in picked) > cap:
                over_cap_groups += 1

    final_sorted = sorted(picked.items(), key=lambda kv: kv[1][0])
    members = tuple(
        (iid, gid, None, score, rank)
        for rank, (iid, (_orig_rank, score, gid)) in enumerate(final_sorted)
    )
    return MakeSetResult(
        members=members,
        after_combine_count=after_combine_count,
        unanswered_excluded=unanswered_excluded,
        dropped_missing_score=dropped_missing_score,
        missing_score_fields=missing_score_fields,
        dropped_ungrouped=dropped_ungrouped,
        group_count=len(by_group),
        over_cap_groups=over_cap_groups,
        mixed_aesthetic_models=mixed_aesthetic_models,
        order_note=order_note,
    )
