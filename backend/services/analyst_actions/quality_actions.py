"""Quality analyst actions: `score` and `delete_duplicate_copies` (`resolve_duplicates`)."""
from __future__ import annotations

import contextlib
import contextvars
from collections.abc import Iterator
from dataclasses import dataclass

from sqlalchemy import case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import Image
from backend.schemas.chat import ChoiceOptionOut, ChoiceOut
from backend.schemas.health import Finding
from backend.services.analyst_actions.contracts import (
    Outcome,
    Scope,
    _changed,
    _filtered,
    _ids_key,
    _parse_multi_choice,
    _plural,
    _scope_note,
)
from backend.utils import chunked

# --- score -------------------------------------------------------------------------------

# The Score images picker's names (`frontend/src/constants/aestheticModels.ts`), in its
# order. The server gives the options, so the card cannot offer a model the job refuses.
AESTHETIC_OPTIONS = (
    ("laion", "LAION (CLIP ViT-L/14)"),
    ("v2_5", "Aesthetic Predictor V2.5 (SigLIP)"),
)
# The check names the score job's own label uses, in the job's order.
_CHECK_ORDER = ("technical", "aesthetic", "watermark", "nsfw")
# Top-level scoring checks offered on non-finding cards (Decision 25 Step 10).
SCORE_CHECK_OPTIONS: tuple[tuple[str, str, str], ...] = (
    ("technical", "Technical", "Blur, noise, uniformity, color, and dataset-wide duplicate check."),
    ("aesthetic", "Aesthetic", "Requires picking an aesthetic model below."),
    ("watermark", "Watermark", "Detects watermarks."),
    ("nsfw", "NSFW", "Detects NSFW content."),
    ("embeddings", "CLIP embeddings", "Used by visual search, near-duplicates, and content groups."),
    ("dino", "DINOv2 embeddings", "Used by style similarity."),
)


async def _score_checks(db: AsyncSession, dataset_id: str, s: Scope) -> list[str]:
    """The checks a score action runs for a finding `s` (the user's ruling of 2026-12-05).

    An unscored finding runs the check that fills it. Stale scores run every check that
    wrote a score the scope holds, since an image loses its stale mark only when every
    score it holds is measured again in one job (`docs/dev/quality/scores-stale.md`
    § The clear predicate); with none held, the technical check alone, since any
    measurement clears an image with no scores."""
    if s.finding_id == "unscored_aesthetic":
        return ["aesthetic"]
    if s.finding_id == "unscored_technical":
        return ["technical"]
    from backend.routers.quality import _TECHNICAL_SCORE_COLUMNS

    technical = func.coalesce(*(getattr(Image, c) for c in sorted(_TECHNICAL_SCORE_COLUMNS)))
    row = (await db.execute(_filtered(select(
        func.count(technical), func.count(Image.aesthetic_score),
        func.count(Image.watermark_score), func.count(Image.nsfw_score),
    ), dataset_id, s))).one()
    held = {"technical": row[0], "aesthetic": row[1], "watermark": row[2], "nsfw": row[3]}
    checks = [c for c in _CHECK_ORDER if held[c]]
    return checks or ["technical"]


async def _score_missing_note(db: AsyncSession, dataset_id: str, s: Scope) -> str:
    """Summarize which checks images in `s` are currently missing, for a non-finding card."""
    from backend.routers.quality import _TECHNICAL_SCORE_COLUMNS

    missing_tech = or_(*(getattr(Image, c).is_(None) for c in sorted(_TECHNICAL_SCORE_COLUMNS)))
    row = (await db.execute(_filtered(select(
        func.coalesce(func.sum(case((missing_tech, 1), else_=0)), 0),
        func.coalesce(func.sum(case((Image.aesthetic_score.is_(None), 1), else_=0)), 0),
        func.coalesce(func.sum(case((Image.watermark_score.is_(None), 1), else_=0)), 0),
        func.coalesce(func.sum(case((Image.nsfw_score.is_(None), 1), else_=0)), 0),
        func.coalesce(func.sum(case((Image.clip_embedding.is_(None), 1), else_=0)), 0),
        func.coalesce(func.sum(case((Image.dino_embedding.is_(None), 1), else_=0)), 0),
    ), dataset_id, s))).one()
    labels = ("technical", "aesthetic", "watermark", "NSFW", "CLIP", "DINOv2")
    parts = [f"{int(n)} {lbl}" for n, lbl in zip(row, labels) if int(n) > 0]
    if parts:
        return "Missing in scope: " + ", ".join(parts) + "."
    return "Every image in scope already has all scores; ticking a check re-scores it."


