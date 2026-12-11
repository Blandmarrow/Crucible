"""Analyst actions (M12 phase 4): the `crucible-actions` block at the end of a reply,
parsed into actions the user confirms one by one. A confirmed action takes a snapshot
first, so a bad one is a restore away, unless the user turned that off in Settings ->
Analyst; the one that deletes files always does. See docs/dev/analyst/actions.md.

The model names an action and a finding, nothing else: never a path, a filter or SQL
(decision 21). The action's scope is the finding's own `filter_spec`, and the action
calls the service the UI's own route calls, never a parallel path.

The block is written by a model that may be small, so parsing is forgiving about form
(case, list markers, a colon, `[[finding:id]]` around the id) and strict about meaning:
an unknown action or finding, or a finding the action does not take, is dropped.
"""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import hashlib
import logging
import re
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import and_, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import BackgroundJob, Chat, ChatAction, ChatMessage, Image
from backend.schemas.chat import ActionConfirm, ChoiceOptionOut, ChoiceOut
from backend.schemas.health import Finding
from backend.services import health_service
from backend.services.dataset_busy import busy, ensure_not_busy
from backend.services.gate_flags import REJECTS_FOLDER
from backend.utils import chunked, join_subfolder

logger = logging.getLogger(__name__)

JOB_TYPE = "analyst_action"

# The block: the fence's info string, then everything to a closing fence at the start of
# a line, or the end (a reply that never closed it). Shaped as `note_proposals.BLOCK_RE`.
BLOCK_RE = re.compile(
    r"```[ \t]*crucible-actions[ \t]*\r?\n(.*?)(?:^[ \t]*```|\Z)",
    re.DOTALL | re.IGNORECASE | re.MULTILINE,
)
_LIST_MARKER = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+")
# `[[finding:id]]`, `finding:id` or a bare id; the id as `health_service` writes them.
_FINDING = r"(?:\[\[\s*finding\s*:\s*(?P<a>[a-z0-9_]+)\s*\]\]|finding\s*:\s*(?P<b>[a-z0-9_]+)|(?P<c>[a-z0-9_]+))"

# One reply proposes a few actions, not a plan of work.
MAX_ACTIONS = 5

VERSIONING_OFF_MSG = ("Versioning is off, and this action takes a snapshot first. Turn versioning on in Settings, "
                      "or turn off \"Take a snapshot before each action\" in Settings \u2192 Analyst.")
VERSIONING_OFF_ALWAYS_MSG = ("Versioning is off, and this action always takes a snapshot first, since it deletes "
                             "files. Turn versioning on in Settings.")
SNAPSHOT_CHANGED_MSG = ("The snapshot setting has changed since the card was shown. "
                        "Check whether a snapshot will be taken, and confirm again.")
CHANGED_MSG = "This suggestion has changed since; reload the chat."
STOPPED_MSG = "The action was stopped before it finished. Check its snapshot on the Versions page."
STOPPED_NO_SNAPSHOT_MSG = ("The action was stopped before it finished, and it took no snapshot. "
                           "Check what it changed.")
STOPPED_EARLY_MSG = "The action was stopped before it changed anything. Nothing was done."
INTERRUPTED_EARLY_MSG = "Crucible stopped before this action changed anything. Nothing was done."
INTERRUPTED_NO_SNAPSHOT_MSG = ("Crucible stopped while this action was waiting or running, and it took no "
                               "snapshot. Some of it may have been done; check what it changed.")
IN_FLIGHT_MSG = ("An earlier action like this one still has a job waiting or running on this dataset. "
                 "Confirm this one once that job has finished.")


# --- The registry ----------------------------------------------------------------------


@dataclass
class Outcome:
    """What an action's `execute` did. `status` follows the counts, not only exceptions
    (PM-023): `partial` when some images failed or were in use."""
    status: str  # done | partial | failed, or stale when nothing was left to act on
    result: dict = field(default_factory=dict)
    error: str | None = None
    # How many images a `partial` left undone: its job's `failed_count` (`_note_partial`).
    not_done: int = 0


@dataclass(frozen=True)
class Action:
    """One action the analyst can propose. A closed registry, like
    `analyst_tools.TOOLS`: an action not in it is dropped by the parser and refused by
    confirm.

    - `findings`: the finding ids it takes; its scope is the finding's `filter_spec`.
    - `prompt`: Crucible's words for the model, what the action does.
    - `title(finding_id, n)`: the card's heading.
    - `scope_count` / `scope_ids`: the images it would act on now, counted by the
      action itself and never by `finding.count` (a duplicates finding counts groups).
    - `choices`: what the card asks the user to pick, from options the server gives.
    - `detail`: action-specific facts for the card (which checks a score runs), and
      `notes`, sentences the card shows as they are. Pinned at confirm: the job runs
      only what the card showed.
    - `refusals`: why the action cannot run now, beside the ones every action shares
      (versioning off, a busy dataset, the cap). Each leaves the card pending.
    - `execute`: runs it on ids already resolved after the snapshot, with the choice
      and the `detail` the user confirmed. When what it would do now differs from that
      detail (a check the card did not list), it refuses rather than run it.
    - `queues_job`: `execute` hands the work to a job of its own and returns. Its images
      then still match the finding until that job reaches them, so a second action on
      the finding is refused while the first is in flight (`_in_flight`).
    - `snapshot`: "setting" takes one when the user's setting says so (on by default);
      "always" takes one whatever it says, for the action that deletes files (ruling 5
      of 2026-12-10). Decided by `_snapshot_plan` and pinned at confirm.
    """
    name: str
    findings: frozenset[str]
    prompt: str
    title: Callable[[str, int], str]
    execute: Callable[..., Awaitable[Outcome]]
    choices: Callable[[AsyncSession, str, Finding], Awaitable[list[ChoiceOut]]] | None = None
    detail: Callable[[AsyncSession, str, Finding], Awaitable[dict]] | None = None
    scope_count: Callable[[AsyncSession, str, Finding], Awaitable[int]] | None = None
    scope_ids: Callable[[AsyncSession, str, Finding], Awaitable[list[str]]] | None = None
    refusals: Callable[[AsyncSession, str, Finding], Awaitable[list[str]]] | None = None
    queues_job: bool = False
    snapshot: str = "setting"

    async def count(self, db: AsyncSession, dataset_id: str, f: Finding) -> int:
        return await (self.scope_count or _filter_count)(db, dataset_id, f)

    async def ids(self, db: AsyncSession, dataset_id: str, f: Finding) -> list[str]:
        return await (self.scope_ids or _filter_ids)(db, dataset_id, f)

    async def choices_for(self, db: AsyncSession, dataset_id: str, f: Finding) -> list[ChoiceOut]:
        return await self.choices(db, dataset_id, f) if self.choices else []

    async def detail_for(self, db: AsyncSession, dataset_id: str, f: Finding) -> dict:
        return await self.detail(db, dataset_id, f) if self.detail else {}

    async def refusals_for(self, db: AsyncSession, dataset_id: str, f: Finding) -> list[str]:
        return await self.refusals(db, dataset_id, f) if self.refusals else []


# --- Scope -------------------------------------------------------------------------------
# The filter builder lives in the images router and is imported late, as
# `analyst_tools._sample_captions` does: nothing moves out of `images.py` (decision 21's
# amendment of 2026-11-19).


def _params(dataset_id: str, f: Finding):
    from backend.schemas.image import ImageIdsParams

    return ImageIdsParams(dataset_id=dataset_id, **f.filter_spec.model_dump(exclude_none=True))


