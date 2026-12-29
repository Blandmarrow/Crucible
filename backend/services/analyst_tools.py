"""The analyst's read-only tools (M12 phase 3c).

A model that passed the tool-call probe (`services/tool_probe.py`) can look things up
during a reply: a finding in detail, captions behind a finding or a filter, how many
images a filter selects, one image in full, tag counts, image counts by source and
license, the snapshots, and what changed since one. Each tool is a `Tool` in `TOOLS`:

- **A hand-written JSON schema** for its arguments, plain types only (no `anyOf`, no
  `null`), since servers differ in how much JSON Schema they accept; and a pydantic model
  (`extra="forbid"`, bounded numbers) that validates what the model sent.
  `test_analyst_tools.py` checks the two name the same fields.
- **The categories it needs.** A tool is offered only while every one is on
  (`tool_specs`), and its result goes through `analyst_context.render_tool_result`, the
  tools' privacy filter, all the same. Two layers: not offered, and filtered anyway. A
  `vision` tool (`view_images`, batch F3) also needs every image gate open.
- **A handler** returning `ContextItem`s or an error, never a string and never an
  exception for a bad argument. It reads the dataset and writes nothing but numbers.

`run_tool` is the one entry point: it finds the tool, checks it is offered, parses and
validates the arguments, runs the handler and renders the result. Whatever goes wrong,
the model gets a short error it can act on. **The one thing a tool writes is the chat's
numbering** (`analyst_refs`): an image or a filter a result shows gets a number the model
cites, `[[image:N]]` or `[[filter:N]]`. The loop that calls it is phase 3d. See
docs/dev/analyst/tools.md and docs/dev/analyst/refs.md.
"""
import difflib
import json
import logging
import random
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, ValidationInfo, model_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import licenses
from backend.models import Dataset, Image
from backend.models.versioning import DatasetBranch, DatasetVersion
from backend.schemas.health import MAX_SCORE_FILTERS, SCORE_FIELDS, FilterSpec
from backend.services import analyst_refs, health_service, version_service
from backend.services.analyst_breakdown import VIEWS as _VIEWS
from backend.services.analyst_images import VIEW_PER_CALL, VIEW_PER_REPLY
from backend.services.analyst_context import (
    TOOL_LOOP_LIMIT_MAX,
    TOOL_RESULT_MAX_CHARS,
    ContextItem,
    ImageItem,
    ToolRender,
    base_name,
    finding_line,
    format_tool_item,
    render_tool_result,
    summary_changes,
    summary_of,
    tool_result_budget,
)
from backend.services.dataset_service import _stats_scan, get_dataset_stats
from backend.services.image_filters import _ALLOWED_SORT_FIELDS
from backend.utils import ALLOWED_FLAG_KEYS, CAPTION_MATCH_VALUES, _subfolder_parts

logger = logging.getLogger(__name__)

SAMPLE_MAX = 20
LIST_IMAGES_DEFAULT = 50
LIST_IMAGES_MAX = 200
LIST_OFFSET_MAX = 1_000_000
SNAPSHOTS_MAX = 20
TAGS_MAX = 100
SOURCES_MAX = 50
DIFF_EXAMPLES = 5

# Plan drafting (`propose_plan` + `get_guide("plan")`) is enabled by default now that
# M13 Phase 4 PR 3 ships the Plan Card UI; tests can still monkeypatch it False.
PLAN_DRAFTING_ENABLED = True

# Shared sort allowlist for `view_images` and `list_images` (Decision 25 Step 14):
# reuses `image_filters._ALLOWED_SORT_FIELDS` verbatim plus `video_order`.
ANALYST_SORT_FIELDS: tuple[str, ...] = tuple(sorted(_ALLOWED_SORT_FIELDS | {"video_order"}))
_ASC_DEFAULT_SORT_FIELDS = frozenset({
    "video_order",
    "source_timestamp_ms",
    "source_shot_index",
    "filename",
    "sort_order",
    "caption_match_logodds",
})


def _default_sort_order(sort_by: str) -> str:
    return "asc" if sort_by in _ASC_DEFAULT_SORT_FIELDS else "desc"


def _effective_sort_order(sort_by: str, sort_order: str | None) -> str:
    # Custom drag-and-drop `sort_order` is ascending by definition (`_apply_image_ordering`).
    if sort_by == "sort_order":
        return "asc"
    return sort_order or _default_sort_order(sort_by)


def _sort_privacy_refusal(sort_by: str | None, privacy: dict) -> str | None:
    """Sorting by `filename` reveals alphabetical order of hidden file names (Step 14 safeguard)."""
    if sort_by == "filename" and not privacy.get("file_names"):
        return (
            "Sorting by filename needs file names, which this chat does not share. "
            "Choose another sort_by."
        )
    return None


@dataclass(frozen=True)
class Outcome:
    items: list[ContextItem]
    error: str | None = None
    staged_plan: dict | None = None


def _fail(message: str) -> Outcome:
    return Outcome(items=[], error=message)


@dataclass(frozen=True)
class ToolCtx:
    """What a handler knows besides its arguments: the chat's privacy, which is for what a
    tool may *query* by (its output goes through the filter whatever the handler does),
    and the chat, whose numbers a tool gives images and filters (`analyst_refs`).
    `images_left` is how many more images this reply may be shown (`max_images_per_reply`,
    or less when the model's context window is tight); only `view_images` reads it.
    `max_chars` is the character cap `render_tool_result` will apply (read by `list_images`
    so cap-aware offset paging never skips truncated rows).
    `in_wakeup` is True during an automated plan wakeup turn (used by `propose_plan` to
    refuse drafting a new plan without changing the offered tool list)."""
    privacy: dict
    chat_id: str
    images_left: int = 0
    images_window_capped: bool = False
    max_images_per_reply: int = VIEW_PER_REPLY
    max_chars: int | None = None
    in_wakeup: bool = False


# (db, dataset, validated args, the call's context).
Handler = Callable[[AsyncSession, Dataset, BaseModel, ToolCtx], Awaitable[Outcome]]


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: dict
    args: type[BaseModel]
    needs: frozenset[str]
    handler: Handler
    # Shows images (batch F3): offered only while every image gate is open as well.
    vision: bool = False
    # Offered only when the dataset defines at least one attribute axis (M13 Phase 3).
    requires_attributes: bool = False

    def spec(self) -> dict:
        return {"type": "function", "function": {
            "name": self.name, "description": self.description, "parameters": self.parameters}}


def _object(properties: dict, required: tuple[str, ...] = ()) -> dict:
    return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- list_snapshots ----------------------------------------------------------------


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


# --- get_finding -------------------------------------------------------------------


def finding_key(raw: str) -> str:
    """A finding id as a model may write it: the bare id, or as the reply cites it,
    `finding:low_resolution` or `[[finding:low_resolution]]`. Qwen 4 wrote the prefix in
    batch F's trials, and the call failed on it."""
    key = raw.strip()
    if key.startswith("[[") and key.endswith("]]"):
        key = key[2:-2].strip()
    return key.removeprefix("finding:").strip()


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


# --- sample_captions ---------------------------------------------------------------


_BIG = 100_000
_MAX_FILE_BYTES = 10**12
LABELS_MAX = 20
IMAGE_NUMBER_MAX = 1_000_000


def _normalize_license_entry(raw: str) -> str:
    """Normalize a license string the model wrote: canonical vocabulary id when it matches
    (case/alias-insensitively), else the stripped string as given."""
    s = raw.strip()
    norm = licenses.normalize_license(s)
    return norm if norm else s


def _has_custom_license(raw_filter: str | None) -> bool:
    if not raw_filter:
        return False
    try:
        items = json.loads(raw_filter)
    except (TypeError, ValueError):
        return True
    return any(isinstance(x, str) and (licenses.normalize_license(x) or x) not in licenses.LICENSE_IDS for x in items)


class ScoreBound(_Args):
    """One score-column bound in `ToolFilter.scores`, turned into `FilterSpec.score_filters`."""
    field: Literal[SCORE_FIELDS]  # type: ignore[valid-type]
    min: float | None = Field(default=None, ge=-_BIG, le=_BIG, allow_inf_nan=False)
    max: float | None = Field(default=None, ge=-_BIG, le=_BIG, allow_inf_nan=False)

    @model_validator(mode="after")
    def _check_bounds(self):
        if self.min is None and self.max is None:
            raise ValueError("give at least min or max for each score entry")
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError("min cannot be greater than max")
        return self


_ATTR_OPS = ("in", "all", "not_in", "missing", "present")


class AttrClause(_Args):
    """One compact attribute filter clause in `ToolFilter.attributes`."""
    axis: str = Field(min_length=1, max_length=64)
    op: Literal[_ATTR_OPS] = "in"  # type: ignore[valid-type]
    values: list[Annotated[str, Field(min_length=1, max_length=64)]] = Field(
        default_factory=list, max_length=64
    )

    @model_validator(mode="after")
    def _check_clause(self):
        self.axis = self.axis.strip().lower()
        if not self.axis:
            raise ValueError("axis must not be blank")
        self.values = [v.strip().lower() for v in self.values if v.strip()]
        if self.op in ("in", "all", "not_in") and not self.values:
            raise ValueError(f"op={self.op!r} requires at least one value in values")
        if self.op in ("missing", "present") and self.values:
            raise ValueError(f"op={self.op!r} does not take values")
        return self


class ToolFilter(FilterSpec):
    """A `FilterSpec` as a model may send it: flat, bounded numbers and capped strings, so
    a wild value is an error for the model, never an overflow in SQLite.

    Labels go by name (`labels`), a detection class as `detection_class`, licenses as
    `licenses`, multiple score bounds as `scores` (turned into `score_filters`), and
    active content groups by name (`content_group`) or a `[[filter:N]]` number from
    `breakdown(by="content")` (`content_group_filter`), with optional `content_typical`
    (`"most"` / `"least"`); `resolve_filter` turns them into `label_filter`,
    `detection_label_exact`, `license_filter`, `score_filters`, and `content_group` IDs.
    UUID-keyed filters (`source_video_id`, `look_for_run`) stay off `ToolFilter` — models
    use `[[filter:N]]` (and `count_images(filter_number=..., filter=...)` to narrow them)."""
    search: str | None = Field(default=None, min_length=1, max_length=200)
    # 500, the gallery link's own cap (`filterLink.ts`), so every stored filter opens.
    subfolder: str | None = Field(default=None, max_length=500)
    labels: list[Annotated[str, Field(min_length=1, max_length=64)]] | None = Field(
        default=None, min_length=1, max_length=LABELS_MAX)
    detection_class: str | None = Field(default=None, min_length=1, max_length=256)
    licenses: list[Annotated[str, Field(min_length=1, max_length=120)]] | None = Field(
        default=None, min_length=1, max_length=LABELS_MAX)
    content_group: str | None = Field(default=None, min_length=1, max_length=120)
    content_group_filter: int | None = Field(default=None, ge=1, le=IMAGE_NUMBER_MAX)
    content_typical: Literal["most", "least"] | None = None
    caption_tokens_min: int | None = Field(default=None, ge=0, le=_BIG)
    caption_tokens_max: int | None = Field(default=None, ge=1, le=_BIG)
    caption_words_min: int | None = Field(default=None, ge=0, le=_BIG)
    caption_words_max: int | None = Field(default=None, ge=1, le=_BIG)
    short_side_max: int | None = Field(default=None, ge=1, le=_BIG)
    file_size_min: int | None = Field(default=None, ge=0, le=_MAX_FILE_BYTES)
    file_size_max: int | None = Field(default=None, ge=0, le=_MAX_FILE_BYTES)
    mp_min: float | None = Field(default=None, ge=0, le=10_000, allow_inf_nan=False)
    mp_max: float | None = Field(default=None, ge=0, le=10_000, allow_inf_nan=False)
    ar_min: float | None = Field(default=None, gt=0, le=1_000, allow_inf_nan=False)
    ar_max: float | None = Field(default=None, gt=0, le=1_000, allow_inf_nan=False)
    format_filter: str | None = Field(default=None, min_length=1, max_length=16)
    quality_flag: str | None = Field(default=None, min_length=1, max_length=64)
    score_field: str | None = Field(default=None, min_length=1, max_length=64)
    min_score: float | None = Field(default=None, ge=-_BIG, le=_BIG, allow_inf_nan=False)
    max_score: float | None = Field(default=None, ge=-_BIG, le=_BIG, allow_inf_nan=False)
    max_score_lt: float | None = Field(default=None, ge=-_BIG, le=_BIG, allow_inf_nan=False)
    scores: list[ScoreBound] | None = Field(default=None, min_length=1, max_length=MAX_SCORE_FILTERS)
    detection_label: str | None = Field(default=None, min_length=1, max_length=256)
    detection_score_min: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    detection_score_max: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    mask_coverage_min: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    mask_coverage_max: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    detection_count_min: int | None = Field(default=None, ge=0, le=10_000)
    detection_count_max: int | None = Field(default=None, ge=0, le=10_000)
    attributes: list[AttrClause] | None = Field(default=None, min_length=1, max_length=20)

    @model_validator(mode="before")
    @classmethod
    def _reject_disallowed_keys(cls, data):
        if isinstance(data, dict):
            if data.get("look_for_run") is not None or data.get("look_for_answer") is not None:
                raise ValueError("a look-for run's images are named by their filter number")
            if data.get("image_set") is not None or data.get("image_set_part") is not None:
                raise ValueError("an image set is named by its filter number")
            if data.get("attr_filter") is not None:
                raise ValueError("use attributes (a list of {axis, op, values}) instead of attr_filter")
        return data

    @model_validator(mode="after")
    def _check_spec(self):
        if self.content_group is not None and not self.content_group.strip():
            raise ValueError("content_group cannot be blank")
        if self.content_group is not None and self.content_group_filter is not None:
            raise ValueError("give content_group or content_group_filter, not both")
        if self.content_typical is not None and not (self.content_group or self.content_group_filter):
            raise ValueError("content_typical requires content_group or content_group_filter")
        return self

    @model_validator(mode="after")
    def _score_rules(self):
        # The filter builder acts on `score_is_null` only when true, and then ignores
        # min/max bounds; refused here so count, gallery and `describe_filter` agree.
        if self.score_is_null is False:
            raise ValueError("score_is_null takes only true; leave it out for scored and unscored images alike")
        if self.score_is_null and (self.min_score is not None or self.max_score is not None
                                   or self.max_score_lt is not None):
            raise ValueError("give score_is_null or score bounds, not both")
        if self.detection_score_null is False:
            raise ValueError("detection_score_null takes only true")
        if self.detection_score_null and (self.detection_score_min is not None
                                          or self.detection_score_max is not None):
            raise ValueError("give detection_score_null or detection score bounds, not both")
        if self.label_missing is True and self.labels is not None:
            raise ValueError("label_missing=true cannot be combined with labels")
        if self.label_match is not None and self.labels is None:
            raise ValueError("label_match requires labels")
        if self.format_filter is not None and not self.format_filter.strip():
            raise ValueError("format_filter cannot be blank")
        if self.licenses is not None:
            if any(not licenses.normalize_license(x) for x in self.licenses):
                raise ValueError("licenses must contain non-empty valid license values")
        if self.label_filter is not None or self.detection_label_exact is not None:
            raise ValueError("name labels with labels and a detection class with detection_class")
        if self.license_filter is not None:
            raise ValueError("name licenses with licenses")
        if self.score_filters is not None:
            raise ValueError(
                "use scores (a list of {field, min, max}) or score_field with "
                "min_score/max_score/max_score_lt instead of score_filters"
            )
        if self.score_is_null and self.scores is not None:
            null_field = self.score_field or "aesthetic_score"
            if any(entry.field == null_field for entry in self.scores):
                raise ValueError(f"cannot combine score_is_null with a score bound on {null_field}")
        if self.source_video_id is not None:
            raise ValueError("source_video_id is not accepted directly; use a filter number")
        # A run's answers are named by the filter number the chat gives them, never by
        # the run's id (batch G).
        if self.look_for_run is not None or self.look_for_answer is not None:
            raise ValueError("a look-for run's images are named by their filter number")
        if self.image_set is not None or self.image_set_part is not None:
            raise ValueError("an image set is named by its filter number")
        if self.attr_filter is not None:
            raise ValueError("use attributes (a list of {axis, op, values}) instead of attr_filter")
        return self