async def _aesthetic_split(db: AsyncSession, dataset_id: str, s: Scope) -> dict[str, int]:
    """How many images in the scope each aesthetic model scored, largest first."""
    rows = (await db.execute(_filtered(
        select(Image.aesthetic_model, func.count(Image.id)).where(Image.aesthetic_score.isnot(None)),
        dataset_id, s,
    ).group_by(Image.aesthetic_model))).all()
    return dict(sorted(((m or "unknown", int(n)) for m, n in rows), key=lambda kv: (-kv[1], kv[0])))


async def _score_choices(db: AsyncSession, dataset_id: str, s: Scope) -> list[ChoiceOut]:
    valid = [v for v, _ in AESTHETIC_OPTIONS]
    if s.kind == "finding":
        if "aesthetic" not in await _score_checks(db, dataset_id, s):
            return []
        default = note = None
        if s.finding_id == "stale_scores":
            # Pre-select the model most of the scope already used (the user's ruling of
            # 2026-12-05). A marker no picker offers (`laion_gelu`) is shown, never chosen.
            split = await _aesthetic_split(db, dataset_id, s)
            default = next((m for m in split if m in valid), None)
            if split:
                note = "Scored now with " + ", ".join(f"{n} {m}" for m, n in split.items()) + "."
        return [ChoiceOut(
            key="aesthetic_model", label="Aesthetic model",
            options=[ChoiceOptionOut(value=v, label=label) for v, label in AESTHETIC_OPTIONS],
            default=default, note=note,
        )]
    split = await _aesthetic_split(db, dataset_id, s)
    model_default = next((m for m in split if m in valid), None)
    model_note = ("Scored now with " + ", ".join(f"{n} {m}" for m, n in split.items()) + ".") if split else None
    return [
        ChoiceOut(
            key="checks", label="Checks to run",
            options=[ChoiceOptionOut(value=v, label=label, note=opt_note)
                     for v, label, opt_note in SCORE_CHECK_OPTIONS],
            default=None, note=await _score_missing_note(db, dataset_id, s), multiple=True,
        ),
        ChoiceOut(
            key="aesthetic_model", label="Aesthetic model",
            options=[ChoiceOptionOut(value=v, label=label) for v, label in AESTHETIC_OPTIONS],
            default=model_default, note=model_note, when_key="checks", when_value="aesthetic",
        ),
    ]


async def _score_detail(db: AsyncSession, dataset_id: str, s: Scope) -> dict:
    if s.kind == "finding":
        return {"checks": await _score_checks(db, dataset_id, s)}
    return {"notes": await _scope_note(db, dataset_id, s)}