def _filtered(query, dataset_id: str, f: Finding):
    from backend.routers.images import _apply_image_filters

    return _apply_image_filters(query, _params(dataset_id, f))


async def _filter_count(db: AsyncSession, dataset_id: str, f: Finding) -> int:
    return int(await db.scalar(_filtered(select(func.count(Image.id)), dataset_id, f)) or 0)


async def _filter_ids(db: AsyncSession, dataset_id: str, f: Finding) -> list[str]:
    from backend.routers.images import _ordered_ids_query

    return list((await db.execute(_ordered_ids_query(_params(dataset_id, f)))).scalars().all())


def _cap() -> int:
    from backend.routers.images import SELECT_ALL_ID_CAP

    return SELECT_ALL_ID_CAP


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


# --- score -------------------------------------------------------------------------------

# The Score images picker's names (`frontend/src/constants/aestheticModels.ts`), in its
# order. The server gives the options, so the card cannot offer a model the job refuses.
AESTHETIC_OPTIONS = (
    ("laion", "LAION (CLIP ViT-L/14)"),
    ("v2_5", "Aesthetic Predictor V2.5 (SigLIP)"),
)
# The check names the score job's own label uses, in the job's order.
_CHECK_ORDER = ("technical", "aesthetic", "watermark", "nsfw")


async def _score_checks(db: AsyncSession, dataset_id: str, f: Finding) -> list[str]:
    """The checks a score action runs for `f` (the user's ruling of 2026-12-05).

    An unscored finding runs the check that fills it. Stale scores run every check that
    wrote a score the scope holds, since an image loses its stale mark only when every
    score it holds is measured again in one job (`docs/dev/quality/scores-stale.md`
    § The clear predicate); with none held, the technical check alone, since any
    measurement clears an image with no scores."""
    if f.id == "unscored_aesthetic":
        return ["aesthetic"]
    if f.id == "unscored_technical":
        return ["technical"]
    from backend.routers.quality import _TECHNICAL_SCORE_COLUMNS

    technical = func.coalesce(*(getattr(Image, c) for c in sorted(_TECHNICAL_SCORE_COLUMNS)))
    row = (await db.execute(_filtered(select(
        func.count(technical), func.count(Image.aesthetic_score),
        func.count(Image.watermark_score), func.count(Image.nsfw_score),
    ), dataset_id, f))).one()
    held = {"technical": row[0], "aesthetic": row[1], "watermark": row[2], "nsfw": row[3]}
    checks = [c for c in _CHECK_ORDER if held[c]]
    return checks or ["technical"]


async def _aesthetic_split(db: AsyncSession, dataset_id: str, f: Finding) -> dict[str, int]:
    """How many images in the scope each aesthetic model scored, largest first."""
    rows = (await db.execute(_filtered(
        select(Image.aesthetic_model, func.count(Image.id)).where(Image.aesthetic_score.isnot(None)),
        dataset_id, f,
    ).group_by(Image.aesthetic_model))).all()
    return dict(sorted(((m or "unknown", int(n)) for m, n in rows), key=lambda kv: (-kv[1], kv[0])))


async def _score_choices(db: AsyncSession, dataset_id: str, f: Finding) -> list[ChoiceOut]:
    if "aesthetic" not in await _score_checks(db, dataset_id, f):
        return []
    valid = [v for v, _ in AESTHETIC_OPTIONS]
    default = note = None
    if f.id == "stale_scores":
        # Pre-select the model most of the scope already used (the user's ruling of
        # 2026-12-05). A marker no picker offers (`laion_gelu`) is shown, never chosen.
        split = await _aesthetic_split(db, dataset_id, f)
        default = next((m for m in split if m in valid), None)
        if split:
            note = "Scored now with " + ", ".join(f"{n} {m}" for m, n in split.items()) + "."
    return [ChoiceOut(
        key="aesthetic_model", label="Aesthetic model",
        options=[ChoiceOptionOut(value=v, label=label) for v, label in AESTHETIC_OPTIONS],
        default=default, note=note,
    )]


async def _score_detail(db: AsyncSession, dataset_id: str, f: Finding) -> dict:
    return {"checks": await _score_checks(db, dataset_id, f)}


async def _score_execute(
    db: AsyncSession, dataset_id: str, f: Finding, ids: list[str], choice: dict, *,
    action_id: int, confirmed: dict,
) -> Outcome:
    """Queue the score job the Quality page's Score images button queues, on exactly
    `ids`, running the checks the card listed. The queue has one worker, so this never
    waits for it: the action is done when the job is queued, and the card follows the job.

    The checks are worked out again here, on the scope the snapshot saw. If they differ
    from the ones confirmed (the images gained a watermark score, or an aesthetic score
    when the card asked for no model), nothing runs: each check loads a model, and the
    user agreed to a list (the user's rulings 2 and 4)."""
    from backend.routers.quality import ScoreRequest, start_score_job

    checks = await _score_checks(db, dataset_id, f)
    model = choice.get("aesthetic_model")
    if checks != confirmed.get("checks") or ("aesthetic" in checks and model is None):
        return Outcome("failed", error="The images changed after you confirmed, so scoring them now needs "
                                       f"other checks ({', '.join(checks)}). Nothing was scored; ask again.")
    body = ScoreRequest(
        dataset_id=dataset_id, image_ids=ids,
        run_technical="technical" in checks, run_aesthetic="aesthetic" in checks,
        aesthetic_model=model or "laion",
        run_watermark="watermark" in checks, run_nsfw="nsfw" in checks,
    )
    res = await start_score_job(db, body, label_prefix="Analyst: ", extra_config={"analyst_action_id": action_id})
    if res.get("job_id") is None:
        # None of the ids was left: deleted since the snapshot.
        return Outcome("stale", error="None of the images was left to score by the time the action ran.")
    return Outcome("done", result={"images": len(ids), "checks": checks, "score_job_id": res.get("job_id"),
                                   "aesthetic_model": model if "aesthetic" in checks else None})


def _score_title(finding_id: str, n: int) -> str:
    if finding_id == "stale_scores":
        return f"Re-score {_plural(n, 'image')} with stale scores"
    kind = "aesthetic" if finding_id == "unscored_aesthetic" else "technical"
    return f"Score {_plural(n, 'image')} with no {kind} score"


def _ids_key(*id_lists) -> str:
    """A short fingerprint of exactly which images, for a `detail`: counts can stay the
    same while the images change (a re-scan between confirm and the job regroups the
    duplicates), and the job must act on the images the card's numbers were about."""
    h = hashlib.sha256()
    for ids in id_lists:
        h.update(",".join(sorted(ids)).encode())
        h.update(b"|")
    return h.hexdigest()[:16]


def _changed(verb: str) -> Outcome:
    return Outcome("failed", error=f"The images changed after you confirmed, so this is no longer what the card "
                                   f"showed. Nothing was {verb}; ask again.")


# --- move_to_rejects -------------------------------------------------------------------
# The user's rulings 7 and 8 of 2026-12-06: an image is filed under `rejects/<its own
# folder>`, the shape the run gate files under, and flagged `gate_rejected` as the gate
# flags its rejects, so an export and a folder's kept count leave it out. Subfolders are
# database labels, so no file moves and nothing is deleted.

# The card's words for each flag finding: (one, many).
_REJECT_WORDS: dict[str, tuple[str, str]] = {
    "blurry": ("blurry image", "blurry images"),
    "noisy": ("noisy image", "noisy images"),
    "uniform": ("near-uniform image", "near-uniform images"),
    "watermarked": ("watermarked image", "watermarked images"),
    "nsfw": ("image flagged NSFW", "images flagged NSFW"),
    "ai_artifacts": ("image with AI artifacts", "images with AI artifacts"),
}


