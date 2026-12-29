"""Analyst actions (M12 phase 4): the `crucible-actions` block at the end of a reply,
parsed into actions the user confirms one by one. A confirmed action takes a snapshot
first, so a bad one is a restore away, unless the user turned that off in Settings ->
Analyst; the one that deletes files always does. See docs/dev/analyst/actions.md and
docs/dev/analyst/action-lifecycle.md.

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
import json
import logging
import math
import re
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field

from fastapi import HTTPException
from sqlalchemy import and_, case, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import utcnow
from backend.models import BackgroundJob, Chat, ChatAction, ChatActionChange, ChatMessage, Image
from backend.schemas.chat import ActionConfirm, ActionContinue, ChoiceOptionOut, ChoiceOut
from backend.schemas.health import Finding
from backend.services import analyst_caption_edits as caption_edits
from backend.services import analyst_content_groups as content_group_actions
from backend.services import analyst_recaption as recaption_actions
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
# The most image numbers one line may name; more is a filter's job (batch D, ruling 2).
MAX_SCOPE_IMAGES = 100
# `[[finding:id]]`, `finding:id` or a bare id; the id as `health_service` writes them.
_FINDING = r"(?:\[\[\s*finding\s*:\s*(?P<a>[a-z0-9_]+)\s*\]\]|finding\s*:\s*(?P<b>[a-z0-9_]+)|(?P<c>[a-z0-9_]+))"
# `[[filter:3]]` or `filter:3`, a number the chat gave out (batch D, ruling 2).
_FILTER = r"(?:\[\[\s*filter\s*:\s*(?P<f1>\d{1,6})\s*\]\]|filter\s*:\s*(?P<f2>\d{1,6}))"
# `images:4,7,12` (or `image:4`, spaces allowed), or `[[image:4]] [[image:7]]`.
# Between two numbers the separator is a comma or a space, **never nothing**: with an
# optional separator `\d{1,6}` twice in a row can split one run of digits any number of
# ways, and 101 numbers took minutes to refuse (found by this file's test, 2026-12-11).
# Between chips it may be nothing, since the brackets mark where each ends. Neither puts
# two runs of spaces side by side (see `_line_re`).
_IMG_CHIP = r"\[\[\s*image\s*:\s*\d{1,6}\s*\]\]"
_IMAGES = (rf"(?P<imgs>images?\s*:\s*\d{{1,6}}(?:(?:\s*,\s*|\s+)\d{{1,6}}){{0,{MAX_SCOPE_IMAGES - 1}}}"
           rf"|{_IMG_CHIP}(?:\s*(?:,\s*)?{_IMG_CHIP}){{0,{MAX_SCOPE_IMAGES - 1}}})")
# A quoted argument, straight or curly quotes, no quote or line break inside: a label
# action's name, or a caption edit's texts (batch E). The second may be empty, `""`, for a
# replacement that deletes. The 64 is the `chat_actions.arg`/`arg2` columns' width.


def _arg(name: str, least: int) -> str:
    return rf"[\"\u201c](?P<{name}>[^\"\u201c\u201d\r\n]{{{least},64}})[\"\u201d]"


_ARG = _arg("arg", 1)
_ARG2 = _arg("arg2", 0)
# `all`: every image in the dataset (batch E, ruling 6), for an action that takes it.
_ALL = r"(?P<all>all)"

# One reply proposes a few actions, not a plan of work.
MAX_ACTIONS = 5
# How many dropped action reasons a single reply records (Decision 25 Step 3).
MAX_DROPPED_ACTIONS = 10
# Per-line inspection cap when classifying an unparsed line for dropped feedback.
_MAX_CLASSIFY_LINE_LEN = 4096
# A pending card's thumbnails; an image scope shows all of its (at most 100).
SAMPLE_IDS = 12

VERSIONING_OFF_MSG = ("Versioning is off, and this action takes a snapshot first. Turn versioning on in Settings, "
                      "or turn off \"Take a snapshot before each action\" in Settings \u2192 Analyst.")
VERSIONING_OFF_ALWAYS_MSG = ("Versioning is off, and this action always takes a snapshot first, since it deletes "
                             "files. Turn versioning on in Settings.")
SNAPSHOT_CHANGED_MSG = ("The snapshot setting has changed since the card was shown. "
                        "Check whether a snapshot will be taken, and confirm again.")
CHANGED_MSG = "This suggestion changed; reload the chat."
STOPPED_MSG = "The action was stopped before it finished. Check its snapshot on the Versions page."
STOPPED_NO_SNAPSHOT_MSG = ("The action was stopped before it finished, and it took no snapshot. "
                           "Check what it changed.")
STOPPED_EARLY_MSG = "The action was stopped before it changed anything. Nothing was done."
CONTINUE_STOPPED_EARLY_MSG = "The remaining captions were stopped before they started. Nothing else was captioned."
CONTINUE_STOPPED_MSG = ("The remaining captions were stopped before they finished. "
                        "Check its snapshot on the Versions page.")
CONTINUE_STOPPED_NO_SNAPSHOT_MSG = ("The remaining captions were stopped before they finished, and they took no "
                                    "snapshot. Check what changed.")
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
    # Caption sidecars an inline action's work rewrote, `(image path, text)`, written by
    # `_run_inline` after every row is staged and just before its commit (batch E).
    sidecars: list[tuple[str, str]] = field(default_factory=list)
    # What those files held before, rewritten as a best effort when the write or the
    # commit fails partway, so a file left ahead of its rolled-back row goes back.
    sidecars_before: list[tuple[str, str]] = field(default_factory=list)
    # `ChatActionChange` rows staged by an inline action, added only after the action's
    # owned row update succeeds (PM-039 guard for `committed_claim` actions).
    changes: list[ChatActionChange] = field(default_factory=list)


@dataclass
class Scope:
    """What an action acts on (decision 21's batch D amendment, ruling 2): a finding, a
    filter the chat numbered, images it numbered, or every image (`all`, batch E), plus
    the action's quoted arguments (a label action's name; a caption edit's two texts). Resolved against the chat each time, so the numbers mean what
    the chat gave out and an image gone since drops out.

    Built from a row without resolving (`from_row`) it names itself for a title; only a
    resolved one carries the finding, the spec or the image ids."""
    kind: str  # finding | filter | images | all | content_groups | threshold
    finding_id: str | None = None
    refs: dict | None = None
    arg: str | None = None
    arg2: str | None = None
    finding: Finding | None = None
    spec: dict | None = None
    image_ids: list[str] | None = None
    chat_id: str | None = None
    # Work an action did on this resolved scope in this request, reused by the count, the
    # detail, the ids and the thumbnails (a caption edit's changes, batch E). Never stored.
    cache: dict = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_row(cls, a: ChatAction) -> "Scope":
        return cls(kind=a.scope_kind or "finding", finding_id=a.finding_id, refs=a.scope_refs, arg=a.arg,
                   arg2=a.arg2)

    def words(self) -> str:
        """Crucible's words for the scope, never the model's: "filter 3", "images 4, 7 and 12"."""
        if self.kind == "content_groups":
            return "Example images"
        if self.kind == "threshold":
            return "all datasets"
        if self.kind == "filter":
            return f"filter {(self.refs or {}).get('filter')}"
        if self.kind == "images":
            ns = [str(n) for n in (self.refs or {}).get("images") or []]
            return "image " + ns[0] if len(ns) == 1 else "images " + ", ".join(ns[:-1]) + " and " + ns[-1]
        if self.kind == "all":
            return "every image in the dataset"
        return f"the finding {self.finding_id}"

    def same_target(self, a: ChatAction) -> bool:
        """Whether `a` targets the same image scope (ignoring structured payload fields
        like `recaption`'s prompt/style so two recaptions on one scope block each other)."""
        def _target_refs(refs: dict | None) -> dict | None:
            if not refs:
                return None
            out = {k: v for k, v in refs.items() if k in ("filter", "images", "ops")}
            return out or None

        return (a.scope_kind or "finding") == self.kind and a.finding_id == self.finding_id \
            and _target_refs(a.scope_refs) == _target_refs(self.refs) and a.arg == self.arg and a.arg2 == self.arg2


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
      of 2026-12-10); "never" for an action with its own `undo`, or for one that changes
      no image (`changes_images` False: `look_for`). Decided by `_snapshot_plan` and
      pinned at confirm.
    - `scopes`: what a line may name (batch D, ruling 2). An action that takes only
      `finding` gets the `Finding` in each callable, as before; one that takes more gets
      the `Scope`, and its `title` is `title(scope, n)`.
    - `clean_arg`: an action that takes a quoted argument cleans it at `store`; None
      drops the line. `needs`: privacy categories that must be on for the prompt to
      offer it (a label name is a tag, ruling 3).
    - `inline`: runs inside confirm's request, with no job and no snapshot, for work of
      milliseconds that the one-worker queue would hold behind a long job (ruling 3).
    - `undo`: reverses exactly what the action recorded in `chat_action_changes`
      (ruling 4); the card offers it once the action is `done`. It may return
      `_sidecars`, which `undo()` writes just before its commit, as `Outcome.sidecars`.
    - `clean_args`: an action that takes two quoted arguments (batch E) cleans both at
      `store` instead of `clean_arg`; None drops the line. A line with a second argument
      for an action without it is dropped.
    - `arg_hint`: the prompt's sentence on how to write its arguments, with `{scope}` for
      an example scope; `fold_args`: whether two lines whose arguments differ only in
      case are one card (label names match whatever their case; caption text does not).
    - `invalidates`: what the card refreshes after Confirm and Undo with no job
      ("labels", "captions", "subfolders", "content_groups", or "thresholds"); "captions" and
      "subfolders" also refresh the dataset's stats (`refresh_stats`) after the commit.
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
    scopes: frozenset[str] = frozenset({"finding"})
    clean_arg: Callable[[AsyncSession, str], Awaitable[str | None]] | None = None
    needs: frozenset[str] = frozenset()
    inline: bool = False
    undo: Callable[..., Awaitable[dict]] | None = None
    # (choice key, value) that overwrites the originals, or True when the action always
    # overwrites (`recaption`), for which the card asks about the snapshot when the
    # setting is off (`_snapshot_options`); with `snapshot="setting"`.
    asks: tuple[str, str] | bool | None = None
    clean_args: Callable[[AsyncSession, str, str | None], Awaitable[tuple[str, str] | None]] | None = None
    arg_hint: str = ""
    fold_args: bool = True
    invalidates: str | None = None
    # False for an action that changes no image (`look_for`, batch G2c): with no snapshot
    # and no Undo, the card says why, rather than blaming the user's setting.
    changes_images: bool = True
    # Optional builder for the preview's "Show images" filter spec (default: `_spec(s)`),
    # letting a scoped action narrow a filter link to the exact eligible subset.
    preview_filter: Callable[[Scope], dict] | None = None
    # False: a finding card acts on what the finding matches when the job runs.
    pin_finding: bool = True
    # True: a finding scope's ids match `_filter_ids` directly, so `_sample_ids` can use
    # the fast `LIMIT` query (including past `SELECT_ALL_ID_CAP`) despite a custom `scope_ids`.
    finding_sample_from_filter: bool = False

    @property
    def scoped(self) -> bool:
        """Takes more than a finding, so its callables get the `Scope`."""
        return self.scopes != frozenset({"finding"})

    def _x(self, s: Scope):
        return s if self.scoped else s.finding

    def title_for(self, s: Scope, n: int) -> str:
        return self.title(s, n) if self.scoped else self.title(s.finding_id, n)

    def preview_spec(self, s: Scope) -> dict:
        return self.preview_filter(s) if self.preview_filter is not None else _spec(s)

    async def count(self, db: AsyncSession, dataset_id: str, s: Scope) -> int:
        return await (self.scope_count or _filter_count)(db, dataset_id, self._x(s))

    async def ids(self, db: AsyncSession, dataset_id: str, s: Scope) -> list[str]:
        return await (self.scope_ids or _filter_ids)(db, dataset_id, self._x(s))

    async def choices_for(self, db: AsyncSession, dataset_id: str, s: Scope) -> list[ChoiceOut]:
        return await self.choices(db, dataset_id, self._x(s)) if self.choices else []

    async def detail_for(self, db: AsyncSession, dataset_id: str, s: Scope) -> dict:
        detail = await self.detail(db, dataset_id, self._x(s)) if self.detail else {}
        if self.scoped and s.kind != "threshold" and (self.pin_finding or s.kind != "finding"):
            # Exactly which images, as the file actions pin theirs: a filter's count can
            # stay the same while its images change, and the work must be on the images
            # the card showed.
            detail = {**detail, "scope_key": _ids_key(await self.ids(db, dataset_id, s))}
        return detail

    async def refusals_for(self, db: AsyncSession, dataset_id: str, s: Scope) -> list[str]:
        return await self.refusals(db, dataset_id, self._x(s)) if self.refusals else []


# --- Scope -------------------------------------------------------------------------------
# The filter builder lives in `services/image_filters.py` (moved out of `routers/images.py`
# in Decision 25 Step 4b).


def _spec(x: Finding | Scope) -> dict:
    if isinstance(x, Scope):
        return dict(x.spec or {}) if x.finding is None else x.finding.filter_spec.model_dump(exclude_none=True)
    return x.filter_spec.model_dump(exclude_none=True)


def _params(dataset_id: str, x: Finding | Scope):
    from backend.schemas.image import ImageIdsParams

    return ImageIdsParams(dataset_id=dataset_id, **_spec(x))


def _filtered(query, dataset_id: str, f: Finding | Scope):
    if isinstance(f, Scope) and f.kind == "images":
        ids = list(f.image_ids or [])
        if not ids:
            return query.where(False)
        return query.where(Image.dataset_id == dataset_id, Image.id.in_(ids))
    from backend.services.image_filters import _apply_image_filters

    return _apply_image_filters(query, _params(dataset_id, f))


async def _filter_count(db: AsyncSession, dataset_id: str, f: Finding | Scope) -> int:
    if isinstance(f, Scope) and f.kind == "images":
        return len(f.image_ids or [])
    return int(await db.scalar(_filtered(select(func.count(Image.id)), dataset_id, f)) or 0)


async def _filter_ids(db: AsyncSession, dataset_id: str, f: Finding | Scope) -> list[str]:
    from backend.services.image_filters import _ordered_ids_query

    if isinstance(f, Scope) and f.kind == "images":
        return list(f.image_ids or [])
    return list((await db.execute(_ordered_ids_query(_params(dataset_id, f)))).scalars().all())


def _cap() -> int:
    from backend.services import image_filters

    return image_filters.SELECT_ALL_ID_CAP


def _plural(n: int, word: str = "image") -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _parse_multi_choice(raw: str | None) -> list[str]:
    return [v.strip() for v in (raw or "").split(",") if v.strip()]


async def _scope_note(db: AsyncSession, dataset_id: str, s: Scope) -> list[str]:
    if s.kind == "filter":
        from backend.services import analyst_refs

        desc = await analyst_refs.describe_filter_for_db(db, dataset_id, s.spec or {}, chat_id=s.chat_id)
        return [f"The images: {s.words()}, {desc}."]
    if s.kind == "images":
        return [f"The images: {s.words()}."]
    if s.kind == "all":
        return ["The images: every image in the dataset."]
    return []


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

# Explicit `gate_reasons` entry when `move_to_rejects` runs on a filter, set, or image
# list with no Health finding (Decision 25 Step 10). Privacy-safe (no dataset text) and
# cleared with `gate_rejected` when an image leaves `rejects/`.
ANALYST_REJECT_REASON = "analyst_rejected"

# The card's words for each flag finding: (one, many).
_REJECT_WORDS: dict[str, tuple[str, str]] = {
    "blurry": ("blurry image", "blurry images"),
    "noisy": ("noisy image", "noisy images"),
    "uniform": ("near-uniform image", "near-uniform images"),
    "watermarked": ("watermarked image", "watermarked images"),
    "nsfw": ("image flagged NSFW", "images flagged NSFW"),
    "ai_artifacts": ("image with AI artifacts", "images with AI artifacts"),
}


def _rejects_title(s: Scope, n: int) -> str:
    if s.kind != "finding":
        return f"Move {_plural(n)} to {REJECTS_FOLDER}/"
    one, many = _REJECT_WORDS.get(s.finding_id or "", ("flagged image", "flagged images"))
    return f"Move {n} {one if n == 1 else many} to {REJECTS_FOLDER}/"


async def _rejects_scope_data(db: AsyncSession, dataset_id: str, s: Scope) -> tuple[list[str], int]:
    """Eligible image ids (never those already under `rejects/`) and how many were skipped.
    Cached on `s.cache` for one request."""
    cached = s.cache.get("rejects")
    if cached is not None:
        return cached
    raw_ids = await _filter_ids(db, dataset_id, s)
    if s.kind == "finding" or not raw_ids:
        res = (raw_ids, 0)
    else:
        from backend.services.gate_flags import under_rejects

        eligible: set[str] = set()
        # Look up by PK `Image.id IN (...)` alone: adding `dataset_id = ?` makes SQLite
        # (without ANALYZE) walk the whole dataset per chunk instead of probing PKs.
        # `raw_ids` already came from `_filter_ids` limited to `dataset_id`.
        for chunk in chunked(raw_ids, 900):
            eligible.update((await db.execute(
                select(Image.id).where(Image.id.in_(chunk), ~under_rejects())
            )).scalars().all())
        kept = [i for i in raw_ids if i in eligible]
        res = (kept, len(raw_ids) - len(kept))
    s.cache["rejects"] = res
    return res


async def _rejects_ids(db: AsyncSession, dataset_id: str, s: Scope) -> list[str]:
    return (await _rejects_scope_data(db, dataset_id, s))[0]


async def _rejects_count(db: AsyncSession, dataset_id: str, s: Scope) -> int:
    return len(await _rejects_ids(db, dataset_id, s))


def _rejects_preview_filter(s: Scope) -> dict:
    spec = _spec(s)
    if s.kind == "filter" and "in_rejects" not in spec:
        return {**spec, "in_rejects": False}
    return spec


async def _rejects_folders(db: AsyncSession, dataset_id: str, ids: list[str]) -> dict[str, int]:
    """Where `ids` would be filed, with how many go to each."""
    out: dict[str, int] = {}
    # PK-only lookup (`ids` are already limited to `dataset_id`); see `_rejects_scope_data`.
    for chunk in chunked(ids, 900):
        rows = (await db.execute(
            select(Image.subfolder, func.count(Image.id))
            .where(Image.id.in_(chunk))
            .group_by(Image.subfolder)
        )).all()
        for sub, n in rows:
            target = join_subfolder(REJECTS_FOLDER, sub or "")
            out[target] = out.get(target, 0) + int(n)
    return dict(sorted(out.items()))


async def _rejects_detail(db: AsyncSession, dataset_id: str, s: Scope) -> dict:
    ids, skipped = await _rejects_scope_data(db, dataset_id, s)
    folders = await _rejects_folders(db, dataset_id, ids)
    shown = ", ".join(f"{t}/" for t in list(folders)[:3]) + (", …" if len(folders) > 3 else "")
    where = (f"Files them in {shown}" if len(folders) <= 1
             else f"Files them in {len(folders)} folders ({shown})")
    notes = await _scope_note(db, dataset_id, s)
    if skipped:
        notes.append(f"{_plural(skipped)} already in {REJECTS_FOLDER}/ {'is' if skipped == 1 else 'are'} left out.")
    if folders:
        notes.append(
            f"{where}, so each image keeps its own folder inside {REJECTS_FOLDER}/, and flags them so an "
            "export and a folder's kept count leave them out. No file is moved or deleted."
        )
    return {
        "folders": folders,
        "ids_key": _ids_key(ids),
        "notes": notes,
    }


async def _rejects_execute(
    db: AsyncSession, dataset_id: str, s: Scope, ids: list[str], choice: dict, *,
    action_id: int, confirmed: dict,
) -> Outcome:
    """Flag and file `ids` as the gate files its rejects (`run_gate.apply_gate`): every
    move staged with `commit=False`, then one commit, so the action moves all of them or
    none. `clear_gate_flags=False`, as the gate passes it: the flags just set are on
    images still outside `rejects/` until the last move is staged."""
    from backend.services.dataset_service import refresh_stats
    from backend.services.image_move import move_to_subfolder

    # Compare destination folders and `ids_key` only (ignoring `notes`, which carry label
    # or filter descriptions, and `scope_key`, already verified by `_attempt`).
    now = await _rejects_detail(db, dataset_id, s)
    if any(now[k] != confirmed.get(k) for k in ("folders", "ids_key")):
        return _changed("moved")
    reason = health_service.FLAG_FINDING_KEYS[s.finding.id] if s.kind == "finding" else ANALYST_REJECT_REASON
    by_target: dict[str, list[str]] = {}
    for chunk in chunked(ids):
        # PK-only lookup (filter `dataset_id` in Python) so SQLite never scans the dataset.
        images = (await db.execute(
            select(Image).where(Image.id.in_(chunk))
        )).scalars().all()
        for img in images:
            if img.dataset_id != dataset_id:
                continue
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


# --- move_to_folder (Decision 25 Step 11) -----------------------------------------------
# Moves images to a virtual subfolder (or "/" for the top level) through
# `image_move.move_to_subfolder(..., rename_on_move=False)`, inline at Confirm with no
# snapshot and its own Undo in `chat_action_changes`. Requires `file_names` on, passes
# the route's own `normalize_subfolder` guard, and refuses `rejects` destinations so
# unflagged images are never filed under `rejects/` (use `move_to_rejects` for those).

_FOLDER_HINT = 'Syntax: move_to_folder "curated/best" {scope} ("/" = top level).'


def _normalize_folder_raw(raw: str) -> str | None:
    """Validate and normalize a folder path from a model line using the route's own
    `normalize_subfolder` guard. Returns None on blank/control chars, `..` segments, or
    paths past `ChatAction.arg`'s 64-char width."""
    from backend.utils import normalize_subfolder

    if not raw.strip() or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        return None
    try:
        clean = normalize_subfolder(raw)
    except HTTPException:
        return None
    if len(clean) > 64:
        return None
    return clean


def _is_rejects_folder_arg(raw: str) -> bool:
    from backend.services.gate_flags import is_under_rejects

    clean = _normalize_folder_raw(raw)
    return clean is not None and is_under_rejects(clean)


async def _clean_folder(db: AsyncSession, raw: str) -> str | None:
    from backend.services.gate_flags import is_under_rejects

    clean = _normalize_folder_raw(raw)
    if clean is None or is_under_rejects(clean):
        return None
    return clean


def _folder_where(target: str) -> str:
    return f'"{target}/"' if target else "the top level"


def _folder_title(s: Scope, n: int) -> str:
    target = s.arg or ""
    return f"Move {_plural(n)} to {_folder_where(target)}"


async def _folder_exists(db: AsyncSession, dataset_id: str, target: str) -> bool:
    if not target:
        return True
    from backend.models import Dataset

    ds = await db.get(Dataset, dataset_id)
    if ds is not None and target in (ds.declared_subfolders or []):
        return True
    found = await db.scalar(
        select(Image.id).where(Image.dataset_id == dataset_id, Image.subfolder == target).limit(1)
    )
    return found is not None


async def _folder_scope_data(db: AsyncSession, dataset_id: str, s: Scope) -> tuple[list[str], int, int]:
    """Eligible image ids (excluding images already in `target`, case-sensitive), how
    many were already there, and how many carry `gate_rejected` that will be cleared on
    move out of `rejects/`. Cached on `s.cache` for one request."""
    cached = s.cache.get("move_folder")
    if cached is not None:
        return cached
    target = s.arg or ""
    raw_ids = await _filter_ids(db, dataset_id, s)
    if not raw_ids:
        res = ([], 0, 0)
    else:
        from backend.services.gate_flags import is_under_rejects

        clears_rejects = not is_under_rejects(target)
        by_id: dict[str, tuple[str, bool]] = {}
        # PK-only lookup (`raw_ids` are already limited to `dataset_id`); see `_rejects_scope_data`.
        for chunk in chunked(raw_ids, 900):
            rows = (await db.execute(
                select(Image.id, Image.subfolder, Image.quality_flags).where(Image.id.in_(chunk))
            )).all()
            for img_id, sub, qflags in rows:
                by_id[img_id] = (sub or "", bool((qflags or {}).get("gate_rejected")))
        kept: list[str] = []
        rejects_leaving = 0
        for img_id in raw_ids:
            info = by_id.get(img_id)
            if info is None or info[0] == target:
                continue
            kept.append(img_id)
            if clears_rejects and info[1]:
                rejects_leaving += 1
        res = (kept, len(raw_ids) - len(kept), rejects_leaving)
    s.cache["move_folder"] = res
    return res


async def _folder_ids(db: AsyncSession, dataset_id: str, s: Scope) -> list[str]:
    return (await _folder_scope_data(db, dataset_id, s))[0]


async def _folder_count(db: AsyncSession, dataset_id: str, s: Scope) -> int:
    return len(await _folder_ids(db, dataset_id, s))


async def _folder_detail(db: AsyncSession, dataset_id: str, s: Scope) -> dict:
    target = s.arg or ""
    ids, already, rejects_leaving = await _folder_scope_data(db, dataset_id, s)
    notes = await _scope_note(db, dataset_id, s)
    if target and not await _folder_exists(db, dataset_id, target):
        notes.append(f'Creates the new folder "{target}/".')
    if already:
        notes.append(
            f"{_plural(already)} already in {_folder_where(target)} "
            f"{'is' if already == 1 else 'are'} left as {'it is' if already == 1 else 'they are'}."
        )
    if rejects_leaving:
        notes.append(
            f"{_plural(rejects_leaving)} from {REJECTS_FOLDER}/ will have "
            f"{'its' if rejects_leaving == 1 else 'their'} reject flag cleared when moved out."
        )
    notes.append("Moves them in the gallery only; no file is moved or renamed on disk.")
    return {
        "subfolder": target,
        "ids_key": _ids_key(ids),
        "rejects_leaving": rejects_leaving,
        "notes": notes,
    }


async def _folder_execute(
    db: AsyncSession, dataset_id: str, s: Scope, ids: list[str], choice: dict, *,
    action_id: int, confirmed: dict,
) -> Outcome:
    """Move `ids` to `s.arg` through `image_move.move_to_subfolder(..., rename_on_move=False,
    commit=False)` and record each image's old folder (plus any cleared reject flags) in
    `chat_action_changes`. `_run_inline` commits claim, move, changes and outcome together."""
    from backend.services.gate_flags import is_under_rejects
    from backend.services.image_move import move_to_subfolder
    from backend.utils import normalize_subfolder

    target = normalize_subfolder(s.arg or "")
    if is_under_rejects(target):
        return Outcome("failed", error=f"Use move_to_rejects to file images under {REJECTS_FOLDER}/. Nothing was moved.")
    loaded: dict[str, Image] = {}
    for chunk in chunked(ids, 900):
        rows = (await db.execute(select(Image).where(Image.id.in_(chunk)))).scalars().all()
        for img in rows:
            if img.dataset_id == dataset_id:
                loaded[img.id] = img
    to_move = [loaded[i] for i in ids if i in loaded and (loaded[i].subfolder or "") != target]
    if not to_move:
        return Outcome("failed", error="No images needed moving any more. Nothing was done.")
    moved_ids = [img.id for img in to_move]
    rejects_leaving = sum(1 for img in to_move if bool((img.quality_flags or {}).get("gate_rejected")))
    if (
        target != confirmed.get("subfolder")
        or _ids_key(moved_ids) != confirmed.get("ids_key")
        or rejects_leaving != confirmed.get("rejects_leaving")
    ):
        return _changed("moved")
    changes: list[ChatActionChange] = []
    for img in to_move:
        changes.append(ChatActionChange(
            action_id=action_id, kind="subfolder", image_id=img.id,
            before=(img.subfolder or ""), after_hash=target,
        ))
        qflags = img.quality_flags or {}
        if qflags.get("gate_rejected"):
            changes.append(ChatActionChange(
                action_id=action_id, kind="gate_flags", image_id=img.id,
                before=json.dumps({
                    "gate_rejected": True,
                    "gate_reasons": list(qflags.get("gate_reasons") or []),
                }),
            ))
    res = await move_to_subfolder(
        db, moved_ids, target, rename_on_move=False, commit=False, clear_gate_flags=True,
    )
    return Outcome(
        "done",
        result={
            "moved": res["moved"],
            "subfolder": target,
            "summary": f"Moved {_plural(res['moved'])} to {_folder_where(target)}.",
        },
        changes=changes,
    )


async def _folder_undo(db: AsyncSession, chat: Chat, a: ChatAction) -> dict:
    """Move back only images that are still in the folder this action moved them to; an
    image moved again since by the user is left where it is and counted. Restores cleared
    `gate_rejected`/`gate_reasons` flags when returning an image back under `rejects/`."""
    from backend.services.gate_flags import clear_gate_flags_outside_rejects, is_under_rejects
    from backend.services.image_move import move_to_subfolder

    rows = (await db.execute(select(ChatActionChange).where(ChatActionChange.action_id == a.id))).scalars().all()
    sub_rows = [r for r in rows if r.kind == "subfolder" and r.image_id]
    gate_rows = {r.image_id: r.before for r in rows if r.kind == "gate_flags" and r.image_id and r.before}
    if not sub_rows:
        return {"undo_summary": "There was nothing to take back.",
                "undo_restored": 0, "undo_moved_since": 0, "undo_gone": 0}
    fallback_after = (a.result or {}).get("subfolder") or ""
    by_id = {
        r.image_id: (r.before or "", r.after_hash if r.after_hash is not None else fallback_after)
        for r in sub_rows
    }
    images: list[Image] = []
    for chunk in chunked(list(by_id), 900):
        chunk_rows = (await db.execute(select(Image).where(Image.id.in_(chunk)))).scalars().all()
        images.extend(img for img in chunk_rows if img.dataset_id == chat.dataset_id)
    by_old: dict[str, list[str]] = {}
    restored_imgs: list[tuple[Image, str]] = []
    moved_since = 0
    for img in images:
        old_sub, expected_after = by_id[img.id]
        if (img.subfolder or "") != expected_after:
            moved_since += 1
            continue
        by_old.setdefault(old_sub, []).append(img.id)
        restored_imgs.append((img, old_sub))
    gone = len(by_id) - len(images)

    # Restore saved reject flags before staging subfolder UPDATEs so ORM flush never
    # races with `move_to_subfolder`'s bulk `sa_update`, then clear any flags outside
    # `rejects/` once at the end.
    restored_flags = False
    for img, old_sub in restored_imgs:
        raw_gate = gate_rows.get(img.id)
        if raw_gate and is_under_rejects(old_sub):
            saved = json.loads(raw_gate)
            flags = dict(img.quality_flags or {})
            flags["gate_rejected"] = True
            if saved.get("gate_reasons"):
                flags["gate_reasons"] = list(saved["gate_reasons"])
            img.quality_flags = flags
            restored_flags = True
    if restored_flags:
        await db.flush()
    for old_sub, group_ids in sorted(by_old.items()):
        await move_to_subfolder(
            db, group_ids, old_sub, rename_on_move=False, commit=False, clear_gate_flags=False,
        )
    if by_old:
        await clear_gate_flags_outside_rejects(db, chat.dataset_id)

    restored = len(restored_imgs)
    if restored:
        noun = "its previous folder" if restored == 1 else "their previous folders"
        summary = f"Moved {_plural(restored)} back to {noun}"
    else:
        summary = "Nothing was moved back"
    if moved_since:
        summary += (f"; {moved_since} {'was' if moved_since == 1 else 'were'} moved since and left "
                    f"where {'it is' if moved_since == 1 else 'they are'}")
    if gone:
        summary += f"; {_plural(gone)} {'is' if gone == 1 else 'are'} gone"
    summary += "."
    return {
        "undo_summary": summary,
        "undo_restored": restored,
        "undo_moved_since": moved_since,
        "undo_gone": gone,
    }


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


# --- recaption (Decision 25 Step 12) ----------------------------------------------------
# Dedicated `crucible-recaption` block with multi-line prompts (including
# `{previous_caption}` rewrites), prompt-taking model picker with remote/billed warnings,
# unconditional snapshot asking when the setting is off, and a 5-image trial first when
# over 5 images match. Keeps `start_caption_job` inside `analyst_actions.py` so
# `analyst_recaption.py` stays off `backend.routers` (`test_router_import_guard.py`).


async def _recaption_execute(
    db: AsyncSession, dataset_id: str, s: Scope, ids: list[str], choice: dict, *,
    action_id: int, confirmed: dict,
) -> Outcome:
    """Queue a caption job overwriting `ids` (or the first 5 when running a trial) with
    the custom prompt from `s.refs["prompt"]`.

    Never pass an empty id list to `start_caption_job`, which widens it to the whole
    dataset."""
    from backend.routers.captioning import CaptionJobRequest, start_caption_job
    from backend.services.caption_setup import providers_key, read_setup

    if not ids:
        return Outcome("stale", error="No images were left to recaption by the time the action ran.")
    setup = await read_setup(db)
    options_list = await recaption_actions.prompt_model_options(db, setup)
    options = {o.value: o for o in options_list}
    prompt = recaption_actions.prompt_of(s)
    exp_style = recaption_actions.explicit_style_of(s)
    if (
        setup.pinned() != confirmed.get("setup")
        or providers_key(options_list) != confirmed.get("providers_key")
        or prompt != confirmed.get("prompt")
        or (exp_style or "detailed") != confirmed.get("style")
    ):
        return Outcome("failed", error="Your Captioning page setup or a provider's settings changed after you "
                                       "confirmed, so this is no longer what the card showed. Nothing was "
                                       "captioned; ask again.")
    model = choice.get("model")
    if not model or model not in options:
        return Outcome("failed", error="The model you picked is no longer offered (Ollama stopped, or the provider "
                                       "changed). Nothing was captioned; ask again.")
    is_trial = len(ids) > recaption_actions.RECAPTION_TRIAL_SIZE and choice.get("run_mode", "trial") == "trial"
    run_ids = list(ids[:recaption_actions.RECAPTION_TRIAL_SIZE]) if is_trial else list(ids)
    if not run_ids:
        return Outcome("stale", error="No images were left to recaption by the time the action ran.")
    job_label = (
        f"Recaption trial ({_plural(len(run_ids))} of {len(ids)})"
        if is_trial else f"Recaption ({_plural(len(run_ids))})"
    )
    fields = recaption_actions.build_request_fields(setup, model, prompt, exp_style)
    trial_started_at = utcnow().isoformat() if is_trial else None
    body = CaptionJobRequest(dataset_id=dataset_id, image_ids=run_ids, label=job_label, **fields)
    res = await start_caption_job(db, body, label_prefix="Analyst: ",
                                  extra_config={"analyst_action_id": action_id})
    if res.get("job_id") is None:
        return Outcome("stale", error="None of the images was left to recaption by the time the action ran.")
    out_result: dict = {
        "images": len(run_ids),
        "total_scope": len(ids),
        "remaining_count": (len(ids) - len(run_ids)) if is_trial else 0,
        "model": options[model].label,
        "model_value": model,
        "caption_job_id": res["job_id"],
        "trial": is_trial,
        "trial_ids": list(run_ids) if is_trial else [],
    }
    if is_trial:
        out_result["trial_started_at"] = trial_started_at
        out_result["trial_settings"] = recaption_actions.trial_settings_from_fields(fields)
    return Outcome("done", result=out_result)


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


def _check_title(s: Scope, n: int) -> str:
    return f"Check {_plural(n, 'caption')} against {'its image' if n == 1 else 'their images'}"


async def _check_scope_data(db: AsyncSession, dataset_id: str, s: Scope) -> tuple[list[str], int, int]:
    """Eligible image ids (captioned with no verdict or a stale verdict, matching
    `start_caption_check(..., recheck_all=False)`) plus `(skipped_uncaptioned,
    skipped_current)` counts for non-finding scopes. Cached on `s.cache`."""
    cached = s.cache.get("check")
    if cached is not None:
        return cached
    raw_ids = await _filter_ids(db, dataset_id, s)
    if s.kind == "finding" or not raw_ids:
        res = (raw_ids, 0, 0)
    else:
        from backend.utils import caption_match_clause

        eligible: set[str] = set()
        uncaptioned = 0
        # PK-only lookups (`raw_ids` are already limited to `dataset_id`); see `_rejects_scope_data`.
        for chunk in chunked(raw_ids, 900):
            eligible.update((await db.execute(
                select(Image.id).where(
                    Image.id.in_(chunk),
                    caption_match_clause("needs_check"),
                )
            )).scalars().all())
            uncaptioned += int(await db.scalar(
                select(func.count(Image.id)).where(
                    Image.id.in_(chunk), Image.caption_text == "",
                )
            ) or 0)
        kept = [i for i in raw_ids if i in eligible]
        current = max(len(raw_ids) - len(kept) - uncaptioned, 0)
        res = (kept, uncaptioned, current)
    s.cache["check"] = res
    return res


async def _check_ids(db: AsyncSession, dataset_id: str, s: Scope) -> list[str]:
    return (await _check_scope_data(db, dataset_id, s))[0]


async def _check_count(db: AsyncSession, dataset_id: str, s: Scope) -> int:
    return len(await _check_ids(db, dataset_id, s))


def _check_preview_filter(s: Scope) -> dict:
    spec = _spec(s)
    if s.kind in ("filter", "all") and "caption_match" not in spec:
        return {**spec, "caption_match": "needs_check"}
    return spec


async def _check_options(db: AsyncSession) -> tuple[list[_CheckOption], int]:
    """The card's options, one per provider and passed model (both logprobs and vision),
    in the panel's order; and how many providers were left out for not sending images.
    `check_options` lists failed and unprobed models too, for the panel to show; only a
    model passing both checks can run."""
    from backend.services.caption_check import check_options, config_label

    out = await check_options(db)
    options = [
        _CheckOption(
            value=f"{p.id}:{m.model}", label=f"{p.name} · {m.model}", provider_id=p.id, model=m.model,
            config=config_label(m.model, m.thinking == "on", p.side), measured=m.measured,
            warning=p.warning, local=not (p.is_remote or p.is_billed),
            pin=(p.id, p.host, p.is_remote, p.is_billed, p.side, m.model, m.thinking, m.vision_ok),
        )
        for p in out.providers for m in p.models if m.ok and m.vision_ok is True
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


async def _check_choices(db: AsyncSession, dataset_id: str, s: Scope) -> list[ChoiceOut]:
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


async def _check_detail(db: AsyncSession, dataset_id: str, s: Scope) -> dict:
    """Pins every option's provider and probe state, as `_caption_detail` pins
    `providers_key`: a switch turned off, a probe cleared or re-run, a new URL, billing or
    image side changes it, so confirm refuses and the job checks nothing."""
    options, _ = await _check_options(db)
    key = hashlib.sha256(repr(sorted(o.pin for o in options)).encode()).hexdigest()[:16]
    notes = await _scope_note(db, dataset_id, s)
    if s.kind != "finding":
        _ids, uncaptioned, current = await _check_scope_data(db, dataset_id, s)
        skipped_parts = []
        if uncaptioned:
            skipped_parts.append(_plural(uncaptioned, "uncaptioned image"))
        if current:
            skipped_parts.append(f"{_plural(current)} with a current verdict")
        if skipped_parts:
            verb = "is" if (uncaptioned + current) == 1 else "are"
            notes.append(f"{' and '.join(skipped_parts).capitalize()} {verb} left out.")
    notes += [
        "Checks each captioned image with no verdict, or whose caption or pixels changed since its "
        "verdict; current verdicts are kept.",
        "Each image is sent to the provider with its caption.",
    ]
    return {"options_key": key, "notes": notes}


async def _no_check_option_refusal(db: AsyncSession, lead: str) -> list[str]:
    """Why a caption check or a look-for has no model to run on, naming the step(s)
    actually missing: Send images only when no provider sends them, Check vision when
    a model already passed logprobs, else Check logprobs and Check vision. A provider
    that sends images by default (a local one) is not told to turn it on."""
    from backend.services.caption_check import check_options

    out = await check_options(db)
    if any(m.ok and m.vision_ok is True for p in out.providers for m in p.models):
        return []
    if not out.providers:
        why = (f" ({_plural(out.images_off, 'provider')} {'has' if out.images_off == 1 else 'have'} "
               "Send images off.)" if out.images_off else "")
        return [f"{lead}: turn on Send images for one in Settings → LLM Providers, then pass Check logprobs "
                "and Check vision for a model in the Captioning page's Check captions panel." + why]
    names = ", ".join(p.name for p in out.providers)
    lp_ok_models = [m for p in out.providers for m in p.models if m.ok]
    if lp_ok_models:
        vision_failed = sum(1 for m in lp_ok_models if m.vision_ok is False)
        tried = (f" ({_plural(vision_failed, 'model')} tried Check vision and failed.)"
                 if vision_failed else "")
        return [f"{lead}: no logprobs-ready model has passed Check vision. Run Check vision for a model "
                f"on {names} in Settings → LLM Providers or the Captioning page's Check captions panel." + tried]
    failed = sum(len(p.models) for p in out.providers)
    tried = (f" ({_plural(failed, 'model')} tried it and failed.)" if failed else "")
    return [f"{lead}: no model has passed Check logprobs and Check vision. Run them for a model on {names} "
            "in the Captioning page's Check captions panel." + tried]


async def _check_refusals(db: AsyncSession, dataset_id: str, s: Scope) -> list[str]:
    return await _no_check_option_refusal(db, "No provider can check captions yet")


async def _check_execute(
    db: AsyncSession, dataset_id: str, s: Scope, ids: list[str], choice: dict, *,
    action_id: int, confirmed: dict,
) -> Outcome:
    """Queue the check the Captioning page's panel queues, on exactly `ids`, with the
    model the card picked. Done once the job is queued; the card follows the job."""
    from backend.schemas.caption_check import CaptionCheckRequest
    from backend.services.caption_check import start_caption_check

    if not ids:
        return Outcome("stale", error="No captions were left to check by the time the action ran.")
    # The providers' pin only: a scoped action's confirmed detail also carries its
    # `scope_key`, which `_attempt` has already checked.
    if (await _check_detail(db, dataset_id, s))["options_key"] != confirmed.get("options_key"):
        return Outcome("failed", error="A provider's settings or a model's logprobs or vision check changed after you "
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


# --- add_label and remove_label (batch D2) ----------------------------------------------
# Rulings 2 and 3 of 2026-12-10 and the batch D amendment: on a finding, a filter or
# images the chat numbered; run at confirm with no job and no snapshot; their own Undo,
# from `chat_action_changes`. Through `label_service`, the code `POST /labels/assign` runs.


_LABEL_HINT = 'Syntax: {action} "needs review" {scope}.'


def _add_label_title(s: Scope, n: int) -> str:
    return f'Add the label "{s.arg}" to {_plural(n)}'


def _remove_label_title(s: Scope, n: int) -> str:
    return f'Remove the label "{s.arg}" from {_plural(n)}'


async def _clean_new_label(db: AsyncSession, name: str) -> str | None:
    """A name the label rules accept, existing or not: blank or too long drops the line.
    An existing label is named in its own spelling, as labels match case-insensitively."""
    from backend.services import label_service

    try:
        clean = label_service.clean_label_name(name)
    except HTTPException:
        return None
    label = await label_service.label_by_name(db, clean)
    return label.name if label is not None else clean


async def _clean_existing_label(db: AsyncSession, name: str) -> str | None:
    """An existing label's own spelling; a name no label has drops the line."""
    from backend.services import label_service

    label = await label_service.label_by_name(db, name)
    return label.name if label is not None else None


async def _with_label(db: AsyncSession, ids: list[str], label_id: str) -> set[str]:
    """Which of `ids` carry the label."""
    from backend.models.label import ImageLabel

    out: set[str] = set()
    for chunk in chunked(ids, 900):
        out.update((await db.execute(select(ImageLabel.image_id).where(
            ImageLabel.image_id.in_(chunk), ImageLabel.label_id == label_id))).scalars().all())
    return out


async def _remove_label_ids(db: AsyncSession, dataset_id: str, s: Scope) -> list[str]:
    """The scope's images that carry the label: only those can lose it."""
    from backend.services import label_service

    ids = await _filter_ids(db, dataset_id, s)
    label = await label_service.label_by_name(db, s.arg or "")
    if label is None or not ids:
        return []
    have = await _with_label(db, ids, label.id)
    return [i for i in ids if i in have]


async def _remove_label_count(db: AsyncSession, dataset_id: str, s: Scope) -> int:
    return len(await _remove_label_ids(db, dataset_id, s))


async def _add_label_detail(db: AsyncSession, dataset_id: str, s: Scope) -> dict:
    from backend.services import label_service

    label = await label_service.label_by_name(db, s.arg or "")
    notes = await _scope_note(db, dataset_id, s)
    if label is None:
        notes.append(f'Creates the new label "{s.arg}". Labels are shared by all datasets.')
    else:
        already = len(await _with_label(db, await _filter_ids(db, dataset_id, s), label.id))
        if already:
            notes.append(f"{_plural(already)} already {'has' if already == 1 else 'have'} it, and "
                         f"{'is' if already == 1 else 'are'} left as {'it is' if already == 1 else 'they are'}.")
    return {"label_id": label.id if label is not None else "new", "notes": notes}


async def _remove_label_detail(db: AsyncSession, dataset_id: str, s: Scope) -> dict:
    from backend.services import label_service

    label = await label_service.label_by_name(db, s.arg or "")
    return {"label_id": label.id if label is not None else None, "notes": await _scope_note(db, dataset_id, s)}


def _label_changed(confirmed: dict, label_id: str) -> bool:
    return confirmed.get("label_id") not in (None, label_id)


async def _add_label_execute(db: AsyncSession, dataset_id: str, s: Scope, ids: list[str], choice: dict, *,
                             action_id: int, confirmed: dict) -> Outcome:
    from backend.services import label_service

    label = await label_service.label_by_name(db, s.arg or "")
    created = label is None
    if created:
        if confirmed.get("label_id") != "new":
            return Outcome("failed", error="The label was deleted since the card was shown. Nothing was done.")
        label = await label_service.create_label_row(db, label_service.clean_label_name(s.arg or ""))
        db.add(ChatActionChange(action_id=action_id, kind="label_created", label_id=label.id))
    elif _label_changed(confirmed, label.id):
        return Outcome("failed", error="The label changed since the card was shown. Nothing was done.")
    res = await label_service.assign(db, ids, [label.id], [], record=True)
    db.add_all(ChatActionChange(action_id=action_id, kind="label_added", image_id=i, label_id=lid)
               for i, lid in res.added_pairs)
    summary = f'Added the label "{label.name}" to {_plural(res.added)}'
    if len(res.images) > res.added:
        summary += f"; {len(res.images) - res.added} already had it"
    summary += "." + (f' The label "{label.name}" is new.' if created else "")
    return Outcome("done", result={"label_id": label.id, "label": label.name, "added": res.added,
                                   "created": created, "summary": summary})


async def _remove_label_execute(db: AsyncSession, dataset_id: str, s: Scope, ids: list[str], choice: dict, *,
                                action_id: int, confirmed: dict) -> Outcome:
    from backend.services import label_service

    label = await label_service.label_by_name(db, s.arg or "")
    if label is None or _label_changed(confirmed, label.id):
        return Outcome("failed", error="The label changed since the card was shown. Nothing was done.")
    res = await label_service.assign(db, ids, [], [label.id], record=True)
    db.add_all(ChatActionChange(action_id=action_id, kind="label_removed", image_id=i, label_id=lid)
               for i, lid in res.removed_pairs)
    return Outcome("done", result={"label_id": label.id, "label": label.name, "removed": res.removed,
                                   "summary": f'Removed the label "{label.name}" from {_plural(res.removed)}.'})


async def _label_undo(db: AsyncSession, chat: Chat, a: ChatAction) -> dict:
    """Ruling 3 of 2026-12-10, exactly: take the label off only the images the action
    put it on, put it back only on the images the action took it from (and still in this
    chat's dataset), and delete a label the action created only if nothing uses it by
    then. A label edited by hand since is left as it is: an image the user took it off
    is not touched, and nothing outside the record is."""
    from backend.models.label import Label
    from backend.services import label_service

    rows = (await db.execute(select(ChatActionChange).where(ChatActionChange.action_id == a.id))).scalars().all()
    # An add that found the label on every image recorded nothing, but its result still
    # names the label: "deleted since" would be false.
    label_id = next((r.label_id for r in rows if r.label_id), None) or (a.result or {}).get("label_id")
    label = await db.get(Label, label_id) if label_id else None
    if label is None:
        return {"undo_summary": "The label was deleted since, so there was nothing to take back."}
    added = [r.image_id for r in rows if r.kind == "label_added" and r.image_id]
    removed = [r.image_id for r in rows if r.kind == "label_removed" and r.image_id]
    taken = put = 0
    if added:
        taken = (await label_service.assign(db, added, [], [label.id])).removed
    if removed:
        here = list((await db.execute(select(Image.id).where(
            Image.id.in_(removed), Image.dataset_id == chat.dataset_id))).scalars().all())
        if here:
            put = (await label_service.assign(db, here, [label.id], [])).added
    deleted = False
    if any(r.kind == "label_created" for r in rows) and await label_service.usage_count(db, label.id) == 0:
        await db.delete(label)
        deleted = True
    parts = []
    if added:
        parts.append(f'Took the label "{label.name}" off {_plural(taken)}')
        if taken < len(added):
            parts[-1] += f" ({len(added) - taken} no longer had it)"
    if removed:
        parts.append(f'put it back on {_plural(put)}' if added else f'Put the label "{label.name}" back on {_plural(put)}')
        if put < len(removed):
            parts[-1] += f" ({len(removed) - put} had it again or are gone)"
    summary = "; ".join(parts) + "." if parts else "There was nothing to take back."
    if deleted:
        summary += " The label it created is deleted, since nothing else uses it."
    return {"undo_summary": summary, "undo_label_deleted": deleted}


# --- upscale (batch D3) ------------------------------------------------------------------
# Ruling 7 of 2026-12-10 and the batch D amendment, rulings 6 and 7: the Upscale page's
# own job (`upscale_job.start_upscale_job`), on `low_resolution`, a filter or images; the
# model a card choice from the models folder; Replace pre-selected, Copy offered; each
# result shrunk to the dataset's target short side; and, with the setting off, the card
# asks whether to snapshot before it overwrites the originals.


def _upscale_models() -> list[dict]:
    from backend.config import settings
    from backend.ml.upscaler import scan_upscale_models

    return scan_upscale_models(settings.upscale_models_dir)


async def _upscale_target(db: AsyncSession, dataset_id: str) -> tuple[int, bool]:
    """The dataset's target short side, and whether it is the dataset's own (not the
    health report's default)."""
    from backend.models import Dataset

    ds = await db.get(Dataset, dataset_id)
    own = ds.target_resolution if ds is not None else None
    return (own or health_service.DEFAULT_TARGET_SHORT_SIDE), own is not None


def _upscale_title(s: Scope, n: int) -> str:
    return f"Upscale {_plural(n)}" + (" below the target resolution" if s.kind == "finding" else "")


async def _short_sides(db: AsyncSession, ids: list[str]) -> list[int]:
    out: list[int] = []
    for chunk in chunked(ids, 900):
        rows = (await db.execute(select(Image.width, Image.height).where(Image.id.in_(chunk)))).all()
        out.extend(min(w, h) for w, h in rows if w and h)
    return out


async def _upscale_ids(db: AsyncSession, dataset_id: str, s: Scope) -> list[str]:
    """The scope's images whose short side is below the target, in the scope's order. A
    finding's are all below it already; a filter or image scope can hold images past it,
    and upscaling one only to shrink it back would be a lossy round trip (the Opus review
    of PR #240)."""
    ids = await _filter_ids(db, dataset_id, s)
    target, _own = await _upscale_target(db, dataset_id)
    below: set[str] = set()
    for chunk in chunked(ids, 900):
        below.update((await db.execute(select(Image.id).where(
            Image.id.in_(chunk), func.min(Image.width, Image.height) < target))).scalars().all())
    return [i for i in ids if i in below]


async def _upscale_count(db: AsyncSession, dataset_id: str, s: Scope) -> int:
    return len(await _upscale_ids(db, dataset_id, s))


async def _upscale_choices(db: AsyncSession, dataset_id: str, s: Scope) -> list[ChoiceOut]:
    models = _upscale_models()
    if not models:
        return []
    target, _own = await _upscale_target(db, dataset_id)
    sides = await _short_sides(db, await _upscale_ids(db, dataset_id, s))
    options = []
    for m in models:
        scale = m.get("scale")
        if scale:
            below = sum(1 for side in sides if side * scale < target)
            note = (f"{scale}x: {_plural(below)} would still be below {target} px." if below
                    else f"{scale}x: every image reaches {target} px.")
        else:
            note = "Its name does not say its scale, so how far it reaches is not known."
        options.append(ChoiceOptionOut(value=m["path"], label=m["name"], note=note))
    model = ChoiceOut(key="model", label="Upscale model", options=options,
                      default=options[0].value if len(options) == 1 else None)
    mode = ChoiceOut(key="mode", label="Write", default="replace", options=[
        ChoiceOptionOut(value="replace", label="Replace the images",
                        note="Each image is overwritten with its upscaled version."),
        ChoiceOptionOut(value="copy", label="Add upscaled copies",
                        note="A copy goes beside each image; the originals stay, and so does the finding."),
    ])
    return [model, mode]


async def _upscale_refusals(db: AsyncSession, dataset_id: str, s: Scope) -> list[str]:
    from backend.config import settings

    if not _upscale_models():
        return [f"No upscale model is installed. Put a .pth or .safetensors model in {settings.upscale_models_dir}, "
                "then ask again."]
    return []


async def _upscale_detail(db: AsyncSession, dataset_id: str, s: Scope) -> dict:
    target, own = await _upscale_target(db, dataset_id)
    whose = "the dataset's target" if own else "the default target, since the dataset sets none"
    notes = [f"Each result is shrunk so its short side is {target} px, {whose}, never enlarged past "
             "what the model made."]
    if s.kind != "finding":
        notes.insert(0, f"The images: {s.words()}, those with a short side under {target} px; any "
                        "already at the target are left out.")
    return {"target_short_side": target, "verb": "upscale", "notes": notes}


async def _upscale_execute(db: AsyncSession, dataset_id: str, s: Scope, ids: list[str], choice: dict, *,
                           action_id: int, confirmed: dict) -> Outcome:
    from backend.schemas.upscale import UpscaleRunRequest
    from backend.services import upscale_job

    picked = next((m for m in _upscale_models() if m["path"] == choice.get("model")), None)
    if picked is None:
        return Outcome("failed", error="The model you picked is no longer in the models folder. Nothing was "
                                       "upscaled; ask again.")
    target = int(confirmed.get("target_short_side") or (await _upscale_target(db, dataset_id))[0])
    replace = choice.get("mode") == "replace"
    # The request the Upscale page would send, tagged as this action's work (`_in_flight`).
    # `batch_upscale` has no retry handler, so the Logs page offers no Retry for it.
    body = UpscaleRunRequest(dataset_id=dataset_id, image_ids=ids, model_path=picked["path"], replace=replace,
                             target_short_side=target)
    job = await upscale_job.start_upscale_job(
        db, dataset_id=dataset_id, image_ids=ids, model_path=picked["path"], replace=replace,
        config={**body.model_dump(), "analyst_action_id": action_id}, target_short_side=target,
        label=f"Analyst: Upscale {_plural(len(ids))}",
    )
    return Outcome("done", result={"images": len(ids), "model": picked["name"],
                                   "mode": "replace" if replace else "copy", "upscale_job_id": job.id})


# --- look_for ----------------------------------------------------------------------------
# Batch G, rulings 13 to 19 (decision 21's batch G amendment): a vision model asked "does
# this image show <phrase>?" about each image, a trial first. The run is
# `services/look_for_service.py`'s, as the gallery's dialog starts it; this action only
# starts it on the images the card showed. It changes no image, so it takes no snapshot,
# and it takes a filter, images or `all` (ruling 17): it has no finding to stand on.

# The second argument names a look-alike to leave out: Qwen 4 wrote "no watermark" there
# after an example ("red flags") that read as anything negative (G2d's trials, 2026-12-15).
_LOOK_FOR_HINT = ('Write what to look for in quotes, a short phrase of a few words, and, when the user names '
                  'something that looks alike but should not count, that in quotes after it, before the scope, '
                  'as look_for "a red cape" "a red scarf" {scope}.')


async def _clean_look_for(db: AsyncSession, phrase: str, exclude: str | None) -> tuple[str, str | None] | None:
    """The phrase and "not this", cleaned as the dialog's request cleans them; None drops
    the line (a blank phrase, or a double quote, which the parser cannot let through anyway)."""
    from backend.schemas.look_for import clean_phrase

    try:
        cleaned = clean_phrase(phrase, field="phrase")
        not_this = clean_phrase(exclude, field='"not this"') if exclude is not None else None
    except ValueError:
        return None
    if not cleaned:
        return None
    return cleaned, (not_this or None)


def _look_for_title(s: Scope, n: int) -> str:
    return f'Look for "{s.arg or "…"}" in {_plural(n)}'


async def _look_for_choices(db: AsyncSession, dataset_id: str, s: Scope) -> list[ChoiceOut]:
    from backend.schemas.look_for import TRIAL_SIZE

    options, _ = await _check_options(db)
    if not options:
        return []  # `_look_for_refusals` says why
    preferred = sorted(options, key=lambda o: not o.local)
    default = next((o.value for o in preferred if o.measured), None)
    if default is None and len(options) == 1:
        default = options[0].value
    out = [ChoiceOut(
        key="model", label="Vision model", default=default,
        options=[ChoiceOptionOut(value=o.value, label=o.label,
                                 note=f"Answers as {o.config}." + (" Measured: recommended." if o.measured else ""),
                                 warning=o.warning) for o in options],
    )]
    n = await _filter_count(db, dataset_id, s)
    if n > TRIAL_SIZE:
        out.append(ChoiceOut(key="trial", label="First", default="trial", options=[
            ChoiceOptionOut(value="trial", label=f"Try on {TRIAL_SIZE}",
                            note=f"Asks {TRIAL_SIZE} images first, the likeliest where CLIP can order them; "
                                 "Run the rest on this card asks the others."),
            ChoiceOptionOut(value="all", label=f"All {n} at once", note=f"Asks every one of the {n} images now."),
        ]))
    return out


async def _look_for_detail(db: AsyncSession, dataset_id: str, s: Scope) -> dict:
    """Pins every option's provider and probe state, as `_check_detail` does, and says what
    is asked in Crucible's words."""
    from backend.ml.yes_no_logprobs import look_for_question

    options, _ = await _check_options(db)
    key = hashlib.sha256(repr(sorted(o.pin for o in options)).encode()).hexdigest()[:16]
    return {"options_key": key, "notes": [
        f"Asks each image: {look_for_question(s.arg or '', s.arg2)}",
        "Each image is sent to the provider. No image is changed: the answers are kept with the run, and a "
        "label is added only if you ask for one.",
    ]}


async def _look_for_refusals(db: AsyncSession, dataset_id: str, s: Scope) -> list[str]:
    return await _no_check_option_refusal(db, "No provider can look at images yet")


async def _look_for_execute(db: AsyncSession, dataset_id: str, s: Scope, ids: list[str], choice: dict, *,
                            action_id: int, confirmed: dict) -> Outcome:
    """Start the run the gallery's dialog starts, on exactly `ids`, with the model and the
    trial the card picked. Done once its job is queued; the card follows the run."""
    from backend.schemas.look_for import TRIAL_SIZE, LookForRequest
    from backend.services.look_for_service import start_run

    if not ids:
        return Outcome("stale", error="No images were left to look at by the time the action ran.")
    # The providers' pin only: a scoped action's confirmed detail also carries its
    # `scope_key`, which confirm has already checked.
    if (await _look_for_detail(db, dataset_id, s))["options_key"] != confirmed.get("options_key"):
        return Outcome("failed", error="A provider's settings or a model's logprobs or vision check changed after you "
                                       "confirmed, so this is no longer what the card showed. Nothing was asked; "
                                       "ask again.")
    picked = {o.value: o for o in (await _check_options(db))[0]}.get(choice.get("model") or "")
    if picked is None:
        return Outcome("failed", error="The model you picked is no longer offered. Nothing was asked; ask again.")
    words = "every image in the dataset" if s.kind == "all" else f"{_plural(len(ids))} the analyst chose"
    body = LookForRequest(
        dataset_id=dataset_id, image_ids=ids, description=words, phrase=s.arg or "", exclude=s.arg2,
        provider_id=picked.provider_id, model=picked.model,
        trial_size=0 if choice.get("trial") == "all" else TRIAL_SIZE,
    )
    res = await start_run(db, body, chat_action_id=action_id, extra_config={"analyst_action_id": action_id})
    if res.get("run_id") is None:
        return Outcome("stale", error="There were no images to look at by the time the action ran.")
    return Outcome("done", result={"images": len(ids), "model": picked.label, "phrase": s.arg,
                                   "look_for_run_id": res["run_id"], "look_for_job_id": res["job_id"]})


# --- set_threshold (Decision 25 Step 16) ------------------------------------------------
# Suggests a global score-derived quality flag threshold (blur, noise, uniformity,
# watermark, NSFW), previewing the exact before/after count in the current dataset via
# `reflag_service.preview_reflag(..., threshold_overrides=...)`, running inline at Confirm
# with one-click Undo, and letting the finished card open Step 15's ReflagModal.

_THRESHOLD_ALIASES: dict[str, str] = {
    "blur": "blur_threshold",
    "blur_threshold": "blur_threshold",
    "blurry": "blur_threshold",
    "is_blurry": "blur_threshold",
    "noise": "noise_threshold",
    "noise_threshold": "noise_threshold",
    "noisy": "noise_threshold",
    "is_noisy": "noise_threshold",
    "uniformity": "uniformity_threshold",
    "uniformity_threshold": "uniformity_threshold",
    "uniform": "uniformity_threshold",
    "is_uniform": "uniformity_threshold",
    "watermark": "watermark_threshold",
    "watermark_threshold": "watermark_threshold",
    "watermarked": "watermark_threshold",
    "has_watermark": "watermark_threshold",
    "nsfw": "nsfw_threshold",
    "nsfw_threshold": "nsfw_threshold",
    "is_nsfw": "nsfw_threshold",
}
_DUPLICATE_THRESHOLD_ALIASES = frozenset({
    "duplicate", "duplicates", "duplicate_threshold", "is_duplicate",
})
_THRESHOLD_MAX: dict[str, float] = {
    "blur_threshold": 1_000_000.0,
    "noise_threshold": 1_000_000.0,
    "uniformity_threshold": 1_000_000.0,
    "watermark_threshold": 1.0,
    "nsfw_threshold": 1.0,
}
_THRESHOLD_OP_SYMBOL: dict[str, str] = {"lt": "<", "gt": ">", "ge": ">="}

# Linear-time matcher for `set_threshold <name> <number>` inside `crucible-actions`:
# forgiving about colon/equals/quotes and short names (`blur` or `blur_threshold`),
# never putting two whitespace quantifiers side by side.
_THRESHOLD_RE = re.compile(
    r"^set[ _-]+threshold\b(?:\s*:\s*|\s+)"
    r"[\"\u201c]?(?P<key>[a-z][a-z0-9_]{0,31})[\"\u201d]?"
    r"(?:\s*[:=]\s*|\s+)"
    r"[\"\u201c]?(?P<val>\d{1,7}(?:\.\d{1,6})?)[\"\u201d]?\s*\.?$",
    re.IGNORECASE | re.ASCII,
)
_THRESHOLD_HEAD_RE = re.compile(r"^set[ _-]+threshold\b", re.IGNORECASE | re.ASCII)


def _format_threshold_val(val: float) -> str:
    from backend.services.threshold_service import format_threshold_value

    return format_threshold_value(val)


def _parse_threshold_spec(raw_key: str, raw_val: str) -> tuple[str | None, float | None, str]:
    """Validate `(raw_key, raw_val)` against `reflag_service.FLAG_RULES` and
    `ThresholdsUpdate` bounds. Returns `(setting_key, value, formatted)` on success or
    `(None, None, privacy_safe_reason)` on failure."""
    norm = raw_key.strip().lower()
    if norm in _DUPLICATE_THRESHOLD_ALIASES:
        return (
            None,
            None,
            "duplicate_threshold cannot be previewed or re-flagged from stored scores; "
            "change it in Settings -> Quality and re-run Technical scoring",
        )
    setting_key = _THRESHOLD_ALIASES.get(norm)
    if setting_key is None:
        return None, None, "unknown threshold name for set_threshold"
    try:
        val = float(raw_val.strip())
    except ValueError:
        return None, None, "threshold value out of range for set_threshold"
    if not math.isfinite(val) or val <= 0.0 or val > _THRESHOLD_MAX[setting_key]:
        return None, None, "threshold value out of range for set_threshold"
    return setting_key, val, _format_threshold_val(val)


def _threshold_display_label(rule) -> str:
    return "NSFW" if rule.check == "nsfw" else rule.label.lower()


def _threshold_rule_and_value(s: Scope):
    from backend.services.reflag_service import RULE_BY_SETTING

    refs = s.refs or {}
    setting_key = refs.get("setting_key") or s.arg
    if not isinstance(setting_key, str):
        return None
    rule = RULE_BY_SETTING.get(setting_key)
    if rule is None:
        return None
    raw_val = refs.get("value")
    if raw_val is None and s.arg2 is not None:
        try:
            raw_val = float(s.arg2)
        except ValueError:
            return None
    if raw_val is None:
        return None
    try:
        val = float(raw_val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(val) or val <= 0.0 or val > _THRESHOLD_MAX[setting_key]:
        return None
    return rule, val


def _threshold_title(s: Scope, n: int) -> str:
    parsed = _threshold_rule_and_value(s)
    if parsed is None:
        return "Set quality threshold"
    rule, val = parsed
    return f"Set {_threshold_display_label(rule)} threshold to {_format_threshold_val(val)}"


async def _threshold_preview_data(db: AsyncSession, dataset_id: str, s: Scope) -> dict:
    """Compute live threshold + exact before/after flag counts in one pinned scan, cached
    on `s.cache` for this request."""
    cached = s.cache.get("threshold_preview")
    if cached is not None:
        return cached
    from backend.services.reflag_service import preview_reflag
    from backend.services.threshold_service import get_thresholds

    parsed = _threshold_rule_and_value(s)
    if parsed is None:
        raise HTTPException(409, "This threshold suggestion is no longer valid.")
    rule, proposed = parsed
    thresholds = await get_thresholds(db)
    live = float(getattr(thresholds, rule.setting_key))
    prev = await preview_reflag(
        db, dataset_id, checks=[rule.check], threshold_overrides={rule.setting_key: proposed},
    )
    data = {
        "rule": rule,
        "live": live,
        "proposed": proposed,
        "row": prev["checks"][0],
    }
    s.cache["threshold_preview"] = data
    return data


async def _threshold_count(db: AsyncSession, dataset_id: str, s: Scope) -> int:
    data = await _threshold_preview_data(db, dataset_id, s)
    return int(data["row"]["after_outside_rejects"])


async def _threshold_ids(db: AsyncSession, dataset_id: str, s: Scope) -> list[str]:
    return []


async def _threshold_refusals(db: AsyncSession, dataset_id: str, s: Scope) -> list[str]:
    from backend.services.reflag_service import THRESHOLD_EPS

    data = await _threshold_preview_data(db, dataset_id, s)
    if abs(data["live"] - data["proposed"]) <= THRESHOLD_EPS:
        return [f"{data['rule'].label} threshold is already {_format_threshold_val(data['proposed'])}."]
    return []


async def _threshold_detail(db: AsyncSession, dataset_id: str, s: Scope) -> dict:
    data = await _threshold_preview_data(db, dataset_id, s)
    rule = data["rule"]
    live = data["live"]
    proposed = data["proposed"]
    row = data["row"]
    display = _threshold_display_label(rule)
    op_sym = _THRESHOLD_OP_SYMBOL[rule.op]
    live_str = _format_threshold_val(live)
    prop_str = _format_threshold_val(proposed)

    eligible = int(row["eligible_count"])
    before_out = int(row["before_outside_rejects"])
    after_out = int(row["after_outside_rejects"])
    before_all = int(row["before_count"])
    after_all = int(row["after_count"])
    changed = int(row["changed_count"])
    stale = int(row["skipped_stale_count"])

    notes = [
        "Quality thresholds are shared by every dataset in Crucible.",
        f"Changes {display} threshold from {live_str} to {prop_str} ({rule.score_col} {op_sym} {prop_str}).",
    ]
    if eligible > 0:
        notes.append(
            f"In this dataset: would flag {after_out:,} {'image' if after_out == 1 else 'images'} "
            f"outside {REJECTS_FOLDER}/ (currently {before_out:,}; {changed:,} "
            f"{'change' if changed == 1 else 'changes'} across {eligible:,} scored "
            f"{'image' if eligible == 1 else 'images'})."
        )
        if before_all != before_out or after_all != after_out:
            notes.append(
                f"Counts match Health (excluding {REJECTS_FOLDER}/); flagged images inside "
                f"{REJECTS_FOLDER}/ are updated too if you re-flag."
            )
    elif stale > 0 or before_all > 0:
        if before_all > 0:
            if before_out == before_all:
                flagged_part = f"{before_out:,} {'image' if before_out == 1 else 'images'} outside {REJECTS_FOLDER}/"
                verb = "is" if before_out == 1 else "are"
            else:
                flagged_part = (
                    f"{before_all:,} {'image' if before_all == 1 else 'images'} "
                    f"({before_out:,} outside {REJECTS_FOLDER}/)"
                )
                verb = "is" if before_all == 1 else "are"
            notes.append(
                f"In this dataset: {flagged_part} {verb} currently flagged, but no stored scores can be "
                "re-flagged here — re-score this dataset to apply the new threshold."
            )
        else:
            notes.append(
                "No stored scores in this dataset can be re-flagged right now — re-score this dataset "
                "to apply the new threshold."
            )
    else:
        notes.append(
            "No eligible scored images in this dataset yet; the new threshold will apply on the next scoring run."
        )
    if stale > 0:
        notes.append(
            f"{stale:,} {'image' if stale == 1 else 'images'} with stale scores would be "
            "skipped until re-scored."
        )
    if eligible > 0:
        notes.append(
            "Saving updates the threshold only. Existing flags stay as they are until you re-flag "
            "this dataset (from this card or Health) or re-score."
        )
    else:
        notes.append(
            "Saving updates the threshold only. Existing flags stay as they are until you re-score."
        )
    return {
        "setting_key": rule.setting_key,
        "check": rule.check,
        "current_threshold": live,
        "proposed_threshold": proposed,
        "eligible_count": eligible,
        "before_outside_rejects": before_out,
        "after_outside_rejects": after_out,
        "before_count": before_all,
        "after_count": after_all,
        "changed_count": changed,
        "skipped_stale_count": stale,
        "notes": notes,
    }


async def _threshold_execute(
    db: AsyncSession, dataset_id: str, s: Scope, ids: list[str], choice: dict, *,
    action_id: int, confirmed: dict,
) -> Outcome:
    """Update the global quality threshold in `ThresholdSettings` inline at Confirm,
    recording the previous value in `chat_action_changes` for one-click Undo. Never
    modifies image flags directly — the user confirms re-flagging separately."""
    from backend.models.threshold_settings import ThresholdSettings
    from backend.services.reflag_service import THRESHOLD_EPS
    from backend.services.threshold_service import DEFAULTS

    parsed = _threshold_rule_and_value(s)
    if parsed is None:
        return Outcome("failed", error="This threshold suggestion is no longer valid.")
    rule, proposed = parsed
    row = await db.get(ThresholdSettings, 1)
    if row is None:
        row = ThresholdSettings(**DEFAULTS)
        db.add(row)
    live = float(getattr(row, rule.setting_key))
    expected_live = confirmed.get("current_threshold")
    if expected_live is None or abs(live - float(expected_live)) > THRESHOLD_EPS:
        return Outcome(
            "failed",
            error="Quality thresholds changed since the card was shown. Check the updated preview and confirm again.",
        )
    if abs(live - proposed) <= THRESHOLD_EPS:
        return Outcome(
            "failed",
            error=f"{rule.label} threshold is already {_format_threshold_val(proposed)}.",
        )
    setattr(row, rule.setting_key, proposed)
    prop_str = _format_threshold_val(proposed)
    live_str = _format_threshold_val(live)
    display = _threshold_display_label(rule)
    change = ChatActionChange(
        action_id=action_id,
        kind="threshold",
        image_id=None,
        before=json.dumps({"setting_key": rule.setting_key, "value": live}),
        after_hash=prop_str,
    )
    return Outcome(
        "done",
        result={
            "setting_key": rule.setting_key,
            "check": rule.check,
            "label": rule.label,
            "before": live,
            "after": proposed,
            "eligible_count": int(confirmed.get("eligible_count") or 0),
            "before_outside_rejects": int(confirmed.get("before_outside_rejects") or 0),
            "after_outside_rejects": int(confirmed.get("after_outside_rejects") or 0),
            "summary": f"Set {display} threshold from {live_str} to {prop_str} (shared by all datasets).",
        },
        changes=[change],
    )


async def _threshold_undo(db: AsyncSession, chat: Chat, a: ChatAction) -> dict:
    """Restore the previous threshold value recorded in `chat_action_changes`, refusing
    with 409 if that threshold has changed since Confirm."""
    from backend.models.threshold_settings import ThresholdSettings
    from backend.services.reflag_service import RULE_BY_SETTING, THRESHOLD_EPS
    from backend.services.threshold_service import DEFAULTS

    rows = (await db.execute(
        select(ChatActionChange).where(ChatActionChange.action_id == a.id, ChatActionChange.kind == "threshold")
    )).scalars().all()
    if not rows or not rows[0].before:
        return {"undo_summary": "There was nothing to take back."}
    change = rows[0]
    before_data = json.loads(change.before)
    setting_key = str(before_data.get("setting_key") or "")
    rule = RULE_BY_SETTING.get(setting_key)
    if rule is None:
        return {"undo_summary": "There was nothing to take back."}
    before_val = float(before_data["value"])
    after_val = float((a.result or {}).get("after") if (a.result or {}).get("after") is not None else change.after_hash)

    row = await db.get(ThresholdSettings, 1)
    if row is None:
        row = ThresholdSettings(**DEFAULTS)
        db.add(row)
    live = float(getattr(row, setting_key))
    if abs(live - after_val) > THRESHOLD_EPS:
        raise HTTPException(
            409,
            f"{rule.label} threshold was changed since this action ran "
            f"(now {_format_threshold_val(live)}, expected {_format_threshold_val(after_val)}); "
            "Undo will not overwrite it.",
        )
    setattr(row, setting_key, before_val)
    display = _threshold_display_label(rule)
    before_str = _format_threshold_val(before_val)
    return {
        "undo_summary": (
            f"Restored {display} threshold to {before_str} (shared by all datasets). "
            "Any dataset already re-flagged keeps its flags until re-flagged again."
        ),
        "undo_restored_value": before_val,
    }


ACTIONS: dict[str, Action] = {a.name: a for a in (
    Action(
        name="score",
        findings=frozenset({"unscored_aesthetic", "unscored_technical", "stale_scores"}),
        prompt="measure scores on images (for a finding, the scores it lacks or stale scores; otherwise, "
               "the checks the user picks on the card)",
        title=_score_title,
        execute=_score_execute,
        pin_finding=False,
        choices=_score_choices,
        detail=_score_detail,
        scopes=frozenset({"finding", "filter", "images", "all"}),
        queues_job=True,
    ),
    Action(
        name="move_to_rejects",
        findings=frozenset(health_service.FLAG_FINDING_KEYS),
        prompt="file images under rejects/, each keeping its folder there, and flag them so an export and "
               "kept counts leave them out; nothing is deleted",
        title=_rejects_title,
        execute=_rejects_execute,
        detail=_rejects_detail,
        scope_count=_rejects_count,
        scope_ids=_rejects_ids,
        scopes=frozenset({"finding", "filter", "images"}),
        preview_filter=_rejects_preview_filter,
        finding_sample_from_filter=True,
    ),
    Action(
        name="move_to_folder",
        findings=frozenset(),
        prompt="move images to a subfolder in this dataset (creating it if needed; moves them in the gallery "
               "only without renaming files; to reject images, use move_to_rejects). The user can undo it "
               "from the card",
        title=_folder_title,
        execute=_folder_execute,
        detail=_folder_detail,
        scope_count=_folder_count,
        scope_ids=_folder_ids,
        scopes=frozenset({"finding", "filter", "images", "all"}),
        clean_arg=_clean_folder,
        needs=frozenset({"file_names"}),
        inline=True,
        snapshot="never",
        undo=_folder_undo,
        arg_hint=_FOLDER_HINT,
        fold_args=False,
        invalidates="subfolders",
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
        name="recaption",
        findings=frozenset(),
        prompt="recaption images with a custom multi-line prompt (and optional {previous_caption} to rewrite "
               "existing captions), using a prompt-taking model the user picks; written in its own "
               "crucible-recaption block",
        title=recaption_actions.action_title,
        execute=_recaption_execute,
        choices=recaption_actions.choices,
        detail=recaption_actions.detail,
        refusals=recaption_actions.refusals,
        scopes=frozenset({"finding", "filter", "images", "all"}),
        queues_job=True,
        snapshot="setting",
        asks=True,
    ),
    Action(
        name="check_captions",
        findings=frozenset({"captions_unchecked"}),
        prompt="check captions against their images with a vision model the user picks: the captioned images "
               "with no verdict, or whose caption or pixels changed since; current verdicts are left alone",
        title=_check_title,
        execute=_check_execute,
        pin_finding=False,
        choices=_check_choices,
        detail=_check_detail,
        refusals=_check_refusals,
        scope_count=_check_count,
        scope_ids=_check_ids,
        scopes=frozenset({"finding", "filter", "images", "all"}),
        queues_job=True,
        preview_filter=_check_preview_filter,
        finding_sample_from_filter=True,
    ),
    Action(
        name="upscale",
        findings=frozenset({"low_resolution"}),
        prompt="upscale images with a model from the user's upscale models folder, each result shrunk to the "
               "dataset's target resolution; the user picks the model and whether to replace the images or "
               "add copies",
        title=_upscale_title,
        execute=_upscale_execute,
        choices=_upscale_choices,
        detail=_upscale_detail,
        refusals=_upscale_refusals,
        scope_count=_upscale_count,
        scope_ids=_upscale_ids,
        scopes=frozenset({"finding", "filter", "images"}),
        queues_job=True,
        asks=("mode", "replace"),
    ),
    Action(
        name="look_for",
        findings=frozenset(),
        # "The card asks": Gemma 4 12B asked the user which model to use instead of writing
        # the line, in G2d's trials (2026-12-15).
        prompt="ask a vision model whether each image shows a visual detail you describe in a short phrase, "
               "one the captions may not mention, such as \"a red cape\"; the card asks the user which "
               "vision model, so never ask it yourself. It answers yes or no "
               "for each image, a trial on 25 images first unless the user picks all. Its matches come "
               "back to you as a filter number. It changes no image",
        title=_look_for_title,
        execute=_look_for_execute,
        choices=_look_for_choices,
        detail=_look_for_detail,
        refusals=_look_for_refusals,
        scopes=frozenset({"filter", "images", "all"}),
        clean_args=_clean_look_for,
        queues_job=True,
        snapshot="never",
        arg_hint=_LOOK_FOR_HINT,
        changes_images=False,
    ),
    Action(
        name="add_label",
        findings=frozenset(),
        prompt="add a label to images, creating it if no label has that name; labels are shared by all "
               "datasets. The user can undo it from the card",
        title=_add_label_title,
        execute=_add_label_execute,
        detail=_add_label_detail,
        # `all` since E3's trials: asked to remove a label "from every image", Gemma 4 12B
        # wrote `remove_label "draft" all` in four of eight runs, which a label action
        # without it dropped (2026-12-12).
        scopes=frozenset({"finding", "filter", "images", "all"}),
        clean_arg=_clean_new_label,
        needs=frozenset({"tags"}),
        inline=True,
        snapshot="never",
        undo=_label_undo,
        arg_hint=_LABEL_HINT,
        invalidates="labels",
    ),
    Action(
        name="remove_label",
        findings=frozenset(),
        prompt="remove an existing label from images that have it. The user can undo it from the card",
        title=_remove_label_title,
        execute=_remove_label_execute,
        detail=_remove_label_detail,
        scope_count=_remove_label_count,
        scope_ids=_remove_label_ids,
        scopes=frozenset({"finding", "filter", "images", "all"}),
        clean_arg=_clean_existing_label,
        needs=frozenset({"tags"}),
        inline=True,
        snapshot="never",
        undo=_label_undo,
        arg_hint=_LABEL_HINT,
        invalidates="labels",
    ),
    # Caption edits (batch E, decision 21's batch E amendment): run at Confirm with no job
    # and no snapshot, undone by caption hash (`analyst_caption_edits`).
    Action(
        name="replace_text",
        findings=frozenset(),
        prompt="replace a word or phrase in captions with another, whole words only and case-sensitive, "
               "or delete it. The user can undo it from the card",
        title=caption_edits.replace_title,
        execute=caption_edits.replace_execute,
        detail=caption_edits.replace_detail,
        scope_count=caption_edits.replace_count,
        scope_ids=caption_edits.replace_ids,
        scopes=frozenset({"finding", "filter", "images", "all"}),
        clean_args=caption_edits.clean_replace,
        needs=frozenset({"captions"}),
        inline=True,
        snapshot="never",
        undo=caption_edits.caption_undo,
        arg_hint='Syntax: replace_text "old words" "new words" {scope} ("" deletes).',
        fold_args=False,
        invalidates="captions",
    ),
    Action(
        name="add_trigger_word",
        findings=frozenset(),
        prompt="put a trigger word first in captions, moving it to the front where a tag-style caption has it "
               "further back; uncaptioned images are skipped. The user can undo it from the card",
        title=caption_edits.add_title,
        execute=caption_edits.add_execute,
        detail=caption_edits.add_detail,
        scope_count=caption_edits.add_count,
        scope_ids=caption_edits.add_ids,
        scopes=frozenset({"finding", "filter", "images", "all"}),
        clean_arg=caption_edits.clean_word,
        needs=frozenset({"captions"}),
        inline=True,
        snapshot="never",
        undo=caption_edits.caption_undo,
        arg_hint='Syntax: add_trigger_word "zxc" all.',
        fold_args=False,
        invalidates="captions",
    ),
    Action(
        name="remove_trigger_word",
        findings=frozenset(),
        prompt="remove a trigger word from captions wherever it stands. The user can undo it from the card",
        title=caption_edits.remove_title,
        execute=caption_edits.remove_execute,
        detail=caption_edits.remove_detail,
        scope_count=caption_edits.remove_count,
        scope_ids=caption_edits.remove_ids,
        scopes=frozenset({"finding", "filter", "images", "all"}),
        clean_arg=caption_edits.clean_word,
        needs=frozenset({"captions"}),
        inline=True,
        snapshot="never",
        undo=caption_edits.caption_undo,
        arg_hint='Syntax: remove_trigger_word "zxc" all.',
        fold_args=False,
        invalidates="captions",
    ),
    Action(
        name="merge_tags",
        findings=frozenset(),
        # "May be new": Gemma 4 12B refused twice in E3's eight `edit-merge` runs because
        # the tag to keep was not in any caption yet (2026-12-12).
        prompt="merge one tag into another in tag-style captions: each caption with the first tag gets the "
               "second instead, never twice, and the second may be a tag no caption has yet; prose "
               "captions are left alone. The user can undo it from the card",
        title=caption_edits.merge_title,
        execute=caption_edits.merge_execute,
        detail=caption_edits.merge_detail,
        scope_count=caption_edits.merge_count,
        scope_ids=caption_edits.merge_ids,
        scopes=frozenset({"finding", "filter", "images", "all"}),
        clean_args=caption_edits.clean_merge,
        needs=frozenset({"tags"}),
        inline=True,
        snapshot="never",
        undo=caption_edits.caption_undo,
        arg_hint='Syntax: merge_tags "blond hair" "blonde hair" {scope} (old tag first, kept tag second).',
        fold_args=False,
        invalidates="captions",
    ),
    # Quality flag threshold (Decision 25 Step 16): inline global setting update with
    # before/after count preview on the current dataset and one-click Undo.
    Action(
        name="set_threshold",
        findings=frozenset(),
        prompt="change a global quality flag threshold shared by every dataset (previews how many images it "
               "would flag here; existing flags stay unchanged until re-flagged or re-scored). The user can "
               "undo it from the card",
        title=_threshold_title,
        execute=_threshold_execute,
        detail=_threshold_detail,
        scope_count=_threshold_count,
        scope_ids=_threshold_ids,
        refusals=_threshold_refusals,
        scopes=frozenset({"threshold"}),
        needs=frozenset({"numbers"}),
        inline=True,
        snapshot="never",
        undo=_threshold_undo,
        fold_args=False,
        invalidates="thresholds",
        changes_images=False,
    ),
    # Custom content groups (Decision 24 Stage 4): dedicated `crucible-content-groups`
    # patch block, inline at Confirm, no snapshot, one-click Undo.
    Action(
        name="update_content_groups",
        findings=frozenset(),
        prompt="create, edit, pause, enable, remove, or regroup custom CLIP content groups; "
               "written in its own crucible-content-groups block",
        title=content_group_actions.action_title,
        execute=content_group_actions.execute,
        choices=content_group_actions.choices,
        detail=content_group_actions.detail,
        refusals=content_group_actions.refusals,
        scope_count=content_group_actions.scope_count,
        scope_ids=content_group_actions.scope_ids,
        scopes=frozenset({"content_groups"}),
        needs=frozenset({"numbers", "identity"}),
        inline=True,
        snapshot="never",
        undo=content_group_actions.undo,
        invalidates="content_groups",
        changes_images=False,
    ),
)}


def action_title(name: str, finding_id: str | None, n: int, scope: Scope | None = None) -> str:
    """An action's card heading; an action no longer in the registry reads as its name."""
    action = ACTIONS.get(name)
    if action is None:
        return name
    return action.title_for(scope or Scope("finding", finding_id=finding_id), n)


def offered(privacy: dict[str, bool] | None = None) -> list[str]:
    """The actions a system prompt offers, by name: those whose `needs` the chat's
    privacy allows (a label name is a tag, so the label actions need Tags)."""
    return [n for n, a in ACTIONS.items() if privacy is None or all(privacy.get(c) for c in a.needs)]


def prompt_section(
    names: list[str] | None = None,
    tools: bool = True,
    *,
    privacy: dict[str, bool] | None = None,
) -> str:
    """The system prompt's action section, from the registry and only for the actions
    offered: added only when the `numbers` category is on, since without it the model
    saw no findings to act on.

    `tools` is whether the reply is offered tools. Without them nothing gives out a filter
    or image number, so the section offers findings alone: Qwen 4, told of numbers it had
    no way to get, sent the user to the gallery for one (D4's live check, 2026-12-11)."""
    all_actions = [ACTIONS[n] for n in (names if names is not None else list(ACTIONS)) if n in ACTIONS]
    all_names = [a.name for a in all_actions]
    has_content_groups = any(a.name == "update_content_groups" for a in all_actions)
    has_recaption = any(a.name == "recaption" for a in all_actions)
    actions = [a for a in all_actions if "content_groups" not in a.scopes and a.name != "recaption"]
    if not actions:
        if tools:
            from backend.services import analyst_guides

            return analyst_guides.guide_index_prompt(action_names=all_names, privacy=privacy)
        extra = []
        if has_recaption:
            extra.append(recaption_actions.prompt_section(tools=tools))
        if has_content_groups:
            extra.append(content_group_actions.prompt_section(tools=tools))
        return "\n\n".join(extra)
    first = actions[0]
    if first.findings:
        example = f"{first.name} {sorted(first.findings)[0]}"
    elif first.name == "set_threshold":
        example = "set_threshold blur_threshold 150"
    else:
        # An action of any finding (today only the label ones, never first in practice):
        # its quoted name, and a scope the prompt offers.
        name = ' "needs review"' if first.clean_arg is not None else ""
        example = f"{first.name}{name} {'filter:1' if tools else 'uncaptioned'}"
    scope_doc = (
        "Scopes: a finding id (prefer the finding id whenever the user asks about a finding — write it even "
        "when an action takes only one, and even if a tool gave a filter number), "
        "a filter number from this chat (`filter:3`), "
        f"image numbers from this chat (`images:4,7,12`, max {MAX_SCOPE_IMAGES}), "
        "or `all` (every image) where listed."
        if tools
        else "Scopes: a finding id (write it even when an action takes only one), or `all` (every image) where listed."
    )
    lines = [
        "You can also suggest an action that Crucible runs on a finding's images"
        + (", or on a numbered filter or images from this chat" if tools else "")
        + ". End your reply with one block like this, one action per line:",
        "",
        "```crucible-actions",
        example,
        "```",
        "",
        scope_doc,
        "",
        "Actions:",
    ]
    for a in actions:
        if a.name == "set_threshold":
            lines.append(
                f"- {a.name}: {a.prompt}. Syntax: set_threshold <name> <number> (no scope — applies globally), "
                "e.g. set_threshold blur_threshold 150 (names: blur_threshold, noise_threshold, "
                "uniformity_threshold, watermark_threshold, nsfw_threshold)."
            )
            continue
        takes = []
        if a.findings:
            takes.append("findings " + ", ".join(sorted(a.findings)))
        elif "finding" in a.scopes:
            takes.append("any finding id")
        if tools and "filter" in a.scopes:
            takes.append("filter:N")
        if tools and "images" in a.scopes:
            takes.append("images:N,M")
        if "all" in a.scopes:
            takes.append("all")
        if "finding" in a.scopes:
            scope = "<finding_id or filter:N>" if tools else "uncaptioned"
        else:
            scope = "filter:N" if tools else "all"
        arg = " " + a.arg_hint.format(scope=scope, action=a.name) if a.arg_hint else ""
        lines.append(f"- {a.name}: {a.prompt}. Scopes: {' | '.join(takes)}.{arg}")
    lines += [""]
    if tools and any("finding" in a.scopes and a.scoped for a in actions):
        # Qwen 4 Q8, after batch E added four more actions whose hints name `filter:3`,
        # counted a finding's images with a tool and acted on the filter instead, in all
        # four `label-finding` runs (E3's trials, 2026-12-12); in D4's it named the finding.
        lines.append("When the user names or asks about a finding, write its finding id directly as the "
                     "action's scope — do not substitute filter:N even if a tool numbered the same images.")
    if tools and any(a.invalidates == "labels" for a in actions):
        # `breakdown` by label counts a label's images but numbers no filter, and Qwen 4
        # stopped there in half its `label-remove` trials (D4, 2026-12-11).
        lines.append("To act on the images that carry a label, count_images with a labels filter gives "
                     "you a filter number for them.")
    lines += [
        # Qwen 4 wrote an action as a tool call in its own syntax, in a reply's text, in a
        # third of its `label-finding` trials (D4, 2026-12-11); nothing reads that.
        "An action is not a tool: never call one. Write it only in the crucible-actions block, "
        f"at most {MAX_ACTIONS} per reply. Nothing runs until the user confirms it. Suggest an "
        "action only when the user wants that done.",
    ]
    out = "\n".join(lines)
    if tools:
        from backend.services import analyst_guides

        if guide_idx := analyst_guides.guide_index_prompt(action_names=all_names, privacy=privacy):
            out += "\n\n" + guide_idx
    else:
        if has_recaption:
            out += "\n\n" + recaption_actions.prompt_section(tools=tools)
        if has_content_groups:
            out += "\n\n" + content_group_actions.prompt_section(tools=tools)
    return out


# --- The parser --------------------------------------------------------------------------


@dataclass(frozen=True)
class ParsedAction:
    action: str
    finding_id: str | None
    scope_kind: str = "finding"
    # A filter's number, or the image numbers in the order written.
    numbers: tuple[int, ...] = ()
    arg: str | None = None
    arg2: str | None = None


def _names() -> str:
    # An action's `_` also matches a space or a hyphen ("move to rejects").
    # Actions with their own fenced block (`content_groups`, `recaption`) or dedicated
    # line grammar (`set_threshold`) are parsed separately.
    block_actions = [
        n for n, a in ACTIONS.items()
        if "content_groups" not in a.scopes and n not in ("recaption", "set_threshold")
    ]
    return "|".join(n.replace("_", "[ _-]+") for n in sorted(block_actions, key=len, reverse=True))


def _line_re() -> re.Pattern:
    # The name ends at a word boundary, and a colon or spaces separate it from the finding.
    # ASCII only: under IGNORECASE alone `ſ` matches `s` and `ı` matches `i`, and such a
    # name, lowercased, is in no registry.
    # One run of spaces is matched by one `\s*` or `\s+`, never by two side by side: with
    # `\s*(?::\s*|\s+)` a long run before something that is no finding was tried at every
    # split, quadratic in its length on a matcher that holds the GIL (3.6 s at 20,000
    # spaces, measured 2026-12-09). The text is a model's reply, so it is not trusted.
    # After the name, up to two quoted arguments and then the target: a filter, image
    # numbers or `all`, tried before the bare finding id, which would otherwise read
    # `filter` or `all` as one. The second argument starts with a quote, so after the
    # first one's `\s*(?::\s*)?` no second run of spaces can follow it side by side.
    return re.compile(
        rf"^(?P<action>{_names()})\b(?:\s*:\s*|\s+)(?:{_ARG}\s*(?::\s*)?(?:{_ARG2}\s*(?::\s*)?)?)?"
        rf"(?:{_FILTER}|{_IMAGES}|{_ALL}|{_FINDING})\s*\.?$",
        re.IGNORECASE | re.ASCII)


def _bare_re() -> re.Pattern:
    # An action named alone, as a model writes one that takes a single finding (Gemini 2.5
    # Flash in the 4e trials wrote `caption_uncaptioned`).
    # `(?::\s*)?`, not `:?\s*`: see `_line_re` on two runs of spaces side by side.
    return re.compile(rf"^(?P<action>{_names()})\s*(?::\s*)?\.?$", re.IGNORECASE | re.ASCII)


def _head_re() -> re.Pattern:
    # Linear-time check for whether an unparsed line begins with a known action name.
    return re.compile(rf"^(?P<action>{_names()})\b", re.IGNORECASE | re.ASCII)


_CG_HEAD_RE = re.compile(r"^update[ _-]+content[ _-]+groups\b", re.IGNORECASE | re.ASCII)
_RECAPTION_HEAD_RE = re.compile(r"^recaption\b", re.IGNORECASE | re.ASCII)
_IMG_LIST_HINT_RE = re.compile(r"(?:\bimages?\s*:|\[\[\s*image\s*:)", re.IGNORECASE | re.ASCII)


def _classify_unparsed_line(line: str, head_re: re.Pattern) -> dict:
    """Privacy-safe reason why an unparsed `crucible-actions` line could not be used.
    Never echoes raw line text, arguments, or unknown identifiers."""
    sample = line[:_MAX_CLASSIFY_LINE_LEN]
    if _CG_HEAD_RE.match(sample):
        return {
            "action": "update_content_groups",
            "reason": "update_content_groups uses a crucible-content-groups block",
        }
    if _RECAPTION_HEAD_RE.match(sample):
        return {
            "action": "recaption",
            "reason": "recaption uses a crucible-recaption block",
        }
    if _THRESHOLD_HEAD_RE.match(sample):
        return {
            "action": "set_threshold",
            "reason": "set_threshold needs a threshold name and a positive number, e.g. set_threshold blur_threshold 150",
        }
    m = head_re.match(sample)
    if m is None:
        return {"action": None, "reason": "unknown action"}
    action = re.sub(r"[ _-]+", "_", m.group("action").lower())
    if _IMG_LIST_HINT_RE.search(sample) and len(re.findall(r"\b\d{1,6}\b", sample)) > MAX_SCOPE_IMAGES:
        return {
            "action": action,
            "reason": f"too many images (limit {MAX_SCOPE_IMAGES}; use a filter)",
        }
    return {"action": action, "reason": f"could not read arguments or scope for {action}"}


def parse_with_dropped(text: str) -> tuple[list[ParsedAction], list[dict]]:
    """Every well-formed line of every `crucible-actions` block, in order, once each,
    at most `MAX_ACTIONS`, alongside privacy-safe reasons for lines dropped during parsing
    (Decision 25 Step 3). Whether the action takes the finding is `store`'s check.

    An action named with no finding is read as its one finding when it takes exactly one
    (`caption_uncaptioned` as `uncaptioned`); one that takes several is dropped, since
    which finding is meant would be a guess."""
    line_re, bare_re, head_re = _line_re(), _bare_re(), _head_re()
    out: list[ParsedAction] = []
    dropped: list[dict] = []

    def _note_drop(entry: dict) -> None:
        if len(dropped) < MAX_DROPPED_ACTIONS:
            dropped.append(entry)

    for block in BLOCK_RE.findall(text):
        for raw in block.splitlines():
            line = _LIST_MARKER.sub("", raw).strip()
            if not line:
                continue
            p: ParsedAction | None = None
            if m := _THRESHOLD_RE.match(line):
                setting_key, _val, formatted_val = _parse_threshold_spec(m.group("key"), m.group("val"))
                if setting_key is None:
                    _note_drop({"action": "set_threshold", "reason": formatted_val})
                    continue
                p = ParsedAction("set_threshold", None, "threshold", (), setting_key, formatted_val)
            elif m := line_re.match(line):
                action = re.sub(r"[ _-]+", "_", m.group("action").lower())
                arg, arg2 = m.group("arg"), m.group("arg2")
                if m.group("f1") or m.group("f2"):
                    p = ParsedAction(action, None, "filter", (int(m.group("f1") or m.group("f2")),), arg, arg2)
                elif m.group("imgs"):
                    # The digits after the word or inside each chip; `\d+` cannot backtrack.
                    nums = tuple(dict.fromkeys(int(n) for n in re.findall(r"\d+", m.group("imgs"))))
                    p = ParsedAction(action, None, "images", nums, arg, arg2)
                elif m.group("all"):
                    p = ParsedAction(action, None, "all", (), arg, arg2)
                else:
                    fid = (m.group("a") or m.group("b") or m.group("c")).lower()
                    p = ParsedAction(action, fid, arg=arg, arg2=arg2)
            elif m := bare_re.match(line):
                action = re.sub(r"[ _-]+", "_", m.group("action").lower())
                known = ACTIONS.get(action)
                # A miss must skip the line, never raise: the caller drops the whole
                # reply's actions on an exception.
                if known is None or len(known.findings) != 1:
                    if known is not None:
                        _note_drop({
                            "action": action,
                            "reason": f"{action} needs a scope (a finding, filter, or images)",
                        })
                    else:
                        _note_drop({"action": None, "reason": "unknown action"})
                    continue
                (fid,) = known.findings
                p = ParsedAction(action, fid)
            else:
                _note_drop(_classify_unparsed_line(line, head_re))
                continue
            if p in out:
                continue
            if len(out) >= MAX_ACTIONS:
                _note_drop({"action": p.action, "reason": f"past the limit of {MAX_ACTIONS} actions per reply"})
                continue
            out.append(p)
    return out, dropped


def parse(text: str) -> list[ParsedAction]:
    """Every well-formed line of every `crucible-actions` block, in order, once each,
    at most `MAX_ACTIONS`. Whether the action takes the finding is `store`'s check."""
    return parse_with_dropped(text)[0]


async def _active(db: AsyncSession, dataset_id: str) -> dict[str, Finding]:
    """The dataset's active findings that select images, by id. A dismissed finding is
    left out: the user has said it is fine as it is."""
    report = await health_service.get_health(db, dataset_id, write_back=False)
    return {f.id: f for f in (report.findings if report else []) if f.filter_spec is not None}


async def _scope_from(db: AsyncSession, chat_id: str, dataset_id: str, kind: str, finding_id: str | None,
                      numbers: list[int], arg: str | None, active: dict[str, Finding],
                      arg2: str | None = None) -> Scope | None:
    """Resolve what a line or a row names, against the chat and the dataset as they are now.
    None when it names nothing any more: a finding gone or dismissed, a filter number the
    chat never gave out, or image numbers none of which still resolve. `all` always
    resolves, to the empty filter: a dataset with no images counts 0, as an empty filter
    does."""
    if kind == "finding":
        f = active.get(finding_id or "")
        return Scope("finding", finding_id=finding_id, arg=arg, arg2=arg2, finding=f, chat_id=chat_id) if f is not None else None
    if kind == "all":
        return Scope("all", arg=arg, arg2=arg2, spec={}, chat_id=chat_id)
    if kind == "threshold":
        if not arg or arg2 is None:
            return None
        setting_key, val, formatted_val = _parse_threshold_spec(arg, arg2)
        if setting_key is None or val is None:
            return None
        return Scope(
            "threshold",
            refs={"setting_key": setting_key, "value": val},
            arg=setting_key,
            arg2=formatted_val,
            chat_id=chat_id,
        )
    from backend.services import analyst_refs

    if kind == "filter":
        spec = await analyst_refs.resolve_filter(db, chat_id, numbers[0]) if numbers else None
        if spec is None:
            return None
        if spec.get("image_set") and await analyst_refs.missing_filter_target(db, dataset_id, spec) == "image_set":
            return None
        return Scope("filter", refs={"filter": numbers[0]}, arg=arg, arg2=arg2, spec=spec, chat_id=chat_id)
    if kind == "images":
        found = await analyst_refs.resolve_images(db, chat_id, dataset_id, numbers)
        if not found:
            return None
        # The numbers stored are the ones that resolved here, sorted: a number never given
        # out is not kept to be named on the card, and the order the model wrote is no
        # part of what the images are. One gone later drops out of the ids then.
        return Scope("images", refs={"images": sorted(n for n, _i in found)}, arg=arg, arg2=arg2,
                     image_ids=[i for _n, i in found], chat_id=chat_id)
    return None


async def _resolve(db: AsyncSession, chat: Chat, a: ChatAction) -> Scope | None:
    """The row's scope as it is now, or None (the card is out of date)."""
    kind = a.scope_kind or "finding"
    refs = a.scope_refs or {}
    if kind == "content_groups":
        ops = refs.get("ops")
        return Scope("content_groups", refs=refs, chat_id=chat.id) if ops else None
    if kind == "threshold":
        raw_key = refs.get("setting_key") or a.arg
        raw_val = refs.get("value") if refs.get("value") is not None else a.arg2
        if not isinstance(raw_key, str) or raw_val is None:
            return None
        setting_key, val, formatted_val = _parse_threshold_spec(raw_key, str(raw_val))
        if setting_key is None or val is None:
            return None
        return Scope(
            "threshold",
            refs={"setting_key": setting_key, "value": val},
            arg=setting_key,
            arg2=formatted_val,
            chat_id=chat.id,
        )
    active = await _active(db, chat.dataset_id) if kind == "finding" else {}
    numbers = [refs["filter"]] if kind == "filter" else list(refs.get("images") or [])
    s = await _scope_from(db, chat.id, chat.dataset_id, kind, a.finding_id, numbers, a.arg, active, a.arg2)
    if s is not None:
        s.chat_id = chat.id
        payload = {k: refs[k] for k in ("prompt", "style") if k in refs}
        if payload:
            s.refs = {**(s.refs or {}), **payload}
    return s


async def store(db: AsyncSession, msg: ChatMessage, dataset_id: str) -> None:
    """Parse a finished reply's block into its pending actions and record privacy-safe
    reasons for any lines dropped (`msg.dropped_actions`, Decision 25 Step 3). Kept only
    when the prompt offered the action and the action takes that kind of scope, and then:

    - a finding must be one the action takes (any, for one with no `findings` of its
      own, as the label actions), in the reply's own `findings_summary`
      (what its context showed), and still active;
    - a filter or image number must be one this chat gave out, with at least one image
      still in the dataset (an image number gone since drops out of the list);
    - an action that takes an argument needs one its `clean_arg` accepts, and one that
      takes none must have none.

    Does not commit: the caller stores them with the reply."""
    text = msg.content or ""
    offered_now = set(((msg.context_manifest or {}).get("actions_offered")) or [])
    dropped: list[dict] = []

    def _drop(action_name: str | None, reason: str, *, partial: bool = False) -> None:
        if len(dropped) < MAX_DROPPED_ACTIONS:
            entry: dict = {"action": action_name, "reason": reason}
            if partial:
                entry["partial"] = True
            dropped.append(entry)

    has_cg_lines = any(
        _LIST_MARKER.sub("", raw).strip()
        for block in content_group_actions.BLOCK_RE.findall(text)
        for raw in block.splitlines()
    )
    has_recaption_blocks = bool(recaption_actions.BLOCK_RE.search(text))
    if not offered_now or msg.findings_summary is None:
        for block in BLOCK_RE.findall(text):
            for raw in block.splitlines():
                if _LIST_MARKER.sub("", raw).strip():
                    _drop(None, "actions are not available under this chat's privacy settings")
        if has_recaption_blocks:
            _drop(
                "recaption",
                "recaption is not offered under this chat's privacy settings",
            )
        if has_cg_lines:
            _drop(
                "update_content_groups",
                "update_content_groups is not offered under this chat's privacy settings",
            )
        msg.dropped_actions = dropped or None
        return

    parsed, parse_dropped = parse_with_dropped(text)
    for d in parse_dropped:
        _drop(d["action"], d["reason"])
    seen = {s.get("id") for s in msg.findings_summary if isinstance(s, dict)}
    # A repeat after cleaning ("Keep" and "keep", images 4,7 and 7,4) is one card, as a
    # repeated line is in `parse`.
    stored: set[tuple] = set()
    active = await _active(db, dataset_id) if any(p.scope_kind == "finding" for p in parsed) else {}
    seq = 0
    for p in parsed:
        action = ACTIONS.get(p.action)
        if action is None:
            _drop(None, "unknown action")
            continue
        if p.action not in offered_now:
            _drop(p.action, f"{p.action} is not offered under this chat's privacy settings")
            continue
        if p.scope_kind not in action.scopes:
            _drop(p.action, f"{p.action} does not accept a {p.scope_kind} scope")
            continue
        # An action with no `findings` of its own (a label action) takes any finding.
        if p.scope_kind == "finding":
            if action.findings and p.finding_id not in action.findings:
                _drop(p.action, f"{p.action} does not apply to that finding")
                continue
            if p.finding_id not in seen:
                _drop(p.action, "finding was not in this reply's report")
                continue
        arg = arg2 = None
        if p.scope_kind == "threshold":
            arg, arg2 = p.arg, p.arg2
        elif action.clean_args is not None:
            if not p.arg:
                _drop(p.action, f"{p.action} requires quoted arguments")
                continue
            cleaned = await action.clean_args(db, p.arg, p.arg2)
            if cleaned is None:
                _drop(p.action, f"invalid arguments for {p.action}")
                continue
            arg, arg2 = cleaned
        elif p.arg2 is not None:
            _drop(p.action, f"{p.action} takes fewer arguments")
            continue
        elif action.clean_arg is not None:
            if not p.arg:
                _drop(p.action, f"{p.action} requires a quoted argument")
                continue
            arg = await action.clean_arg(db, p.arg)
            if arg is None:
                if p.action == "remove_label":
                    reason = "label does not exist"
                elif p.action == "move_to_folder":
                    reason = (
                        f"use move_to_rejects to file images under {REJECTS_FOLDER}/"
                        if _is_rejects_folder_arg(p.arg)
                        else "invalid folder path for move_to_folder"
                    )
                else:
                    reason = f"invalid argument for {p.action}"
                _drop(p.action, reason)
                continue
        elif p.arg:
            _drop(p.action, f"{p.action} does not take a quoted argument")
            continue
        scope = await _scope_from(db, msg.chat_id, dataset_id, p.scope_kind, p.finding_id, list(p.numbers), arg,
                                  active, arg2)
        if scope is None:
            if p.scope_kind == "finding":
                _drop(p.action, "finding is no longer active")
            elif p.scope_kind == "filter":
                _drop(p.action, f"unknown filter number {p.numbers[0]}")
            elif p.scope_kind == "images":
                _drop(p.action, "none of those image numbers are in this dataset")
            else:
                _drop(p.action, "scope could not be resolved")
            continue
        # Label names match whatever their case, so the name does too; caption text and
        # subfolder paths do not (`fold_args`).
        fold = (lambda t: t.casefold()) if action.fold_args else (lambda t: t)
        key = (p.action, scope.kind, scope.finding_id, json.dumps(scope.refs, sort_keys=True),
               fold(arg) if arg is not None else None, fold(arg2) if arg2 is not None else None)
        if key in stored:
            continue
        stored.add(key)
        if p.scope_kind == "images":
            requested = list(dict.fromkeys(p.numbers))
            resolved = set(scope.refs.get("images") or [])
            missing = [n for n in requested if n not in resolved]
            if missing:
                from backend.services import analyst_refs

                issued = await analyst_refs.issued_image_numbers(db, msg.chat_id, missing)
                reason = (
                    "some image numbers were not issued by this chat"
                    if any(n not in issued for n in missing)
                    else "some image numbers are no longer in this dataset"
                )
                _drop(p.action, reason, partial=True)
        n = await action.count(db, dataset_id, scope)
        msg.actions.append(ChatAction(
            seq=seq, action=p.action, scope_kind=p.scope_kind, finding_id=p.finding_id, scope_refs=scope.refs,
            arg=arg, arg2=arg2, count_at_proposal=n,
        ))
        seq += 1

    if has_recaption_blocks:
        if "recaption" not in offered_now:
            _drop("recaption", "recaption is not offered under this chat's privacy settings")
        else:
            recap_items, recap_dropped = recaption_actions.parse_with_dropped(text)
            for reason in recap_dropped:
                _drop("recaption", reason)
            if any(r.scope_kind == "finding" for r in recap_items) and not active:
                active = await _active(db, dataset_id)
            recap_action = ACTIONS["recaption"]
            for r in recap_items:
                if r.scope_kind == "finding" and r.finding_id not in seen:
                    _drop("recaption", "finding was not in this reply's report")
                    continue
                scope = await _scope_from(
                    db, msg.chat_id, dataset_id, r.scope_kind, r.finding_id, list(r.numbers), None, active, None
                )
                if scope is None:
                    if r.scope_kind == "finding":
                        _drop("recaption", "finding is no longer active")
                    elif r.scope_kind == "filter":
                        _drop("recaption", f"unknown filter number {r.numbers[0]}")
                    elif r.scope_kind == "images":
                        _drop("recaption", "none of those image numbers are in this dataset")
                    else:
                        _drop("recaption", "scope could not be resolved")
                    continue
                payload: dict = {"prompt": r.prompt}
                if r.style is not None:
                    payload["style"] = r.style
                full_refs = {**(scope.refs or {}), **payload}
                scope.refs = full_refs
                key = ("recaption", scope.kind, scope.finding_id, json.dumps(full_refs, sort_keys=True), None, None)
                if key in stored:
                    continue
                if seq >= MAX_ACTIONS:
                    _drop("recaption", f"past the limit of {MAX_ACTIONS} actions per reply")
                    continue
                stored.add(key)
                if r.scope_kind == "images":
                    requested = list(dict.fromkeys(r.numbers))
                    resolved = set(full_refs.get("images") or [])
                    missing = [n for n in requested if n not in resolved]
                    if missing:
                        from backend.services import analyst_refs

                        issued = await analyst_refs.issued_image_numbers(db, msg.chat_id, missing)
                        reason = (
                            "some image numbers were not issued by this chat"
                            if any(n not in issued for n in missing)
                            else "some image numbers are no longer in this dataset"
                        )
                        _drop("recaption", reason, partial=True)
                n = await recap_action.count(db, dataset_id, scope)
                msg.actions.append(ChatAction(
                    seq=seq,
                    action="recaption",
                    scope_kind=r.scope_kind,
                    finding_id=r.finding_id,
                    scope_refs=full_refs,
                    arg=None,
                    arg2=None,
                    count_at_proposal=n,
                ))
                seq += 1

    if has_cg_lines:
        if "update_content_groups" not in offered_now:
            _drop(
                "update_content_groups",
                "update_content_groups is not offered under this chat's privacy settings",
            )
        else:
            cg_ops, cg_dropped = await content_group_actions.parse_and_prepare_with_dropped(
                db, msg.chat_id, dataset_id, text
            )
            for reason, is_partial in cg_dropped:
                _drop("update_content_groups", reason, partial=is_partial)
            if cg_ops:
                msg.actions.append(ChatAction(
                    seq=seq,
                    action="update_content_groups",
                    scope_kind="content_groups",
                    finding_id=None,
                    scope_refs={"ops": cg_ops},
                    arg=None,
                    arg2=None,
                    count_at_proposal=len(cg_ops),
                ))
    msg.dropped_actions = dropped or None


# --- Preview, confirm, reject, undo ------------------------------------------------------


async def _claim(db: AsyncSession, a: ChatAction, from_status: str, to_status: str) -> None:
    """Move the action's status with a conditional UPDATE, as `note_proposals._claim`
    does: two requests at once (a double click, two panes) are serialised by SQLite's
    write lock, and the second finds the status already moved and gets a 409."""
    res = await db.execute(
        update(ChatAction)
        .where(ChatAction.id == a.id, ChatAction.status == from_status)
        .values(status=to_status, updated_at=utcnow())
        .execution_options(synchronize_session=False)
    )
    if res.rowcount != 1:
        await db.rollback()
        raise HTTPException(409, CHANGED_MSG)
    a.status = to_status


async def _versioning_mode(db: AsyncSession) -> str:
    from backend.services.threshold_service import get_thresholds

    return (await get_thresholds(db)).versioning_mode


async def _snapshot_options(db: AsyncSession, action: Action, choice: dict | None) -> list[bool]:
    """The snapshot plans Confirm may send for `action` with `choice`: one, or two when the
    card must ask (batch D's ruling 7). Always for the action that deletes files, never for
    one with its own Undo, else the user's setting (Settings -> Analyst, on by default).
    An `asks` action whose choice overwrites the originals (an in-place upscale) asks
    instead when the setting is off: both buttons, neither a default, so a snapshot the
    user does not want never fills the Versions page, and none is skipped by a quick click.
    With versioning off only "without" is left, and the card warns."""
    from backend.services.threshold_service import get_thresholds

    if action.snapshot == "always":
        return [True]
    if action.snapshot == "never":
        return [False]
    setting = bool((await get_thresholds(db)).analyst_snapshot_before_action)
    if action.asks is True and not setting:
        return [True, False] if await _versioning_mode(db) != "off" else [False]
    if isinstance(action.asks, tuple) and not setting and (choice or {}).get(action.asks[0]) == action.asks[1]:
        return [True, False] if await _versioning_mode(db) != "off" else [False]
    return [setting]


async def _snapshot_plan(db: AsyncSession, action: Action) -> bool:
    """The plan when there is no choice to ask about: the one option."""
    return (await _snapshot_options(db, action, None))[0]


def _versioning_off_msg(action: Action) -> str:
    return VERSIONING_OFF_ALWAYS_MSG if action.snapshot == "always" else VERSIONING_OFF_MSG


async def _in_flight(db: AsyncSession, dataset_id: str, a: ChatAction, *, handed_on_only: bool = False) -> bool:
    """Whether another action of `a`'s kind on `a`'s scope still has work waiting or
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
    # The same action on the same scope: compared here, since a scope's numbers are JSON.
    # Filter and image numbers are per-chat, so another chat's filter:1 never blocks this one.
    mine = Scope.from_row(a)
    rows = (await db.execute(
        select(ChatAction, ChatMessage.chat_id)
        .join(ChatMessage, ChatMessage.id == ChatAction.message_id)
        .where(ChatAction.id.in_(others), ChatAction.action == a.action)
    )).all()
    chat_id = await db.scalar(select(ChatMessage.chat_id).where(ChatMessage.id == a.message_id))
    return any(mine.same_target(r) and (mine.kind not in ("filter", "images") or c == chat_id) for r, c in rows)


async def preview(db: AsyncSession, chat: Chat, a: ChatAction) -> dict:
    """What confirming would do now, for the card. Changes nothing."""
    with _one_scan():
        return await _preview(db, chat, a)


async def _sample_ids(db: AsyncSession, dataset_id: str, action: Action, s: Scope, n: int) -> list[str]:
    """A pending card's thumbnails, without the full id list a preview would otherwise
    read every time any job ends (up to the id cap, for 12 pictures): every image of an
    image scope (at most `MAX_SCOPE_IMAGES`), else the first `SAMPLE_IDS` of the filter,
    shown even past the cap. An action with its own `scope_ids` (`move_to_rejects`,
    `check_captions`, `upscale`, `remove_label`, the caption edits) reads its own list,
    except on a finding scope whose `finding_sample_from_filter` keeps the `LIMIT` query."""
    if n <= 0:
        return []
    if s.kind == "images":
        return await action.ids(db, dataset_id, s)
    if action.scope_ids is None or (s.kind == "finding" and action.finding_sample_from_filter):
        from backend.services.image_filters import _ordered_ids_query

        q = _ordered_ids_query(_params(dataset_id, action._x(s))).limit(SAMPLE_IDS)
        return list((await db.execute(q)).scalars().all())
    return (await action.ids(db, dataset_id, s))[:SAMPLE_IDS] if n <= _cap() else []


def _gone_msg(a: ChatAction) -> str:
    """Why a card is out of date, by what it named."""
    kind = a.scope_kind or "finding"
    if kind == "content_groups":
        return "This content-group update has no valid changes left, so there is nothing to do."
    if kind == "threshold":
        return "This threshold suggestion is no longer valid, so there is nothing to do."
    if kind == "filter":
        return "The filter this names is gone from the chat, so there is nothing to do."
    if kind == "images":
        return "None of the images this names is in the dataset any more, so there is nothing to do."
    if kind == "all":
        return "The dataset has no images, so there is nothing to do."
    return "The finding is gone since this reply, so there is nothing to do."


async def _preview(db: AsyncSession, chat: Chat, a: ChatAction) -> dict:
    from backend.schemas.chat import ActionOut

    action = ACTIONS.get(a.action)
    mode = await _versioning_mode(db)
    s = await _resolve(db, chat, a) if action else None
    base = {"action": ActionOut.model_validate(a), "versioning_mode": mode,
            "undo": bool(action and action.undo),
            "changes_images": bool(action is None or action.changes_images)}
    if action is None or s is None:
        return {**base, "title": action_title(a.action, a.finding_id, a.count_at_proposal, Scope.from_row(a)),
                "count": 0, "stale": True,
                "snapshot": await _snapshot_plan(db, action) if action else True,
                "refusals": [_gone_msg(a)]}
    n = await action.count(db, chat.dataset_id, s)
    snapshot = await _snapshot_plan(db, action)
    choices = await action.choices_for(db, chat.dataset_id, s)
    # An action that asks has a plan per value of its choice (upscale) or unconditional
    # snapshot options (recaption): the card shows two buttons where there are two plans,
    # and the versioning refusal only when the one plan is a snapshot.
    plans = None
    snap_options = None
    asks_always = action.asks is True
    if isinstance(action.asks, tuple):
        key = action.asks[0]
        c = next((c for c in choices if c.key == key), None)
        plans = {o.value: await _snapshot_options(db, action, {key: o.value}) for o in c.options} if c else {}
    elif asks_always:
        snap_options = await _snapshot_options(db, action, None)
    refusals = []
    if snapshot and mode == "off" and plans is None and not asks_always:
        refusals.append(_versioning_off_msg(action))
    try:
        ensure_not_busy(chat.dataset_id)
    except HTTPException as e:
        refusals.append(e.detail)
    if action.queues_job and await _in_flight(db, chat.dataset_id, a):
        refusals.append(IN_FLIGHT_MSG)
    if s.kind != "threshold" and n > _cap():
        refusals.append(f"{n} images is more than one action can take ({_cap()}).")
    if s.kind == "content_groups":
        own_refusals = await action.refusals_for(db, chat.dataset_id, s)
        refusals += own_refusals
        if n == 0 and not own_refusals:
            refusals.append("Nothing in this update would change your current content groups.")
    elif s.kind == "threshold":
        refusals += await action.refusals_for(db, chat.dataset_id, s)
    elif n == 0:
        refusals.append("No images match any more, so there is nothing to do.")
    else:
        refusals += await action.refusals_for(db, chat.dataset_id, s)
    return {
        **base,
        "title": action.title_for(s, n),
        "count": n,
        # "Show images": a finding's or a filter's own spec (narrowed to eligible rows
        # where the action defines `preview_filter`); an image scope is shown by its
        # thumbnails, all of them (at most MAX_SCOPE_IMAGES).
        "filter_spec": action.preview_spec(s) if s.kind not in ("images", "content_groups", "threshold") else None,
        "sample_ids": await _sample_ids(db, chat.dataset_id, action, s, n),
        "scope_words": None if s.kind in ("finding", "threshold") else s.words(),
        "choices": choices,
        "detail": await action.detail_for(db, chat.dataset_id, s),
        "snapshot": snapshot,
        "snapshot_key": action.asks[0] if isinstance(action.asks, tuple) else None,
        "snapshot_asks": action.asks[1] if isinstance(action.asks, tuple) else None,
        "snapshot_plans": plans,
        "snapshot_asks_always": asks_always,
        "snapshot_options": snap_options,
        "snapshot_refusal": _versioning_off_msg(action) if (plans is not None or asks_always) and mode == "off" else None,
        "refusals": refusals,
    }


def _check_choice(choices: list[ChoiceOut], given: dict[str, str]) -> dict[str, str]:
    """The choice to store: every applicable key the card asked for, each value one the
    server offered, a missing one filled from its default. Anything else is a 422."""
    keys = {c.key for c in choices}
    extra = set(given) - keys
    if extra:
        raise HTTPException(422, f"This action takes no choice named {', '.join(sorted(extra))}.")
    by_key = {c.key: c for c in choices}
    out: dict[str, str] = {}
    for c in choices:
        if c.when_key is not None and c.when_value is not None:
            parent = by_key.get(c.when_key)
            parent_val = out.get(c.when_key)
            active_vals = _parse_multi_choice(parent_val) if (parent and parent.multiple) else (
                [parent_val] if parent_val is not None else []
            )
            if c.when_value not in active_vals:
                continue
        valid = [o.value for o in c.options]
        valid_set = set(valid)
        if c.multiple:
            raw = given.get(c.key, c.default)
            picked = _parse_multi_choice(raw)
            if not picked:
                raise HTTPException(422, f"Pick at least one value for {c.label}.")
            bad = [v for v in picked if v not in valid_set]
            if bad:
                raise HTTPException(422, f"{bad[0]!r} is not one of the choices for {c.label}.")
            picked_set = set(picked)
            out[c.key] = ",".join(v for v in valid if v in picked_set)
        else:
            value = given.get(c.key, c.default)
            if value is None:
                raise HTTPException(422, f"Pick a value for {c.label}.")
            if value not in valid_set:
                raise HTTPException(422, f"{value!r} is not one of the choices for {c.label}.")
            out[c.key] = value
    return out


async def _mark_stale(db: AsyncSession, action_id: int) -> None:
    await db.execute(
        update(ChatAction).where(ChatAction.id == action_id, ChatAction.status == "pending")
        .values(status="stale", updated_at=utcnow())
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
    f = await _resolve(db, chat, a) if action else None
    if action is None or f is None:
        await _mark_stale(db, a.id)
        raise HTTPException(409, _gone_msg(a).replace(", so there is nothing to do.", "; this suggestion is out of date."))
    if f.kind == "content_groups" and body.detail is not None:
        # Check pinned config fingerprint before `_check_choice` so a manual edit that
        # removed available choices answers 409 (stale preview) rather than 422.
        live_detail = await action.detail_for(db, chat.dataset_id, f)
        if body.detail != live_detail:
            raise HTTPException(409, "Your custom content groups changed since the card was shown. "
                                     "Check the updated preview and confirm again.")
    choice = _check_choice(await action.choices_for(db, chat.dataset_id, f), body.choice)
    # The plan the card showed, or none: an action never runs with or without a snapshot
    # the card did not say. Where the card asks, the user's button is the plan.
    options = await _snapshot_options(db, action, choice)
    if body.snapshot is None:
        if len(options) > 1:
            raise HTTPException(409, "Pick whether to take a snapshot first.")
        snapshot = options[0]
    elif body.snapshot not in options:
        raise HTTPException(409, SNAPSHOT_CHANGED_MSG)
    else:
        snapshot = body.snapshot
    if snapshot and await _versioning_mode(db) == "off":
        raise HTTPException(409, _versioning_off_msg(action))
    ensure_not_busy(chat.dataset_id)
    # Before the recount: the earlier action's job changes the count as it works, and
    # "the images changed" would send the user to confirm again into the same race.
    if action.queues_job and await _in_flight(db, chat.dataset_id, a):
        raise HTTPException(409, IN_FLIGHT_MSG)
    n = await action.count(db, chat.dataset_id, f)
    if f.kind == "content_groups":
        own = await action.refusals_for(db, chat.dataset_id, f)
        if own:
            raise HTTPException(409, own[0])
        if n == 0:
            raise HTTPException(409, "Nothing in this update would change your current content groups.")
    elif f.kind == "threshold":
        own = await action.refusals_for(db, chat.dataset_id, f)
        if own:
            raise HTTPException(409, own[0])
    elif n == 0:
        await _mark_stale(db, a.id)
        raise HTTPException(409, "No images match any more, so there is nothing to do.")
    if f.kind != "threshold" and n > _cap():
        raise HTTPException(409, f"{n} images is more than one action can take ({_cap()}).")
    if n != body.expected_count:
        raise HTTPException(409, f"The images changed since the card was shown: {n} now, not "
                                 f"{body.expected_count}. Check them and confirm again.")
    if f.kind not in ("content_groups", "threshold"):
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
    title = action.title_for(f, n)
    if action.inline:
        return await _run_inline(db, chat, a, action, f, choice, detail)
    job = BackgroundJob(
        job_type=JOB_TYPE, label=(body.label or f"Analyst: {title}")[:200], dataset_id=chat.dataset_id,
        total_items=n,
        config={"action_id": a.id, "chat_id": chat.id, "action": a.action, "finding_id": a.finding_id,
                "scope_kind": a.scope_kind, "choice": choice, "detail": detail, "snapshot": snapshot},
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


def _owned_action_where(action_id: int, message_id: int, chat_id: str, expected_status: str):
    """PM-039 guard for updates after a `committed_claim`: SQLite can reuse a freed
    `chat_actions.id` if a chat is deleted mid-flight, so gate every post-claim update
    on `(id, message_id, chat_id, status)` (`chat_id` is a UUID and never reused)."""
    return (
        ChatAction.id == action_id,
        ChatAction.message_id == message_id,
        ChatAction.message_id.in_(select(ChatMessage.id).where(ChatMessage.chat_id == chat_id)),
        ChatAction.status == expected_status,
    )


async def _run_inline(db: AsyncSession, chat: Chat, a: ChatAction, action: Action, s: Scope,
                      choice: dict, detail: dict) -> ChatAction:
    """An `inline` action, inside confirm's request (batch D, ruling 3): the claim, the
    work and its `chat_action_changes` rows, and the outcome commit together, so a
    failure leaves the card pending with nothing done. No job and no snapshot: its
    `undo` is the way back.

    Caption sidecars (batch E) are written last, after every row is staged, so only the
    commit stands between the files and the rows that describe them, the order the Bulk
    Edit route keeps; a failed write rolls the rows back with the card pending, and the
    files already written go back to what they held (`_put_back`)."""
    outcome = None
    writing = False
    action_id = a.id
    message_id = a.message_id
    chat_id = chat.id
    committed_claim = s.kind == "content_groups"
    try:
        ids = await action.ids(db, chat.dataset_id, s)
        if not ids and s.kind not in ("content_groups", "threshold"):
            raise HTTPException(409, "No images match any more, so there is nothing to do.")
        if committed_claim:
            # Release SQLite's write lock before `execute` acquires
            # `content_groups_service.dataset_lock` or runs CLIP encoding (avoids AB-BA
            # deadlock with concurrent modal writes and long DB write-lock holds).
            await db.commit()
        outcome = await action.execute(db, chat.dataset_id, action._x(s), ids, choice, action_id=action_id,
                                       confirmed=detail)
        if outcome.status == "failed":
            if committed_claim:
                # Failed before mutating content_custom_configs: revert owned claim to pending.
                await db.execute(
                    update(ChatAction)
                    .where(*_owned_action_where(action_id, message_id, chat_id, "running"))
                    .values(status="pending", choice=None, snapshot=None, updated_at=utcnow())
                    .execution_options(synchronize_session=False)
                )
                await db.commit()
            raise HTTPException(409, outcome.error or "The action could not run.")
        if committed_claim:
            res = await db.execute(
                update(ChatAction)
                .where(*_owned_action_where(action_id, message_id, chat_id, "running"))
                .values(status=outcome.status, result=outcome.result or None, error=outcome.error,
                        updated_at=utcnow())
                .execution_options(synchronize_session=False)
            )
            if res.rowcount != 1:
                await db.rollback()
                raise HTTPException(404, "This chat or action was deleted while the action was running.")
            for ch in outcome.changes:
                db.add(ch)
        else:
            for ch in outcome.changes:
                db.add(ch)
            await db.execute(
                update(ChatAction).where(ChatAction.id == action_id)
                .values(status=outcome.status, result=outcome.result or None, error=outcome.error,
                        updated_at=utcnow())
                .execution_options(synchronize_session=False)
            )
        await db.flush()
        if outcome.sidecars:
            from backend.services.caption_service import _write_sidecars_async

            writing = True
            await _write_sidecars_async(outcome.sidecars)
        await db.commit()
    except BaseException as exc:
        await db.rollback()
        if writing and outcome is not None:
            await _put_back(outcome.sidecars_before)
        if committed_claim:
            # Never leave an inline action wedged at `running` after an error or disconnect.
            # On HTTPException (before mutation) or CancelledError (after `execute` handled
            # any save-first partial commit), revert `running -> pending`; on unexpected
            # runtime errors, mark `failed`.
            async def _cleanup_claim(err: BaseException) -> None:
                try:
                    if isinstance(err, (HTTPException, asyncio.CancelledError)):
                        await db.execute(
                            update(ChatAction)
                            .where(*_owned_action_where(action_id, message_id, chat_id, "running"))
                            .values(status="pending", choice=None, snapshot=None, updated_at=utcnow())
                            .execution_options(synchronize_session=False)
                        )
                    else:
                        msg = str(err) or type(err).__name__
                        await db.execute(
                            update(ChatAction)
                            .where(*_owned_action_where(action_id, message_id, chat_id, "running"))
                            .values(status="failed", error=msg[:500], updated_at=utcnow())
                            .execution_options(synchronize_session=False)
                        )
                    await db.commit()
                except Exception:
                    await db.rollback()

            try:
                await asyncio.shield(_cleanup_claim(exc))
            except BaseException:
                pass
        raise
    if committed_claim:
        await db.refresh(a)
    else:
        a.status, a.result, a.error = outcome.status, outcome.result or None, outcome.error
    await _after_inline(db, chat, action)
    return a


async def _after_inline(db: AsyncSession, chat: Chat, action: Action) -> None:
    """After an inline action's or its Undo's commit: a caption edit moves caption stats
    and a subfolder move changes subfolder/reject-flag stats (via `Dataset.updated_at`),
    so refresh them. `refresh_stats` commits on its own, and the edit is already
    committed, so a failure here is logged and never changes the outcome (CLAUDE.md,
    nothing fallible before the commit)."""
    if action.invalidates not in ("captions", "subfolders"):
        return
    from backend.services.dataset_service import refresh_stats

    try:
        await refresh_stats(db, chat.dataset_id)
    except Exception:
        await db.rollback()
        logger.exception("Refreshing the stats after analyst action %s failed", action.name)


async def _put_back(pairs: list[tuple[str, str]]) -> None:
    """Best effort, after a failed write or commit: rewrite each sidecar with what it held
    before, so none is left ahead of the row that rolled back. A failure here is logged;
    the row is the record, and a rescan would otherwise read the edit back in."""
    if not pairs:
        return
    from backend.services.caption_service import _write_sidecars_async

    try:
        await _write_sidecars_async(pairs)
    except Exception:
        logger.exception("Putting back %d caption sidecars after a failed action failed", len(pairs))


async def undo(db: AsyncSession, chat: Chat, a: ChatAction) -> ChatAction:
    """Back to pending, from rejected. Or, for an action with its own `undo` (the label
    actions), from done to undone: it reverses exactly what `chat_action_changes`
    recorded, claimed with a conditional UPDATE so it runs once, and commits with it.
    Any other action that ran has no undo here: its snapshot on the Versions page is the
    undo, where it took one."""
    action = ACTIONS.get(a.action)
    if a.status in ("done", "partial") and action is not None and action.undo is not None:
        ensure_not_busy(chat.dataset_id)
        action_id = a.id
        message_id = a.message_id
        chat_id = chat.id
        dataset_id = chat.dataset_id
        prev_status = a.status
        prev_result = dict(a.result or {})
        await _claim(db, a, prev_status, "undone")
        committed_claim = a.scope_kind == "content_groups"
        if committed_claim:
            # Release SQLite's write lock before `undo` acquires `dataset_lock` or runs
            # regrouping. `analyst_content_groups.undo` raises `HTTPException` only before
            # mutating `content_custom_configs`, and catches Step 2 errors into a summary.
            await db.commit()
        writing, before = False, None
        try:
            undone = dict(await action.undo(db, chat, a))
            sidecars = undone.pop("_sidecars", None)
            before = undone.pop("_sidecars_before", None)
            result = {**prev_result, **undone}
            if committed_claim:
                res = await db.execute(
                    update(ChatAction)
                    .where(*_owned_action_where(action_id, message_id, chat_id, "undone"))
                    .values(result=result, updated_at=utcnow())
                    .execution_options(synchronize_session=False)
                )
                if res.rowcount != 1:
                    await db.rollback()
                    raise HTTPException(404, "This chat or action was deleted while Undo was running.")
            else:
                await db.execute(
                    update(ChatAction).where(ChatAction.id == action_id)
                    .values(result=result, updated_at=utcnow()).execution_options(synchronize_session=False)
                )
            await db.flush()
            if sidecars:
                from backend.services.caption_service import _write_sidecars_async

                writing = True
                await _write_sidecars_async(sidecars)
            await db.commit()
        except BaseException as exc:
            await db.rollback()
            if committed_claim:
                # Revert `undone -> prev_status` whenever Step 1 did not mutate
                # `content_custom_configs` (all 409 refusals, or a CancelledError/error
                # before Step 1 ran such as waiting on `dataset_lock`).
                async def _cleanup_undo(err: BaseException) -> None:
                    try:
                        is_404 = isinstance(err, HTTPException) and err.status_code == 404
                        should_revert = isinstance(err, HTTPException) and not is_404
                        if not should_revert and not is_404:
                            after_fp = prev_result.get("after_fingerprint")
                            if after_fp:
                                from backend.models import ContentCustomConfig

                                live_cfg = (await db.execute(
                                    select(ContentCustomConfig)
                                    .where(ContentCustomConfig.dataset_id == dataset_id)
                                    .execution_options(populate_existing=True)
                                )).scalar_one_or_none()
                                should_revert = content_group_actions.config_fingerprint(live_cfg) == after_fp
                        if should_revert:
                            await db.execute(
                                update(ChatAction)
                                .where(*_owned_action_where(action_id, message_id, chat_id, "undone"))
                                .values(status=prev_status, updated_at=utcnow())
                                .execution_options(synchronize_session=False)
                            )
                            await db.commit()
                        elif not is_404:
                            # Step 1 already restored config before a cancel/error in Step 2:
                            # persist a clear fallback `undo_summary` on the undone row.
                            fallback = {
                                **prev_result,
                                "undo_summary": "Reverted the saved custom content-group changes, "
                                                "but Undo was interrupted before restoring the active grouping.",
                                "undo_restored_grouping": False,
                            }
                            await db.execute(
                                update(ChatAction)
                                .where(*_owned_action_where(action_id, message_id, chat_id, "undone"))
                                .values(result=fallback, updated_at=utcnow())
                                .execution_options(synchronize_session=False)
                            )
                            await db.commit()
                    except Exception:
                        await db.rollback()

                try:
                    await asyncio.shield(_cleanup_undo(exc))
                except BaseException:
                    pass
            if writing:
                await _put_back(before or [])
            raise
        if committed_claim:
            await db.refresh(a)
        else:
            a.status, a.result = "undone", result
        await _after_inline(db, chat, action)
        return a
    if a.status != "rejected":
        raise HTTPException(409, "Only a rejected action can go back to pending. "
                                 "Restore the action's snapshot on the Versions page to undo one that ran, "
                                 "if it took one.")
    await _claim(db, a, "rejected", "pending")
    await db.commit()
    return a


# --- The job -----------------------------------------------------------------------------


async def _end(action_id: int, job_id: str, status: str, *, result: dict | None = None,
               error: str | None = None) -> None:
    """Record the action's outcome from a fresh session, whatever the job's session
    went through. Only on the row this job was confirmed for (`_is_this_jobs`): an id
    alone may by now name another chat's card."""
    from backend.database import AsyncSessionLocal

    async with AsyncSessionLocal() as s:
        values: dict = {"status": status, "updated_at": utcnow()}
        if result is not None:
            values["result"] = result
        if error is not None:
            values["error"] = error[:500]
        await s.execute(update(ChatAction).where(*_is_this_jobs(action_id, job_id)).values(**values))
        await s.commit()


def _is_this_jobs(action_id: int, job_id: str) -> tuple:
    """The row `job_id` was confirmed for, and no other. `chat_actions.id` is a plain
    integer key, and SQLite gives the highest freed id to the next row: a chat deleted
    while its action's job waited frees its ids, and the next reply's actions take them. The
    id alone then names a card nobody confirmed, in whatever chat got it (the final review
    of 2026-12-16). Confirm writes `job_id` in the commit that queues the job, so the pair
    names one confirm."""
    return (ChatAction.id == action_id, ChatAction.job_id == job_id)


def _job(action_id: int, title: str, *, snapshot: bool = True):
    """The `analyst_action` job: inside `busy`, the snapshot (when confirm planned one)
    and then the ids, so the scope is what the snapshot saw; then, with `busy` released
    (holds stack, but `ensure_not_busy` still refuses inside a non-plan hold), the action,
    through a service that checks `busy` for itself.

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
            await _end(action_id, job_id, "failed", error=message)
            raise RuntimeError(message) from e
        except _Stopped as e:
            await _end(action_id, job_id, "failed", error=str(e))
            # The queue's own word for a job that stopped when asked: it records
            # `cancelled`, or `failed` with its interrupted message at shutdown.
            raise asyncio.CancelledError() from e
        except BaseException as e:
            # Shielded: a forced stop must still leave the row saying so, rather than
            # `running` until the next startup's sweep.
            stopped = STOPPED_MSG if snapshot else STOPPED_NO_SNAPSHOT_MSG
            message = stopped if isinstance(e, asyncio.CancelledError) else (str(e) or type(e).__name__)
            await asyncio.shield(_end(action_id, job_id, "failed", error=message))
            raise
        if outcome is None:
            return  # the chat was deleted while the job waited, or its card is not this job's
        await _end(action_id, job_id, outcome.status, result=outcome.result, error=outcome.error)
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
        # Not `a is None` alone: a deleted chat's ids are given out again, so the row
        # under this id may be another chat's card, pending and never confirmed
        # (`_is_this_jobs`). Only the row confirm claimed for this job runs.
        if a is None or a.status != "running" or a.job_id != job_id:
            return None
        msg = await s.get(ChatMessage, a.message_id)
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
                       " Turn it back on and ask again." if action.asks else
                       " Turn it back on, or turn off \"Take a snapshot before each action\" in "
                       "Settings \u2192 Analyst, and ask again.")
            raise _Refused("Versioning was turned off before the action ran. Nothing was done." + way_out)
        f = await _resolve(s, chat, a)
        if f is None:
            return Outcome("stale", error=_gone_msg(a).replace(", so there is nothing to do.", " by the time the "
                                                                "action ran. Nothing was done."))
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
                    update(ChatAction).where(*_is_this_jobs(action_id, job_id)).values(updated_at=utcnow())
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
                    update(ChatAction).where(*_is_this_jobs(action_id, job_id)).values(version_id=version.id)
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
        if action.scoped and confirmed.get("scope_key") not in (None, _ids_key(ids)):
            # A filter's or a finding's images changed between confirm and the job: the
            # work is on the images the card showed, or none.
            raise _Refused("The images changed between confirming and the job running. Nothing was done; "
                           "ask again.")
        if len(ids) > _cap():
            raise _Refused(f"{len(ids)} images is more than one action can take ({_cap()}). Nothing was done.")
        # `busy` is released before the action: holds stack, but `ensure_not_busy` still
        # refuses inside a non-plan hold and the service the action calls checks it. If an
        # unrelated active plan holds the dataset, that check refuses the action cleanly.
        return await action.execute(s, dataset_id, action._x(f), ids, choice, action_id=action_id,
                                    confirmed=confirmed)


def _is_recaption_continuation(a: ChatAction) -> bool:
    """True when `a` is a recaption trial currently running its continuation job (not the
    first trial job, whose `result` is still empty, and not already handed off to a rest job)."""
    return (
        a.action == "recaption"
        and isinstance(a.result, dict)
        and a.result.get("trial") is True
        and not a.result.get("rest_job_id")
    )


async def _revert_continue_recaption(action_id: int, job_id: str, error: str) -> bool:
    """When a recaption continuation fails, stops, or is refused before queuing a rest job,
    return the row to `done` with its trial record, `version_id`, and `snapshot` intact,
    and store the reason in `result["rest_error"]` so the card can show it and let the user
    try again. Every write goes through `_is_this_jobs` (PM-039)."""
    from backend.database import AsyncSessionLocal

    async with AsyncSessionLocal() as s:
        row = (await s.execute(
            select(ChatAction).where(*_is_this_jobs(action_id, job_id), ChatAction.status == "running")
        )).scalar_one_or_none()
        if row is None or not _is_recaption_continuation(row):
            return False
        restored = dict(row.result or {})
        restored["rest_error"] = error[:500]
        res = await s.execute(
            update(ChatAction)
            .where(*_is_this_jobs(action_id, job_id), ChatAction.status == "running")
            .values(
                status="done",
                version_id=restored.get("trial_version_id"),
                snapshot=restored.get("trial_snapshot"),
                result=restored,
                error=None,
                updated_at=utcnow(),
            )
            .execution_options(synchronize_session=False)
        )
        await s.commit()
        return (res.rowcount or 0) == 1


async def settle_after_job(job_id: str, job_status: str, job_error: str | None = None) -> int:
    """Settle an action whose `analyst_action` job ended without recording an outcome:
    cancelled while it waited in the queue (the worker then never calls the job), or a
    job that failed before or while writing one. Called by the cancel route and by the
    queue's post-terminal hook; a no-op for an action that recorded its own outcome.
    A recaption continuation whose rest job never started goes back to `done` with its
    trial intact and `rest_error` set, rather than becoming a failed dead end."""
    from backend.database import AsyncSessionLocal

    if job_status == "cancelled":
        cancelled = "The action was cancelled before it ran. Nothing was done."
        errors = {True: cancelled, False: cancelled}
    else:
        ended = f"The action's job ended without recording what it did ({job_error or job_status}). "
        errors = {True: ended + "Check its snapshot on the Versions page.",
                  False: ended + "It took no snapshot; check what it changed."}
    async with AsyncSessionLocal() as s:
        rows = (await s.execute(
            select(ChatAction).where(ChatAction.job_id == job_id, ChatAction.status == "running")
        )).scalars().all()
        total = 0
        now = utcnow()
        for row in rows:
            if _is_recaption_continuation(row):
                if job_status == "cancelled":
                    msg = "The remaining captions were cancelled before they started. Nothing else was captioned."
                else:
                    base = f"The job for the remaining captions ended without starting them ({job_error or job_status}). "
                    msg = base + ("Check its snapshot on the Versions page." if row.version_id else "Nothing else was captioned.")
                restored = dict(row.result or {})
                restored["rest_error"] = msg[:500]
                res = await s.execute(
                    update(ChatAction)
                    .where(*_is_this_jobs(row.id, job_id), ChatAction.status == "running")
                    .values(
                        status="done",
                        version_id=restored.get("trial_version_id"),
                        snapshot=restored.get("trial_snapshot"),
                        result=restored,
                        error=None,
                        updated_at=now,
                    )
                    .execution_options(synchronize_session=False)
                )
                total += res.rowcount or 0
            else:
                # A row confirmed before the setting existed has NULL here, and took a snapshot.
                took = row.snapshot is not False
                res = await s.execute(
                    update(ChatAction)
                    .where(*_is_this_jobs(row.id, job_id), ChatAction.status == "running")
                    .values(status="failed", error=errors[took][:500], updated_at=now)
                    .execution_options(synchronize_session=False)
                )
                total += res.rowcount or 0
        await s.commit()
        return total


class _Refused(Exception):
    """A refusal inside the job: the action fails with this message, nothing done."""


class _Stopped(Exception):
    """The user stopped the job before the action ran: the action fails with this
    message, nothing done, and the job ends `cancelled`."""


def _raise_if_stopped(job_id: str, *, snapshot: bool, early_msg: str = STOPPED_EARLY_MSG) -> None:
    from backend.workers.job_queue import job_queue

    if job_queue.cancel_requested(job_id):
        raise _Stopped(early_msg + (" The snapshot it took is kept." if snapshot else ""))


async def mark_interrupted() -> int:
    """At startup: an action left `running` by a crash or a forced stop becomes
    `failed` (or, for a recaption continuation that never started its rest job, returns
    to `done` with its trial record intact and `rest_error` recorded). Its job did not
    survive the restart, and the queue has no other way to say so. A snapshot it took
    is kept and still linked."""
    from backend.database import AsyncSessionLocal

    async with AsyncSessionLocal() as s:
        total = 0
        now = utcnow()
        # Handle running recaption continuations first so they return to `done` with the
        # trial intact and honest wording rather than being marked `failed`.
        cont_rows = (await s.execute(
            select(ChatAction).where(ChatAction.status == "running", ChatAction.action == "recaption")
        )).scalars().all()
        for row in cont_rows:
            if not _is_recaption_continuation(row):
                continue
            planned_snap = row.snapshot is not False
            if planned_snap and row.version_id is not None:
                msg = ("Crucible stopped while preparing the remaining captions. "
                       "The snapshot it took is kept on the Versions page; check it or try again.")
            elif planned_snap:
                msg = "Crucible stopped before the remaining captions started. Nothing else was captioned."
            else:
                started_at = (
                    await s.scalar(select(BackgroundJob.started_at).where(BackgroundJob.id == row.job_id))
                    if row.job_id else None
                )
                if row.job_id and started_at is None:
                    msg = "Crucible stopped before the remaining captions started. Nothing else was captioned."
                else:
                    msg = ("Crucible stopped while starting the remaining captions, and they took no snapshot. "
                           "Check what changed before trying again.")
            restored = dict(row.result or {})
            restored["rest_error"] = msg[:500]
            where_owner = (
                _is_this_jobs(row.id, row.job_id)
                if row.job_id is not None
                else (ChatAction.id == row.id, ChatAction.job_id.is_(None))
            )
            res = await s.execute(
                update(ChatAction)
                .where(*where_owner, ChatAction.status == "running")
                .values(
                    status="done",
                    version_id=restored.get("trial_version_id"),
                    snapshot=restored.get("trial_snapshot"),
                    result=restored,
                    error=None,
                    updated_at=now,
                )
                .execution_options(synchronize_session=False)
            )
            total += res.rowcount or 0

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
                .values(status="failed", updated_at=now, error=error)
            )
            total += res.rowcount or 0
        await s.commit()
        return total


# --- Recaption trial continuation (Decision 25 Step 12) ---------------------------------


async def _resolve_trial_settings(
    db: AsyncSession,
    result: dict,
    trial_job: BackgroundJob | None,
    model_value: str,
    prompt: str,
    exp_style: str | None,
) -> dict:
    """Return the captioning settings the trial used, stored on `result` (falling back
    to the trial job's config for legacy rows, then live setup)."""
    from backend.services import caption_setup

    stored = result.get("trial_settings")
    if isinstance(stored, dict):
        return recaption_actions.trial_settings_from_fields(stored)
    if trial_job is not None and isinstance(trial_job.config, dict):
        return recaption_actions.trial_settings_from_fields(trial_job.config)
    setup = await caption_setup.read_setup(db)
    return recaption_actions.trial_settings_from_fields(
        recaption_actions.build_request_fields(setup, model_value, prompt, exp_style)
    )


async def _recaption_continue_state(db: AsyncSession, chat: Chat, a: ChatAction) -> dict:
    """Compute live trial samples, remaining scope ids, pinned detail, snapshot plans,
    and refusals for continuing a `recaption` 5-image trial onto the rest of its scope."""
    from backend.services import caption_setup

    if a.action != "recaption":
        raise HTTPException(409, "Only a recaption trial can be continued.")
    result = dict(a.result or {})
    if not result.get("trial"):
        raise HTTPException(409, "This recaption action was not a trial.")
    action = ACTIONS["recaption"]
    trial_ids = [str(i) for i in (result.get("trial_ids") or []) if i]
    trial_job_id = result.get("caption_job_id")
    trial_job: BackgroundJob | None = None
    trial_job_status: str | None = None
    if isinstance(trial_job_id, str) and trial_job_id:
        trial_job = await db.get(BackgroundJob, trial_job_id)
        if trial_job is not None:
            trial_job_status = trial_job.status
    since = recaption_actions.parse_trial_started_at(result.get("trial_started_at"))
    if since is None and trial_job is not None:
        since = recaption_actions.parse_trial_started_at(trial_job.created_at)

    trial_samples = await recaption_actions.load_trial_samples(db, chat.dataset_id, trial_ids, since=since)
    done_trial_ids = {sample["id"] for sample in trial_samples if sample["captioned"]}
    s = await _resolve(db, chat, a)
    if s is not None:
        all_ids = await action.ids(db, chat.dataset_id, s)
        remaining_ids = [i for i in all_ids if i not in done_trial_ids]
    else:
        remaining_ids = []

    model_value = str(result.get("model_value") or (a.choice or {}).get("model") or "")
    # Pass `setup=None` and `pinned_model=model_value` so `providers_key` and model
    # availability reflect live provider settings/warnings without drifting when the
    # user changes `selectedModel` on the Captioning page.
    prompt_options = await recaption_actions.prompt_model_options(db, None, pinned_model=model_value)
    picked = next((o for o in prompt_options if o.value == model_value), None)
    model_label = picked.label if picked is not None else str(result.get("model") or model_value)
    model_warning = (
        caption_setup.provider_warning(picked.is_remote, picked.is_billed, picked.host)
        if picked is not None else None
    )
    prompt = recaption_actions.prompt_of(s) if s is not None else str((a.scope_refs or {}).get("prompt") or "")
    exp_style = (
        recaption_actions.explicit_style_of(s)
        if s is not None else ((a.scope_refs or {}).get("style") or None)
    )
    trial_settings = await _resolve_trial_settings(db, result, trial_job, model_value, prompt, exp_style)
    detail = {
        "prompt": prompt,
        "style": trial_settings["style"],
        "trial_settings": trial_settings,
        "providers_key": caption_setup.providers_key(prompt_options),
        "model_value": model_value,
        "scope_key": _ids_key(remaining_ids),
    }

    mode = await _versioning_mode(db)
    snap_opts = await _snapshot_options(db, action, None)
    refusals: list[str] = []
    if result.get("rest_job_id"):
        refusals.append("The remaining images were already queued.")
    elif a.status != "done":
        refusals.append("This recaption trial is not ready to continue.")
    if trial_job_status in ("pending", "running"):
        refusals.append(
            f"Wait for the {recaption_actions.RECAPTION_TRIAL_SIZE}-image trial to finish before running the rest."
        )
    if s is None or not remaining_ids:
        refusals.append("No remaining images match any more, so there is nothing left to recaption.")
    elif len(remaining_ids) > _cap():
        refusals.append(f"{len(remaining_ids)} images is more than one action can take ({_cap()}).")
    if picked is None:
        refusals.append(
            "The model picked for the trial is no longer offered (Ollama stopped, or the provider changed). "
            "Ask again."
        )
    try:
        ensure_not_busy(chat.dataset_id)
    except HTTPException as e:
        refusals.append(e.detail)
    if await _in_flight(db, chat.dataset_id, a):
        refusals.append(IN_FLIGHT_MSG)

    return {
        "result": result,
        "scope": s,
        "trial_ids": trial_ids,
        "trial_started_at": since.isoformat() if since is not None else None,
        "trial_settings": trial_settings,
        "remaining_ids": remaining_ids,
        "picked": picked,
        "model_value": model_value,
        "model_label": model_label,
        "model_warning": model_warning,
        "detail": detail,
        "trial_samples": trial_samples,
        "trial_job_status": trial_job_status,
        "versioning_mode": mode,
        "snapshot": snap_opts[0],
        "snapshot_options": snap_opts,
        "snapshot_refusal": _versioning_off_msg(action) if mode == "off" else None,
        "refusals": refusals,
    }


async def continue_recaption_preview(db: AsyncSession, chat: Chat, a: ChatAction) -> dict:
    """Read-only preview for continuing a `recaption` 5-image trial."""
    st = await _recaption_continue_state(db, chat, a)
    return {
        "trial_samples": st["trial_samples"],
        "remaining_count": len(st["remaining_ids"]),
        "model_label": st["model_label"],
        "model_warning": st["model_warning"],
        "detail": st["detail"],
        "versioning_mode": st["versioning_mode"],
        "snapshot": st["snapshot"],
        "snapshot_asks_always": True,
        "snapshot_options": st["snapshot_options"],
        "snapshot_refusal": st["snapshot_refusal"],
        "refusals": st["refusals"],
        "trial_job_status": st["trial_job_status"],
    }


async def continue_recaption(db: AsyncSession, chat: Chat, a: ChatAction, body: ActionContinue) -> ChatAction:
    """Queue the remaining images of a completed `recaption` 5-image trial inside a new
    `analyst_action` job (claiming `done -> running` atomically so double clicks cannot
    queue two full runs)."""
    from backend.workers.job_queue import job_queue

    st = await _recaption_continue_state(db, chat, a)
    result = st["result"]
    if result.get("rest_job_id"):
        raise HTTPException(409, "The remaining images were already queued.")
    if a.status != "done":
        raise HTTPException(409, CHANGED_MSG)
    if st["trial_job_status"] in ("pending", "running"):
        raise HTTPException(
            409,
            f"Wait for the {recaption_actions.RECAPTION_TRIAL_SIZE}-image trial to finish before running the rest.",
        )

    options = st["snapshot_options"]
    if body.snapshot is None:
        if len(options) > 1:
            raise HTTPException(409, "Pick whether to take a snapshot first.")
        snapshot = options[0]
    elif body.snapshot not in options:
        raise HTTPException(409, SNAPSHOT_CHANGED_MSG)
    else:
        snapshot = body.snapshot
    if snapshot and st["versioning_mode"] == "off":
        raise HTTPException(409, _versioning_off_msg(ACTIONS["recaption"]))
    ensure_not_busy(chat.dataset_id)
    if await _in_flight(db, chat.dataset_id, a):
        raise HTTPException(409, IN_FLIGHT_MSG)

    remaining_ids: list[str] = st["remaining_ids"]
    if st["scope"] is None or not remaining_ids:
        raise HTTPException(409, "No remaining images match any more, so there is nothing left to recaption.")
    if len(remaining_ids) > _cap():
        raise HTTPException(409, f"{len(remaining_ids)} images is more than one action can take ({_cap()}).")
    if len(remaining_ids) != body.expected_count:
        raise HTTPException(
            409,
            f"The remaining images changed since the card was shown: {len(remaining_ids)} now, not "
            f"{body.expected_count}. Check them and try again.",
        )
    if st["picked"] is None:
        raise HTTPException(
            409,
            "The model picked for the trial is no longer offered (Ollama stopped, or the provider changed). "
            "Ask again.",
        )
    if body.detail is not None and body.detail != st["detail"]:
        raise HTTPException(
            409,
            "A provider's settings or the remaining images changed since the card was shown. "
            "Check it and try again.",
        )

    await _claim(db, a, "done", "running")
    merged_result = dict(result)
    if "trial_version_id" not in merged_result:
        merged_result["trial_version_id"] = a.version_id
    if "trial_snapshot" not in merged_result:
        merged_result["trial_snapshot"] = a.snapshot
    if st["trial_started_at"] and "trial_started_at" not in merged_result:
        merged_result["trial_started_at"] = st["trial_started_at"]
    if "trial_settings" not in merged_result:
        merged_result["trial_settings"] = st["trial_settings"]
    merged_result.pop("rest_error", None)
    a.result = merged_result
    a.error = None
    # Clear `version_id` before the continuation snapshot runs so `mark_interrupted` knows
    # accurately whether the continuation snapshot was created before any crash.
    a.version_id = None
    a.snapshot = snapshot

    n = len(remaining_ids)
    title = f"Recaption remaining {_plural(n)}"
    job = BackgroundJob(
        job_type=JOB_TYPE,
        label=(body.label or f"Analyst: {title}")[:200],
        dataset_id=chat.dataset_id,
        total_items=n,
        config={
            "action_id": a.id,
            "chat_id": chat.id,
            "action": a.action,
            "scope_kind": a.scope_kind,
            "continue_recaption": True,
            "trial_ids": st["trial_ids"],
            "model_value": st["model_value"],
            "detail": st["detail"],
            "snapshot": snapshot,
        },
    )
    db.add(job)
    await db.flush()
    a.job_id = job.id
    await db.commit()
    await job_queue.enqueue(job, _job_continue_recaption(a.id, title, snapshot=snapshot))
    return a


def _job_continue_recaption(action_id: int, title: str, *, snapshot: bool = True):
    async def _run(job_id: str) -> None:
        try:
            outcome = await _attempt_continue_recaption(action_id, title, job_id, snapshot)
        except (HTTPException, _Refused) as e:
            message = str(e.detail) if isinstance(e, HTTPException) else str(e)
            await _revert_continue_recaption(action_id, job_id, message)
            raise RuntimeError(message) from e
        except _Stopped as e:
            await _revert_continue_recaption(action_id, job_id, str(e))
            raise asyncio.CancelledError() from e
        except BaseException as e:
            stopped = CONTINUE_STOPPED_MSG if snapshot else CONTINUE_STOPPED_NO_SNAPSHOT_MSG
            message = stopped if isinstance(e, asyncio.CancelledError) else (str(e) or type(e).__name__)
            await asyncio.shield(_revert_continue_recaption(action_id, job_id, message))
            raise
        if outcome is None:
            return
        if outcome.status == "failed":
            msg = outcome.error or "The remaining captions could not start."
            await _revert_continue_recaption(action_id, job_id, msg)
            raise RuntimeError(msg)
        await _end(action_id, job_id, outcome.status, result=outcome.result, error=outcome.error)

    return _run


async def _attempt_continue_recaption(
    action_id: int, title: str, job_id: str, snapshot: bool,
) -> Outcome | None:
    """Run the continuation `analyst_action` job: optional snapshot inside `busy`, then
    verify pinned scope/providers and queue `start_caption_job` on `remaining_ids` using
    the trial's stored settings."""
    from backend.database import AsyncSessionLocal
    from backend.routers.captioning import CaptionJobRequest, start_caption_job
    from backend.services import caption_setup, version_service

    async with AsyncSessionLocal() as s:
        a = await s.get(ChatAction, action_id)
        if a is None or a.status != "running" or a.job_id != job_id:
            return None
        msg = await s.get(ChatMessage, a.message_id)
        chat = await s.get(Chat, msg.chat_id) if msg is not None else None
        if chat is None:
            return None
        dataset_id = chat.dataset_id
        prev_result = dict(a.result or {})
        job = await s.get(BackgroundJob, job_id)
        config = (job.config or {}) if job is not None else {}
        confirmed = dict(config.get("detail") or {})
        trial_ids = [str(i) for i in (config.get("trial_ids") or prev_result.get("trial_ids") or []) if i]
        model_value = str(config.get("model_value") or prev_result.get("model_value") or "")
        action = ACTIONS["recaption"]

        trial_job_id = prev_result.get("caption_job_id")
        trial_job = (
            await s.get(BackgroundJob, trial_job_id)
            if isinstance(trial_job_id, str) and trial_job_id else None
        )
        since = recaption_actions.parse_trial_started_at(prev_result.get("trial_started_at"))
        if since is None and trial_job is not None:
            since = recaption_actions.parse_trial_started_at(trial_job.created_at)

        if snapshot and await _versioning_mode(s) == "off":
            raise _Refused("Versioning was turned off before the remaining captions ran. Nothing else was captioned. "
                           "Turn it back on and try again.")
        f = await _resolve(s, chat, a)
        if f is None:
            return Outcome("failed", error="The scope is gone by the time the remaining run started. "
                                           "Nothing else was captioned.")
        if await _in_flight(s, dataset_id, a, handed_on_only=True):
            raise _Refused("An earlier recaption action still has a job running on these images. "
                           "Nothing else was captioned.")
        _raise_if_stopped(job_id, snapshot=False, early_msg=CONTINUE_STOPPED_EARLY_MSG)
        async with busy(dataset_id, "analyst action"):
            if not snapshot:
                alive = await s.execute(
                    update(ChatAction).where(*_is_this_jobs(action_id, job_id)).values(updated_at=utcnow())
                    .execution_options(synchronize_session=False)
                )
                await s.commit()
                if alive.rowcount != 1:
                    return None
                all_ids = await action.ids(s, dataset_id, f)
            else:
                try:
                    version = await version_service.create_snapshot(
                        s, dataset_id, name=None,
                        description=f"Taken by the analyst before: {title}.",
                        job_id=job_id, source="analyst_action", require_complete=True,
                    )
                except version_service.SnapshotIncomplete as e:
                    raise _Refused(f"The snapshot could not save every file ({e}). Nothing else was captioned.") from e
                stored = await s.execute(
                    update(ChatAction).where(*_is_this_jobs(action_id, job_id)).values(version_id=version.id)
                    .execution_options(synchronize_session=False)
                )
                await s.commit()
                if stored.rowcount != 1:
                    return None
                a.version_id = version.id
                all_ids = await action.ids(s, dataset_id, f)
            done_trial_ids = set(await recaption_actions.trial_succeeded_ids(s, dataset_id, trial_ids, since))
            remaining_ids = [i for i in all_ids if i not in done_trial_ids]

        _raise_if_stopped(job_id, snapshot=snapshot, early_msg=CONTINUE_STOPPED_EARLY_MSG)
        if not remaining_ids:
            return Outcome("failed", error="No remaining images were left to recaption. Nothing else was captioned.")
        if confirmed.get("scope_key") not in (None, _ids_key(remaining_ids)):
            raise _Refused("The remaining images changed between confirming and the job running. "
                           "Nothing else was captioned; try again.")
        if len(remaining_ids) > _cap():
            raise _Refused(f"{len(remaining_ids)} images is more than one action can take ({_cap()}). "
                           "Nothing else was captioned.")

        prompt_options = await recaption_actions.prompt_model_options(s, None, pinned_model=model_value)
        options = {o.value: o for o in prompt_options}
        prompt = recaption_actions.prompt_of(f)
        exp_style = recaption_actions.explicit_style_of(f)
        trial_settings = await _resolve_trial_settings(s, prev_result, trial_job, model_value, prompt, exp_style)
        if (
            trial_settings != confirmed.get("trial_settings")
            or caption_setup.providers_key(prompt_options) != confirmed.get("providers_key")
            or prompt != confirmed.get("prompt")
            or trial_settings["style"] != confirmed.get("style")
        ):
            return Outcome("failed", error="A provider's settings changed after you pressed Run the rest. "
                                           "Nothing else was captioned; review the card and try again.")
        if not model_value or model_value not in options:
            return Outcome("failed", error="The model picked for the trial is no longer offered. "
                                           "Nothing else was captioned; try again.")

        fields = recaption_actions.request_fields_from_trial(trial_settings, model_value, prompt)
        body = CaptionJobRequest(
            dataset_id=dataset_id,
            image_ids=remaining_ids,
            label=f"Recaption rest ({_plural(len(remaining_ids))})",
            **fields,
        )
        res = await start_caption_job(
            s, body, label_prefix="Analyst: ", extra_config={"analyst_action_id": action_id}
        )
        if res.get("job_id") is None:
            return Outcome("failed", error="None of the remaining images was left to recaption.")
        done_result = {
            **prev_result,
            "rest_job_id": res["job_id"],
            "rest_images": len(remaining_ids),
            "remaining_count": 0,
        }
        done_result.pop("rest_error", None)
        return Outcome("done", result=done_result)


# --- Plan-and-Run helpers (M13 Phase 4, Decision 27) -----------------------------------

PLAN_TIER1_ACTIONS: frozenset[str] = frozenset({
    "add_label",
    "remove_label",
    "move_to_folder",
    "replace_text",
    "add_trigger_word",
    "remove_trigger_word",
    "merge_tags",
    "set_threshold",
})


async def start_plan_score_job(
    db: AsyncSession,
    dataset_id: str,
    *,
    checks: list[str],
    aesthetic_model: str = "laion",
    only_unscored: bool = True,
    image_ids: list[str] | None = None,
    extra_config: dict | None = None,
    label_prefix: str = "Plan: ",
) -> dict:
    """Queue a quality scoring job on behalf of an `AnalystPlan` `ensure_scores` step.

    Lives here so `analyst_plan_service.py` stays free of `backend.routers` imports
    (`test_router_import_guard.py`). Never passes `image_ids=[]` (which widens to the
    whole dataset in `start_score_job`).
    """
    from backend.routers.quality import ScoreRequest, start_score_job

    if image_ids is not None and len(image_ids) == 0:
        return {"job_id": None, "message": "Nothing left to score"}
    body = ScoreRequest(
        dataset_id=dataset_id,
        image_ids=image_ids if image_ids else None,
        only_unscored=only_unscored,
        run_technical="technical" in checks,
        run_aesthetic="aesthetic" in checks,
        aesthetic_model=aesthetic_model,
        run_watermark="watermark" in checks,
        run_nsfw="nsfw" in checks,
        run_embeddings="embeddings" in checks,
        run_dino="dino" in checks,
    )
    return await start_score_job(
        db,
        body,
        label_prefix=label_prefix,
        extra_config=extra_config,
    )


async def execute_plan_tier1_action(
    db: AsyncSession,
    chat: Chat,
    message_id: int,
    *,
    action_name: str,
    scope_kind: str,
    filter_number: int | None = None,
    arg: str | None = None,
    arg2: str | None = None,
    pre_plan_version_id: str | None = None,
) -> ChatAction:
    """Execute one opt-in Tier 1 inline undoable action on behalf of an approved
    `AnalystPlan` step (Decision 27).

    Creates a real `ChatAction` row linked to `message_id`, runs it through the exact
    same `_run_inline` + `ChatActionChange` path as interactive confirmation so standard
    per-step chat Undo works identically, and returns the committed `ChatAction` row.
    """
    if action_name not in PLAN_TIER1_ACTIONS:
        raise HTTPException(
            409,
            f"Action {action_name!r} is not an allowed Tier 1 plan action.",
        )
    action = ACTIONS.get(action_name)
    if action is None or not action.inline or action.undo is None:
        raise HTTPException(409, f"Action {action_name!r} is not available for inline plan execution.")

    # Clean arguments using the action's own cleaner before building the Scope.
    cleaned_arg = arg
    cleaned_arg2 = arg2
    if action_name == "set_threshold":
        setting_key, _val, formatted_val = _parse_threshold_spec(arg or "", str(arg2 if arg2 is not None else ""))
        if setting_key is None:
            raise HTTPException(400, f"Invalid threshold setting: {formatted_val}")
        cleaned_arg, cleaned_arg2 = setting_key, formatted_val
        scope_kind = "threshold"
    elif action.clean_args is not None:
        cleaned_pair = await action.clean_args(db, arg or "", arg2)
        if cleaned_pair is None:
            raise HTTPException(400, f"Invalid arguments for {action_name}.")
        cleaned_arg, cleaned_arg2 = cleaned_pair
    elif action.clean_arg is not None:
        cleaned_one = await action.clean_arg(db, arg or "")
        if cleaned_one is None:
            raise HTTPException(400, f"Invalid argument for {action_name}.")
        cleaned_arg = cleaned_one

    if scope_kind not in action.scopes:
        raise HTTPException(400, f"{action_name} does not support scope {scope_kind!r}.")

    numbers = [filter_number] if scope_kind == "filter" and filter_number is not None else []
    scope = await _scope_from(
        db,
        chat.id,
        chat.dataset_id,
        scope_kind,
        None,
        numbers,
        cleaned_arg,
        {},
        cleaned_arg2,
    )
    if scope is None:
        raise HTTPException(409, f"Could not resolve scope for {action_name}.")

    n = await action.count(db, chat.dataset_id, scope)
    if scope.kind != "threshold" and n > _cap():
        raise HTTPException(409, f"{n} images is more than one action can take ({_cap()}).")
    if scope.kind != "threshold" and n == 0:
        raise HTTPException(409, f"No images matched for {action_name}.")
    own_refusals = await action.refusals_for(db, chat.dataset_id, scope)
    if own_refusals:
        raise HTTPException(409, own_refusals[0])

    choices = await action.choices_for(db, chat.dataset_id, scope)
    if choices:
        raise HTTPException(409, f"{action_name} requires interactive choices and cannot auto-run in a plan.")

    detail = await action.detail_for(db, chat.dataset_id, scope)
    next_seq = int(await db.scalar(
        select(func.coalesce(func.max(ChatAction.seq), -1)).where(ChatAction.message_id == message_id)
    )) + 1

    action_row = ChatAction(
        message_id=message_id,
        seq=next_seq,
        action=action_name,
        scope_kind=scope.kind,
        finding_id=None,
        scope_refs=scope.refs,
        arg=cleaned_arg,
        arg2=cleaned_arg2,
        count_at_proposal=n,
        status="running",
        snapshot=bool(pre_plan_version_id),
        version_id=pre_plan_version_id,
    )
    db.add(action_row)
    await db.flush()
    return await _run_inline(db, chat, action_row, action, scope, {}, detail)