async def _score_execute(
    db: AsyncSession, dataset_id: str, s: Scope, ids: list[str], choice: dict, *,
    action_id: int, confirmed: dict,
) -> Outcome:
    """Queue the score job the Quality page's Score images button queues, on exactly
    `ids`, running the checks the card listed (or for a non-finding scope, the checks the
    user picked on the card). The queue has one worker, so this never waits for it: the
    action is done when the job is queued, and the card follows the job.

    On a finding scope, the checks are worked out again here, on the scope the snapshot
    saw. If they differ from the ones confirmed (the images gained a watermark score, or
    an aesthetic score when the card asked for no model), nothing runs: each check loads a
    model, and the user agreed to a list (the user's rulings 2 and 4)."""
    from backend.routers.quality import ScoreRequest, start_score_job

    model = choice.get("aesthetic_model")
    if s.kind == "finding":
        checks = await _score_checks(db, dataset_id, s)
        if checks != confirmed.get("checks") or ("aesthetic" in checks and model is None):
            return Outcome("failed", error="The images changed after you confirmed, so scoring them now needs "
                                           f"other checks ({', '.join(checks)}). Nothing was scored; ask again.")
    else:
        valid_checks = {v for v, _, _ in SCORE_CHECK_OPTIONS}
        checks = _parse_multi_choice(choice.get("checks"))
        if not checks or any(c not in valid_checks for c in checks) or ("aesthetic" in checks and model is None):
            return Outcome("failed", error="The checks chosen for this action are no longer valid. Nothing was "
                                           "scored; ask again.")
    body = ScoreRequest(
        dataset_id=dataset_id, image_ids=ids,
        run_technical="technical" in checks, run_aesthetic="aesthetic" in checks,
        aesthetic_model=model or "laion",
        run_watermark="watermark" in checks, run_nsfw="nsfw" in checks,
        run_embeddings="embeddings" in checks, run_dino="dino" in checks,
    )
    res = await start_score_job(db, body, label_prefix="Analyst: ", extra_config={"analyst_action_id": action_id})
    if res.get("job_id") is None:
        # None of the ids was left: deleted since the snapshot.
        return Outcome("stale", error="None of the images was left to score by the time the action ran.")
    return Outcome("done", result={"images": len(ids), "checks": checks, "score_job_id": res.get("job_id"),
                                   "aesthetic_model": model if "aesthetic" in checks else None})


def _score_title(s: Scope, n: int) -> str:
    if s.kind != "finding":
        return f"Score {_plural(n)}"
    if s.finding_id == "stale_scores":
        return f"Re-score {_plural(n, 'image')} with stale scores"
    kind = "aesthetic" if s.finding_id == "unscored_aesthetic" else "technical"
    return f"Score {_plural(n, 'image')} with no {kind} score"


# --- delete_duplicate_copies -----------------------------------------------------------
# The user's ruling 6 of 2026-12-06: the survivor of each group is a card choice, Keep
# best or Keep first, the Quality page's two bulk buttons, with their rules (QualityPage's
# `bulkPlans` and `rankForKeepBest`): Keep best ranks by aesthetic score, unscored last,
# and skips a group with nothing scored or scored by two models. The groups come from the
# route the Quality page reads, and the delete goes through the route its buttons call.


@dataclass
class _DupPlan:
    groups: int = 0
    rootless: int = 0
    first: tuple[list[str], list[str]] = ((), ())  # keep ids, delete ids
    best: tuple[list[str], list[str]] = ((), ())
    best_groups: int = 0
    # Roots Keep best deletes, where a copy scored higher: the finding's filter (and so
    # Show images) lists only the flagged copies, so the card says so.
    best_roots_deleted: int = 0
    skipped_unscored: int = 0
    skipped_mixed: int = 0
    same_source: int = 0
    edited: int = 0


def _rank_best(group: list[dict]) -> list[dict]:
    """`QualityPage.rankForKeepBest`: score descending, unscored last in their order.
    Stable, as the page's sort is."""
    return sorted(group, key=lambda m: (m["aesthetic_score"] is None, -(m["aesthetic_score"] or 0.0)))


# The plans one `_one_scan` block has worked out, by dataset; None outside a block.
_dup_plans: contextvars.ContextVar[dict[str, _DupPlan] | None] = contextvars.ContextVar("_dup_plans", default=None)


@contextlib.contextmanager
def _one_scan() -> Iterator[None]:
    """Inside the block, `_dup_plan` scans a dataset's duplicate groups once and hands the
    same plan to every caller. A card's choices, detail and refusals each ask for it, and
    without this one preview ran the whole group scan three times, and a confirm three
    more.

    Only for code that changes no duplicate in between: a preview, a confirm up to its
    queued job, and the job's reads before its delete. The plan is dropped with the
    block, never kept on the session, so the next request scans again."""
    if _dup_plans.get() is not None:
        yield  # an outer block already holds the plans
        return
    token = _dup_plans.set({})
    try:
        yield
    finally:
        _dup_plans.reset(token)