PAGES_MAX = 1_000


class SampleCaptionsArgs(_Args):
    finding_id: str | None = Field(default=None, min_length=1, max_length=64)
    filter_number: int | None = Field(default=None, ge=1, le=IMAGE_NUMBER_MAX)
    limit: int = Field(default=SAMPLE_MAX, ge=1, le=SAMPLE_MAX)
    page: int = Field(default=1, ge=1, le=PAGES_MAX)

    @model_validator(mode="after")
    def _one_scope(self):
        if self.finding_id is not None and self.filter_number is not None:
            raise ValueError("give at most one of finding_id or filter_number")
        return self


_GROUP_NUM_RE = re.compile(r"^group\s+(\d+)$", re.IGNORECASE)
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)


def _is_constant_content_group(name: str) -> bool:
    folded = name.strip().casefold()
    return folded == "other / unmatched" or bool(_GROUP_NUM_RE.fullmatch(folded))


def _group_privacy_category(kind: str, category: str | None, name: str | None) -> str:
    if kind == "other" or not name:
        return "numbers"
    if kind == "custom":
        return "identity"
    return "tags" if category == "Tags" else "captions"


def _filter_refusal(spec: ToolFilter | None, privacy: dict) -> str | None:
    """Why a filter the model sent may not run under this privacy, or None. A filter can
    find text one guess at a time from its match count, so it may only match on what the
    chat shares."""
    if spec is None:
        return None
    # `search` matches captions and file names both, so it needs both shared: a count of
    # matches would otherwise spell out either one. `count_images` needs only numbers.
    if spec.search is not None and not (privacy.get("file_names") and privacy.get("captions")):
        return ("search matches captions and file names, and this chat does not share both. "
                "Use the other filters.")
    # A subfolder is part of a file's path; label and class names are tags.
    if spec.subfolder is not None and not privacy.get("file_names"):
        return "subfolder needs file names, which this chat does not share. Use the other filters."
    if (spec.labels is not None or spec.detection_class is not None or spec.detection_label is not None) \
            and not privacy.get("tags"):
        return ("labels, detection_class and detection_label need tags, which this chat does not share. "
                "Use the other filters.")
    if spec.licenses is not None and not privacy.get("sources"):
        if any(_normalize_license_entry(x) not in licenses.LICENSE_IDS for x in spec.licenses):
            return "custom licenses need sources, which this chat does not share. Use vocabulary license ids or other filters."
    if spec.content_group is not None and not _is_constant_content_group(spec.content_group):
        if not (privacy.get("identity") or privacy.get("tags") or privacy.get("captions")):
            return ("Filtering by a content group name needs Identity (for custom groups) or Tags/Captions "
                    "(for auto groups). Use content_group_filter with a [[filter:N]] number from "
                    "breakdown(by='content'), 'Group N', or 'Other / Unmatched' instead.")
    if spec.attributes is not None and not privacy.get("identity"):
        return "attributes need identity, which this chat does not share. Use the other filters."
    return None


async def _stored_refusal(
    db: AsyncSession, dataset_id: str, stored: dict, privacy: dict,
) -> str | None:
    """Why a filter the chat numbered earlier may not run under this privacy, or None:
    `_filter_refusal`'s rules on the stored spec, whose labels are ids by now, plus the
    stored privacy categories of any fixed `image_set` (Decision 25 Step 6). The chat's
    privacy may have narrowed since `count_images` or `search_visual` numbered it, and
    re-running it would send a match count and images chosen by text the chat no longer
    shares (the F3 review)."""
    if stored.get("search") is not None and not (privacy.get("file_names") and privacy.get("captions")):
        return ("That filter searches captions and file names, and this chat no longer shares both. "
                "Count a filter without search, and use its number.")
    if (stored.get("subfolder") is not None or stored.get("source_video_id")) and not privacy.get("file_names"):
        return ("That filter picks a subfolder or source video, which needs file names, and this chat "
                "does not share them. Count a filter without them, and use its number.")
    if (stored.get("label_filter") is not None or stored.get("detection_label_exact") is not None
            or stored.get("detection_label") is not None) and not privacy.get("tags"):
        return ("That filter picks labels or a detection class, which need tags, and this chat does not "
                "share them. Count a filter without them, and use its number.")
    if _has_custom_license(stored.get("license_filter")) and not privacy.get("sources"):
        return ("That filter picks a custom license, which needs sources, and this chat does not share them. "
                "Count a filter without it, and use its number.")
    if stored.get("attr_filter") is not None and not privacy.get("identity"):
        return ("That filter picks dataset attributes, which need identity, and this chat does not share them. "
                "Count a filter without them, and use its number.")
    if stored.get("image_set"):
        from backend.services import image_set_service

        set_row = await image_set_service.get_set(db, dataset_id, str(stored["image_set"]))
        if set_row is not None:
            blocked = [c for c in (set_row.privacy_categories or []) if c and not privacy.get(c)]
            if blocked:
                cats_text = ", ".join(blocked)
                return (
                    f"That image set was built using {cats_text}, which this chat no longer shares. "
                    "Build a new filter without them."
                )
    return None


async def _load_stored_filter(
    db: AsyncSession,
    dataset_id: str,
    chat_id: str,
    filter_number: int,
    privacy: dict,
) -> tuple[dict | None, Outcome | None]:
    """Resolve `[[filter:N]]` for a tool call, enforcing current chat privacy first and
    then verifying that any referenced content group, look-for run, source video, or
    image set still exists in `dataset_id`."""
    stored = await analyst_refs.resolve_filter(db, chat_id, filter_number)
    if stored is None:
        return None, _fail(
            f"This chat has no filter {filter_number}. "
            "Use a [[filter:N]] number from this chat."
        )
    refusal = await _stored_refusal(db, dataset_id, stored, privacy)
    if refusal:
        return None, _fail(refusal)
    missing = await analyst_refs.missing_filter_target(db, dataset_id, stored)
    if missing == "content_group":
        return None, _fail(
            f"[[filter:{filter_number}]] refers to a content group that was replaced by a regroup; "
            "call breakdown(by='content') to get current filter numbers."
        )
    if missing == "look_for_run":
        return None, _fail(
            f"[[filter:{filter_number}]] refers to a look-for run that is no longer in this dataset; "
            "call breakdown(by='look_for') to see current look-for runs."
        )
    if missing == "source_video_id":
        return None, _fail(
            f"[[filter:{filter_number}]] refers to a video that is no longer in this dataset; "
            "call breakdown(by='video_frames') to see current videos."
        )
    if missing == "image_set":
        return None, _fail(
            f"[[filter:{filter_number}]] refers to an image set that is no longer available."
        )
    return stored, None


async def resolve_filter(
    db: AsyncSession,
    spec: ToolFilter | None,
    *,
    dataset_id: str | None = None,
    chat_id: str | None = None,
    privacy: dict | None = None,
) -> tuple[FilterSpec | None, Outcome | None]:
    """The model's filter as a `FilterSpec` the filter builder takes: label names to ids,
    the detection class to `detection_label_exact`, licenses to canonical `license_filter`,
    content-group name or `content_group_filter` to active `content_group` id, format
    normalized, and the subfolder normalized as stored folders are
    (`utils._subfolder_parts`). Returns (spec, None), or (None, the outcome to answer
    with instead). Call after `_filter_refusal`, so the categories an answer carries are
    ones the chat shares."""
    from backend.models import ContentGroup, ContentGrouping, Label

    if spec is None:
        return None, None
    values = spec.model_dump(
        exclude_none=True,
        exclude={"labels", "detection_class", "licenses", "content_group_filter", "scores", "attributes"},
    )
    if spec.subfolder is not None:
        parts = _subfolder_parts(spec.subfolder)
        if ".." in parts:
            return None, _fail("The filter was refused: subfolder must not contain '..'.")
        values["subfolder"] = "/".join(parts)
    if spec.format_filter is not None:
        fmt = spec.format_filter.strip().upper()
        if fmt == "JPG":
            fmt = "JPEG"
        values["format_filter"] = fmt
    if spec.labels is not None:
        # Matched in Python: SQLite's lower() folds ASCII only, so "Ödland" would never
        # match itself, and its unique index lets "Éclair" and "éclair" both exist; a
        # name that matches several labels keeps them all.
        vocabulary = (await db.execute(select(Label.id, Label.name).order_by(Label.name))).all()
        by_fold: dict[str, list[str]] = {}
        for label_id, name in vocabulary:
            by_fold.setdefault(name.casefold(), []).append(label_id)
        ids: set[str] = set()
        missing = []
        for wanted in spec.labels:
            hit = by_fold.get(wanted.strip().casefold())
            if hit:
                ids.update(hit)
            else:
                missing.append(wanted)
        if missing:
            names = [name for _id, name in vocabulary]
            near = sorted({m for miss in missing for m in difflib.get_close_matches(miss, names, n=3, cutoff=0.6)})
            items = [ContextItem("numbers", "No label is named " + ", ".join(repr(m) for m in missing) + (
                f". {len(names)} labels exist; breakdown(by=\"label\") lists those this dataset uses."
                if names else ". There are no labels yet."))]
            if near:
                items.append(ContextItem("numbers", "Close names, which a filter may use:", own=True))
                items += [ContextItem("tags", name) for name in near]
            return None, Outcome(items)
        values["label_filter"] = json.dumps(sorted(ids), separators=(",", ":"))
    if values.get("label_match") == "any":
        values.pop("label_match", None)
    if spec.detection_class is not None:
        values["detection_label_exact"] = spec.detection_class
    if spec.licenses is not None:
        cleaned = sorted({_normalize_license_entry(x) for x in spec.licenses if x.strip()})
        if not cleaned:
            return None, _fail("The filter was refused: licenses cannot be blank.")
        values["license_filter"] = json.dumps(cleaned, separators=(",", ":"))
    if spec.scores is not None:
        raw_scores = [entry.model_dump(exclude_none=True) for entry in spec.scores]
        canon_sf = analyst_refs.canonicalize_filter({"score_filters": json.dumps(raw_scores)})
        if "score_filters" in canon_sf:
            values["score_filters"] = canon_sf["score_filters"]
    if spec.content_group_filter is not None:
        if not chat_id:
            return None, _fail("Cannot resolve content_group_filter without a chat context.")
        stored = await analyst_refs.resolve_filter(db, chat_id, spec.content_group_filter)
        if stored is None:
            return None, _fail(
                f"This chat has no filter {spec.content_group_filter}. "
                "Use a [[filter:N]] number from breakdown(by='content')."
            )
        refusal = await _stored_refusal(db, dataset_id or "", stored, privacy or {})
        if refusal:
            return None, _fail(refusal)
        cg_id = stored.get("content_group")
        if not cg_id:
            return None, _fail(
                f"[[filter:{spec.content_group_filter}]] is not a content-group filter. "
                "Use a [[filter:N]] number from breakdown(by='content')."
            )
        extra_keys = set(stored) - {"content_group"}
        if extra_keys:
            return None, _fail(
                f"[[filter:{spec.content_group_filter}]] already combines other filters; pass a "
                "content-group [[filter:N]] from breakdown(by='content') and put the other filter "
                "fields directly in filter."
            )
        if dataset_id:
            if await analyst_refs.missing_filter_target(db, dataset_id, {"content_group": str(cg_id)}) is not None:
                return None, _fail(
                    f"[[filter:{spec.content_group_filter}]] refers to a content group that was "
                    "replaced by a regroup; call breakdown(by='content') to get current filter numbers."
                )
        values["content_group"] = str(cg_id)
    elif spec.content_group is not None:
        raw = spec.content_group.strip()
        if _UUID_RE.fullmatch(raw):
            return None, _fail(
                "Do not pass a raw content group ID; use the group's name, 'Other / Unmatched', "
                "'Group N', or content_group_filter with a [[filter:N]] number from breakdown(by='content')."
            )
        if not dataset_id:
            return None, _fail("Cannot resolve content_group without a dataset.")
        grouping = (await db.execute(
            select(ContentGrouping).where(ContentGrouping.dataset_id == dataset_id)
        )).scalar_one_or_none()
        if grouping is None:
            return None, _fail("This dataset has no active content grouping yet.")
        active_groups = list((await db.execute(
            select(ContentGroup)
            .where(ContentGroup.grouping_id == grouping.id)
            .order_by(ContentGroup.index)
        )).scalars().all())
        if not active_groups:
            return None, _fail("This dataset has no active content grouping yet.")
        priv = privacy or {}
        folded = raw.casefold()
        matched_group = None
        if folded == "other / unmatched":
            matched_group = next((g for g in active_groups if (g.kind or "auto") == "other"), None)
            if matched_group is None:
                return None, _fail("The active content grouping has no 'Other / Unmatched' group.")
        else:
            visible_matches = [
                g for g in active_groups
                if g.name
                and priv.get(_group_privacy_category(g.kind or "auto", g.category, g.name))
                and g.name.strip().casefold() == folded
            ]
            if len(visible_matches) > 1:
                return None, _fail(
                    f"More than one active content group is named {raw!r}; use 'Group N' or "
                    "content_group_filter with a [[filter:N]] number from breakdown(by='content')."
                )
            if len(visible_matches) == 1:
                matched_group = visible_matches[0]
            if matched_group is None:
                m = _GROUP_NUM_RE.fullmatch(folded)
                if m:
                    want_idx = int(m.group(1)) - 1
                    matched_group = next(
                        (g for g in active_groups if g.index == want_idx and (g.kind or "auto") != "other"),
                        None,
                    )
                    if matched_group is None:
                        return None, _fail(
                            f"No active content group matches {raw!r}. "
                            "Call breakdown(by='content') to see active groups."
                        )
        if matched_group is None:
            hidden_cats = sorted({
                _group_privacy_category(g.kind or "auto", g.category, g.name)
                for g in active_groups
                if g.name and not priv.get(_group_privacy_category(g.kind or "auto", g.category, g.name))
            })
            if hidden_cats:
                return None, _fail(
                    "Content group names are not shared in this chat ("
                    + ", ".join(hidden_cats)
                    + " is off). Use content_group_filter with a [[filter:N]] number from "
                    "breakdown(by='content'), 'Group N', or 'Other / Unmatched' instead."
                )
            named_groups = [
                (g.name, _group_privacy_category(g.kind or "auto", g.category, g.name))
                for g in active_groups if g.name
            ]
            names = list(dict.fromkeys(n for n, _ in named_groups))
            cat_by_name = {n: c for n, c in named_groups}
            near = difflib.get_close_matches(raw, names, n=3, cutoff=0.4)
            if not near:
                near = names[:8]
            items = [ContextItem(
                "numbers",
                f"No active content group is named {raw!r}. "
                'Call breakdown(by="content") to see active groups.',
            )]
            if near:
                items.append(ContextItem("numbers", "Active group names you may use:", own=True))
                items += [ContextItem(cat_by_name[n], n) for n in near]
            return None, Outcome(items)
        values["content_group"] = matched_group.id
    if spec.attributes is not None:
        from backend.models import AttributeAxis

        if not dataset_id:
            return None, _fail("Cannot resolve attributes without a dataset.")
        ds_axes = list((await db.execute(
            select(AttributeAxis).where(AttributeAxis.dataset_id == dataset_id)
        )).scalars().all())
        axes_by_key = {a.key: a for a in ds_axes}
        raw_clauses: list[dict] = []
        for cl in spec.attributes:
            ax = axes_by_key.get(cl.axis)
            if ax is None:
                return None, _fail(
                    f"No attribute axis is keyed {cl.axis!r} on this dataset. "
                    'Call breakdown(by="attributes") to see defined axes.'
                )
            allowed = {str(v.get("key") or "") for v in (ax.allowed_values or []) if isinstance(v, dict)}
            unknown = [v for v in cl.values if v not in allowed]
            if unknown:
                return None, _fail(
                    f"Unknown value(s) {', '.join(repr(v) for v in unknown)} for axis {cl.axis!r}. "
                    'Call breakdown(by="attributes") to see allowed values.'
                )
            entry: dict = {"axis": cl.axis, "op": cl.op}
            if cl.values:
                entry["values"] = cl.values
            raw_clauses.append(entry)
        canon_af = analyst_refs.canonicalize_filter({"attr_filter": json.dumps(raw_clauses)})
        if "attr_filter" in canon_af:
            values["attr_filter"] = canon_af["attr_filter"]
    return FilterSpec(**values), None


