"""Pydantic filter models, filter merging, and validation messages for analyst tools."""
import json
from typing import Annotated, Literal

from pydantic import Field, ValidationError, model_validator

from backend import licenses
from backend.schemas.health import MAX_SCORE_FILTERS, SCORE_FIELDS, FilterSpec
from backend.services import analyst_refs
from backend.services.analyst_tools.contracts import IMAGE_NUMBER_MAX, _Args

_BIG = 100_000
_MAX_FILE_BYTES = 10**12
LABELS_MAX = 20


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