def _rejects_title(finding_id: str, n: int) -> str:
    one, many = _REJECT_WORDS.get(finding_id, ("flagged image", "flagged images"))
    return f"Move {n} {one if n == 1 else many} to rejects/"


async def _rejects_folders(db: AsyncSession, dataset_id: str, f: Finding) -> dict[str, int]:
    """Where the scope's images would be filed, with how many go to each."""
    rows = (await db.execute(
        _filtered(select(Image.subfolder, func.count(Image.id)), dataset_id, f).group_by(Image.subfolder)
    )).all()
    out: dict[str, int] = {}
    for sub, n in rows:
        target = join_subfolder(REJECTS_FOLDER, sub or "")
        out[target] = out.get(target, 0) + int(n)
    return dict(sorted(out.items()))


async def _rejects_detail(db: AsyncSession, dataset_id: str, f: Finding) -> dict:
    folders = await _rejects_folders(db, dataset_id, f)
    shown = ", ".join(f"{t}/" for t in list(folders)[:3]) + (", …" if len(folders) > 3 else "")
    where = (f"Files them in {shown}" if len(folders) <= 1
             else f"Files them in {len(folders)} folders ({shown})")
    return {
        "folders": folders,
        "ids_key": _ids_key(await _filter_ids(db, dataset_id, f)),
        "notes": [f"{where}, so each image keeps its own folder inside {REJECTS_FOLDER}/, and flags them so an "
                  "export and a folder's kept count leave them out. No file is moved or deleted."],
    }


async def _rejects_execute(
    db: AsyncSession, dataset_id: str, f: Finding, ids: list[str], choice: dict, *,
    action_id: int, confirmed: dict,
) -> Outcome:
    """Flag and file `ids` as the gate files its rejects (`run_gate.apply_gate`): every
    move staged with `commit=False`, then one commit, so the action moves all of them or
    none. `clear_gate_flags=False`, as the gate passes it: the flags just set are on
    images still outside `rejects/` until the last move is staged."""
    from backend.services.dataset_service import refresh_stats
    from backend.services.image_move import move_to_subfolder

    if await _rejects_detail(db, dataset_id, f) != confirmed:
        return _changed("moved")
    reason = health_service.FLAG_FINDING_KEYS[f.id]
    by_target: dict[str, list[str]] = {}
    for chunk in chunked(ids):
        images = (await db.execute(
            select(Image).where(Image.id.in_(chunk), Image.dataset_id == dataset_id)
        )).scalars().all()
        for img in images:
            flags = dict(img.quality_flags or {})
            reasons = [r for r in (flags.get("gate_reasons") or []) if r != reason] + [reason]
            # Copied and reassigned: an in-place edit of a loaded JSON value is not seen
            # as a change, and the UPDATE would be skipped (CLAUDE.md).
            img.quality_flags = {**flags, "gate_rejected": True, "gate_reasons": reasons}
            by_target.setdefault(join_subfolder(REJECTS_FOLDER, img.subfolder or ""), []).append(img.id)
    moved = 0
    for target, target_ids in sorted(by_target.items()):
        res = await move_to_subfolder(db, target_ids, target, rename_on_move=False, commit=False,
                                      clear_gate_flags=False)
        moved += res["moved"]
    await db.commit()
    try:
        # `move_to_subfolder` leaves the stats to its caller.
        await refresh_stats(db, dataset_id)
    except Exception:
        logger.warning("analyst action %s: refreshing stats after the move failed", action_id, exc_info=True)
    if not moved:
        return Outcome("stale", error="None of the images was left to move by the time the action ran.")
    return Outcome("done", result={
        "moved": moved, "folders": sorted(by_target),
        "summary": f"Moved {_plural(moved, 'image')} to {REJECTS_FOLDER}/ and flagged them.",
    })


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


# --- caption_uncaptioned ---------------------------------------------------------------
# The user's rulings 10 to 13 of 2026-12-06: the job runs the Captioning page's saved
# setup (`caption_setup`), with ruling 10's overrides; the model is a card choice from the
# server's list, started on the saved model; and a remote or billed provider gets a
# warning on the card and nothing more.

_PROMPT_SHOWN = 80
_CLEANUPS = (
    ("strip_refusals", "strip refusals"), ("strip_thinking", "strip thinking"),
    ("strip_underscores", "replace underscores"), ("strip_hedges", "strip hedges"),
    ("dedupe_tags", "remove duplicate tags"),
)


def _caption_title(finding_id: str, n: int) -> str:
    return f"Caption {_plural(n, 'image')} with no caption"


def _option_note(model: str, setup) -> str:
    from backend.services.caption_setup import prompt_styles, style_for, takes_prompt

    if model.startswith("wd14:"):
        note = f"Writes tags at threshold {setup.wd14_threshold:g}."
    else:
        style, changed = style_for(model, setup)
        note = f"Style: {style}" + (f", since it has no {setup.style} style." if changed else ".")
        if (model.startswith(("ollama:", "openai_compat:")) and not setup.custom_prompt
                and style not in prompt_styles(model)):
            note += f" It has no {style} prompt, so it is asked with the detailed one."
    if setup.custom_prompt and not takes_prompt(model):
        note += " It takes no prompt, so your saved prompt is not used."
    return note


def _option_warning(o) -> str | None:
    from backend.services.caption_setup import provider_warning

    return provider_warning(o.is_remote, o.is_billed, o.host)


async def _caption_choices(db: AsyncSession, dataset_id: str, f: Finding) -> list[ChoiceOut]:
    from backend.services.caption_setup import model_options, read_setup, saved_value

    setup = await read_setup(db)
    options = await model_options(db, setup)
    default = saved_value(setup, options)
    note = None
    if setup.model and default is None:
        note = f"Your saved model ({setup.model}) is not available now, so pick one."
    return [ChoiceOut(
        key="model", label="Captioning model",
        options=[ChoiceOptionOut(value=o.value, label=o.label, note=_option_note(o.value, setup),
                                 warning=_option_warning(o)) for o in options],
        default=default, note=note,
    )]


async def _caption_detail(db: AsyncSession, dataset_id: str, f: Finding) -> dict:
    from backend.services.caption_setup import model_options, providers_key, read_setup

    setup = await read_setup(db)
    # The providers' warnings are pinned with the setup (ruling 13): see `providers_key`.
    pkey = providers_key(await model_options(db, setup))
    if setup.saved:
        parts = []
        if setup.custom_prompt:
            prompt = " ".join(setup.custom_prompt.split())
            shown = prompt if len(prompt) <= _PROMPT_SHOWN else prompt[:_PROMPT_SHOWN - 1] + "…"
            parts.append(f"your prompt “{shown}”")
        cleanups = [label for key, label in _CLEANUPS if getattr(setup, key)]
        if cleanups:
            parts.append("clean-up: " + ", ".join(cleanups))
        if setup.target_width and setup.target_height:
            parts.append(f"images sized to {setup.target_width}×{setup.target_height} first")
        notes = ["Captions them with your saved setup from the Captioning page"
                 + (f": {'; '.join(parts)}." if parts else ".")]
        if setup.extra_steps:
            notes.append(f"Your saved setup has {_plural(setup.extra_steps, 'more step')}; only step 1 runs here.")
    else:
        notes = ["Nothing is saved on the Captioning page, so the caption job's defaults apply."]
    if setup.ignored:
        notes.append(f"Part of your saved setup could not be read ({', '.join(setup.ignored)}), "
                     "so the defaults stand in for it.")
    return {"setup": setup.pinned(), "providers_key": pkey, "notes": notes}


