from datetime import datetime
from uuid import uuid4

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, JSON, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.database import Base


class DatasetBranch(Base):
    __tablename__ = "dataset_branches"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    dataset_id: Mapped[str] = mapped_column(String(36), ForeignKey("datasets.id", ondelete="CASCADE"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    head_version_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("dataset_versions.id", use_alter=True, name="fk_branch_head", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    versions: Mapped[list["DatasetVersion"]] = relationship(
        "DatasetVersion",
        back_populates="branch",
        foreign_keys="DatasetVersion.branch_id",
        cascade="all, delete-orphan",
    )

    __table_args__ = (
        Index("uq_branch_dataset_name", "dataset_id", "name", unique=True),
    )


class DatasetVersion(Base):
    __tablename__ = "dataset_versions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    dataset_id: Mapped[str] = mapped_column(String(36), ForeignKey("datasets.id", ondelete="CASCADE"), nullable=False, index=True)
    branch_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("dataset_branches.id", ondelete="SET NULL"), nullable=True, index=True)
    parent_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("dataset_versions.id", ondelete="SET NULL"), nullable=True)
    name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    description: Mapped[str] = mapped_column(Text, default="")
    image_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="manual")
    is_pinned: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # The health report's findings when the snapshot was taken, as
    # [{"id", "count", "severity"}] (M12). NULL for a snapshot taken before the column
    # existed, or when the report failed: the Health page then shows "no baseline".
    findings_summary: Mapped[list | None] = mapped_column(JSON, nullable=True)

    branch: Mapped["DatasetBranch | None"] = relationship(
        "DatasetBranch",
        back_populates="versions",
        foreign_keys=[branch_id],
    )
    # passive_deletes: version_image_states.version_id has ondelete="CASCADE" and
    # PRAGMA foreign_keys=ON is set per connection, so the DB deletes state rows —
    # the ORM must not load thousands of them just to delete a version.
    image_states: Mapped[list["VersionImageState"]] = relationship(
        "VersionImageState",
        back_populates="version",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class VersionImageState(Base):
    __tablename__ = "version_image_states"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    version_id: Mapped[str] = mapped_column(String(36), ForeignKey("dataset_versions.id", ondelete="CASCADE"), nullable=False, index=True)
    image_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)

    filename: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    original_filename: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    subfolder: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    file_path: Mapped[str] = mapped_column(String(1024), nullable=False, default="")
    file_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)

    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    file_size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    format: Mapped[str | None] = mapped_column(String(16), nullable=True)

    caption_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    quality_flags: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # Threshold values that produced `quality_flags` (Decision 25 Step 15).
    # Mirrored and restored alongside `quality_flags` so restoring an older snapshot
    # never leaves newer threshold numbers attached to restored older flags;
    # deliberately not diffed (`quality_flags` itself carries the visible change).
    flag_thresholds: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    # Quality scores — same rule as the provenance and lineage blocks below: a
    # score column added to `Image` without a mirror here is silently blanked by
    # the next restore. Nothing recomputes a technical score (quality scoring is
    # a manual job, and `score_coverage["technical"]` counts `blur_score` alone),
    # so a snapshot is the only record of an old one. All ten are mirrored.
    nsfw_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    aesthetic_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Not bookkeeping, and so not a `captioned_by`-style exemption: without this
    # mirror a restore writes a snapshot's LAION score onto a row whose marker
    # still reads "v2_5", silently disarming a guard that gates image *deletion*.
    aesthetic_model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    blur_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    noise_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    uniformity_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    watermark_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    color_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    saturation_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    luminance_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    style_similarity_score: Mapped[float | None] = mapped_column(Float, nullable=True)

    # The bit that qualifies the ten scores above: True when the image's pixels
    # were rewritten in place after they were measured. It travels with them —
    # a snapshot restoring stale scores without the flag would silently declare
    # them trustworthy. Mutable state, so it is diffed as well as mirrored.
    scores_stale: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")

    # Pixel-revision token mirrored alongside `Image.pixel_tag` (M13 Phase 3).
    # Restored with the pixels (and reconciled in Pass 3b on failed writes) so
    # restored attributes match their pixels' staleness state; deliberately not
    # diffed (`processing_history` and `attributes` already show the visible change).
    pixel_tag: Mapped[str | None] = mapped_column(String(16), nullable=True)

    dino_layer_scores: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    generation_metadata: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    # Provenance mirror — must stay in step with the Image columns of the same
    # name, or a snapshot restore silently wipes source/license information.
    source_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    source_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    license: Mapped[str | None] = mapped_column(String(64), nullable=True)
    attribution: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_meta: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    processing_history: Mapped[list | None] = mapped_column(JSON, nullable=True)
    sort_order: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Frame lineage mirror — same rule as the provenance block above: a column
    # added to `Image` without a mirror here is silently wiped by a restore.
    # No FK on source_video_id, matching `image_id`: a snapshot outlives the
    # image it names (deleted, or moved to another dataset), and it must survive
    # its source video's deletion (which is exactly when the lineage record is
    # worth the most).
    source_video_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    source_timestamp_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source_shot_index: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Label mirror. Labels hang off `image_labels`, not off a column on `Image`,
    # but the rule is the same one: a restore rebuilds the dataset's state, so an
    # unmirrored attachment is silently dropped by it.
    #
    # **Ids, not names.** A *rename* means "same concept, new spelling" — with
    # ids a restore reattaches the concept under its current name for free, where
    # names would name a label that no longer exists. A *delete* is a deliberate
    # removal of a concept, and with ids a restore honestly drops the assignment
    # rather than resurrecting it. Storing both is worse than either: a rename
    # would flip the blob for every image at once and produce a full-dataset
    # "modified" diff for a vocabulary edit that changed no image.
    #
    # NOT NULL with a `'[]'` server_default rather than nullable, so pre- and
    # post-migration rows do not differ on a NULL/`[]` split. Stored **sorted**,
    # because the diff compares with `!=` and an unsorted list would report a
    # reorder as a change. No FK, matching `image_id`/`source_video_id` above:
    # a snapshot must survive the deletion of what it names.
    label_ids: Mapped[list] = mapped_column(
        JSON, nullable=False, default=list, server_default=text("'[]'")
    )

    # Detection mirror (GPT-026) — the second join-shaped attachment, `detections`
    # rows rather than a column. Their geometry is normalized to the pixels it was
    # measured on, so it qualifies the pixels exactly as the scores do: a restore
    # that brought back older pixels and left a later crop's boxes framed the
    # wrong picture.
    #
    # One canonical dict per row (`detection_service.serialize_detection`:
    # label/bbox/score/model/task/mask/detected_at — no ids, no derived
    # `mask_area`), stored **sorted** because the diff compares with `!=`.
    #
    # **Nullable with no server default, unlike `label_ids`, on purpose.** NULL
    # means "not recorded" — a row that predates this column — and a restore
    # leaves that image's detections alone. A `'[]'` default would read as
    # "recorded: none" and wipe every detection on restoring an old snapshot; a
    # backfill from today's rows would multiply storage across every snapshot
    # and record geometry in a pixel frame the snapshot may never have had.
    # Every snapshot written since records a list (`[]` for none).
    detections: Mapped[list | None] = mapped_column(JSON, nullable=True)

    # Caption-check mirror (M12 5b): the five `Image.caption_match_*` columns as one
    # dict, `version_service.caption_match_mirror`'s shape — `{}` for an unchecked
    # image, else `{verdict, logodds, model, hash, at}`. A verdict describes a caption
    # and pixels together, so it travels with them through a restore.
    #
    # **Nullable with no server default, as `detections` is and for its reason**: NULL
    # means "not recorded" (a snapshot from before this column), and a restore leaves
    # that image's verdict alone. Every snapshot written since records a dict.
    caption_match: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    # First-class dataset attributes mirror (M13 Phase 3): keyed canonically by
    # `axis_key` -> sorted list of serialized value dicts (`attribute_service.serialize_attributes`).
    # **Nullable with no server default**: NULL means a pre-Phase-3 snapshot (restore
    # leaves live attributes alone); every snapshot written since records a dict (`{}`
    # when an image has no attributes). Reconciled in Pass 3b on failed content writes
    # (PM-032) because framing/visual attributes qualify the pixels on disk.
    attributes: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    is_present: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    version: Mapped["DatasetVersion"] = relationship("DatasetVersion", back_populates="image_states")