async def _filter_params(ds: Dataset, spec: FilterSpec | None):
    """(`ImageFilterParams`, the spec's set keys) or (None, an error). The filter builder
    lives in `services/image_filters.py`."""
    from backend.schemas.image import ImageFilterParams

    values = spec.model_dump(exclude_none=True) if spec is not None else {}
    try:
        return ImageFilterParams(dataset_id=ds.id, **values), values
    except ValidationError as exc:
        return None, "The filter was refused: " + _validation_message(exc)


def stratified_page(n: int, k: int, page: int, seed: str) -> tuple[list[int], int]:
    """(row numbers, 1-based, for `page`; how many pages there are) out of `n` rows in
    `k` equal strata by caption length. Each stratum is shuffled once by a generator
    seeded on `seed` and its stratum, and page p takes the p-th of each: pages never
    repeat a row, every page still spans short and long captions, and the same call
    gives the same rows. The last pages can be short, since strata differ by one."""
    out: list[int] = []
    pages = 0
    for i in range(k):
        lo, hi = (i * n) // k, ((i + 1) * n) // k
        pages = max(pages, hi - lo)
        if page <= hi - lo:
            order = list(range(lo + 1, hi + 1))
            random.Random(f"{seed}:{i}").shuffle(order)
            out.append(order[page - 1])
    return out, pages


async def _finding_spec(db: AsyncSession, ds: Dataset, finding_id: str) -> tuple[FilterSpec | None, str, Outcome | None]:
    """(a finding's image filter, its scope in words, None), or (None, "", the error to
    answer with)."""
    f = await health_service.find(db, ds.id, finding_key(finding_id))
    if f is None:
        return None, "", _fail(f"No finding has the id {finding_id!r}.")
    if f.filter_spec is None:
        return None, "", _fail(f"[[finding:{f.id}]] has no image filter: it is about the dataset as a whole, "
                               "not a set of images. Call get_finding for its detail.")
    return f.filter_spec, f"[[finding:{f.id}]]", None


@dataclass(frozen=True)
class _Page:
    total: int  # how many images match
    pages: int
    ids: list[str]  # the page's image ids, shortest caption first or rank-ordered
    order_note: str = "spread across caption lengths"
    unscored: int = 0


def _fmt_score(val: float) -> str:
    """Format a numeric score cleanly without scientific notation on large values
    (e.g. unbounded Laplacian variance `blur_score` >= 1,000)."""
    if val == 0:
        val = 0.0
    if abs(val) >= 100:
        return f"{val:.1f}".rstrip("0").rstrip(".")
    return f"{val:.3g}"


def _unscored_note(sort_by: str | None, unscored: int, total: int) -> str:
    if not sort_by or unscored <= 0:
        return ""
    if unscored == total:
        if total == 1:
            return f" 1 has no {sort_by}."
        return f" All {total} have no {sort_by}."
    verb = "has" if unscored == 1 else "have"
    return f" {unscored} {verb} no {sort_by} (sorted last)."


async def _sample_page(
    db: AsyncSession, ds: Dataset, spec: FilterSpec | None, scope: str, limit: int, page: int,
    *, sort_by: str | None = None, sort_order: str | None = None,
) -> "_Page | Outcome":
    """One page of images `spec` selects: ordered via `_apply_image_ordering` when
    `sort_by` is given, ordered by `content_group_rank` when `spec` carries `content_group`
    (most typical first by default, least typical first when `content_typical == 'least'`),
    ordered by set rank when `spec` carries `image_set`, or a fixed stratified sample across
    caption lengths otherwise. Returns `_Page` or an `Outcome` (no match, page past end,
    refused filter)."""
    from fastapi import HTTPException
    from sqlalchemy import literal_column

    from backend.services import content_groups_service
    from backend.services.image_filters import _apply_image_filters, _apply_image_ordering

    params, spec_values = await _filter_params(ds, spec)
    if params is None:
        return _fail(spec_values)
    try:
        if sort_by is not None and sort_by in _SCORE_COLUMNS:
            cnt_row = (await db.execute(
                _apply_image_filters(
                    select(func.count(), func.count(getattr(Image, sort_by))).select_from(Image),
                    params,
                )
            )).one()
            n, scored = int(cnt_row[0] or 0), int(cnt_row[1] or 0)
            unscored = n - scored
        else:
            n = int(await db.scalar(_apply_image_filters(select(func.count()).select_from(Image), params)) or 0)
            unscored = 0
        if not n:
            return Outcome([ContextItem("numbers", f"No images match {scope}.", own=True)])
        k = min(limit, n)
        if sort_by is not None:
            pages = (n + k - 1) // k
            if page > pages:
                return _fail(f"{n} images match {scope}, {pages} page{'s' if pages != 1 else ''} of {k}; "
                             f"page {page} is past the end.")
            eff_order = _effective_sort_order(sort_by, sort_order)
            q = (
                _apply_image_ordering(
                    _apply_image_filters(select(Image.id), params), sort_by, eff_order, nulls_last=True,
                )
                .offset((page - 1) * k)
                .limit(k)
            )
            ids = list((await db.scalars(q)).all())
            return _Page(
                total=n, pages=pages, ids=ids, order_note=f"ordered by {sort_by} ({eff_order})", unscored=unscored,
            )
        if spec is not None and spec.content_group:
            pages = (n + k - 1) // k
            if page > pages:
                return _fail(f"{n} images match {scope}, {pages} page{'s' if pages != 1 else ''} of {k}; "
                             f"page {page} is past the end.")
            descending = spec.content_typical == "least"
            rank_col = content_groups_service.rank_subquery(spec.content_group)
            rowid_col = literal_column("images.rowid")
            direction = rank_col.desc() if descending else rank_col.asc()
            tie = rowid_col.desc() if descending else rowid_col.asc()
            q = (
                _apply_image_filters(select(Image.id), params)
                .order_by(direction.nulls_last(), tie)
                .offset((page - 1) * k)
                .limit(k)
            )
            ids = list((await db.scalars(q)).all())
            note = "ordered least typical first" if descending else "ordered most typical first"
            return _Page(total=n, pages=pages, ids=ids, order_note=note)
        if spec is not None and spec.image_set:
            from backend.services import image_set_service

            pages = (n + k - 1) // k
            if page > pages:
                return _fail(f"{n} images match {scope}, {pages} page{'s' if pages != 1 else ''} of {k}; "
                             f"page {page} is past the end.")
            rank_col = image_set_service.rank_subquery(spec.image_set, dataset_id=ds.id)
            rowid_col = literal_column("images.rowid")
            q = (
                _apply_image_filters(select(Image.id), params)
                .order_by(rank_col.asc().nulls_last(), rowid_col.asc())
                .offset((page - 1) * k)
                .limit(k)
            )
            ids = list((await db.scalars(q)).all())
            return _Page(total=n, pages=pages, ids=ids, order_note="ordered by set rank")
        # `k` is in the seed, as the strata depend on it: a page is the same page only
        # for the same limit, which the tool's description asks the model to keep.
        picks, pages = stratified_page(n, k, page, f"{ds.id}:{k}:{json.dumps(spec_values, sort_keys=True)}")
        if not picks:
            return _fail(f"{n} images match {scope}, {pages} page{'s' if pages != 1 else ''} of {k}; "
                         f"page {page} is past the end.")
        tokens = func.coalesce(Image.caption_token_count, 0)
        ranked = _apply_image_filters(
            select(Image.id, func.row_number().over(order_by=(tokens, Image.id)).label("rn")), params
        ).subquery()
    except HTTPException as exc:
        return _fail(f"The filter was refused: {exc.detail}")
    order = {
        row_id: rn for row_id, rn in (await db.execute(
            select(ranked.c.id, ranked.c.rn).where(ranked.c.rn.in_(picks)))).all()
    }
    return _Page(total=n, pages=pages, ids=sorted(order, key=lambda i: order[i]))


def _paged(page: int, pages: int) -> str:
    return (f" Page {page} of {min(pages, PAGES_MAX)}; a later page with the same limit shows others."
            if pages > 1 else "")


async def _sample_captions(db: AsyncSession, ds: Dataset, args: SampleCaptionsArgs, ctx: ToolCtx) -> Outcome:
    scope = "the whole dataset"
    spec: FilterSpec | None = None
    if args.finding_id is not None:
        spec, scope, instead = await _finding_spec(db, ds, args.finding_id)
        if instead is not None:
            return instead
    elif args.filter_number is not None:
        stored, instead = await _load_stored_filter(db, ds.id, ctx.chat_id, args.filter_number, ctx.privacy)
        if instead is not None:
            return instead
        assert stored is not None
        spec = FilterSpec(**stored)
        scope = f"[[filter:{args.filter_number}]]"
    got = await _sample_page(db, ds, spec, scope, args.limit, args.page)
    if isinstance(got, Outcome):
        return got
    order = {image_id: i for i, image_id in enumerate(got.ids)}
    found = sorted((await db.execute(
        select(Image.id, Image.filename, Image.caption_text).where(Image.id.in_(got.ids)))).all(),
        key=lambda r: order[r[0]])
    numbers = await analyst_refs.number_images(db, ctx.chat_id, [r[0] for r in found])
    items = [ContextItem(
        "numbers", f"{got.total} images match {scope}; {len(found)} sampled, {got.order_note}."
                   f"{_paged(args.page, got.pages)}",
        own=True)]
    for image_id, filename, caption in found:
        items.append(ContextItem("captions", (caption or "").strip() or "(no caption)",
                                 label=base_name(filename or ""), label_category="file_names",
                                 prefix=f"[[image:{numbers[image_id]}]] "))
    return Outcome(items)


# --- count_images --------------------------------------------------------------------

_SINGLE_SCORE_KEYS = frozenset({"score_field", "min_score", "max_score", "max_score_lt", "score_is_null"})
_SINGLE_SCORE_BOUND_KEYS = frozenset({"min_score", "max_score", "max_score_lt"})
_DETECTION_SCORE_BOUND_KEYS = frozenset({"detection_score_min", "detection_score_max"})
# Keys that share one EXISTS subquery in `image_filters._apply_image_filters`.
_DETECTION_EXISTS_KEYS = frozenset({
    "detection_label_exact",
    "detection_score_min",
    "detection_score_max",
    "detection_score_null",
})
# Map internal `FilterSpec` keys back to the `ToolFilter` argument names a model can send.
_TOOL_FILTER_KEY_NAMES = {
    "label_filter": "labels",
    "detection_label_exact": "detection_class",
    "license_filter": "licenses",
    "score_filters": "scores",
    "attr_filter": "attributes",
}
_MAKE_SET_HINT = (
    " Use make_set(all_of=[...]) or make_set(any_of=[...]) to combine filters that set the same key."
)


def _merge_filters(base: dict, added: dict) -> tuple[dict | None, str | None]:
    """Combine two canonical `FilterSpec` dicts so both hold (Decision 25 Step 5).

    Disjoint keys merge cleanly and identical values are idempotent. Disjoint-field
    `score_filters` entries combine up to `MAX_SCORE_FILTERS`. Any key with two
    different values (or an implicit vs. explicit `score_field` mismatch, null-vs-bound
    conflict, missing-vs-list conflict, or same-field `scores` conflict) is refused,
    naming the `ToolFilter` key (and score column names where applicable) and pointing
    to `make_set` without echoing dataset values."""
    b = analyst_refs.canonicalize_filter(base)
    a = analyst_refs.canonicalize_filter(added)
    if not a:
        return b, None
    if not b:
        return a, None

    # Guard the single-score group before key-by-key merging: `{min_score: 7}` implicitly
    # means `aesthetic_score`, so merging with `{score_field: "blur_score", max_score: 200}`
    # would silently rebind `min_score` onto `blur_score`.
    if (b.keys() & _SINGLE_SCORE_KEYS) and (a.keys() & _SINGLE_SCORE_KEYS):
        b_field = b.get("score_field") or "aesthetic_score"
        a_field = a.get("score_field") or "aesthetic_score"
        if b_field != a_field:
            return None, (
                f"Cannot combine filters: conflicting values for 'score_field' ({b_field} vs {a_field}). "
                "Use scores (a list of {field, min, max}) to filter on multiple score columns, or use "
                "make_set(all_of=[...]) to combine separate filters."
            )
        if (b.get("score_is_null") is True and (a.keys() & _SINGLE_SCORE_BOUND_KEYS)) or (
            a.get("score_is_null") is True and (b.keys() & _SINGLE_SCORE_BOUND_KEYS)
        ):
            return None, (
                "Cannot combine filters: conflicting values for 'score_is_null' and score bounds."
                + _MAKE_SET_HINT
            )

    if (b.get("detection_score_null") is True and (a.keys() & _DETECTION_SCORE_BOUND_KEYS)) or (
        a.get("detection_score_null") is True and (b.keys() & _DETECTION_SCORE_BOUND_KEYS)
    ):
        return None, (
            "Cannot combine filters: conflicting values for 'detection_score_null' and detection score bounds."
            + _MAKE_SET_HINT
        )

    # `canonicalize_filter` drops default `look_for_answer="yes"`, so compare effective
    # answers whenever both sides name the same look-for run.
    if (
        b.get("look_for_run") is not None
        and a.get("look_for_run") is not None
        and b["look_for_run"] == a["look_for_run"]
    ):
        b_ans = b.get("look_for_answer") or "yes"
        a_ans = a.get("look_for_answer") or "yes"
        if b_ans != a_ans:
            return None, (
                "Cannot combine filters: conflicting values for 'look_for_answer' (yes vs no)."
                + _MAKE_SET_HINT
            )

    merged = dict(b)
    for k, v in a.items():
        if k not in merged:
            merged[k] = v
            continue
        if merged[k] == v:
            continue
        if k == "score_filters":
            try:
                b_list = json.loads(merged["score_filters"])
                a_list = json.loads(v)
            except (TypeError, ValueError):
                return None, "Cannot combine filters: conflicting values for 'scores'." + _MAKE_SET_HINT
            b_by_field: dict[str, list[dict]] = {}
            for entry in b_list:
                b_by_field.setdefault(entry["field"], []).append(entry)
            a_by_field: dict[str, list[dict]] = {}
            for entry in a_list:
                a_by_field.setdefault(entry["field"], []).append(entry)
            combined = list(b_list)
            for field, a_entries in a_by_field.items():
                if field in b_by_field:
                    if any(e not in b_by_field[field] for e in a_entries):
                        return None, (
                            f"Cannot combine filters: conflicting values for 'scores' on '{field}'."
                            + _MAKE_SET_HINT
                        )
                else:
                    combined.extend(a_entries)
            if len(combined) > MAX_SCORE_FILTERS:
                return None, f"Cannot combine filters: too many 'scores' entries (max {MAX_SCORE_FILTERS})."
            merged["score_filters"] = analyst_refs.canonicalize_filter(
                {"score_filters": json.dumps(combined)}
            )["score_filters"]
            continue
        if k == "attr_filter":
            from backend.utils import MAX_ATTR_FILTER_CLAUSES

            try:
                b_list = json.loads(merged["attr_filter"])
                a_list = json.loads(v)
            except (TypeError, ValueError):
                return None, "Cannot combine filters: conflicting values for 'attributes'." + _MAKE_SET_HINT
            combined_af = list(b_list)
            for clause in a_list:
                if clause not in combined_af:
                    combined_af.append(clause)
            if len(combined_af) > MAX_ATTR_FILTER_CLAUSES:
                return None, (
                    f"Cannot combine filters: too many 'attributes' clauses (max {MAX_ATTR_FILTER_CLAUSES})."
                )
            merged["attr_filter"] = analyst_refs.canonicalize_filter(
                {"attr_filter": json.dumps(combined_af)}
            )["attr_filter"]
            continue
        key_name = _TOOL_FILTER_KEY_NAMES.get(k, k)
        return None, f"Cannot combine filters: conflicting values for '{key_name}'." + _MAKE_SET_HINT

    merged = analyst_refs.canonicalize_filter(merged)
    if merged.get("label_missing") is True and merged.get("label_filter") is not None:
        return None, "Cannot combine filters: conflicting 'label_missing' and 'labels'." + _MAKE_SET_HINT
    if merged.get("license_missing") is True and merged.get("license_filter") is not None:
        return None, "Cannot combine filters: conflicting 'license_missing' and 'licenses'." + _MAKE_SET_HINT
    if merged.get("score_is_null") is True and merged.get("score_filters"):
        null_field = merged.get("score_field") or "aesthetic_score"
        try:
            sf_entries = json.loads(merged["score_filters"])
        except (TypeError, ValueError):
            sf_entries = []
        if any(isinstance(e, dict) and e.get("field") == null_field for e in sf_entries):
            return None, (
                f"Cannot combine filters: conflicting 'score_is_null' and 'scores' on '{null_field}'."
                + _MAKE_SET_HINT
            )
    return merged, None


