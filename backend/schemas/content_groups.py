"""Content groups (M12 batch H, H2a). See services/content_groups_service.py."""
from pydantic import BaseModel

from backend.schemas import UtcDatetime


class ContentGroupsRequest(BaseModel):
    dataset_id: str


class ContentTermOut(BaseModel):
    """One of a name's terms: its share of the group's captioned images, and of the rest's."""

    term: str
    group: float
    rest: float


class ContentGroupOut(BaseModel):
    id: str
    # 0-based, largest first when grouped; "Group N" is `index + 1`.
    index: int
    # NULL when the captions give no name: the page shows "Group N".
    name: str | None
    category: str
    terms: list[ContentTermOut]
    # The size when grouped, which the Typical quarters are cut from, and the members
    # still in the dataset now.
    size: int
    live_size: int
    # `live_size` over every group's `live_size`.
    share: float
    # Up to 12 live members nearest the centre, nearest first, and up to 12 farthest,
    # farthest first.
    most_typical: list[str]
    least_typical: list[str]


class ContentGroupingOut(BaseModel):
    id: str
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
    # A grouping needs at least this many vectors.
    min_vectors: int
    # NULL until the dataset is grouped; then `changed` and `groups` are filled.
    grouping: ContentGroupingOut | None
    changed: ContentChangedOut | None
    groups: list[ContentGroupOut]


class ContentGroupRefOut(BaseModel):
    """One group, for the gallery chip: a 404 says a regroup replaced it."""

    id: str
    dataset_id: str
    index: int
    name: str | None
