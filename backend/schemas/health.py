"""The health report and dataset notes (M12 phase 1). See docs/dev/analyst/health.md."""
import json
import math
from datetime import datetime
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend import licenses
from backend.schemas import UtcDatetime
from backend.services.notes_service import NOTES_CAP_MAX
from backend.utils import MAX_LABEL_FILTER_IDS, parse_and_validate_attr_filter

Severity = Literal["error", "warn", "info"]

# The score columns a filter may name: `services/image_filters.py::_ALLOWED_SCORE_FIELDS`, kept
# here so schemas can validate them without importing the service at load.
# `test_analyst_tools.py` checks the two sets match.
SCORE_FIELDS: tuple[str, ...] = (
    "aesthetic_score", "blur_score", "noise_score", "uniformity_score", "watermark_score",
    "color_score", "saturation_score", "luminance_score", "style_similarity_score",
)
_SCORE_FIELD_SET = frozenset(SCORE_FIELDS)
_BIG = 100_000
_MAX_FILE_BYTES = 10**12
MAX_SCORE_FILTERS = 20
MAX_LICENSE_FILTERS = 50
_FLOAT_FILTER_FIELDS = (
    "min_score", "max_score", "max_score_lt", "mp_min", "mp_max", "ar_min", "ar_max",
    "detection_score_min", "detection_score_max", "mask_coverage_min", "mask_coverage_max",
)