class CountImagesArgs(_Args):
    filter: ToolFilter | None = None
    filter_number: int | None = Field(default=None, ge=1, le=IMAGE_NUMBER_MAX)

    @model_validator(mode="after")
    def _need_scope(self):
        if self.filter is None and self.filter_number is None:
            raise ValueError("give filter, or filter_number with filter")
        return self


async def _count_images(db: AsyncSession, ds: Dataset, args: CountImagesArgs, ctx: ToolCtx) -> Outcome:
    from fastapi import HTTPException

    from backend.services.image_filters import _apply_image_filters

    base: dict = {}
    if args.filter_number is not None:
        stored, instead = await _load_stored_filter(db, ds.id, ctx.chat_id, args.filter_number, ctx.privacy)
        if instead is not None:
            return instead
        assert stored is not None
        base = stored

    added: dict = {}
    if args.filter is not None:
        refusal = _filter_refusal(args.filter, ctx.privacy)
        if refusal:
            return _fail(refusal)
        resolved, instead = await resolve_filter(
            db, args.filter, dataset_id=ds.id, chat_id=ctx.chat_id, privacy=ctx.privacy
        )
        if instead is not None:
            return instead
        if resolved is not None:
            added = resolved.model_dump(exclude_none=True)

    merged, merge_err = _merge_filters(base, added)
    if merge_err is not None or merged is None:
        return _fail(merge_err or "Cannot combine filters.")
    refusal = await _stored_refusal(db, ds.id, merged, ctx.privacy)
    if refusal:
        return _fail(refusal)
    try:
        spec = FilterSpec(**merged)
    except ValidationError as exc:
        return _fail("Cannot combine filters: " + _validation_message(exc))

    params, spec_values = await _filter_params(ds, spec)
    if params is None:
        return _fail(spec_values)
    try:
        n = int(await db.scalar(_apply_image_filters(select(func.count()).select_from(Image), params)) or 0)
    except HTTPException as exc:
        return _fail(f"The filter was refused: {exc.detail}")
    k = await analyst_refs.number_filter(db, ctx.chat_id, spec_values)
    desc = await analyst_refs.describe_filter_for_model(db, ctx.chat_id, ds.id, spec_values, ctx.privacy)
    if spec_values.get("image_set"):
        if any(key not in ("image_set", "image_set_part") for key in spec_values):
            kind_note = (
                f"Live filter over a fixed set (the set stays fixed; extra conditions update live): "
                f"write [[filter:{k}]] in your reply; "
                "Crucible shows it as a link that opens these images in the gallery."
            )
        else:
            kind_note = (
                f"Fixed set (its members do not update live): write [[filter:{k}]] in your reply; "
                "Crucible shows it as a link that opens these images in the gallery."
            )
    else:
        kind_note = (
            f"Live filter: write [[filter:{k}]] in your reply; "
            "Crucible shows it as a link that opens these images in the gallery."
        )
    return Outcome([
        ContextItem("numbers", f"{n} images match [[filter:{k}]].", own=True),
        # Not `own`: a `search` or visual-search phrase in it is model text, so it is cleaned.
        # Dataset names stay out, so the line carries no tags or file names.
        ContextItem("numbers", desc, prefix="The filter: "),
        ContextItem("numbers", kind_note, own=True),
    ])


# --- get_image -----------------------------------------------------------------------

# Every score column, `nsfw_score` included (a filter cannot name it; a reader can).
_SCORE_COLUMNS = (
    "aesthetic_score", "nsfw_score", "blur_score", "noise_score", "uniformity_score", "watermark_score",
    "color_score", "saturation_score", "luminance_score", "style_similarity_score",
)
_PROMPT_KEYS = (("prompt", "Prompt"), ("negative_prompt", "Negative prompt"))


class GetImageArgs(_Args):
    image: int | None = Field(default=None, ge=1, le=IMAGE_NUMBER_MAX)
    file_name: str | None = Field(default=None, min_length=1, max_length=255)

    @model_validator(mode="after")
    def _one_image(self):
        if (self.image is None) == (self.file_name is None):
            raise ValueError("give image or file_name, one of them")
        return self


def _size(n: int | None) -> str:
    if not n:
        return "size unknown"
    return f"{n / 1_048_576:.1f} MB" if n >= 1_048_576 else f"{max(1, round(n / 1024))} KB"


def _edits(history: list | None) -> str | None:
    ops = [str(e.get("op")) for e in history or [] if isinstance(e, dict) and e.get("op")]
    if not ops:
        return None
    counts: dict[str, int] = {}
    for op in ops:
        counts[op] = counts.get(op, 0) + 1
    return ", ".join(f"{op} ×{c}" if c > 1 else op for op, c in counts.items())


async def _get_image(db: AsyncSession, ds: Dataset, args: GetImageArgs, ctx: ToolCtx) -> Outcome:
    from backend.models import Detection, ImageLabel, Label, Video

    if args.file_name is not None:
        # An exact name only, and only while names are shared: a model must not find
        # names one guess at a time.
        if not ctx.privacy.get("file_names"):
            return _fail("This chat does not share file names, so an image cannot be looked up by one. "
                         "Use an image number a tool gave.")
        name = base_name(args.file_name)
        img = await db.scalar(select(Image).where(Image.dataset_id == ds.id, Image.filename == name))
        if img is None:
            # Names are unique as spelt, so a case-blind match counts only when it is one.
            found = (await db.execute(select(Image).where(
                Image.dataset_id == ds.id, func.lower(Image.filename) == name.lower()).limit(2))).scalars().all()
            if len(found) != 1:
                return _fail(f"No image in this dataset is named {args.file_name!r}." if not found else
                             f"More than one image matches {args.file_name!r} ignoring case; give its exact name.")
            img = found[0]
        n = (await analyst_refs.number_images(db, ctx.chat_id, [img.id]))[img.id]
    else:
        img, why = await analyst_refs.resolve_image(db, ctx.chat_id, ds.id, args.image)
        if img is None:
            return _fail(why)
        n = args.image

    items: list[ContextItem] = []
    shape = f"{img.width}×{img.height} px" if img.width and img.height else "size in pixels unknown"
    items.append(ContextItem("numbers", f"[[image:{n}]]: {shape}, {(img.format or 'unknown format').upper()}, "
                                        f"{_size(img.file_size_bytes)}.", own=True,
                             label=base_name(img.filename or ""), label_category="file_names"))
    if img.subfolder:
        items.append(ContextItem("file_names", img.subfolder, prefix="In the subfolder: "))

    tokens = int(img.caption_token_count or 0)
    if (img.caption_text or "").strip():
        items.append(ContextItem("captions", img.caption_text.strip(), prefix="Caption: "))
        items.append(ContextItem("numbers", f"The caption: {tokens} tokens.", own=True))
        if img.caption_style:
            # Free text a caption edit can set: cleaned, never Crucible's own words.
            items.append(ContextItem("numbers", img.caption_style, prefix="Caption style: "))
        if img.captioned_by:
            # A model name from the user's own settings: cleaned, not Crucible's words.
            items.append(ContextItem("numbers", img.captioned_by, prefix="Written by: "))
        if img.caption_match_verdict:
            stale = img.caption_match_hash != img.caption_hash
            items.append(ContextItem("numbers", (
                f"The caption check said {img.caption_match_verdict}"
                + (", but the caption or image has changed since." if stale else ".")), own=True))
        else:
            items.append(ContextItem("numbers", "The caption has not been checked against the image.", own=True))
    else:
        items.append(ContextItem("numbers", "No caption.", own=True))

    scores = [f"{c.removesuffix('_score').replace('_', ' ')} {_fmt_score(getattr(img, c))}"
              for c in _SCORE_COLUMNS if getattr(img, c) is not None]
    if scores:
        model = f" (aesthetic model {img.aesthetic_model})" if img.aesthetic_model else ""
        stale = " They predate an edit to the pixels, so they may be out of date." if img.scores_stale else ""
        items.append(ContextItem("numbers", "Scores: " + ", ".join(scores) + f"{model}.{stale}", own=True))
    else:
        items.append(ContextItem("numbers", "Not scored yet.", own=True))
    flags = dict(img.quality_flags or {})
    on = sorted(k for k in ALLOWED_FLAG_KEYS if flags.get(k))
    items.append(ContextItem("numbers", ("Quality flags: " + ", ".join(on) + ".") if on else "No quality flags.",
                             own=True))
    root = flags.get("duplicate_of")
    if isinstance(root, str) and root:
        rn = await analyst_refs.number_of(db, ctx.chat_id, root)
        items.append(ContextItem("numbers", (
            f"A duplicate of [[image:{rn}]]." if rn else "A duplicate of another image in this dataset."), own=True))

    edits = _edits(img.processing_history)
    if edits:
        items.append(ContextItem("numbers", f"Edited in place: {edits}.", own=True))

    if img.source_video_id:
        video = await db.get(Video, img.source_video_id)
        when = (f" at {img.source_timestamp_ms / 1000:.1f} s" if img.source_timestamp_ms is not None else "")
        shot = f", shot {img.source_shot_index}" if img.source_shot_index is not None else ""
        items.append(ContextItem("numbers", f"A frame taken from a video{when}{shot}.", own=True))
        if video is not None:
            items.append(ContextItem("file_names", base_name(video.filename or ""), prefix="The video: "))

    labels = (await db.execute(
        select(Label.name).join(ImageLabel, ImageLabel.label_id == Label.id)
        .where(ImageLabel.image_id == img.id).order_by(Label.name))).scalars().all()
    items += [ContextItem("tags", name, prefix="Label: ") for name in labels]
    detections = (await db.execute(
        select(Detection.label, func.count(Detection.id)).where(Detection.image_id == img.id)
        .group_by(Detection.label).order_by(func.count(Detection.id).desc(), Detection.label))).all()
    items += [ContextItem("tags", label or "(unnamed)", prefix="Detected: ", suffix=f" ({c})")
              for label, c in detections]

    from backend.models import AttributeAxis, ImageAttribute
    from backend.services import attribute_service

    attr_rows = (await db.execute(
        select(ImageAttribute, AttributeAxis)
        .join(AttributeAxis, AttributeAxis.id == ImageAttribute.axis_id)
        .where(ImageAttribute.image_id == img.id)
        .order_by(AttributeAxis.sort_order, AttributeAxis.key, ImageAttribute.value_key)
    )).all()
    if attr_rows:
        by_axis: dict[str, tuple[list[str], bool]] = {}
        for row, ax in attr_rows:
            vals, any_stale = by_axis.setdefault(ax.key, ([], False))
            vals.append(row.value_key)
            if attribute_service.is_row_stale(
                row.pixel_tag, img.pixel_tag, row.source, row.rubric_hash, ax.rubric_hash
            ):
                any_stale = True
            by_axis[ax.key] = (vals, any_stale)
        for ax_key, (vals, any_stale) in by_axis.items():
            items.append(ContextItem(
                "identity",
                f"{ax_key}: {', '.join(vals)}",
                prefix="Attribute: ",
                suffix=" (stale)" if any_stale else "",
            ))

    # The four columns only: `resolve_provenance` also reads `source_meta`, which is
    # deferred, and a lazy load on an async session raises MissingGreenlet.
    prov = licenses.resolve_provenance(
        SimpleNamespace(**{f: getattr(img, f) for f in licenses.PROVENANCE_FIELDS}), ds)
    if prov.get("source_name"):
        items.append(ContextItem("sources", prov["source_name"], prefix="Source: "))
    lic = licenses.normalize_license(prov.get("license") or "")
    if not lic:
        items.append(ContextItem("numbers", "No license recorded.", own=True))
    elif lic in licenses.LICENSE_IDS:
        items.append(ContextItem("numbers", f"License: {licenses.license_label(lic)} ({lic}).", own=True))
    else:
        items.append(ContextItem("sources", lic.removeprefix(licenses.OTHER_PREFIX), prefix="Custom license: "))

    meta = img.generation_metadata if isinstance(img.generation_metadata, dict) else {}
    if meta:
        # A PNG comment or an EXIF UserComment is stored as `source: unknown`; cameras and
        # editors write those, so only a generator's own block is called one.
        made = {"a1111": "an A1111-style tool", "comfyui": "ComfyUI"}.get(str(meta.get("source")))
        items.append(ContextItem("numbers", (
            f"The file carries generation metadata from {made}." if made else
            "The file carries a text comment, which a generator, a camera or an editor may have written."),
            own=True))
        for key, words in _PROMPT_KEYS:
            text = meta.get(key)
            if isinstance(text, str) and text.strip():
                items.append(ContextItem("prompts", text.strip(), prefix=f"{words}: "))
        # Part of a ComfyUI prompt can be written at run time (an LLM node); its output is
        # not in the file. Say so, and keep the node's instruction with the other prompts.
        for key, words in (("prompt_runtime", "prompt"), ("negative_prompt_runtime", "negative prompt")):
            entries = meta.get(key)
            for entry in entries if isinstance(entries, list) else []:
                if not isinstance(entry, dict) or not isinstance(entry.get("class_type"), str):
                    continue
                # The node's class name comes from the file, so it is dataset text, not Crucible's own.
                items.append(ContextItem(
                    "prompts", entry["class_type"],
                    prefix=f"Part of the {words} was written at run time and is not in the file; the node was: "))
                instr = entry.get("instruction")
                if isinstance(instr, str) and instr.strip():
                    items.append(ContextItem("prompts", instr.strip(), prefix=f"Instruction given to that node for the {words}: "))
    return Outcome(items)


# --- view_images ----------------------------------------------------------------------


class ViewImagesArgs(_Args):
    images: list[Annotated[int, Field(ge=1, le=IMAGE_NUMBER_MAX)]] | None = Field(
        default=None, min_length=1, max_length=TOOL_LOOP_LIMIT_MAX)
    filter_number: int | None = Field(default=None, ge=1, le=IMAGE_NUMBER_MAX)
    finding_id: str | None = Field(default=None, min_length=1, max_length=64)
    sort_by: Literal[ANALYST_SORT_FIELDS] | None = None  # type: ignore[valid-type]
    sort_order: Literal["asc", "desc"] | None = None
    limit: int | None = Field(default=None, ge=1, le=TOOL_LOOP_LIMIT_MAX)
    page: int = Field(default=1, ge=1, le=PAGES_MAX)

    @model_validator(mode="after")
    def _one_scope(self, info: ValidationInfo):
        given = [k for k in ("images", "filter_number", "finding_id") if getattr(self, k) is not None]
        if len(given) > 1:
            raise ValueError("give one of images, filter_number and finding_id, or none for the whole dataset")
        if self.sort_order is not None and self.sort_by is None:
            raise ValueError("sort_order requires sort_by")
        if self.images is not None and self.sort_by is not None:
            raise ValueError("sort_by applies to a filter, finding, or the whole dataset, not an explicit images list")
        cap = (info.context or {}).get("max_images", VIEW_PER_REPLY)
        if self.images is not None and len(self.images) > cap:
            raise ValueError(f"images: list should have at most {cap} item{'s' if cap != 1 else ''}")
        if self.limit is not None and self.limit > cap:
            raise ValueError(f"limit: input should be less than or equal to {cap}")
        if self.limit is None:
            self.limit = min(VIEW_PER_CALL, cap)
        return self