async def _dup_plan(db: AsyncSession, dataset_id: str) -> _DupPlan:
    held = _dup_plans.get()
    if held is not None and dataset_id in held:
        return held[dataset_id]
    plan = await _scan_dup_plan(db, dataset_id)
    if held is not None:
        held[dataset_id] = plan
    return plan


async def _scan_dup_plan(db: AsyncSession, dataset_id: str) -> _DupPlan:
    from backend.routers.quality import get_duplicates

    groups = (await get_duplicates(dataset_id, db))["groups"]
    plan = _DupPlan(groups=len(groups))
    first_keep, first_del, best_keep, best_del = [], [], [], []
    for g in groups:
        if not any(m["kept"] for m in g):
            plan.rootless += 1
        first_keep.append(g[0]["id"])
        first_del += [m["id"] for m in g[1:]]
        video = g[0]["source_video_id"]
        if video and all(m["source_video_id"] == video for m in g):
            plan.same_source += 1
        if not any(m["aesthetic_score"] is not None for m in g):
            plan.skipped_unscored += 1
        elif len({m["aesthetic_model"] for m in g if m["aesthetic_model"]}) > 1:
            plan.skipped_mixed += 1
        else:
            ranked = _rank_best(g)
            best_keep.append(ranked[0]["id"])
            best_del += [m["id"] for m in ranked[1:]]
            plan.best_roots_deleted += sum(1 for m in ranked[1:] if m["kept"])
            plan.best_groups += 1
    plan.first = (first_keep, first_del)
    plan.best = (best_keep, best_del)
    members = first_keep + first_del
    for chunk in chunked(members):
        plan.edited += int(await db.scalar(
            select(func.count(Image.id)).where(Image.id.in_(chunk), Image.scores_stale == True)  # noqa: E712
        ) or 0)
    return plan


def _groups(n: int) -> str:
    return _plural(n, "group")


async def _dup_choices(db: AsyncSession, dataset_id: str, f: Finding) -> list[ChoiceOut]:
    plan = await _dup_plan(db, dataset_id)
    first = ChoiceOptionOut(value="first", label=f"Keep first: delete {_plural(len(plan.first[1]), 'image')} "
                                                 f"in {_groups(plan.groups)}")
    skipped = plan.skipped_unscored + plan.skipped_mixed
    if not plan.best_groups:
        return [ChoiceOut(
            key="keep", label="Which image each group keeps", options=[first], default="first",
            note="Keep best needs an aesthetic score from one model, and no group has one. "
                 "Keep first keeps the image the scan saw first.",
        )]
    best = ChoiceOptionOut(value="best", label=f"Keep best: delete {_plural(len(plan.best[1]), 'image')} "
                                               f"in {_groups(plan.best_groups)}"
                                               + (f", skip {skipped}" if skipped else ""))
    why = []
    if plan.skipped_unscored:
        why.append(f"{_groups(plan.skipped_unscored)} with nothing scored")
    if plan.skipped_mixed:
        why.append(f"{_groups(plan.skipped_mixed)} scored by two aesthetic models")
    note = "Keep best keeps each group's highest aesthetic score"
    note += f", and skips {' and '.join(why)}." if why else "."
    note += " Keep first keeps the image the scan saw first."
    return [ChoiceOut(key="keep", label="Which image each group keeps", options=[best, first],
                      default="best", note=note)]