class FilterSpec(BaseModel):
    """The images a finding, tool or attached gallery filter is about, covering all 46
    fields of `ImageFilterParams`.

    Typed and closed (`extra="forbid"`), never a URL or a raw string: the Health page
    sends it to `GET /images/` as it is, and phase 2's buttons, phase 3's tools and
    attached gallery filters take the same object. Every field must exist on
    `ImageFilterParams` with the same meaning; `backend/tests/test_health_findings.py`
    checks that.
    """

    model_config = ConfigDict(extra="forbid")

    captioned: bool | None = None
    search: str | None = Field(default=None, max_length=500)
    min_score: float | None = Field(default=None, ge=-_BIG, le=_BIG, allow_inf_nan=False)
    max_score: float | None = Field(default=None, ge=-_BIG, le=_BIG, allow_inf_nan=False)
    max_score_lt: float | None = Field(default=None, ge=-_BIG, le=_BIG, allow_inf_nan=False)
    score_field: str | None = Field(default=None, max_length=64)
    score_is_null: bool | None = None
    quality_flag: str | None = Field(default=None, max_length=64)
    file_size_min: int | None = Field(default=None, ge=0, le=_MAX_FILE_BYTES)
    file_size_max: int | None = Field(default=None, ge=0, le=_MAX_FILE_BYTES)
    mp_min: float | None = Field(default=None, ge=0, le=10_000, allow_inf_nan=False)
    mp_max: float | None = Field(default=None, ge=0, le=10_000, allow_inf_nan=False)
    ar_min: float | None = Field(default=None, gt=0, le=1_000, allow_inf_nan=False)
    ar_max: float | None = Field(default=None, gt=0, le=1_000, allow_inf_nan=False)
    short_side_max: int | None = Field(default=None, ge=1, le=_BIG)
    scores_stale: bool | None = None
    in_rejects: bool | None = None
    format_filter: str | None = Field(default=None, max_length=16)
    # JSON array of {field, min?, max?}; validated here because `_apply_image_filters`
    # silently drops invalid JSON or unknown fields.
    score_filters: str | None = Field(default=None, max_length=10_000)
    # Batch B (decision 21's batch B amendment). `subfolder` is the folder and every one
    # below it; "" is the top-level folder only.
    subfolder: str | None = Field(default=None, max_length=500)
    source_video_id: str | None = Field(default=None, max_length=64)
    detection_label: str | None = Field(default=None, max_length=256)
    detection_label_exact: str | None = Field(default=None, max_length=256)
    detection_score_min: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    detection_score_max: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    detection_score_null: bool | None = None
    mask_coverage_min: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    mask_coverage_max: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    detection_count_min: int | None = Field(default=None, ge=0, le=10_000)
    detection_count_max: int | None = Field(default=None, ge=0, le=10_000)
    caption_words_min: int | None = Field(default=None, ge=0, le=_BIG)
    caption_words_max: int | None = Field(default=None, ge=1, le=_BIG)
    caption_tokens_min: int | None = Field(default=None, ge=0, le=_BIG)
    caption_tokens_max: int | None = Field(default=None, ge=1, le=_BIG)
    license_filter: str | None = Field(default=None, max_length=10_000)
    license_missing: bool | None = None
    label_filter: str | None = Field(default=None, max_length=10_000)
    label_match: Literal["any", "all"] | None = None
    label_missing: bool | None = None
    # A `Literal` here though `ImageFilterParams` takes a plain `str`: a spec is built by
    # Crucible or validated from a tool call, so a bad value never reaches the 400.
    caption_match: Literal["no", "unchecked", "stale", "needs_check"] | None = None
    # Batch G: a look-for run's answers. `look_for_answer` defaults to "yes" there too.
    look_for_run: str | None = Field(default=None, max_length=64)
    look_for_answer: Literal["yes", "no"] | None = None
    # Batch H: a content group, or its quarter nearest or farthest from the centre.
    content_group: str | None = Field(default=None, max_length=64)
    content_typical: Literal["most", "least"] | None = None
    # Decision 25 Step 6 + M13 Phase 3: a fixed image set built by an analyst tool,
    # optionally narrowed to `keep`, `extra`, or `runner_up` members (omitted = all).
    image_set: str | None = Field(default=None, max_length=64)
    image_set_part: Literal["keep", "extra", "runner_up"] | None = None
    # M13 Phase 3: first-class dataset attribute clauses & staleness filter.
    attr_filter: str | None = Field(default=None, max_length=10_000)
    attr_stale: bool | None = None

    @model_validator(mode="after")
    def _check_spec(self):
        for name in _FLOAT_FILTER_FIELDS:
            val = getattr(self, name)
            if val is not None and not math.isfinite(val):
                raise ValueError(f"{name} must be a finite number")
        if self.look_for_answer is not None and not self.look_for_run:
            raise ValueError("look_for_answer requires look_for_run")
        if self.content_typical is not None and not self.content_group:
            raise ValueError("content_typical requires content_group")
        if self.image_set_part is not None and not self.image_set:
            raise ValueError("image_set_part requires image_set")
        if self.score_filters is not None:
            try:
                parsed = json.loads(self.score_filters)
            except ValueError as exc:
                raise ValueError("score_filters must be valid JSON") from exc
            if not isinstance(parsed, list) or len(parsed) > MAX_SCORE_FILTERS:
                raise ValueError(f"score_filters must be a JSON array of at most {MAX_SCORE_FILTERS} entries")
            for item in parsed:
                if not isinstance(item, dict) or item.get("field") not in _SCORE_FIELD_SET:
                    raise ValueError("each score_filters entry needs a valid score field")
                for bound in ("min", "max"):
                    v = item.get(bound)
                    if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float))
                                          or not math.isfinite(v) or not (-_BIG <= v <= _BIG)):
                        raise ValueError(f"score_filters {bound} must be a finite number")
        license_ids: list[str] = []
        if self.license_filter is not None:
            try:
                parsed = json.loads(self.license_filter)
            except ValueError as exc:
                raise ValueError("license_filter must be valid JSON") from exc
            if not isinstance(parsed, list) or len(parsed) > MAX_LICENSE_FILTERS:
                raise ValueError(f"license_filter must be a JSON array of at most {MAX_LICENSE_FILTERS} entries")
            if any(not isinstance(x, str) or not licenses.normalize_license(x) for x in parsed):
                raise ValueError("license_filter must be a JSON array of non-empty valid licenses")
            license_ids = parsed
        if self.license_missing is True and license_ids:
            raise ValueError("license_missing=true cannot be combined with license_filter")
        label_ids: list[str] = []
        if self.label_filter is not None:
            try:
                parsed = json.loads(self.label_filter)
            except ValueError as exc:
                raise ValueError("label_filter must be valid JSON") from exc
            if not isinstance(parsed, list) or any(not isinstance(x, str) or not x.strip() for x in parsed):
                raise ValueError("label_filter must be a JSON array of non-empty strings")
            if len(parsed) > MAX_LABEL_FILTER_IDS:
                raise ValueError(f"label_filter accepts at most {MAX_LABEL_FILTER_IDS} ids")
            label_ids = parsed
        if self.label_missing is True and label_ids:
            raise ValueError("label_missing=true cannot be combined with label_filter")
        if self.attr_filter is not None:
            try:
                parse_and_validate_attr_filter(self.attr_filter)
            except HTTPException as exc:
                raise ValueError(str(exc.detail)) from exc
        return self