async def _view_images(db: AsyncSession, ds: Dataset, args: ViewImagesArgs, ctx: ToolCtx) -> Outcome:
    """Images for the model to look at (batch F3, ruling 6; Decision 25 Steps 4 & 14):
    the ones it names by number, or a page of a filter's, a finding's or the whole
    dataset's (stratified/rank-ordered by default, or sorted by `sort_by`/`sort_order`).
    One call may use all images remaining in the reply's budget. The result names each
    image; the pixels are `ImageItem`s, which `render_tool_result` lets through only while
    every image gate is open, and the loop sends after the results."""
    if ctx.in_wakeup:
        return _fail(
            "Image viewing is not available during automatic plan wakeups; "
            "summarize from the step results."
        )
    sort_refusal = _sort_privacy_refusal(args.sort_by, ctx.privacy)
    if sort_refusal:
        return _fail(sort_refusal)
    left = ctx.images_left
    max_imgs = ctx.max_images_per_reply
    if left <= 0:
        if ctx.images_window_capped:
            return _fail(
                "The model's context window has no room left for more images in this reply. "
                "Answer from what you have; to view more images, raise the model's context "
                "window, lower Max tokens, or start a new chat."
            )
        return _fail(
            f"This reply has already been shown {max_imgs} image{'s' if max_imgs != 1 else ''}, "
            "the most one reply may see. "
            "Answer from what you saw; the user can ask you to look at more in their next message."
        )
    items: list = []
    if args.images is not None:
        wanted = list(dict.fromkeys(args.images))
        found: list[tuple[int, Image]] = []
        for n in wanted:
            img, why = await analyst_refs.resolve_image(db, ctx.chat_id, ds.id, n)
            if img is None:
                items.append(ContextItem("numbers", why, own=True))
            else:
                found.append((n, img))
        if not found:
            return _fail(" ".join(i.text for i in items))
        show, held = found[:left], found[left:]
        lead = f"Showing {len(show)} image{'s' if len(show) != 1 else ''}."
        shown = [(n, img.id, img.filename) for n, img in show]
        held_ns = [n for n, _img in held]
    else:
        scope = "the whole dataset"
        spec: FilterSpec | None = None
        if args.finding_id is not None:
            spec, scope, instead = await _finding_spec(db, ds, args.finding_id)
            if instead is not None:
                return instead
        elif args.filter_number is not None:
            # Checked again: privacy may have narrowed or the target may have been replaced/deleted.
            stored, instead = await _load_stored_filter(db, ds.id, ctx.chat_id, args.filter_number, ctx.privacy)
            if instead is not None:
                return instead
            assert stored is not None
            spec = FilterSpec(**stored)
            scope = f"[[filter:{args.filter_number}]]"
        assert args.limit is not None
        got = await _sample_page(
            db, ds, spec, scope, args.limit, args.page,
            sort_by=args.sort_by, sort_order=args.sort_order,
        )
        if isinstance(got, Outcome):
            return got
        # The page is the page at `limit`, so a later call can ask for the next one; past
        # the reply's allowance, only its first images go.
        names = {row_id: name for row_id, name in (await db.execute(
            select(Image.id, Image.filename).where(Image.id.in_(got.ids)))).all()}
        numbers = await analyst_refs.number_images(db, ctx.chat_id, got.ids[:left])
        shown = [(numbers[i], i, names.get(i)) for i in got.ids[:left]]
        held_ns = []
        lead = (f"{got.total} images match {scope}; showing {len(shown)}, {got.order_note}."
                f"{_paged(args.page, got.pages)}{_unscored_note(args.sort_by, got.unscored, got.total)}")
        if len(got.ids) > left:
            if ctx.images_window_capped:
                lead += f" This page has {len(got.ids)}, but only {left} more fit in the model's context window."
            else:
                lead += (f" This page has {len(got.ids)}, but this reply may be shown only {left} more "
                         f"(at most {max_imgs} in one reply).")
    items.insert(0, ContextItem(
        "numbers", f"{lead} They follow in the next message, each after its number.", own=True))
    for n, image_id, filename in shown:
        items.append(ContextItem("numbers", f"[[image:{n}]]", own=True,
                                 label=base_name(filename or ""), label_category="file_names"))
    if held_ns:
        why_cap = (
            "no more fit in the model's context window"
            if ctx.images_window_capped
            else f"past the most one reply may see ({max_imgs})"
        )
        items.append(ContextItem("numbers", "Not shown: " + ", ".join(f"[[image:{n}]]" for n in held_ns)
                                 + f", {why_cap}.", own=True))
    items += [ImageItem(number=n, image_id=image_id) for n, image_id, _name in shown]
    return Outcome(items)


# --- list_images ----------------------------------------------------------------------


class ListImagesArgs(_Args):
    filter_number: int | None = Field(default=None, ge=1, le=IMAGE_NUMBER_MAX)
    finding_id: str | None = Field(default=None, min_length=1, max_length=64)
    sort_by: Literal[ANALYST_SORT_FIELDS] | None = None  # type: ignore[valid-type]
    sort_order: Literal["asc", "desc"] | None = None
    limit: int = Field(default=LIST_IMAGES_DEFAULT, ge=1, le=LIST_IMAGES_MAX)
    offset: int = Field(default=0, ge=0, le=LIST_OFFSET_MAX)

    @model_validator(mode="after")
    def _validate(self):
        if self.filter_number is not None and self.finding_id is not None:
            raise ValueError("give at most one of filter_number or finding_id")
        if self.sort_order is not None and self.sort_by is None:
            raise ValueError("sort_order requires sort_by")
        return self


def _format_list_sort_value(sort_by: str | None, val) -> str | None:
    """Compact `numbers`-only display of the active `sort_by` value for one `list_images` row."""
    if sort_by is None or sort_by in (
        "filename", "width", "height", "video_order", "source_timestamp_ms", "source_shot_index",
    ):
        return None
    if sort_by.endswith("_score"):
        label = sort_by.removesuffix("_score").replace("_", " ")
        return f"{label} {_fmt_score(val)}" if val is not None else f"{label} —"
    if sort_by == "file_size_bytes":
        return _size(val)
    if sort_by == "caption_token_count":
        return f"{int(val or 0)} tok"
    if sort_by in ("created_at", "updated_at"):
        return f"{val:%Y-%m-%d %H:%M}" if val is not None else "date unknown"
    if sort_by == "sort_order":
        return f"order {val}" if val is not None else "unpositioned"
    if sort_by == "caption_match_logodds":
        return f"match {val:.2f}" if val is not None else "unchecked"
    return None


async def _list_images(db: AsyncSession, ds: Dataset, args: ListImagesArgs, ctx: ToolCtx) -> Outcome:
    """Compact, ordered, cap-aware image listing (Decision 25 Step 14).

    Measures each candidate row against the exact character budget `render_tool_result`
    uses, emits only the prefix that fits with `cut == 0`, numbers only the shown rows,
    and returns `Next: offset=<offset + shown>` so paging never skips truncated images.
    """
    from fastapi import HTTPException
    from sqlalchemy import literal_column

    from backend.services import content_groups_service, image_set_service
    from backend.services.image_filters import _apply_image_filters, _apply_image_ordering

    sort_refusal = _sort_privacy_refusal(args.sort_by, ctx.privacy)
    if sort_refusal:
        return _fail(sort_refusal)

    scope = "the whole dataset"
    spec: FilterSpec | None = None
    if args.finding_id is not None:
        spec, scope, instead = await _finding_spec(db, ds, args.finding_id)
        if instead is not None:
            return instead
    elif args.filter_number is not None:
        stored, instead = await _load_stored_filter(db, ds.id, ctx.chat_id, args.filter_number, ctx.privacy)
        if instead is not None:
            return instead
        assert stored is not None
        spec = FilterSpec(**stored)
        scope = f"[[filter:{args.filter_number}]]"

    params, spec_values = await _filter_params(ds, spec)
    if params is None:
        return _fail(spec_values)
    try:
        if args.sort_by is not None and args.sort_by in _SCORE_COLUMNS:
            cnt_row = (await db.execute(
                _apply_image_filters(
                    select(func.count(), func.count(getattr(Image, args.sort_by))).select_from(Image),
                    params,
                )
            )).one()
            total, scored = int(cnt_row[0] or 0), int(cnt_row[1] or 0)
            unscored = total - scored
        else:
            total = int(await db.scalar(_apply_image_filters(select(func.count()).select_from(Image), params)) or 0)
            unscored = 0
        if not total:
            return Outcome([ContextItem("numbers", f"No images match {scope}.", own=True)])
        if args.offset >= total:
            return _fail(
                f"{total} image{'s' if total != 1 else ''} match {scope}; offset {args.offset} is past "
                f"the end (valid offsets: 0–{total - 1})."
            )

        id_q = _apply_image_filters(select(Image.id), params)
        if args.sort_by is not None:
            eff_order = _effective_sort_order(args.sort_by, args.sort_order)
            id_q = _apply_image_ordering(id_q, args.sort_by, eff_order, nulls_last=True)
            order_note = f"ordered by {args.sort_by} ({eff_order})"
        elif spec is not None and spec.content_group:
            descending = spec.content_typical == "least"
            rank_col = content_groups_service.rank_subquery(spec.content_group)
            rowid_col = literal_column("images.rowid")
            direction = rank_col.desc() if descending else rank_col.asc()
            tie = rowid_col.desc() if descending else rowid_col.asc()
            id_q = id_q.order_by(direction.nulls_last(), tie)
            order_note = "ordered least typical first" if descending else "ordered most typical first"
        elif spec is not None and spec.image_set:
            rank_col = image_set_service.rank_subquery(spec.image_set, dataset_id=ds.id)
            rowid_col = literal_column("images.rowid")
            id_q = id_q.order_by(rank_col.asc().nulls_last(), rowid_col.asc())
            order_note = "ordered by set rank"
        elif spec is not None and spec.source_video_id:
            id_q = _apply_image_ordering(id_q, "video_order", "asc")
            order_note = "ordered by video_order (asc)"
        else:
            id_q = _apply_image_ordering(id_q, "created_at", "desc")
            order_note = "ordered by created_at (desc)"

        ids = list((await db.scalars(id_q.offset(args.offset).limit(args.limit))).all())
    except HTTPException as exc:
        return _fail(f"The filter was refused: {exc.detail}")

    if not ids:
        return _fail(
            f"{total} image{'s' if total != 1 else ''} match {scope}; offset {args.offset} returned no rows."
        )

    # Fetch only lightweight metadata columns for the page's IDs (never deferred blobs,
    # `generation_metadata`, or `caption_text`).
    base_cols = [
        Image.id,
        Image.filename,
        Image.width,
        Image.height,
        Image.source_timestamp_ms,
        Image.source_shot_index,
        Image.aesthetic_score,
        Image.blur_score,
        Image.scores_stale,
    ]
    base_names = {
        "id", "filename", "width", "height", "source_timestamp_ms", "source_shot_index",
        "aesthetic_score", "blur_score", "scores_stale",
    }
    extra_col_name = args.sort_by if (args.sort_by in _ALLOWED_SORT_FIELDS and args.sort_by not in base_names) else None
    select_cols = [*base_cols, getattr(Image, extra_col_name)] if extra_col_name else base_cols
    order_pos = {iid: idx for idx, iid in enumerate(ids)}
    raw_rows = sorted(
        (await db.execute(select(*select_cols).where(Image.id.in_(ids)))).all(),
        key=lambda r: order_pos[r[0]],
    )

    # Peek exact ref numbers first so we measure true rendered line widths without writing
    # `ChatRef` rows for any image that gets trimmed by the character cap.
    peeked = await analyst_refs.peek_numbers(db, ctx.chat_id, [r[0] for r in raw_rows])
    cap = ctx.max_chars or TOOL_RESULT_MAX_CHARS
    total_budget = tool_result_budget("Result of list_images", ctx.max_chars)
    unscored_note = _unscored_note(args.sort_by, unscored, total)

    def _make_header(count: int, *, capped: bool) -> ContextItem:
        start = args.offset + 1
        end = args.offset + count
        cap_note = f" (capped to fit the {cap:,}-char tool result limit)" if capped else ""
        tail = (
            f" Next: offset={args.offset + count}."
            if args.offset + count < total
            else " End of list."
        )
        return ContextItem(
            "numbers",
            f"Showing {start}–{end} of {total} image{'s' if total != 1 else ''} matching {scope}, "
            f"{order_note}{cap_note}.{unscored_note}{tail}",
            own=True,
        )

    candidates: list[tuple[str, ContextItem, int]] = []
    for row in raw_rows:
        iid, fname, width, height, ts_ms, shot_idx, aes, blur, scores_stale = row[:9]
        if extra_col_name:
            sort_val = row[9]
        elif args.sort_by == "aesthetic_score":
            sort_val = aes
        elif args.sort_by == "blur_score":
            sort_val = blur
        else:
            sort_val = None

        bits: list[str] = [f"[[image:{peeked[iid]}]]"]
        if width and height:
            bits.append(f"{width}×{height}")
        if ts_ms is not None or shot_idx is not None:
            vparts: list[str] = []
            if ts_ms is not None:
                vparts.append(f"{ts_ms / 1000:.1f}s")
            if shot_idx is not None:
                vparts.append(f"shot {shot_idx}")
            bits.append(" ".join(vparts))
        sort_bit = _format_list_sort_value(args.sort_by, sort_val)
        if sort_bit:
            if scores_stale and args.sort_by in _SCORE_COLUMNS and sort_val is not None:
                sort_bit += " (stale)"
            bits.append(sort_bit)
        elif args.sort_by is None:
            showed_score = False
            if aes is not None:
                bits.append(f"aes {_fmt_score(aes)}")
                showed_score = True
            if blur is not None:
                bits.append(f"blur {_fmt_score(blur)}")
                showed_score = True
            if scores_stale and showed_score:
                bits.append("scores stale")

        item = ContextItem(
            "numbers",
            " · ".join(bits),
            own=True,
            label=base_name(fname or ""),
            label_category="file_names",
        )
        rendered, _, _ = format_tool_item(item, ctx.privacy)
        assert rendered is not None
        candidates.append((iid, item, len(rendered) + 1))

    # Fit the longest prefix guaranteed not to be cut by `render_tool_result`.
    kept_ids: list[str] = []
    kept_items: list[ContextItem] = []
    used_rows_chars = 0
    total_candidates = len(candidates)
    for idx, (iid, item, line_len) in enumerate(candidates, 1):
        tentative_capped = idx < total_candidates
        hdr_line, _, _ = format_tool_item(_make_header(idx, capped=tentative_capped), ctx.privacy)
        assert hdr_line is not None
        hdr_len = len(hdr_line) + 1
        if hdr_len + used_rows_chars + line_len > total_budget:
            break
        kept_ids.append(iid)
        kept_items.append(item)
        used_rows_chars += line_len

    if not kept_ids:
        return _fail(
            f"The remaining tool-result budget ({cap:,} chars) is too small to list an image; "
            "retry with fewer parallel tool calls."
        )

    # Commit ref numbers ONLY for the shown prefix (exact match to `peek_numbers`).
    await analyst_refs.number_images(db, ctx.chat_id, kept_ids)
    header_item = _make_header(len(kept_ids), capped=len(kept_ids) < total_candidates)
    return Outcome([header_item, *kept_items])


# --- tag_stats ---------------------------------------------------------------------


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


# --- search_visual -----------------------------------------------------------------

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


# --- find_near_duplicates -----------------------------------------------------------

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


# --- make_set -----------------------------------------------------------------------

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


# --- solve_quota -------------------------------------------------------------------

_QUOTA_CONSTRAINTS_MAX = 64


class QuotaConstraintArg(_Args):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    axis: str = Field(min_length=1, max_length=64)
    value: str = Field(min_length=1, max_length=64)
    min_count: int | None = Field(default=None, ge=0, le=_MAKE_SET_TAKE_MAX)
    max_count: int | None = Field(default=None, ge=0, le=_MAKE_SET_TAKE_MAX)
    min_percent: float | None = Field(default=None, ge=0.0, le=100.0)
    max_percent: float | None = Field(default=None, ge=0.0, le=100.0)