async def _caption_execute(
    db: AsyncSession, dataset_id: str, f: Finding, ids: list[str], choice: dict, *,
    action_id: int, confirmed: dict,
) -> Outcome:
    """Queue the caption job the Captioning page queues, on exactly `ids`, with the saved
    setup the card showed and the model it picked. As with `score`, the action is done
    once the job is queued, and the card follows the job.

    Never an empty id list: `start_caption_job` widens one to the whole dataset."""
    from backend.routers.captioning import CaptionJobRequest, start_caption_job
    from backend.services.caption_setup import model_options, read_setup, request_fields

    if not ids:
        return Outcome("stale", error="No images were left to caption by the time the action ran.")
    if await _caption_detail(db, dataset_id, f) != confirmed:
        return Outcome("failed", error="Your Captioning page setup or a provider's settings changed after you "
                                       "confirmed, so this is no longer what the card showed. Nothing was "
                                       "captioned; ask again.")
    setup = await read_setup(db)
    options = {o.value: o for o in await model_options(db, setup)}
    model = choice.get("model")
    if model not in options:
        return Outcome("failed", error="The model you picked is no longer offered (Ollama stopped, or the provider "
                                       "changed). Nothing was captioned; ask again.")
    body = CaptionJobRequest(dataset_id=dataset_id, image_ids=ids, **request_fields(setup, model))
    res = await start_caption_job(db, body, label_prefix="Analyst: ",
                                  extra_config={"analyst_action_id": action_id})
    if res.get("job_id") is None:
        return Outcome("stale", error="None of the images was still without a caption by the time the action ran.")
    return Outcome("done", result={"images": len(ids), "model": options[model].label,
                                   "caption_job_id": res["job_id"]})


# --- check_captions --------------------------------------------------------------------
# Phase 5b-4 (docs/dev/analyst/caption-check-job.md, caption-check-panel.md): the caption check the Captioning page's
# panel runs, on the finding's images. The model is a card choice from the providers that
# may receive images and the models that passed their logprobs probe; the user's ruling 15
# of 2026-12-08 starts the card on the configuration most of the dataset's current
# verdicts came from, so the new verdicts compare with them, else on the measured one.


@dataclass(frozen=True)
class _CheckOption:
    value: str
    label: str
    provider_id: str
    model: str
    config: str  # the `caption_match_model` its verdicts will carry
    measured: bool
    warning: str | None
    local: bool  # neither remote nor billed: preferred when two options are otherwise alike
    pin: tuple

    @property
    def same(self) -> str:
        return _model_and_side(self.config)


# `config_label`'s thinking part. A model probed with thinking off can still think on some
# images, and the job then labels that verdict thinking on (caption-check-job.md § The job):
# one option makes both labels, so ruling 15's match reads a verdict by model and side.
_THINKING_PART = re.compile(r" · thinking (?:on|off)(?= · |$)")


def _model_and_side(config: str) -> str:
    return _THINKING_PART.sub("", config)


def _check_title(finding_id: str, n: int) -> str:
    return f"Check {_plural(n, 'caption')} against {'its image' if n == 1 else 'their images'}"


async def _check_options(db: AsyncSession) -> tuple[list[_CheckOption], int]:
    """The card's options, one per provider and passed model, in the panel's order; and
    how many providers were left out for not sending images. `check_options` lists failed
    and unprobed models too, for the panel to show; only a passed one can run."""
    from backend.services.caption_check import check_options, config_label

    out = await check_options(db)
    options = [
        _CheckOption(
            value=f"{p.id}:{m.model}", label=f"{p.name} · {m.model}", provider_id=p.id, model=m.model,
            config=config_label(m.model, m.thinking == "on", p.side), measured=m.measured,
            warning=p.warning, local=not (p.is_remote or p.is_billed), pin=(p.id, p.host, p.is_remote, p.is_billed, p.side, m.model, m.thinking),
        )
        for p in out.providers for m in p.models if m.ok
    ]
    return options, out.images_off


async def _verdict_split(db: AsyncSession, dataset_id: str) -> dict[str, int]:
    """How many of the dataset's current verdicts each model and image side made, largest
    first, thinking on or off counted together (`_model_and_side`). Current as the filter
    reads it: a caption, and a hash that still matches."""
    rows = (await db.execute(
        select(Image.caption_match_model, func.count(Image.id))
        .where(Image.dataset_id == dataset_id, Image.caption_text != "",
               Image.caption_match_verdict.is_not(None),
               Image.caption_match_hash.is_not_distinct_from(Image.caption_hash))
        .group_by(Image.caption_match_model)
    )).all()
    split: dict[str, int] = {}
    for m, n in rows:
        key = _model_and_side(m) if m else "unknown"
        split[key] = split.get(key, 0) + int(n)
    return dict(sorted(split.items(), key=lambda kv: (-kv[1], kv[0])))


async def _check_choices(db: AsyncSession, dataset_id: str, f: Finding) -> list[ChoiceOut]:
    options, _ = await _check_options(db)
    if not options:
        return []  # nothing to pick: `_check_refusals` says why, and confirm answers with it
    split = await _verdict_split(db, dataset_id)
    # Where two providers offer one model, the card starts on one that keeps the images on
    # this machine and costs nothing, never on a paid one because its name sorts first.
    preferred = sorted(options, key=lambda o: not o.local)
    top = next(iter(split), None)
    default = next((o.value for o in preferred if o.same == top), None) if top else None
    if default is None:
        default = next((o.value for o in preferred if o.measured), None)
    note = None
    if top and not any(o.same == top for o in options):
        note = f"Most current verdicts came from {top}, which is not offered now."
    elif len(split) > 1:
        note = "Current verdicts: " + ", ".join(f"{n} from {m}" for m, n in split.items()) + "."

    def option_note(o: _CheckOption) -> str:
        text = f"Writes verdicts as {o.config}."
        if o.measured:
            text += " Measured: recommended."
        if split.get(o.same):
            text += f" Made {_plural(split[o.same], 'current verdict')}."
        return text

    return [ChoiceOut(
        key="model", label="Checking model",
        options=[ChoiceOptionOut(value=o.value, label=o.label, note=option_note(o), warning=o.warning)
                 for o in options],
        default=default, note=note,
    )]


async def _check_detail(db: AsyncSession, dataset_id: str, f: Finding) -> dict:
    """Pins every option's provider and probe state, as `_caption_detail` pins
    `providers_key`: a switch turned off, a probe cleared or re-run, a new URL, billing or
    image side changes it, so confirm refuses and the job checks nothing."""
    options, _ = await _check_options(db)
    key = hashlib.sha256(repr(sorted(o.pin for o in options)).encode()).hexdigest()[:16]
    return {"options_key": key, "notes": [
        "Checks each captioned image with no verdict, or whose caption or pixels changed since its "
        "verdict; current verdicts are kept.",
        "Each image is sent to the provider with its caption.",
    ]}


async def _check_refusals(db: AsyncSession, dataset_id: str, f: Finding) -> list[str]:
    options, images_off = await _check_options(db)
    if options:
        return []
    why = (f" ({_plural(images_off, 'provider')} {'has' if images_off == 1 else 'have'} Send images off.)"
           if images_off else "")
    return ["No provider can check captions yet: turn on Send images for one in Settings → LLM Providers, "
            "and pass Check logprobs for a model in the Captioning page's Check captions panel." + why]