class FindingFix(BaseModel):
    """The existing tool that fixes a finding: a dataset page (a pane `PageType`) and
    the button text."""

    page: str
    label: str


class Finding(BaseModel):
    id: str
    severity: Severity
    title: str
    # What `count` and `total` count: images, distinct tags, or duplicate groups.
    unit: Literal["images", "tags", "groups"] = "images"
    count: int
    total: int
    numbers: dict = Field(default_factory=dict)
    # None when no single filter selects the affected images (tags used once, spread
    # aspect ratios); the finding then has no "Show images".
    filter_spec: FilterSpec | None = None
    fix: FindingFix | None = None
    # Coarse state, stored with a dismissal so the report can tell when it got worse.
    fingerprint: dict = Field(default_factory=dict)
    # The count in the current branch head's snapshot; None when there is no baseline.
    # 0 when the baseline exists and did not have this finding.
    was: int | None = None
    # Set on a dismissed finding, and on one that came back because it got worse.
    dismissal: "DismissalOut | None" = None
    resurfaced: bool = False


class DismissalOut(BaseModel):
    note_id: str
    reason: str
    permanent: bool
    dismissed_at: UtcDatetime
    # The count when it was dismissed.
    count_then: int | None = None


class Baseline(BaseModel):
    version_id: str
    version_name: str | None
    created_at: UtcDatetime
    # True for a snapshot taken before findings were recorded, or whose report failed.
    missing: bool = False


class ResolvedFinding(BaseModel):
    """A finding the baseline had and the current report does not."""

    id: str
    severity: Severity
    was: int


class HealthSummary(BaseModel):
    error: int = 0
    warn: int = 0
    info: int = 0


class OutdatedFlagOut(BaseModel):
    """One score-derived quality flag whose stored values were made with an earlier threshold."""

    check: Literal["blur", "noise", "uniformity", "watermark", "nsfw"]
    finding_id: str
    label: str
    setting_key: str
    current_threshold: float
    recorded_min: float | None = None
    recorded_max: float | None = None
    has_legacy: bool = False
    outdated_count: int
    before_count: int
    after_count: int
    changed_count: int
    before_outside_rejects: int
    after_outside_rejects: int
    skipped_stale_count: int = 0


class HealthReport(BaseModel):
    dataset_id: str
    findings: list[Finding]
    dismissed: list[Finding]
    resolved: list[ResolvedFinding] = Field(default_factory=list)
    outdated_flags: list[OutdatedFlagOut] = Field(default_factory=list)
    summary: HealthSummary
    baseline: Baseline | None = None
    computed_at: UtcDatetime


class DismissRequest(BaseModel):
    finding_id: str = Field(..., min_length=1, max_length=64)
    reason: str = Field("", max_length=500)
    permanent: bool = False


# --- Notes -------------------------------------------------------------------

DatasetNoteSection = Literal["preference", "decision", "open_item"]
AppNoteSection = Literal["about_me"]


class NoteItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    section: str
    text: str
    position: int
    decided_at: UtcDatetime | None = None
    finding_id: str | None = None
    permanent: bool = False
    # The chat whose accepted proposal added it; null when the user wrote it.
    source_chat_id: str | None = None
    created_at: UtcDatetime
    updated_at: UtcDatetime
    deleted_at: UtcDatetime | None = None


class NotesOut(BaseModel):
    items: list[NoteItemOut]
    used_chars: int
    cap_chars: int


class DatasetNoteCreate(BaseModel):
    section: DatasetNoteSection
    text: str = Field(..., min_length=1, max_length=NOTES_CAP_MAX)
    decided_at: datetime | None = None


class AppNoteCreate(BaseModel):
    section: AppNoteSection = "about_me"
    text: str = Field(..., min_length=1, max_length=NOTES_CAP_MAX)


class NoteUpdate(BaseModel):
    text: str | None = Field(None, min_length=1, max_length=NOTES_CAP_MAX)
    position: int | None = Field(None, ge=0)
    # Absent = leave unchanged; an explicit null clears it (read via model_fields_set).
    decided_at: datetime | None = None


Finding.model_rebuild()