class SolveQuotaArgs(_Args):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    target_total: int = Field(ge=1, le=_MAKE_SET_TAKE_MAX)
    constraints: list[QuotaConstraintArg] = Field(default_factory=list, max_length=_QUOTA_CONSTRAINTS_MAX)
    balance_axes: list[Annotated[str, Field(min_length=1, max_length=64)]] | None = Field(
        default=None, min_length=1, max_length=20
    )
    filter_number: int | None = Field(default=None, ge=1, le=IMAGE_NUMBER_MAX)
    exclude_rejects: bool = True
    dedupe_similarity: float = Field(default=0.96, ge=0.50, le=1.0)
    no_dedupe: bool = False
    dedupe_across_videos: bool = False
    rank_by: list[RankTerm] | None = Field(default=None, min_length=1, max_length=_MAKE_SET_RANK_MAX)
    diversity_weight: float = Field(default=0.35, ge=0.0, le=1.0)


async def _solve_quota(db: AsyncSession, ds: Dataset, args: SolveQuotaArgs, ctx: ToolCtx) -> Outcome:
    from backend.services import quota_solver

    scope_spec: dict | None = None
    if args.filter_number is not None:
        stored, instead = await _load_stored_filter(db, ds.id, ctx.chat_id, args.filter_number, ctx.privacy)
        if instead is not None:
            return instead
        scope_spec = stored

    rank_pairs = [(t.field, t.direction) for t in args.rank_by] if args.rank_by is not None else None
    dedupe_sim = None if args.no_dedupe else args.dedupe_similarity

    try:
        res = await quota_solver.solve_and_save_quota_set(
            db,
            dataset_id=ds.id,
            target_total=args.target_total,
            constraints=[c.model_dump(exclude_none=True) for c in args.constraints],
            balance_axes=args.balance_axes,
            scope_spec=scope_spec,
            exclude_rejects=args.exclude_rejects,
            dedupe_similarity=dedupe_sim,
            dedupe_across_videos=args.dedupe_across_videos,
            rank_by=rank_pairs,
            diversity_weight=args.diversity_weight,
            chat_id=ctx.chat_id,
            save_set=True,
            seed=f"{ctx.chat_id}:{ds.id}:{args.target_total}",
        )
    except ValueError as exc:
        return _fail(str(exc))

    sel_n = len(res.selected_ids)
    ru_n = len(res.runner_up_ids)
    if sel_n == 0 or res.set_id is None:
        return Outcome([ContextItem(
            "numbers",
            f"Solved 0 images out of {res.candidate_count} candidates (target {res.target_total}); no set was saved.",
            own=True,
        )])

    keep_spec = {"image_set": res.set_id, "image_set_part": "keep"}
    keep_ref = await analyst_refs.number_filter(db, ctx.chat_id, keep_spec)
    ru_ref: int | None = None
    if ru_n > 0:
        ru_spec = {"image_set": res.set_id, "image_set_part": "runner_up"}
        ru_ref = await analyst_refs.number_filter(db, ctx.chat_id, ru_spec)

    items: list[ContextItem] = [
        ContextItem(
            "numbers",
            f"Selected {sel_n} of target {res.target_total} images -> [[filter:{keep_ref}]]"
            + (f" ({ru_n} runner-ups -> [[filter:{ru_ref}]])" if ru_ref is not None else "")
            + f" from {res.candidate_count} candidates ({res.unique_group_count} unique dedupe groups, "
            f"{res.dedupe_groups_collapsed} near-duplicate copies collapsed).",
            own=True,
        ),
    ]
    if res.missing_vector_count:
        items.append(ContextItem(
            "numbers",
            f"{res.missing_vector_count} candidate(s) had no CLIP vector (treated as singleton groups).",
            own=True,
        ))
    if res.missing_score_count:
        items.append(ContextItem(
            "numbers",
            f"{res.missing_score_count} candidate(s) missed one or more rank_by scores (ranked with neutral fallback).",
            own=True,
        ))
    if res.mixed_aesthetic_models:
        items.append(ContextItem(
            "numbers",
            "Note: aesthetic_score spans multiple models (" + ", ".join(res.mixed_aesthetic_models) + ").",
            own=True,
        ))
    if res.stale_selected_count or res.stale_candidate_count:
        items.append(ContextItem(
            "numbers",
            f"Note: {res.stale_selected_count} selected image(s) "
            f"({res.stale_candidate_count} of {res.candidate_count} candidates) "
            "carry stale attribute tags on solved axes (pixels changed or rubric edited since tagging).",
            own=True,
        ))

    shortfalls = [r for r in res.constraint_reports if r.shortfall > 0]
    if shortfalls:
        total_short = sum(r.shortfall for r in shortfalls)
        cap_blocked = any(r.supply_groups >= r.min_count for r in shortfalls)
        note = (
            " Some constraints had enough single-axis supply, so cross-axis caps or solver limits "
            "prevented meeting them."
            if cap_blocked
            else ""
        )
        items.append(ContextItem(
            "numbers",
            f"{len(shortfalls)} constraint(s) had shortfalls totaling {total_short} images.{note}",
            own=True,
        ))
    for r in res.constraint_reports:
        cap_str = f", max {r.max_count}" if r.max_count is not None else ""
        if r.shortfall > 0 and r.supply_groups >= r.min_count:
            sf_str = (
                f" [SHORTFALL {r.shortfall} — prevented by cross-axis caps or solver limits, "
                "not single-axis supply]"
            )
        elif r.shortfall > 0:
            sf_str = f" [SHORTFALL {r.shortfall}]"
        else:
            sf_str = " [ok]"
        items.append(ContextItem(
            "identity",
            f"{r.axis}={r.value}: selected {r.selected_count} (min {r.min_count}{cap_str}; "
            f"supply {r.supply_groups} groups){sf_str}",
            prefix="Quota: ",
        ))
    for ax_key, counts in res.balance_summary.items():
        bits = ", ".join(f"{vk}={cnt}" for vk, cnt in counts.items() if cnt > 0)
        if bits:
            items.append(ContextItem("identity", f"{ax_key}: {bits}", prefix="Distribution: "))

    items.append(ContextItem(
        "numbers",
        f"Fixed quota set: write [[filter:{keep_ref}]] in your reply so the user can inspect it in Gallery, "
        "click Save as Label, or click Export this Set.",
        own=True,
    ))
    return Outcome(items)


# --- propose_plan ------------------------------------------------------------------


class PlanStepArg(_Args):
    kind: Literal[
        "ensure_scores",
        "create_axes",
        "tag_attributes",
        "find_near_duplicates",
        "solve_quota",
        "visual_audit",
        "backfill_quota",
        "make_set",
        "apply_action",
    ]
    title: str = Field(min_length=1, max_length=120)
    params: dict = Field(default_factory=dict)


class ProposePlanArgs(_Args):
    title: str = Field(min_length=1, max_length=120)
    goal: str = Field(min_length=1, max_length=500)
    steps: list[PlanStepArg] = Field(min_length=1, max_length=12)


async def _propose_plan(db: AsyncSession, ds: Dataset, args: ProposePlanArgs, ctx: ToolCtx) -> Outcome:
    if ctx.in_wakeup:
        return _fail(
            "Cannot propose a new plan during an automated plan update; "
            "wait for the user to ask in chat."
        )
    from backend.models import Chat
    from backend.services import analyst_plan_service

    chat = await db.get(Chat, ctx.chat_id)
    raw = {
        "title": args.title,
        "goal": args.goal,
        "steps": [s.model_dump() for s in args.steps],
    }
    res = await analyst_plan_service.validate_and_dry_run_plan(
        db, ds, chat, raw, ctx.privacy
    )
    if res.error:
        return _fail(res.error)

    items: list[ContextItem] = [
        ContextItem(
            "numbers",
            f"Plan staged: {len(res.draft['steps'])} step{'s' if len(res.draft['steps']) != 1 else ''} "
            f"(~{res.draft['estimated_tokens']:,} est. tokens).",
            own=True,
        ),
        ContextItem("identity", res.draft["title"], prefix="Plan: "),
    ]
    for st in res.draft["steps"]:
        tier_tag = "Tier 1 (opt-in)" if st["tier"] == 1 else "Tier 0"
        est_note = ""
        est = st.get("estimate") or {}
        if est.get("images"):
            est_note = f", ~{int(est['images']):,} imgs"
        if est.get("tokens"):
            est_note += f", ~{int(est['tokens']):,} tok"
        items.append(ContextItem(
            "numbers",
            f"Step {st['step_index'] + 1} [{st['kind']}, {tier_tag}{est_note}].",
            own=True,
        ))
    for w in res.warnings:
        items.append(ContextItem("numbers", f"Note: {w}", own=True))
    items.append(ContextItem(
        "numbers",
        "The Plan Card will attach to this reply once you finish answering; nothing runs until the user approves it.",
        own=True,
    ))
    return Outcome(items, staged_plan=res.draft)


# --- get_guide ---------------------------------------------------------------------


class GetGuideArgs(_Args):
    topic: str = Field(min_length=1, max_length=64)

    @model_validator(mode="after")
    def _normalize_topic(self) -> "GetGuideArgs":
        self.topic = self.topic.strip().lower()
        if not self.topic:
            raise ValueError("Topic must not be blank.")
        return self


async def _get_guide(db: AsyncSession, ds: Dataset, args: GetGuideArgs, ctx: ToolCtx) -> Outcome:
    from backend.services import analyst_guides

    available = {g.topic: g for g in analyst_guides.offered_guides(ctx.privacy)}
    guide = available.get(args.topic)
    if guide is None:
        if args.topic == "plan" and not PLAN_DRAFTING_ENABLED:
            return _fail("The 'plan' guide is not available yet.")
        if args.topic in analyst_guides.GUIDES:
            return _fail(
                f"The {args.topic!r} guide is not available under this chat's privacy settings."
            )
        opts = ", ".join(available)
        return _fail(
            f"Unknown guide topic. Available topics: {opts}." if opts
            else "No guides are available under this chat's privacy settings."
        )
    return Outcome([ContextItem("numbers", sec, own=True) for sec in guide.render(True)])


def _get_guide_parameters(topics: list[str] | None = None) -> dict:
    from backend.services import analyst_guides

    enum = topics if topics is not None else list(analyst_guides.GUIDES)
    return _object(
        {"topic": {"type": "string", "enum": enum, "description": "Guide topic to load."}},
        ("topic",),
    )


# --- search_docs / read_doc --------------------------------------------------------


class SearchDocsArgs(_Args):
    query: str = Field(min_length=1, max_length=200)
    limit: int = Field(default=6, ge=1, le=12)

    @model_validator(mode="after")
    def _not_blank(self):
        if not self.query.strip():
            raise ValueError("query must not be blank")
        return self


class ReadDocArgs(_Args):
    doc: str = Field(min_length=1, max_length=80)
    section: str | None = Field(default=None, min_length=1, max_length=120)
    offset: int = Field(default=0, ge=0, le=500_000)

    @model_validator(mode="after")
    def _not_blank(self):
        if not self.doc.strip():
            raise ValueError("doc must not be blank")
        if self.section is not None and not self.section.strip():
            raise ValueError("section must not be blank")
        return self


async def _search_docs(db: AsyncSession, ds: Dataset, args: SearchDocsArgs, ctx: ToolCtx) -> Outcome:
    from backend.services import user_docs_service

    hits = user_docs_service.search_docs(args.query, limit=args.limit)
    noun = "match" if len(hits) == 1 else "matches"
    items: list[ContextItem] = [ContextItem(None, f"Docs search: {len(hits)} {noun}.", own=True)]
    if not hits:
        items.append(ContextItem(
            None,
            "No documentation sections matched. Try broader keywords, or call read_doc with a topic slug "
            "(e.g. captioning, gallery, export, scoring, comfyui, settings).",
            own=True,
        ))
        return Outcome(items)
    for hit in hits:
        label = f"{hit.ref} — {hit.doc_title} · {hit.heading}" if hit.anchor else f"{hit.ref} — {hit.doc_title}"
        line = f"{label}: {hit.excerpt}" if hit.excerpt else label
        items.append(ContextItem(None, line, own=True))
    items.append(ContextItem(
        None,
        'Call read_doc(doc="<slug>", section="<anchor>") to read a section in full, '
        "and cite [[doc:...]] references in your reply.",
        own=True,
    ))
    return Outcome(items)


async def _read_doc(db: AsyncSession, ds: Dataset, args: ReadDocArgs, ctx: ToolCtx) -> Outcome:
    from backend.services import user_docs_service

    def _header_for(res: user_docs_service.DocReadResult) -> str:
        if res.mode == "outline":
            return f"Doc outline: [[doc:{res.doc_slug}]] — {res.doc_title}"
        if res.mode == "section":
            range_note = (
                f" (chars {res.offset}–{res.next_offset or res.total_chars} of {res.total_chars})"
                if (res.offset > 0 or res.next_offset is not None)
                else ""
            )
            if res.is_intro:
                return f"Doc: [[doc:{res.doc_slug}]] — {res.doc_title} · Intro{range_note}"
            return f"Doc: [[doc:{res.doc_slug}#{res.anchor}]] — {res.doc_title} · {res.heading}{range_note}"
        return f"Doc: [[doc:{res.doc_slug}]] — {res.doc_title}"

    budget = tool_result_budget("Result of read_doc", ctx.max_chars)
    content_budget = max(400, min(user_docs_service.DEFAULT_READ_MAX_CHARS, budget - 260))
    res = user_docs_service.read_doc(
        args.doc,
        section=args.section,
        offset=args.offset,
        max_chars=content_budget,
    )
    if not res.ok:
        return _fail(res.error or "Documentation page or section not found.")
    header = _header_for(res)
    # Re-budget against the actual rendered header length (+32 chars headroom in case
    # tightening adds a char-range suffix to the header) so `render_tool_result` never
    # drops `res.content`.
    if (len(header) + 3) + (len(res.content) + 3) > budget:
        exact_budget = max(200, budget - (len(header) + 3) - 3 - 32)
        res = user_docs_service.read_doc(
            args.doc,
            section=args.section,
            offset=args.offset,
            max_chars=exact_budget,
        )
        if not res.ok:
            return _fail(res.error or "Documentation page or section not found.")
        header = _header_for(res)
    return Outcome([
        ContextItem(None, header, own=True),
        ContextItem(None, res.content, own=True),
    ])


# --- The registry ------------------------------------------------------------------