async def _check_execute(
    db: AsyncSession, dataset_id: str, f: Finding, ids: list[str], choice: dict, *,
    action_id: int, confirmed: dict,
) -> Outcome:
    """Queue the check the Captioning page's panel queues, on exactly `ids`, with the
    model the card picked. Done once the job is queued; the card follows the job."""
    from backend.schemas.caption_check import CaptionCheckRequest
    from backend.services.caption_check import start_caption_check

    if not ids:
        return Outcome("stale", error="No captions were left to check by the time the action ran.")
    if await _check_detail(db, dataset_id, f) != confirmed:
        return Outcome("failed", error="A provider's settings or a model's logprobs check changed after you "
                                       "confirmed, so this is no longer what the card showed. Nothing was "
                                       "checked; ask again.")
    options = {o.value: o for o in (await _check_options(db))[0]}
    picked = options.get(choice.get("model") or "")
    if picked is None:
        return Outcome("failed", error="The model you picked is no longer offered. Nothing was checked; ask again.")
    body = CaptionCheckRequest(dataset_id=dataset_id, provider_id=picked.provider_id, model=picked.model,
                               image_ids=ids)
    res = await start_caption_check(db, body, label_prefix="Analyst: ",
                                    extra_config={"analyst_action_id": action_id})
    if res.get("job_id") is None:
        return Outcome("stale", error="None of the captions still needed checking by the time the action ran.")
    return Outcome("done", result={"images": len(ids), "model": picked.label, "check_job_id": res["job_id"]})


ACTIONS: dict[str, Action] = {a.name: a for a in (
    Action(
        name="score",
        findings=frozenset({"unscored_aesthetic", "unscored_technical", "stale_scores"}),
        prompt="measure the scores the images lack, or measure stale scores again",
        title=_score_title,
        execute=_score_execute,
        choices=_score_choices,
        detail=_score_detail,
        queues_job=True,
    ),
    Action(
        name="move_to_rejects",
        findings=frozenset(health_service.FLAG_FINDING_KEYS),
        prompt="file the flagged images under rejects/, each keeping its folder there, and flag them so an "
               "export leaves them out; nothing is deleted",
        title=_rejects_title,
        execute=_rejects_execute,
        detail=_rejects_detail,
    ),
    Action(
        name="delete_duplicate_copies",
        findings=frozenset({"duplicates"}),
        prompt="delete duplicates, keeping one image per group (the user picks the best-scored or the first); "
               "the files are deleted, and the snapshot is the undo",
        title=_dup_title,
        execute=_dup_execute,
        choices=_dup_choices,
        detail=_dup_detail,
        refusals=_dup_refusals,
        snapshot="always",
    ),
    Action(
        name="caption_uncaptioned",
        findings=frozenset({"uncaptioned"}),
        prompt="caption the images that have no caption, with the user's saved captioning setup and a model "
               "the user picks; captions already written are left alone",
        title=_caption_title,
        execute=_caption_execute,
        choices=_caption_choices,
        detail=_caption_detail,
        queues_job=True,
    ),
    Action(
        name="check_captions",
        findings=frozenset({"captions_unchecked"}),
        prompt="check captions against their images with a vision model the user picks: the captioned images "
               "with no verdict, or whose caption or pixels changed since; current verdicts are left alone",
        title=_check_title,
        execute=_check_execute,
        choices=_check_choices,
        detail=_check_detail,
        refusals=_check_refusals,
        queues_job=True,
    ),
)}


def action_title(name: str, finding_id: str, n: int) -> str:
    """An action's card heading; an action no longer in the registry reads as its name."""
    action = ACTIONS.get(name)
    return action.title(finding_id, n) if action else name


def offered() -> list[str]:
    """The actions a system prompt offers, by name."""
    return list(ACTIONS)


def prompt_section() -> str:
    """The system prompt's action section, from the registry: added only when the
    `numbers` category is on, since without it the model saw no findings to act on."""
    lines = [
        "You can also suggest an action that Crucible runs on a finding's images. End your "
        "reply with one block like this, one action and one finding id per line, the id "
        "written even when the action takes only one finding:",
        "",
        "```crucible-actions",
        f"{next(iter(ACTIONS))} {sorted(next(iter(ACTIONS.values())).findings)[0]}",
        "```",
        "",
        "The actions, and the findings each one takes:",
    ]
    for a in ACTIONS.values():
        lines.append(f"- {a.name}: {a.prompt}. Findings: {', '.join(sorted(a.findings))}.")
    lines += [
        "",
        f"At most {MAX_ACTIONS} per reply. Nothing runs until the user confirms it. Suggest an action "
        "only when the user wants that finding fixed.",
    ]
    return "\n".join(lines)


# --- The parser --------------------------------------------------------------------------


@dataclass(frozen=True)
class ParsedAction:
    action: str
    finding_id: str


def _names() -> str:
    # An action's `_` also matches a space or a hyphen ("move to rejects").
    return "|".join(n.replace("_", "[ _-]+") for n in sorted(ACTIONS, key=len, reverse=True))


def _line_re() -> re.Pattern:
    # The name ends at a word boundary, and a colon or spaces separate it from the finding.
    # ASCII only: under IGNORECASE alone `ſ` matches `s` and `ı` matches `i`, and such a
    # name, lowercased, is in no registry.
    # One run of spaces is matched by one `\s*` or `\s+`, never by two side by side: with
    # `\s*(?::\s*|\s+)` a long run before something that is no finding was tried at every
    # split, quadratic in its length on a matcher that holds the GIL (3.6 s at 20,000
    # spaces, measured 2026-12-09). The text is a model's reply, so it is not trusted.
    return re.compile(rf"^(?P<action>{_names()})\b(?:\s*:\s*|\s+){_FINDING}\s*\.?$", re.IGNORECASE | re.ASCII)


def _bare_re() -> re.Pattern:
    # An action named alone, as a model writes one that takes a single finding (Gemini 2.5
    # Flash in the 4e trials wrote `caption_uncaptioned`).
    # `(?::\s*)?`, not `:?\s*`: see `_line_re` on two runs of spaces side by side.
    return re.compile(rf"^(?P<action>{_names()})\s*(?::\s*)?\.?$", re.IGNORECASE | re.ASCII)


def parse(text: str) -> list[ParsedAction]:
    """Every well-formed line of every `crucible-actions` block, in order, once each,
    at most `MAX_ACTIONS`. Whether the action takes the finding is `store`'s check.

    An action named with no finding is read as its one finding when it takes exactly one
    (`caption_uncaptioned` as `uncaptioned`); one that takes several is dropped, since
    which finding is meant would be a guess."""
    line_re, bare_re = _line_re(), _bare_re()
    out: list[ParsedAction] = []
    for block in BLOCK_RE.findall(text):
        for raw in block.splitlines():
            line = _LIST_MARKER.sub("", raw).strip()
            if not line:
                continue
            if m := line_re.match(line):
                action = re.sub(r"[ _-]+", "_", m.group("action").lower())
                fid = (m.group("a") or m.group("b") or m.group("c")).lower()
            elif m := bare_re.match(line):
                action = re.sub(r"[ _-]+", "_", m.group("action").lower())
                known = ACTIONS.get(action)
                # A miss must skip the line, never raise: the caller drops the whole
                # reply's actions on an exception.
                if known is None or len(known.findings) != 1:
                    continue
                (fid,) = known.findings
            else:
                continue
            p = ParsedAction(action, fid)
            if p not in out:
                out.append(p)
            if len(out) >= MAX_ACTIONS:
                return out
    return out


