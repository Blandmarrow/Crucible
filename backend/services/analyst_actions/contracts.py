"""Shared contracts, constants, dataclasses, scope helpers, and facade-lookup helper
for `backend/services/analyst_actions/` (Layer 0 leaf; zero intra-package imports).

Analyst actions (M12 phase 4): the `crucible-actions` block at the end of a reply,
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

import hashlib
import logging
import re
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import ChatAction, ChatActionChange, Image
from backend.schemas.chat import ChoiceOut
from backend.schemas.health import Finding

logger = logging.getLogger("backend.services.analyst_actions")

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


def _facade_attr(name: str, default: Any) -> Any:
    """Read an attribute from the `backend.services.analyst_actions` facade when loaded so
    tests monkeypatching `analyst_actions.<attr>` intercept calls from submodules."""
    pkg = sys.modules.get("backend.services.analyst_actions")
    return getattr(pkg, name, default) if pkg is not None else default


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
        return await (self.scope_count or _facade_attr("_filter_count", _filter_count))(db, dataset_id, self._x(s))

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