_LIMIT = {"type": "integer", "minimum": 1}
_FILTER_SCHEMA = _object({
    "captioned": {"type": "boolean", "description": "true = captioned only; false = uncaptioned."},
    "search": {"type": "string", "maxLength": 200,
               "description": "Case-insensitive text in caption or filename (% and _ wildcards)."},
    "caption_tokens_min": {"type": "integer", "minimum": 0, "maximum": _BIG, "description": "Min caption tokens (>=)."},
    "caption_tokens_max": {"type": "integer", "minimum": 1, "maximum": _BIG, "description": "Max caption tokens (<)."},
    "caption_words_min": {"type": "integer", "minimum": 0, "maximum": _BIG, "description": "Min caption words (>=)."},
    "caption_words_max": {"type": "integer", "minimum": 1, "maximum": _BIG, "description": "Max caption words (<)."},
    "short_side_max": {"type": "integer", "minimum": 1, "maximum": _BIG, "description": "Short side below px (<)."},
    "file_size_min": {"type": "integer", "minimum": 0, "maximum": _MAX_FILE_BYTES, "description": "Min bytes (>=)."},
    "file_size_max": {"type": "integer", "minimum": 0, "maximum": _MAX_FILE_BYTES, "description": "Max bytes (<=)."},
    "mp_min": {"type": "number", "minimum": 0, "maximum": 10_000, "description": "Min megapixels (>=)."},
    "mp_max": {"type": "number", "minimum": 0, "maximum": 10_000, "description": "Max megapixels (<)."},
    "ar_min": {"type": "number", "exclusiveMinimum": 0, "maximum": 1_000, "description": "Min aspect ratio w/h (>=)."},
    "ar_max": {"type": "number", "exclusiveMinimum": 0, "maximum": 1_000, "description": "Max aspect ratio w/h (<)."},
    "format_filter": {"type": "string", "maxLength": 16, "description": "Format, e.g. PNG, JPEG, WEBP."},
    "quality_flag": {"type": "string", "enum": sorted(ALLOWED_FLAG_KEYS), "description": "Quality flag set."},
    "score_field": {"type": "string", "enum": list(SCORE_FIELDS),
                    "description": "Column for min_score/max_score/max_score_lt/score_is_null (default aesthetic_score)."},
    "score_is_null": {"type": "boolean", "description": "true = unscored on score_field."},
    "min_score": {"type": "number", "minimum": -_BIG, "maximum": _BIG, "description": "score_field >= value."},
    "max_score": {"type": "number", "minimum": -_BIG, "maximum": _BIG, "description": "score_field <= value."},
    "max_score_lt": {"type": "number", "minimum": -_BIG, "maximum": _BIG, "description": "score_field < value."},
    "scores": {
        "type": "array",
        "minItems": 1,
        "maxItems": MAX_SCORE_FILTERS,
        "items": _object({
            "field": {"type": "string", "enum": list(SCORE_FIELDS)},
            "min": {"type": "number", "minimum": -_BIG, "maximum": _BIG},
            "max": {"type": "number", "minimum": -_BIG, "maximum": _BIG},
        }, ("field",)),
        "description": "Multiple inclusive score bounds (all must hold). Use for 2+ score columns.",
    },
    "scores_stale": {"type": "boolean", "description": "true = scores predate an edit."},
    "licenses": {"type": "array", "items": {"type": "string", "maxLength": 120}, "minItems": 1,
                 "maxItems": LABELS_MAX, "description": "Effective license ids (e.g. CC-BY-4.0, owned, other:...)."},
    "license_missing": {"type": "boolean", "description": "true = no license; false = has one."},
    "in_rejects": {"type": "boolean", "description": "true = only rejects/; false = exclude rejects/."},
    "subfolder": {"type": "string", "maxLength": 500,
                  "description": "Subfolder and descendants, exact case (\"\" = top level only)."},
    "labels": {"type": "array", "items": {"type": "string", "maxLength": 64}, "minItems": 1,
               "maxItems": LABELS_MAX, "description": "Label names."},
    "label_match": {"type": "string", "enum": ["any", "all"], "description": "Match any (default) or all labels."},
    "label_missing": {"type": "boolean", "description": "true = unlabeled; false = has any label."},
    "detection_class": {"type": "string", "maxLength": 256, "description": "Exact detected class."},
    "detection_label": {"type": "string", "maxLength": 256, "description": "Case-insensitive substring in class."},
    "detection_score_min": {"type": "number", "minimum": 0, "maximum": 1, "description": "Min detection score (0-1, >=)."},
    "detection_score_max": {"type": "number", "minimum": 0, "maximum": 1, "description": "Max detection score (0-1, <)."},
    "detection_score_null": {"type": "boolean", "description": "true = detection has no score."},
    "detection_count_min": {"type": "integer", "minimum": 0, "maximum": 10_000, "description": "Min detections (>=)."},
    "detection_count_max": {"type": "integer", "minimum": 0, "maximum": 10_000, "description": "Max detections (<=)."},
    "mask_coverage_min": {"type": "number", "minimum": 0, "maximum": 1, "description": "Min mask coverage (0-1, >=)."},
    "mask_coverage_max": {"type": "number", "minimum": 0, "maximum": 1, "description": "Max mask coverage (0-1, <)."},
    "caption_match": {"type": "string", "enum": list(CAPTION_MATCH_VALUES),
                      "description": "Caption check (captioned only): no, unchecked, stale, or needs_check."},
    "content_group": {"type": "string", "minLength": 1, "maxLength": 120,
                      "description": "Active content group name (case-insensitive), 'Other / Unmatched', or 'Group N' (never raw ID)."},
    "content_group_filter": {"type": "integer", "minimum": 1, "maximum": IMAGE_NUMBER_MAX,
                             "description": "[[filter:N]] from breakdown(by='content') to combine with other filters."},
    "content_typical": {"type": "string", "enum": ["most", "least"],
                        "description": "Restrict content_group(_filter) to most or least typical 25%."},
    "attributes": {
        "type": "array",
        "minItems": 1,
        "maxItems": 20,
        "items": _object({
            "axis": {"type": "string", "minLength": 1, "maxLength": 64},
            "op": {"type": "string", "enum": list(_ATTR_OPS)},
            "values": {"type": "array", "items": {"type": "string", "maxLength": 64}, "maxItems": 64},
        }, ("axis",)),
        "description": "Attribute clauses (op: in, all, not_in, missing, present).",
    },
    "attr_stale": {"type": "boolean", "description": "Stale attributes filter."},
})

_SORT_BY_SCHEMA = {
    "type": "string",
    "enum": list(ANALYST_SORT_FIELDS),
    "description": "Sort field (e.g. video_order for chronological frames, blur_score, aesthetic_score, filename).",
}
_SORT_ORDER_SCHEMA = {
    "type": "string",
    "enum": ["asc", "desc"],
    "description": "Direction (requires sort_by; default asc for video_order/filename/timestamps, desc for scores/dates).",
}


def _view_images_description(max_images: int) -> str:
    return (
        f"Show up to {max_images} images (pixels follow in the next message). Pass images ([[image:N]]), "
        "filter_number, finding_id, or none (whole dataset). Pass sort_by (e.g. video_order) to view in order."
    )


def _view_images_parameters(max_images: int) -> dict:
    default_limit = min(VIEW_PER_CALL, max_images)
    return _object({
        "images": {"type": "array", "items": {"type": "integer", "minimum": 1, "maximum": IMAGE_NUMBER_MAX},
                   "minItems": 1, "maxItems": max_images, "description": "[[image:N]] numbers."},
        "filter_number": {"type": "integer", "minimum": 1, "maximum": IMAGE_NUMBER_MAX, "description": "[[filter:N]] number."},
        "finding_id": {"type": "string", "maxLength": 64, "description": "[[finding:id]]."},
        "sort_by": _SORT_BY_SCHEMA,
        "sort_order": _SORT_ORDER_SCHEMA,
        "limit": {**_LIMIT, "maximum": max_images, "description": f"Page size (default {default_limit}, max {max_images})."},
        "page": {**_LIMIT, "maximum": PAGES_MAX, "description": "Page (default 1)."},
    })


TOOLS: dict[str, Tool] = {t.name: t for t in (
    # First and argument-free, so the e2e suite's `[[fake:tool]]` (which calls the first
    # tool offered with `{}`) exercises a real tool.
    Tool(
        name="list_snapshots",
        description="List branches and snapshots (newest first) with ids, counts, and branch heads for compare_snapshot.",
        parameters=_object({"limit": {**_LIMIT, "maximum": SNAPSHOTS_MAX, "description": "Max rows (default 10)."}}),
        args=ListSnapshotsArgs, needs=frozenset({"numbers"}), handler=_list_snapshots,
    ),
    Tool(
        name="get_finding",
        description="Details for one finding (including dismissed): numbers, fix, dismissal reason, and tags.",
        parameters=_object({"finding_id": {"type": "string", "description": "Finding id, as in [[finding:id]]."}},
                           ("finding_id",)),
        args=GetFindingArgs, needs=frozenset({"numbers"}), handler=_get_finding,
    ),
    Tool(
        name="sample_captions",
        description="Sample up to 20 captions for finding_id, filter_number (call count_images or make_set first), or whole dataset.",
        parameters=_object({
            "finding_id": {"type": "string", "description": "[[finding:id]]."},
            "filter_number": {"type": "integer", "minimum": 1, "maximum": IMAGE_NUMBER_MAX, "description": "[[filter:N]] number."},
            "limit": {**_LIMIT, "maximum": SAMPLE_MAX, "description": "Count (default 20)."},
            "page": {**_LIMIT, "maximum": PAGES_MAX, "description": "Page (default 1)."},
        }),
        args=SampleCaptionsArgs, needs=frozenset({"captions"}), handler=_sample_captions,
    ),
    Tool(
        name="count_images",
        description="Count images matching filter, or narrow an existing [[filter:N]] (filter_number) with filter — "
                    'e.g. {"filter_number": 2, "filter": {"subfolder": "...", "scores": [...]}}. '
                    "Returns a numbered gallery link [[filter:N]].",
        parameters=_object({
            "filter": _FILTER_SCHEMA,
            "filter_number": {"type": "integer", "minimum": 1, "maximum": IMAGE_NUMBER_MAX,
                              "description": "Existing [[filter:N]] to narrow with filter."},
        }),
        args=CountImagesArgs, needs=frozenset({"numbers"}), handler=_count_images,
    ),
    # Needs numbers only: each detail goes out under its own category, and the filter
    # leaves out and counts what the chat does not share.
    Tool(
        name="get_image",
        description="Full details for one image (size, caption, scores, flags, edits, labels, detections, source, prompts) by [[image:N]] or exact file_name.",
        parameters=_object({
            "image": {"type": "integer", "minimum": 1, "maximum": IMAGE_NUMBER_MAX, "description": "[[image:N]] number."},
            "file_name": {"type": "string", "maxLength": 255, "description": "Exact file name."},
        }),
        args=GetImageArgs, needs=frozenset({"numbers"}), handler=_get_image,
    ),
    # Offered only while every image gate is open too (`vision`, batch F3): the Images
    # category, the provider's Send images, and the model's vision check.
    Tool(
        name="view_images",
        description=_view_images_description(VIEW_PER_REPLY),
        parameters=_view_images_parameters(VIEW_PER_REPLY),
        args=ViewImagesArgs, needs=frozenset({"numbers", "images"}), handler=_view_images, vision=True,
    ),
    Tool(
        name="list_images",
        description="Compact ordered list of images (number, filename, size, video time/shot, sort value) for filter_number, "
                    "finding_id, or whole dataset. Pass sort_by (e.g. video_order, blur_score, aesthetic_score, filename) "
                    "and offset (use returned Next offset to continue).",
        parameters=_object({
            "filter_number": {"type": "integer", "minimum": 1, "maximum": IMAGE_NUMBER_MAX, "description": "[[filter:N]] number."},
            "finding_id": {"type": "string", "maxLength": 64, "description": "[[finding:id]]."},
            "sort_by": _SORT_BY_SCHEMA,
            "sort_order": _SORT_ORDER_SCHEMA,
            "limit": {**_LIMIT, "maximum": LIST_IMAGES_MAX,
                      "description": f"Max rows (default {LIST_IMAGES_DEFAULT}, max {LIST_IMAGES_MAX}; may cap to fit)."},
            "offset": {"type": "integer", "minimum": 0, "maximum": LIST_OFFSET_MAX,
                       "description": "0-based offset (default 0; pass returned Next offset)."},
        }),
        args=ListImagesArgs, needs=frozenset({"numbers"}), handler=_list_images,
    ),
    Tool(
        name="tag_stats",
        description="Tag counts over tag-style captions (most used or containing text).",
        parameters=_object({
            "contains": {"type": "string", "description": "Case-insensitive substring."},
            "limit": {**_LIMIT, "maximum": TAGS_MAX, "description": "Max tags (default 30)."},
        }),
        args=TagStatsArgs, needs=frozenset({"tags"}), handler=_tag_stats,
    ),
    Tool(
        name="compare_snapshot",
        description="Diff snapshot version_id against the live dataset (or against other_version_id).",
        parameters=_object({
            "version_id": {"type": "string", "description": "Snapshot id from list_snapshots."},
            "other_version_id": {"type": "string", "description": "Optional second snapshot id (omit for live diff)."},
        }, ("version_id",)),
        args=CompareSnapshotArgs, needs=frozenset({"numbers"}), handler=_compare_snapshot,
    ),
    # Needs numbers only, as get_image: each name goes out under its own category.
    Tool(
        name="breakdown",
        description="Counts/summaries by: subfolder, label, detection_class, edits, captioned_by, video_frames "
                    "(with [[filter:N]]), generated, content (CLIP groups + custom configs, with [[filter:N]]), "
                    "look_for (with [[filter:N]]), scores, duplicates (with [[image:N]]), or attributes. "
                    "Pass filter_number to count matches alongside totals.",
        parameters=_object({
            "by": {"type": "string", "enum": list(_VIEWS), "description": "Breakdown view."},
            "limit": {**_LIMIT, "maximum": BREAKDOWN_MAX, "description": "Max groups (default 20; duplicates default 10)."},
            "filter_number": {"type": "integer", "minimum": 1, "maximum": IMAGE_NUMBER_MAX,
                              "description": "Optional [[filter:N]] to count matches per group."},
        }, ("by",)),
        args=BreakdownArgs, needs=frozenset({"numbers"}), handler=_breakdown,
    ),
    # Needs numbers only: licenses from Crucible's vocabulary are its own words. Source
    # names and custom license text are `sources` items, left out and counted when that
    # toggle is off. Source URLs and attributions are never read.
    Tool(
        name="source_stats",
        description="Image counts by source and effective license (includes rejects/; omits URLs/attributions).",
        parameters=_object({"limit": {**_LIMIT, "maximum": SOURCES_MAX, "description": "Max entries (default 20)."}}),
        args=SourceStatsArgs, needs=frozenset({"numbers"}), handler=_source_stats,
    ),
    Tool(
        name="search_visual",
        description="Fast read-only approximate CLIP search over stored vectors (phrases, exclude_phrases, and/or "
                    "example_images). Returns fixed set [[filter:N]] plus top and borderline hits.",
        parameters=_object({
            "phrases": {
                "type": "array",
                "items": {"type": "string", "minLength": 1, "maxLength": SEARCH_VISUAL_PHRASE_CHARS},
                "maxItems": SEARCH_VISUAL_PHRASES_MAX,
                "description": "Visual match phrases (max 20).",
            },
            "exclude_phrases": {
                "type": "array",
                "items": {"type": "string", "minLength": 1, "maxLength": SEARCH_VISUAL_PHRASE_CHARS},
                "maxItems": SEARCH_VISUAL_PHRASES_MAX,
                "description": "Visual traits to exclude (max 20).",
            },
            "example_images": {
                "type": "array",
                "items": {"type": "integer", "minimum": 1, "maximum": IMAGE_NUMBER_MAX},
                "maxItems": SEARCH_VISUAL_EXAMPLES_MAX,
                "description": "[[image:N]] visual examples (max 20).",
            },
            "strictness": {
                "type": "string",
                "enum": ["loose", "balanced", "strict"],
                "description": "loose, balanced (default), or strict.",
            },
            "filter_number": {
                "type": "integer",
                "minimum": 1,
                "maximum": IMAGE_NUMBER_MAX,
                "description": "Optional [[filter:N]] scope (call count_images first if needed).",
            },
            "limit": {**_LIMIT, "maximum": SEARCH_VISUAL_LIMIT_MAX, "description": "Top matches shown (default 12, max 30)."},
        }),
        args=SearchVisualArgs, needs=frozenset({"numbers"}), handler=_search_visual,
    ),
    Tool(
        name="find_near_duplicates",
        description="Read-only CPU CLIP near-duplicate search (does not write flags; within each video unless "
                    "across_videos=true). Returns fixed sets [[filter:N]] for extras and all members plus sample groups.",
        parameters=_object({
            "filter_number": {
                "type": "integer",
                "minimum": 1,
                "maximum": IMAGE_NUMBER_MAX,
                "description": "Optional [[filter:N]] scope (call count_images first if needed).",
            },
            "similarity_min": {
                "type": "number",
                "minimum": 0.50,
                "maximum": 1.0,
                "description": "Min CLIP cosine (default 0.96).",
            },
            "include_flagged": {"type": "boolean", "description": "Include already-flagged duplicates (default false)."},
            "across_videos": {"type": "boolean", "description": "Compare across different videos (default false)."},
            "keep_by": {
                "type": "string",
                "enum": ["blur_score", "aesthetic_score", "resolution", "earliest"],
                "description": "Kept image per group (default blur_score = sharpest).",
            },
        }),
        args=FindNearDuplicatesArgs, needs=frozenset({"numbers"}), handler=_find_near_duplicates,
    ),
    Tool(
        name="make_set",
        description="Combine [[filter:N]] numbers (call count_images in parallel first) with all_of (AND), any_of (OR), "
                    "none_of (NOT), optional rank_by or random, and take/take_percent (overall or per group). "
                    "To exclude a flag (e.g. watermark), count it first and pass it in none_of. For look-for runs, "
                    "put 'noes' in all_of OR 'yeses' in none_of (leaves unanswered out; never put 'noes' in none_of "
                    "to keep 'no'). Returns a live filter or fixed set [[filter:N]].",
        parameters=_object({
            "all_of": {
                "type": "array",
                "items": {"type": "integer", "minimum": 1, "maximum": IMAGE_NUMBER_MAX},
                "minItems": 1,
                "maxItems": _MAKE_SET_FILTER_MAX,
                "description": "AND filter numbers (put look-for 'noes' here to keep 'no').",
            },
            "any_of": {
                "type": "array",
                "items": {"type": "integer", "minimum": 1, "maximum": IMAGE_NUMBER_MAX},
                "minItems": 1,
                "maxItems": _MAKE_SET_FILTER_MAX,
                "description": "OR filter numbers (intersected with all_of if both set).",
            },
            "none_of": {
                "type": "array",
                "items": {"type": "integer", "minimum": 1, "maximum": IMAGE_NUMBER_MAX},
                "minItems": 1,
                "maxItems": _MAKE_SET_FILTER_MAX,
                "description": "NOT filter numbers to exclude (e.g. watermark or look-for 'yeses', never 'noes' to keep 'no').",
            },
            "rank_by": {
                "type": "array",
                "minItems": 1,
                "maxItems": _MAKE_SET_RANK_MAX,
                "items": _object({
                    "field": {"type": "string", "enum": list(SCORE_FIELDS),
                              "description": "Higher blur/aesthetic = better; lower noise/watermark = cleaner."},
                    "direction": {"type": "string", "enum": ["desc", "asc"],
                                  "description": "desc (default, highest) or asc (lowest)."},
                }, ("field",)),
                "description": "1-3 score columns averaged by percentile (unscored dropped).",
            },
            "random": {"type": "boolean", "description": "Deterministic shuffle (cannot combine with rank_by)."},
            "take": {"type": "integer", "minimum": 1, "maximum": _MAKE_SET_TAKE_MAX, "description": "Max images to keep."},
            "take_percent": {"type": "number", "exclusiveMinimum": 0, "maximum": 100,
                             "description": "Percent to keep (cannot combine with take)."},
            "per": {"type": "string", "enum": ["folder", "video", "label", "content_group"],
                    "description": "Apply take/take_percent separately per group."},
        }),
        args=MakeSetArgs, needs=frozenset({"numbers"}), handler=_make_set,
    ),
    Tool(
        name="solve_quota",
        description="Build a balanced, deduplicated, diverse fixed set [[filter:N]] meeting multi-axis attribute quotas "
                    "plus ranked runner-ups (call get_guide(topic='attributes') if unsure of options).",
        parameters=_object({
            "target_total": {"type": "integer", "minimum": 1, "maximum": _MAKE_SET_TAKE_MAX,
                             "description": "Target number of images to select."},
            "constraints": {
                "type": "array",
                "maxItems": _QUOTA_CONSTRAINTS_MAX,
                "items": _object({
                    "axis": {"type": "string", "minLength": 1, "maxLength": 64},
                    "value": {"type": "string", "minLength": 1, "maxLength": 64},
                    "min_count": {"type": "integer", "minimum": 0, "maximum": _MAKE_SET_TAKE_MAX},
                    "max_count": {"type": "integer", "minimum": 0, "maximum": _MAKE_SET_TAKE_MAX},
                    "min_percent": {"type": "number", "minimum": 0, "maximum": 100},
                    "max_percent": {"type": "number", "minimum": 0, "maximum": 100},
                }, ("axis", "value")),
                "description": "Per-(axis, value) min/max count or percent quotas.",
            },
            "balance_axes": {"type": "array", "items": {"type": "string", "minLength": 1, "maxLength": 64},
                             "minItems": 1, "maxItems": 20,
                             "description": "Axes to spread picks evenly across."},
            "filter_number": {"type": "integer", "minimum": 1, "maximum": IMAGE_NUMBER_MAX,
                              "description": "Optional [[filter:N]] candidate pool."},
            "exclude_rejects": {"type": "boolean", "description": "Exclude rejects/ images (default true)."},
            "dedupe_similarity": {"type": "number", "minimum": 0.50, "maximum": 1.0,
                                  "description": "CLIP cosine threshold for <=1 pick per group (default 0.96)."},
            "no_dedupe": {"type": "boolean", "description": "Set true to skip near-duplicate grouping."},
            "dedupe_across_videos": {"type": "boolean", "description": "Dedupe across different source videos."},
            "rank_by": {
                "type": "array", "minItems": 1, "maxItems": _MAKE_SET_RANK_MAX,
                "items": _object({
                    "field": {"type": "string", "enum": list(SCORE_FIELDS)},
                    "direction": {"type": "string", "enum": ["desc", "asc"]},
                }, ("field",)),
                "description": "1-3 quality score columns (default aesthetic_score, blur_score).",
            },
            "diversity_weight": {"type": "number", "minimum": 0.0, "maximum": 1.0,
                                 "description": "CLIP diversity weight vs quality (default 0.35)."},
        }, ("target_total",)),
        args=SolveQuotaArgs, needs=frozenset({"numbers", "identity"}), handler=_solve_quota,
        requires_attributes=True,
    ),
    Tool(
        name="propose_plan",
        description="Draft and validate a 1-12 step curation plan (call get_guide(topic='plan') first in Round 1). "
                    "Stages a Plan Card attached to your reply; nothing runs until the user approves it.",
        parameters=_object({
            "title": {"type": "string", "minLength": 1, "maxLength": 120, "description": "Short plan title."},
            "goal": {"type": "string", "minLength": 1, "maxLength": 500, "description": "Curation goal."},
            "steps": {
                "type": "array",
                "minItems": 1,
                "maxItems": 12,
                "items": _object({
                    "kind": {
                        "type": "string",
                        "enum": [
                            "ensure_scores", "create_axes", "tag_attributes",
                            "find_near_duplicates", "solve_quota", "visual_audit",
                            "backfill_quota", "make_set", "apply_action",
                        ],
                    },
                    "title": {"type": "string", "minLength": 1, "maxLength": 120},
                    "params": {"type": "object", "description": "Step params per get_guide('plan')."},
                }, ("kind", "title")),
                "description": "Ordered steps (VRAM rule: ensure_scores before vision steps).",
            },
        }, ("title", "goal", "steps")),
        args=ProposePlanArgs, needs=frozenset({"numbers"}), handler=_propose_plan,
    ),
    # Kept after dataset tools so `list_snapshots` stays tool #0 for e2e `[[fake:tool]]`.
    Tool(
        name="get_guide",
        description="Load syntax or workflow rules for a topic before proposing actions or running attribute workflows.",
        parameters=_get_guide_parameters(),
        args=GetGuideArgs, needs=frozenset({"numbers"}), handler=_get_guide,
    ),
    Tool(
        name="search_docs",
        description="Search Crucible's user docs for features, settings, or workflows; returns [[doc:slug#section]] matches.",
        parameters=_object({
            "query": {"type": "string", "minLength": 1, "maxLength": 200},
            "limit": {**_LIMIT, "maximum": 12},
        }, ("query",)),
        args=SearchDocsArgs, needs=frozenset(), handler=_search_docs,
    ),
    Tool(
        name="read_doc",
        description="Read a Crucible user-doc page or section (outline if long; use section='intro' for a truncated intro and offset from Next: offset=K to continue). Cite [[doc:...]].",
        parameters=_object({
            "doc": {"type": "string", "minLength": 1, "maxLength": 80, "description": "Slug, e.g. captioning."},
            "section": {"type": "string", "minLength": 1, "maxLength": 120, "description": "Optional anchor/heading (or 'intro')."},
            "offset": {"type": "integer", "minimum": 0, "maximum": 500_000, "description": "Character offset to continue a truncated section (from Next: offset=K)."},
        }, ("doc",)),
        args=ReadDocArgs, needs=frozenset(), handler=_read_doc,
    ),
)}