async def _active(db: AsyncSession, dataset_id: str) -> dict[str, Finding]:
    """The dataset's active findings that select images, by id. A dismissed finding is
    left out: the user has said it is fine as it is."""
    report = await health_service.get_health(db, dataset_id, write_back=False)
    return {f.id: f for f in (report.findings if report else []) if f.filter_spec is not None}


async def store(db: AsyncSession, msg: ChatMessage, dataset_id: str) -> None:
    """Parse a finished reply's block into its pending actions. Kept only when the
    prompt offered the action, the action takes the finding, and the finding was in the
    reply's own `findings_summary` (what its context showed) and is still active.
    Does not commit: the caller stores them with the reply."""
    offered_now = set(((msg.context_manifest or {}).get("actions_offered")) or [])
    if not offered_now or msg.findings_summary is None:
        return
    parsed = parse(msg.content or "")
    if not parsed:
        return
    seen = {s.get("id") for s in msg.findings_summary if isinstance(s, dict)}
    active = await _active(db, dataset_id)
    seq = 0
    for p in parsed:
        action = ACTIONS.get(p.action)
        f = active.get(p.finding_id)
        if action is None or p.action not in offered_now or p.finding_id not in action.findings:
            continue
        if p.finding_id not in seen or f is None:
            continue
        n = await action.count(db, dataset_id, f)
        msg.actions.append(ChatAction(seq=seq, action=p.action, finding_id=p.finding_id, count_at_proposal=n))
        seq += 1


# --- Preview, confirm, reject, undo ------------------------------------------------------


async def _claim(db: AsyncSession, a: ChatAction, from_status: str, to_status: str) -> None:
    """Move the action's status with a conditional UPDATE, as `note_proposals._claim`
    does: two requests at once (a double click, two panes) are serialised by SQLite's
    write lock, and the second finds the status already moved and gets a 409."""
    res = await db.execute(
        update(ChatAction)
        .where(ChatAction.id == a.id, ChatAction.status == from_status)
        .values(status=to_status, updated_at=datetime.utcnow())
        .execution_options(synchronize_session=False)
    )
    if res.rowcount != 1:
        await db.rollback()
        raise HTTPException(409, CHANGED_MSG)
    a.status = to_status


async def _versioning_mode(db: AsyncSession) -> str:
    from backend.services.threshold_service import get_thresholds

    return (await get_thresholds(db)).versioning_mode


async def _snapshot_plan(db: AsyncSession, action: Action) -> bool:
    """Whether confirming `action` now would take a snapshot first: always for the action
    that deletes files, else the user's setting (Settings -> Analyst, on by default)."""
    from backend.services.threshold_service import get_thresholds

    if action.snapshot == "always":
        return True
    return bool((await get_thresholds(db)).analyst_snapshot_before_action)


def _versioning_off_msg(action: Action) -> str:
    return VERSIONING_OFF_ALWAYS_MSG if action.snapshot == "always" else VERSIONING_OFF_MSG


async def _in_flight(db: AsyncSession, dataset_id: str, a: ChatAction, *, handed_on_only: bool = False) -> bool:
    """Whether another action of `a`'s kind on `a`'s finding still has work waiting or
    running on the dataset: its own `analyst_action` job, or the job that one handed the
    work to (`extra_config={"analyst_action_id": ...}`, which a retry of that job carries
    on: `job_retry._carried`).

    A `queues_job` action is done once its job is queued, and the images go on matching
    the finding until that job reaches them. A second action run in between takes the
    same ids: every caption written twice, every call paid twice. The queue has one
    worker and runs in order, so the gap is real only while the first action's own job
    has not run; the handed-on job is counted too, so the rule is one sentence.

    `handed_on_only` is the job's own check: another action's `analyst_action` job
    waiting behind this one is no reason to stop, only work already handed on is."""
    # The two keys only, never the whole config: a score job's holds its image ids, up to
    # the id cap, and every pending card's preview asks this each time a job ends.
    rows = (await db.execute(
        select(BackgroundJob.job_type,
               func.json_extract(BackgroundJob.config, "$.action_id"),
               func.json_extract(BackgroundJob.config, "$.analyst_action_id"))
        .where(BackgroundJob.dataset_id == dataset_id, BackgroundJob.status.in_(("pending", "running")))
    )).all()
    others: set[int] = set()
    for job_type, own, handed_on in rows:
        other = (None if handed_on_only else own) if job_type == JOB_TYPE else handed_on
        if isinstance(other, int) and other != a.id:
            others.add(other)
    if not others:
        return False
    return bool(await db.scalar(
        select(func.count(ChatAction.id))
        .where(ChatAction.id.in_(others), ChatAction.action == a.action, ChatAction.finding_id == a.finding_id)
    ))


async def preview(db: AsyncSession, chat: Chat, a: ChatAction) -> dict:
    """What confirming would do now, for the card. Changes nothing."""
    with _one_scan():
        return await _preview(db, chat, a)


async def _preview(db: AsyncSession, chat: Chat, a: ChatAction) -> dict:
    from backend.schemas.chat import ActionOut

    action = ACTIONS.get(a.action)
    mode = await _versioning_mode(db)
    f = (await _active(db, chat.dataset_id)).get(a.finding_id) if action else None
    base = {"action": ActionOut.model_validate(a), "versioning_mode": mode}
    if action is None or f is None:
        return {**base, "title": action_title(a.action, a.finding_id, a.count_at_proposal), "count": 0, "stale": True,
                "snapshot": await _snapshot_plan(db, action) if action else True,
                "refusals": ["The finding is gone since this reply, so there is nothing to do."]}
    n = await action.count(db, chat.dataset_id, f)
    snapshot = await _snapshot_plan(db, action)
    refusals = []
    if snapshot and mode == "off":
        refusals.append(_versioning_off_msg(action))
    try:
        ensure_not_busy(chat.dataset_id)
    except HTTPException as e:
        refusals.append(e.detail)
    if action.queues_job and await _in_flight(db, chat.dataset_id, a):
        refusals.append(IN_FLIGHT_MSG)
    if n > _cap():
        refusals.append(f"{n} images is more than one action can take ({_cap()}).")
    if n == 0:
        refusals.append("No images match any more, so there is nothing to do.")
    else:
        refusals += await action.refusals_for(db, chat.dataset_id, f)
    return {
        **base,
        "title": action.title(f.id, n),
        "count": n,
        "filter_spec": f.filter_spec.model_dump(exclude_none=True),
        "choices": await action.choices_for(db, chat.dataset_id, f),
        "detail": await action.detail_for(db, chat.dataset_id, f),
        "snapshot": snapshot,
        "refusals": refusals,
    }


def _check_choice(choices: list[ChoiceOut], given: dict[str, str]) -> dict[str, str]:
    """The choice to store: every key the card asked for, each value one the server
    offered, a missing one filled from its default. Anything else is a 422."""
    keys = {c.key for c in choices}
    extra = set(given) - keys
    if extra:
        raise HTTPException(422, f"This action takes no choice named {', '.join(sorted(extra))}.")
    out: dict[str, str] = {}
    for c in choices:
        value = given.get(c.key, c.default)
        if value is None:
            raise HTTPException(422, f"Pick a value for {c.label}.")
        if value not in {o.value for o in c.options}:
            raise HTTPException(422, f"{value!r} is not one of the choices for {c.label}.")
        out[c.key] = value
    return out


async def _mark_stale(db: AsyncSession, action_id: int) -> None:
    await db.execute(
        update(ChatAction).where(ChatAction.id == action_id, ChatAction.status == "pending")
        .values(status="stale", updated_at=datetime.utcnow())
        .execution_options(synchronize_session=False)
    )
    await db.commit()