async def _dup_detail(db: AsyncSession, dataset_id: str, f: Finding) -> dict:
    plan = await _dup_plan(db, dataset_id)
    notes = ["Deletes the image files. The snapshot keeps them, so a restore brings them back."]
    if plan.same_source:
        notes.append(f"{_groups(plan.same_source)} {'is' if plan.same_source == 1 else 'are'} frames of one "
                     "video. Frames of a held shot can look alike without being duplicates; check with Show images.")
    if plan.best_roots_deleted:
        n = plan.best_roots_deleted
        notes.append(f"Keep best also deletes {_plural(n, 'image')} the scan kept, where a copy scored higher; "
                     "Show images lists the copies only.")
    if plan.edited:
        notes.append(f"{_plural(plan.edited, 'image')} in these groups {'was' if plan.edited == 1 else 'were'} "
                     "edited after being scored, so the grouping may be out of date. The technical check on "
                     "Score images scans for duplicates again.")
    return {
        "groups": plan.groups,
        "keep_first": {"delete": len(plan.first[1]), "ids_key": _ids_key(*plan.first)},
        "keep_best": {"delete": len(plan.best[1]), "groups": plan.best_groups,
                      "skipped_unscored": plan.skipped_unscored, "skipped_mixed": plan.skipped_mixed,
                      "ids_key": _ids_key(*plan.best)},
        "notes": notes,
    }


def _rootless_msg(n: int) -> str:
    return (f"{_groups(n)} lost the image the scan kept, so which copy to keep is unknown. Scan for duplicates "
            "again first: run the technical check on Score images.")


async def _dup_refusals(db: AsyncSession, dataset_id: str, f: Finding) -> list[str]:
    plan = await _dup_plan(db, dataset_id)
    return [_rootless_msg(plan.rootless)] if plan.rootless else []


async def _dup_execute(
    db: AsyncSession, dataset_id: str, f: Finding, ids: list[str], choice: dict, *,
    action_id: int, confirmed: dict,
) -> Outcome:
    """Resolve every group through `quality.resolve_duplicates`, the route the Quality
    page's Keep best and Keep first call, keeping one image per group. A file in use or
    one that would not delete is kept, and so is its group (`resolve_duplicates`)."""
    from backend.routers.quality import DuplicateResolve, resolve_duplicates

    with _one_scan():
        if await _dup_detail(db, dataset_id, f) != confirmed:
            return _changed("deleted")
        plan = await _dup_plan(db, dataset_id)
    if plan.rootless:
        return Outcome("failed", error=_rootless_msg(plan.rootless) + " Nothing was deleted.")
    mode = choice.get("keep", "first")
    keep, delete = plan.best if mode == "best" else plan.first
    if not delete:
        return Outcome("stale", error="No group was left to resolve by the time the action ran.")
    res = await resolve_duplicates(DuplicateResolve(keep_ids=list(keep), delete_ids=list(delete)), db)
    deleted, in_use, failed = int(res["deleted"]), int(res["in_use"]), int(res["failed"])
    groups = plan.best_groups if mode == "best" else plan.groups
    result = {"deleted": deleted, "in_use": in_use, "failed": failed, "keep": mode, "groups": groups,
              "summary": f"Deleted {_plural(deleted, 'image')} in {_groups(groups)}, keeping the "
                         f"{'best' if mode == 'best' else 'first'} of each."}
    if deleted == len(delete):
        return Outcome("done", result=result)
    error = _dup_shortfall(len(delete), deleted, in_use, failed)
    return Outcome("partial" if deleted else "failed", result=result, error=error, not_done=len(delete) - deleted)


def _dup_shortfall(planned: int, deleted: int, in_use: int, failed: int) -> str:
    """Why fewer were deleted than planned. `resolve_duplicates` keeps a file in use or
    one that would not delete, and skips a row already gone without counting it."""
    gone = max(planned - deleted - in_use - failed, 0)
    bits = [b for n, b in ((in_use, f"{in_use} in use"), (failed, f"{failed} would not delete"),
                           (gone, f"{gone} already gone")) if n]
    head = f"Deleted {deleted} of {planned}." if deleted else "Nothing was deleted."
    tail = " Those files are kept." if in_use or failed else ""
    return f"{head} Not deleted: {', '.join(bits)}.{tail}"


def _dup_title(finding_id: str, n: int) -> str:
    return f"Delete duplicates, keeping one image per group ({n} {'copy' if n == 1 else 'copies'} found)"