def offered(
    privacy: dict[str, bool],
    vision: bool = False,
    *,
    has_attributes: bool = False,
) -> list[Tool]:
    """The tools this chat's privacy allows, in registry order. `vision` is whether every
    image gate is open (`analyst_images.image_gate`); a `vision` tool needs it.
    `has_attributes` gates attribute-only tools (`solve_quota`) so datasets without axes
    pay zero schema overhead."""
    from backend.services import analyst_guides

    has_guides = bool(analyst_guides.offered_guides(privacy))
    return [
        t for t in TOOLS.values()
        if all(privacy.get(c) for c in t.needs)
        and (vision or not t.vision)
        and (has_attributes or not t.requires_attributes)
        and (PLAN_DRAFTING_ENABLED or t.name != "propose_plan")
        and (t.name != "get_guide" or has_guides)
    ]


def tool_specs(
    privacy: dict[str, bool],
    vision: bool = False,
    *,
    max_images: int | None = None,
    has_attributes: bool = False,
) -> list[dict]:
    """The `tools` a request offers under this privacy. A tool's description and schema
    are Crucible's own text; nothing about the dataset is in them. `max_images` sizes
    `view_images`'s per-send schema without mutating the registry."""
    from backend.services import analyst_guides

    cap = max_images if max_images is not None else VIEW_PER_REPLY
    guide_topics = [g.topic for g in analyst_guides.offered_guides(privacy)]
    out: list[dict] = []
    for t in offered(privacy, vision, has_attributes=has_attributes):
        if t.name == "view_images":
            out.append({"type": "function", "function": {
                "name": t.name,
                "description": _view_images_description(cap),
                "parameters": _view_images_parameters(cap),
            }})
        elif t.name == "get_guide":
            out.append({"type": "function", "function": {
                "name": t.name,
                "description": t.description,
                "parameters": _get_guide_parameters(guide_topics),
            }})
        else:
            out.append(t.spec())
    return out


def _validation_message(exc: ValidationError, *, tool_name: str | None = None) -> str:
    # Field and message only: never the input, which is the model's own text anyway.
    parts = []
    misplaced_count_key = False
    misplaced_filter_number = False
    inline_filter_tool: str | None = None
    sample_sort_hint = False
    for err in exc.errors(include_input=False, include_url=False)[:5]:
        loc = err.get("loc") or ()
        where = ".".join(str(p) for p in loc) or "arguments"
        parts.append(f"{where}: {err.get('msg', 'invalid')}")
        if err.get("type") == "extra_forbidden":
            if len(loc) == 1:
                key = str(loc[0])
                if tool_name == "count_images" and key in ToolFilter.model_fields:
                    misplaced_count_key = True
                elif tool_name in ("sample_captions", "list_images", "view_images") and (
                    key == "filter" or key in ToolFilter.model_fields
                ):
                    inline_filter_tool = tool_name
                elif tool_name == "sample_captions" and key in ("sort_by", "sort_order"):
                    sample_sort_hint = True
            elif tool_name == "count_images" and tuple(str(p) for p in loc) == ("filter", "filter_number"):
                misplaced_filter_number = True
    msg = "; ".join(parts)
    if misplaced_count_key:
        msg += '. Put filter fields inside the "filter" object (e.g. {"filter": {...}}).'
    if misplaced_filter_number:
        msg += '. Put "filter_number" at the top level alongside "filter", not inside "filter".'
    if inline_filter_tool:
        takes = (
            "images, finding_id, or filter_number"
            if inline_filter_tool == "view_images"
            else "finding_id or filter_number"
        )
        msg += (
            f". {inline_filter_tool} takes {takes} (not an inline filter). "
            "Call count_images(filter={...}) first, then pass its filter_number."
        )
    if sample_sort_hint:
        msg += ". sample_captions does not take sort_by/sort_order; use list_images or view_images for ordered browsing."
    return msg


async def run_tool(
    db: AsyncSession, ds: Dataset, name: str, arguments: str, privacy: dict[str, bool],
    max_chars: int | None = None, *, chat_id: str, vision: bool = False, images_left: int = 0,
    images_window_capped: bool = False, max_images: int = VIEW_PER_REPLY,
    has_attributes: bool = False, in_wakeup: bool = False,
) -> ToolRender:
    """Run one tool call and render its result through the privacy filter, at most
    `max_chars` (the send's `Sizing.tool_result_chars`). Never raises for anything the
    model sent; an unexpected failure is logged and reported as one. A tool may number
    images and filters in `chat_id`'s numbering (`analyst_refs`): flushed here, committed
    by the caller with the call's row. `vision` is whether every image gate was open at
    the send, and `images_left` how many more images the reply may be shown (batch F3):
    the images a result may carry come back in `ToolRender.images`."""
    title = f"Result of {name}" if name in TOOLS else "Result of the tool call"
    tool = TOOLS.get(name)
    if tool is None:
        # An action called as a tool (G2d's trials: Gemma 4 12B called `look_for` so in
        # five of eight runs, read "There is no tool" as "it cannot be done", and wrote no
        # block): say what it is and how to write it, as the prompt does.
        from backend.services import analyst_actions, analyst_guides

        if privacy.get("numbers") and name in analyst_actions.offered(privacy):
            block = (
                "crucible-content-groups" if name == "update_content_groups"
                else "crucible-recaption" if name == "recaption"
                else "crucible-actions"
            )
            topic = analyst_guides.action_to_guide_topic(name)
            if topic is not None and any(g.topic == topic for g in analyst_guides.offered_guides(privacy)):
                return render_tool_result(title, [], privacy, error=(
                    f"{name} is an action, not a tool. Call get_guide(topic={topic!r}) for the exact "
                    f"{block} block format, then write that block at the end of your reply; "
                    "it runs only once the user confirms it."))
            return render_tool_result(title, [], privacy, error=(
                f"{name} is an action, not a tool. Write it in a {block} block at the "
                "end of your reply, as your instructions show; it runs only once the user confirms it."))
        return render_tool_result(title, [], privacy, error=(
            f"There is no tool called {name[:60]!r}. The tools are: "
            + ", ".join(t.name for t in offered(privacy, vision, has_attributes=has_attributes)) + "."))
    if tool not in offered(privacy, vision, has_attributes=has_attributes):
        if tool.name == "propose_plan" and not PLAN_DRAFTING_ENABLED:
            return render_tool_result(title, [], privacy, error=(
                "Plan drafting is not enabled in this chat yet."))
        if tool.requires_attributes and not has_attributes and tool in offered(privacy, vision, has_attributes=True):
            return render_tool_result(title, [], privacy, error=(
                "This tool is not available yet: this dataset has no attribute axes defined."))
        if tool in offered(privacy, True, has_attributes=has_attributes):
            return render_tool_result(title, [], privacy, error=(
                "This tool is not available in this chat: images cannot be sent to this model now."))
        return render_tool_result(title, [], privacy, error=(
            "This tool is not available in this chat: the user does not share what it reads."))
    try:
        raw = json.loads(arguments) if (arguments or "").strip() else {}
    except (ValueError, RecursionError):  # deeply nested JSON exhausts the parser's stack
        return render_tool_result(title, [], privacy, error="The arguments were not valid JSON.")
    if not isinstance(raw, dict):
        return render_tool_result(title, [], privacy, error="The arguments must be a JSON object.")
    try:
        args = tool.args.model_validate(raw, context={"max_images": max_images})
    except ValidationError as exc:
        return render_tool_result(
            title, [], privacy, error="Invalid arguments: " + _validation_message(exc, tool_name=name)
        )
    try:
        outcome = await tool.handler(
            db, ds, args,
            ToolCtx(privacy=privacy, chat_id=chat_id, images_left=images_left,
                    images_window_capped=images_window_capped, max_images_per_reply=max_images,
                    max_chars=max_chars, in_wakeup=in_wakeup),
        )
    except Exception:  # noqa: BLE001 — the model gets an error, the log gets the detail
        logger.error("Analyst tool %s failed for dataset %s", name, ds.id, exc_info=True)
        return render_tool_result(title, [], privacy, error="The tool failed inside Crucible; see the log.")
    return render_tool_result(title, outcome.items, privacy, error=outcome.error, max_chars=max_chars,
                              images_ok=vision, staged_plan=outcome.staged_plan)