async def confirm(db: AsyncSession, chat: Chat, a: ChatAction, body: ActionConfirm) -> ChatAction:
    """Run a pending action, in this order: check the choice and the snapshot plan,
    refuse when the plan takes a snapshot and versioning is off, the dataset is busy or
    an earlier action like it is in flight, recount, claim the row, queue the job.
    Every refusal leaves the row `pending`, but a finding gone since makes it `stale`."""
    with _one_scan():
        return await _confirm(db, chat, a, body)


async def _confirm(db: AsyncSession, chat: Chat, a: ChatAction, body: ActionConfirm) -> ChatAction:
    from backend.workers.job_queue import job_queue

    if a.status != "pending":
        raise HTTPException(409, CHANGED_MSG)
    action = ACTIONS.get(a.action)
    f = (await _active(db, chat.dataset_id)).get(a.finding_id) if action else None
    if action is None or f is None:
        await _mark_stale(db, a.id)
        raise HTTPException(409, "The finding is gone since this reply; this suggestion is out of date.")
    choice = _check_choice(await action.choices_for(db, chat.dataset_id, f), body.choice)
    # The plan the card showed, or none: an action never runs with or without a snapshot
    # the card did not say.
    snapshot = await _snapshot_plan(db, action)
    if body.snapshot is not None and body.snapshot != snapshot:
        raise HTTPException(409, SNAPSHOT_CHANGED_MSG)
    if snapshot and await _versioning_mode(db) == "off":
        raise HTTPException(409, _versioning_off_msg(action))
    ensure_not_busy(chat.dataset_id)
    # Before the recount: the earlier action's job changes the count as it works, and
    # "the images changed" would send the user to confirm again into the same race.
    if action.queues_job and await _in_flight(db, chat.dataset_id, a):
        raise HTTPException(409, IN_FLIGHT_MSG)
    n = await action.count(db, chat.dataset_id, f)
    if n == 0:
        await _mark_stale(db, a.id)
        raise HTTPException(409, "No images match any more, so there is nothing to do.")
    if n > _cap():
        raise HTTPException(409, f"{n} images is more than one action can take ({_cap()}).")
    if n != body.expected_count:
        raise HTTPException(409, f"The images changed since the card was shown: {n} now, not "
                                 f"{body.expected_count}. Check them and confirm again.")
    own = await action.refusals_for(db, chat.dataset_id, f)
    if own:
        raise HTTPException(409, own[0])
    # What the card showed, pinned in the job: the job refuses to run anything else.
    detail = await action.detail_for(db, chat.dataset_id, f)
    if body.detail is not None and body.detail != detail:
        raise HTTPException(409, "What this action would run has changed since the card was shown. "
                                 "Check it and confirm again.")
    await _claim(db, a, "pending", "running")
    a.choice = choice or None
    a.snapshot = snapshot
    title = action.title(f.id, n)
    job = BackgroundJob(
        job_type=JOB_TYPE, label=(body.label or f"Analyst: {title}")[:200], dataset_id=chat.dataset_id,
        total_items=n,
        config={"action_id": a.id, "chat_id": chat.id, "action": a.action, "finding_id": a.finding_id,
                "choice": choice, "detail": detail, "snapshot": snapshot},
    )
    db.add(job)
    await db.flush()
    a.job_id = job.id
    await db.commit()
    await job_queue.enqueue(job, _job(a.id, title, snapshot=snapshot))
    return a


async def reject(db: AsyncSession, a: ChatAction) -> ChatAction:
    await _claim(db, a, "pending", "rejected")
    await db.commit()
    return a


async def undo(db: AsyncSession, a: ChatAction) -> ChatAction:
    """Back to pending, from rejected only. A run action has no undo here: its snapshot
    on the Versions page is the undo, where it took one."""
    if a.status != "rejected":
        raise HTTPException(409, "Only a rejected action can go back to pending. "
                                 "Restore the action's snapshot on the Versions page to undo one that ran, "
                                 "if it took one.")
    await _claim(db, a, "rejected", "pending")
    await db.commit()
    return a


# --- The job -----------------------------------------------------------------------------


async def _end(action_id: int, status: str, *, result: dict | None = None, error: str | None = None) -> None:
    """Record the action's outcome from a fresh session, whatever the job's session
    went through."""
    from backend.database import AsyncSessionLocal

    async with AsyncSessionLocal() as s:
        values: dict = {"status": status, "updated_at": datetime.utcnow()}
        if result is not None:
            values["result"] = result
        if error is not None:
            values["error"] = error[:500]
        await s.execute(update(ChatAction).where(ChatAction.id == action_id).values(**values))
        await s.commit()


def _job(action_id: int, title: str, *, snapshot: bool = True):
    """The `analyst_action` job: inside `busy`, the snapshot (when confirm planned one)
    and then the ids, so the scope is what the snapshot saw; then, with `busy` released (it is not reentrant),
    the action, through a service that checks `busy` for itself.

    A failure before the action ran (a snapshot with a hole, a locked file) fails it
    with nothing done. A refusal from the service the action calls (an `HTTPException`)
    fails it with the snapshot kept. The job fails with it, so the job list agrees.
    A stop asked for before the action ran (`_Stopped`) fails it with nothing done, and
    the job ends `cancelled`, as any job stopped by its own check does.
    The outcome is written by `_end` once the job's own session has closed; a job that
    ends without one (cancelled while queued) is settled by `settle_after_job`."""

    async def _run(job_id: str) -> None:
        try:
            outcome = await _attempt(action_id, title, job_id, snapshot)
        except (HTTPException, _Refused) as e:
            message = str(e.detail) if isinstance(e, HTTPException) else str(e)
            await _end(action_id, "failed", error=message)
            raise RuntimeError(message) from e
        except _Stopped as e:
            await _end(action_id, "failed", error=str(e))
            # The queue's own word for a job that stopped when asked: it records
            # `cancelled`, or `failed` with its interrupted message at shutdown.
            raise asyncio.CancelledError() from e
        except BaseException as e:
            # Shielded: a forced stop must still leave the row saying so, rather than
            # `running` until the next startup's sweep.
            stopped = STOPPED_MSG if snapshot else STOPPED_NO_SNAPSHOT_MSG
            message = stopped if isinstance(e, asyncio.CancelledError) else (str(e) or type(e).__name__)
            await asyncio.shield(_end(action_id, "failed", error=message))
            raise
        if outcome is None:
            return  # the chat was deleted while the job waited
        await _end(action_id, outcome.status, result=outcome.result, error=outcome.error)
        if outcome.status == "partial":
            await _note_partial(job_id, outcome)
        if outcome.status == "failed":
            raise RuntimeError(outcome.error or "The action failed.")

    return _run


async def _note_partial(job_id: str, outcome: Outcome) -> None:
    """A `partial` action returns normally, so its job ends `completed`; without
    `result_data` the Logs page showed a clean success for a delete that left files behind
    (PM-023). The two keys its amber line reads go on the job's row.

    After `_end`, and unable to change the outcome: the action's row already says
    `partial`, and a job failed here would say the action did nothing."""
    from backend.database import AsyncSessionLocal

    try:
        async with AsyncSessionLocal() as s:
            job = await s.get(BackgroundJob, job_id)
            if job is not None:
                job.result_data = {
                    **outcome.result,
                    "failed_count": max(outcome.not_done, 1),
                    "failure_summary": (outcome.error or "The action left some images undone.")[:300],
                }
                await s.commit()
    except Exception:
        logger.warning("analyst action job %s: could not record its partial outcome", job_id, exc_info=True)


