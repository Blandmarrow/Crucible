"""Content groups (M12 batch H, H2a): the dataset's images grouped by what they show, by
spherical k-means over their stored CLIP vectors (`services/content_grouping.py`).

- **One grouping per dataset** (batch H's ruling 6): `dataset_id` is unique, and Regroup
  deletes the old grouping before it writes the new one, so a filter on a replaced group
  matches nothing.
- **A grouping pins its images when it is made**: one `content_group_members` row per image
  that had a vector, with its cosine to its group's centre and its rank from the centre out.
  The Health page counts what changed since (images added, removed, or with a vector cleared
  by a pixel edit) rather than moving images between groups.
- **Not mirrored on `VersionImageState`**, by batch G's ruling 19: a grouping records what
  one run found, as `look_for_results` does, not something about the image, so a restore
  neither reads nor writes it and no mirror guard lists it.
- **No foreign key to the image**, as `look_for_results`: every read joins `images` on the
  grouping's dataset, so a deleted or moved image simply drops out. The grouping cascades
  with its dataset; its groups with it, and their members with them.

See docs/dev/analyst/content-groups.md.
"""
from datetime import datetime
from uuid import uuid4

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Index, Integer, String, text
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base


class ContentCustomConfig(Base):
    """Saved per-dataset user-chosen content group setup (Decision 22).

    Survives switching back to Auto grouping. Carries no foreign key to `images`
    (deleted example images are skipped cleanly) and is not mirrored on
    `VersionImageState`, matching `content_groupings`.
    """

    __tablename__ = "content_custom_configs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    dataset_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("datasets.id", ondelete="CASCADE"), nullable=False
    )
    # List of {"name": str, "phrases": list[str], "exclude_phrases": list[str], "example_image_ids": list[str], "enabled": bool}.
    groups: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    # "off" | "loose" | "balanced" | "strict"
    strictness: Mapped[str] = mapped_column(String(16), nullable=False, default="loose")
    # False: linked exclusive partition; True: independent per-group CLIP searches (images can overlap).
    independent: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("0"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )

    __table_args__ = (Index("uq_content_custom_configs_dataset", "dataset_id", unique=True),)


class ContentGrouping(Base):
    __tablename__ = "content_groupings"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    dataset_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("datasets.id", ondelete="CASCADE"), nullable=False
    )
    # "auto" (spherical k-means) or "custom" (user-chosen groups, Decision 22).
    mode: Mapped[str] = mapped_column(String(16), nullable=False, default="auto", server_default="auto")
    # NULL for auto; "off" | "loose" | "balanced" | "strict" for custom.
    strictness: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # False: linked exclusive partition; True: independent per-group CLIP searches (images can overlap).
    independent: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("0"))
    # The number of groups made; the count rule's k (auto), or custom groups + optional Other.
    k: Mapped[int] = mapped_column(Integer, nullable=False)
    # The dataset's images, and those of them with a vector, when it was grouped.
    image_total: Mapped[int] = mapped_column(Integer, nullable=False)
    vector_count: Mapped[int] = mapped_column(Integer, nullable=False)
    # How long the grouping took, k-means and names (or custom scoring), for the record.
    seconds: Mapped[float] = mapped_column(Float, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)

    # One grouping per dataset (ruling 6); a second Regroup racing the first fails here
    # rather than leaving two.
    __table_args__ = (Index("uq_content_groupings_dataset", "dataset_id", unique=True),)


class ContentGroup(Base):
    __tablename__ = "content_groups"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    grouping_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("content_groupings.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # 0-based: largest first for auto; user order with Other pinned last for custom.
    index: Mapped[int] = mapped_column(Integer, nullable=False)
    # "auto" | "custom" | "other"
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default="auto", server_default="auto")
    # The group's size when grouped. The Typical filter's quarters are cut from this and
    # the stored ranks, so they stay put as images come and go.
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    # Up to three caption terms (auto, NULL for "Group N"), or user-chosen name / "Other / Unmatched".
    name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # `Tags` or `Captions` for auto; `Custom` for custom/other.
    category: Mapped[str] = mapped_column(String(16), nullable=False)
    # The name's terms with their share in the group and in the rest of the dataset:
    # `[{"term", "group", "rest"}]`, for the page's "why this name".
    terms: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    # Match phrases, exclude phrases, and valid example image IDs used when grouped (empty for auto/other).
    phrases: Mapped[list] = mapped_column(JSON, nullable=False, default=list, server_default="[]")
    exclude_phrases: Mapped[list] = mapped_column(JSON, nullable=False, default=list, server_default="[]")
    example_image_ids: Mapped[list] = mapped_column(JSON, nullable=False, default=list, server_default="[]")


class ContentGroupMember(Base):
    __tablename__ = "content_group_members"

    group_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("content_groups.id", ondelete="CASCADE"), primary_key=True
    )
    image_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # The cosine to the group's centre, and the 0-based place from the centre out.
    cosine: Mapped[float] = mapped_column(Float, nullable=False)
    rank: Mapped[int] = mapped_column(Integer, nullable=False)

    # The gallery filter and the summary find a member through the key (`group_id`,
    # `image_id`); the ends of a group through (`group_id`, `rank`). No index on `image_id`
    # alone: no read uses one (the H2a review), and every regroup would write it.
    __table_args__ = (Index("ix_content_group_members_group_rank", "group_id", "rank"),)
