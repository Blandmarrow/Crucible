"""Content groups (M12 batch H, Decision 22). See services/content_groups_service.py."""
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from backend.schemas import UtcDatetime
from backend.services.content_grouping import (
    MAX_CUSTOM_GROUPS,
    MAX_EXAMPLES_PER_GROUP,
    MAX_PHRASES_PER_GROUP,
)

Strictness = Literal["off", "loose", "balanced", "strict"]
GroupKind = Literal["auto", "custom", "other"]
GroupingMode = Literal["auto", "custom"]
ExampleState = Literal["ok", "no_vector", "missing"]


class ContentGroupsRequest(BaseModel):
    dataset_id: str


class CustomGroupSpec(BaseModel):
    """One user-chosen content group: display name, optional CLIP phrases, optional exclude
    phrases, and optional example IDs."""

    name: str
    phrases: list[str] = Field(default_factory=list)
    exclude_phrases: list[str] = Field(default_factory=list)
    example_image_ids: list[str] = Field(default_factory=list)
    enabled: bool = True

    @field_validator("name")
    @classmethod
    def _clean_name(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("Group name cannot be empty")
        if len(s) > 120:
            raise ValueError("Group name must be 120 characters or fewer")
        return s

    @field_validator("phrases")
    @classmethod
    def _clean_phrases(cls, v: list[str]) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        for raw in v:
            s = raw.strip()
            if not s or s in seen:
                continue
            if len(s) > 200:
                raise ValueError("Each match phrase must be 200 characters or fewer")
            seen.add(s)
            out.append(s)
        if len(out) > MAX_PHRASES_PER_GROUP:
            raise ValueError(f"A group can have at most {MAX_PHRASES_PER_GROUP} match phrases")
        return out

    @field_validator("exclude_phrases")
    @classmethod
    def _clean_exclude_phrases(cls, v: list[str]) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        for raw in v:
            s = raw.strip()
            if not s or s in seen:
                continue
            if len(s) > 200:
                raise ValueError("Each exclude phrase must be 200 characters or fewer")
            seen.add(s)
            out.append(s)
        if len(out) > MAX_PHRASES_PER_GROUP:
            raise ValueError(f"A group can have at most {MAX_PHRASES_PER_GROUP} exclude phrases")
        return out

    @field_validator("example_image_ids")
    @classmethod
    def _clean_examples(cls, v: list[str]) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        for raw in v:
            s = raw.strip()
            if not s or s in seen:
                continue
            seen.add(s)
            out.append(s)
        if len(out) > MAX_EXAMPLES_PER_GROUP:
            raise ValueError(f"A group can have at most {MAX_EXAMPLES_PER_GROUP} example images")
        return out


def _validate_unique_names(groups: list[CustomGroupSpec]) -> None:
    seen: set[str] = set()
    for g in groups:
        key = g.name.casefold()
        if key in seen:
            raise ValueError(f"Duplicate group name: {g.name}")
        seen.add(key)


class ContentCustomConfigIn(BaseModel):
    dataset_id: str
    groups: list[CustomGroupSpec] = Field(default_factory=list, max_length=MAX_CUSTOM_GROUPS)
    strictness: Strictness | None = None
    independent: bool = False

    @model_validator(mode="after")
    def _check_config(self) -> "ContentCustomConfigIn":
        _validate_unique_names(self.groups)
        enabled_count = sum(1 for g in self.groups if g.enabled)
        if self.strictness == "off":
            if self.independent:
                raise ValueError("Strictness 'off' cannot be used in independent mode")
            if enabled_count == 1:
                raise ValueError("Strictness 'off' cannot be used with a single custom group")
        return self


class ContentCustomConfigOut(BaseModel):
    dataset_id: str
    groups: list[CustomGroupSpec]
    strictness: Strictness
    independent: bool = False
    example_states: dict[str, ExampleState]
    updated_at: UtcDatetime | None


class ContentCustomRunRequest(BaseModel):
    dataset_id: str
    groups: list[CustomGroupSpec] | None = Field(default=None, max_length=MAX_CUSTOM_GROUPS)
    strictness: Strictness | None = None
    independent: bool | None = None

    @model_validator(mode="after")
    def _check_run(self) -> "ContentCustomRunRequest":
        if self.groups is not None:
            enabled_count = sum(1 for g in self.groups if g.enabled)
            if enabled_count < 1:
                raise ValueError("At least one enabled custom group is required")
            _validate_unique_names(self.groups)
            if self.strictness == "off":
                if self.independent:
                    raise ValueError("Strictness 'off' cannot be used in independent mode")
                if not self.independent and enabled_count == 1:
                    raise ValueError("Strictness 'off' cannot be used with a single custom group")
        return self


class ContentCandidateItem(BaseModel):
    id: str
    filename: str
    subfolder: str
    has_vector: bool


class ContentCandidatesOut(BaseModel):
    items: list[ContentCandidateItem]
    total: int


class ContentTermOut(BaseModel):
    """One of a name's terms: its share of the group's captioned images, and of the rest's."""

    term: str
    group: float
    rest: float


class ContentGroupOut(BaseModel):
    id: str
    # 0-based: largest first for auto; user order with Other pinned last for custom.
    index: int
    kind: GroupKind = "auto"
    # NULL when auto captions give no name: the page shows "Group N".
    name: str | None
    category: str
    terms: list[ContentTermOut]
    # Custom mode: match phrases, exclude phrases, and valid example image IDs used when grouped.
    phrases: list[str] = Field(default_factory=list)
    exclude_phrases: list[str] = Field(default_factory=list)
    example_image_ids: list[str] = Field(default_factory=list)
    # The size when grouped, which the Typical quarters are cut from, and the members
    # still in the dataset now.
    size: int
    live_size: int
    # `live_size` over every group's `live_size`.
    share: float
    # Up to 12 live members nearest the centre (or clearest Other), and up to 12 farthest.
    most_typical: list[str]
    least_typical: list[str]


class ContentGroupingOut(BaseModel):
    id: str
    mode: GroupingMode = "auto"
    strictness: Strictness | None = None
    independent: bool = False
    k: int
    image_total: int
    vector_count: int
    seconds: float
    created_at: UtcDatetime


class ContentChangedOut(BaseModel):
    """What changed since the grouping: images with a vector it does not hold, members gone
    from the dataset, and members whose vector a pixel edit cleared."""

    added: int
    removed: int
    cleared: int


class ContentSummaryOut(BaseModel):
    dataset_id: str
    # The dataset's images now, and those with a stored CLIP vector.
    image_total: int
    with_vector: int
    # Minimum vectors for Auto (30) and Custom (1).
    min_vectors: int
    min_custom_vectors: int = 1
    has_custom_config: bool = False
    clip_text_available: bool = True
    # NULL until the dataset is grouped; then `changed` and `groups` are filled.
    grouping: ContentGroupingOut | None
    changed: ContentChangedOut | None
    groups: list[ContentGroupOut]
    # Unique live images present in the active grouping (equals sum of `live_size` in
    # linked/auto mode, and the de-duplicated count in independent mode).
    live_grouped: int = 0


class ContentGroupRefOut(BaseModel):
    """One group, for the gallery chip: a 404 says a regroup replaced it."""

    id: str
    dataset_id: str
    index: int
    kind: GroupKind = "auto"
    name: str | None