async def _attempt(action_id: int, title: str, job_id: str, snapshot: bool) -> Outcome | None:
    """The job's work in one session. Returns the outcome to record, None when the chat
    is gone, or raises a refusal (`_Refused`, `HTTPException`)."""
    from backend.database import AsyncSessionLocal
    from backend.services import version_service

    async with AsyncSessionLocal() as s:
        a = await s.get(ChatAction, action_id)
        msg = await s.get(ChatMessage, a.message_id) if a is not None else None
        chat = await s.get(Chat, msg.chat_id) if msg is not None else None
        if chat is None:
            return None
        dataset_id, choice = chat.dataset_id, dict(a.choice or {})
        job = await s.get(BackgroundJob, job_id)
        config = (job.config or {}) if job is not None else {}
        confirmed = dict(config.get("detail") or {})
        # `snapshot` is the plan confirm pinned (also in the job's config, for the record): a
        # setting changed while the job waited changes nothing.
        action = ACTIONS[a.action]
        if snapshot and await _versioning_mode(s) == "off":
            way_out = ("" if action.snapshot == "always" else
                       " Turn it back on, or turn off \"Take a snapshot before each action\" in "
                       "Settings \u2192 Analyst, and ask again.")
            raise _Refused("Versioning was turned off before the action ran. Nothing was done." + way_out)
        f = (await _active(s, dataset_id)).get(a.finding_id)
        if f is None:
            return Outcome("stale", error="The finding was gone by the time the action ran. Nothing was done.")
        if action.queues_job and await _in_flight(s, dataset_id, a, handed_on_only=True):
            # Confirm refuses this, but two confirms at once can both pass its check.
            raise _Refused("An earlier action like this one had handed the same images to a job that has not "
                           "finished, so this one would have repeated its work. Nothing was done.")
        _raise_if_stopped(job_id, snapshot=False)
        async with busy(dataset_id, "analyst action"):
            if not snapshot:
                # The snapshot path learns from its conditional UPDATE that the chat was
                # deleted while the job got going; with no snapshot, the same probe, so a
                # card that no longer exists runs nothing (no paid caption run, no move).
                alive = await s.execute(
                    update(ChatAction).where(ChatAction.id == action_id).values(updated_at=datetime.utcnow())
                    .execution_options(synchronize_session=False)
                )
                await s.commit()
                if alive.rowcount != 1:
                    return None
                ids = await action.ids(s, dataset_id, f)
            else:
                try:
                    version = await version_service.create_snapshot(
                        s, dataset_id, name=None,
                        description=f"Taken by the analyst before: {title}.",
                        job_id=job_id, source="analyst_action", require_complete=True,
                    )
                except version_service.SnapshotIncomplete as e:
                    raise _Refused(f"The snapshot could not save every file ({e}). Nothing was done.") from e
                # A conditional UPDATE, not `a.version_id = ...`: a chat deleted since the row
                # was loaded took the row with it, and the ORM's flush would fail the job on
                # "0 rows matched". It ends as a chat deleted while the job waited does,
                # quietly and with nothing done; the snapshot it already took stays.
                stored = await s.execute(
                    update(ChatAction).where(ChatAction.id == action_id).values(version_id=version.id)
                    .execution_options(synchronize_session=False)
                )
                await s.commit()
                if stored.rowcount != 1:
                    return None
                a.version_id = version.id
                ids = await action.ids(s, dataset_id, f)
        # The Stop button only raises a flag (`jobs.cancel_job`), and nothing below reads
        # it: an action that deletes would still delete, and one that queues a job would
        # still queue a paid run. The snapshot cannot be interrupted, so this is the
        # first moment a stop pressed during it can be honoured.
        _raise_if_stopped(job_id, snapshot=snapshot)
        if not ids:
            return Outcome("stale", error="No images matched by the time the action ran. Nothing was done.")
        if len(ids) > _cap():
            raise _Refused(f"{len(ids)} images is more than one action can take ({_cap()}). Nothing was done.")
        # `busy` is released before the action: it is not reentrant, and the service the
        # action calls may check it. Every other holder is a job on this same worker, so
        # nothing can take it in between.
        return await action.execute(s, dataset_id, f, ids, choice, action_id=action_id, confirmed=confirmed)


async def settle_after_job(job_id: str, job_status: str, job_error: str | None = None) -> int:
    """Settle an action whose `analyst_action` job ended without recording an outcome:
    cancelled while it waited in the queue (the worker then never calls the job), or a
    job that failed before or while writing one. Called by the cancel route and by the
    queue's post-terminal hook; a no-op for an action that recorded its own outcome."""
    from backend.database import AsyncSessionLocal

    if job_status == "cancelled":
        cancelled = "The action was cancelled before it ran. Nothing was done."
        errors = {True: cancelled, False: cancelled}
    else:
        ended = f"The action's job ended without recording what it did ({job_error or job_status}). "
        errors = {True: ended + "Check its snapshot on the Versions page.",
                  False: ended + "It took no snapshot; check what it changed."}
    async with AsyncSessionLocal() as s:
        total = 0
        # A row confirmed before the setting existed has NULL here, and took a snapshot.
        for took, error in errors.items():
            planned = ChatAction.snapshot.is_not(False) if took else ChatAction.snapshot.is_(False)
            res = await s.execute(
                update(ChatAction).where(ChatAction.job_id == job_id, ChatAction.status == "running", planned)
                .values(status="failed", error=error[:500], updated_at=datetime.utcnow())
            )
            total += res.rowcount or 0
        await s.commit()
        return total


class _Refused(Exception):
    """A refusal inside the job: the action fails with this message, nothing done."""


class _Stopped(Exception):
    """The user stopped the job before the action ran: the action fails with this
    message, nothing done, and the job ends `cancelled`."""


def _raise_if_stopped(job_id: str, *, snapshot: bool) -> None:
    from backend.workers.job_queue import job_queue

    if job_queue.cancel_requested(job_id):
        raise _Stopped(STOPPED_EARLY_MSG + (" The snapshot it took is kept." if snapshot else ""))


async def mark_interrupted() -> int:
    """At startup: an action left `running` by a crash or a forced stop becomes
    `failed`. Its job did not survive the restart, and the queue has no other way
    to say so. A snapshot it took is kept and still linked."""
    from backend.database import AsyncSessionLocal

    async with AsyncSessionLocal() as s:
        total = 0
        # With no snapshot stored, an action that planned one had not started its work: the
        # snapshot's id is committed before `execute` runs. So there is no snapshot to send
        # the user to. One that planned none leaves no such mark, so it may have begun.
        # Its job's `started_at` is the mark instead: one still queued at the restart did
        # nothing. A job row pruned since (`job_id` NULL) may have started.
        planned = ChatAction.snapshot.is_not(False)
        unplanned = ChatAction.snapshot.is_(False)
        queued = ChatAction.job_id.in_(select(BackgroundJob.id).where(BackgroundJob.started_at.is_(None)))
        for taken, error in (
            (and_(planned, ChatAction.version_id.is_not(None)),
             "Crucible stopped before this action finished. Check its snapshot on the Versions page."),
            (and_(planned, ChatAction.version_id.is_(None)), INTERRUPTED_EARLY_MSG),
            (and_(unplanned, queued), INTERRUPTED_EARLY_MSG),
            (unplanned, INTERRUPTED_NO_SNAPSHOT_MSG),
        ):
            res = await s.execute(
                update(ChatAction).where(ChatAction.status == "running", taken)
                .values(status="failed", updated_at=datetime.utcnow(), error=error)
            )
            total += res.rowcount or 0
        await s.commit()
        return total
