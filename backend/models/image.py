from datetime import datetime
import secrets
from typing import Any
from uuid import uuid4

from sqlalchemy import BigInteger, Boolean, DateTime, Float, ForeignKey, Index, Integer, JSON, LargeBinary, String, Text, UniqueConstraint, event
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.database import Base
from backend.utils import caption_hash, count_caption_tokens


class Image(Base):
    __tablename__ = "images"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    # `index=True` is `ix_images_dataset_id`. **Do not drop or rename it as redundant.**
    # Nine other indexes start with `dataset_id` and any of them can answer
    # `WHERE dataset_id = ?`, but this is the only one that lists a dataset's rows in
    # table (`rowid`) order, and the Stats scans are pinned to it by name for that order
    # (`dataset_service._stats_scan`, decision 15). A pin to a missing index is an error,
    # not a slowdown: the Stats page would fail. `backend/tests/test_stats_plan.py` guards it.
    dataset_id: Mapped[str] = mapped_column(String(36), ForeignKey("datasets.id", ondelete="CASCADE"), nullable=False, index=True)
    filename: Mapped[str] = mapped_column(String(512), nullable=False)
    original_filename: Mapped[str] = mapped_column(String(512), default="")
    subfolder: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    # Indexed for the equality lookup the file browser does per file: every
    # move, rename and delete under `routers/filesystem.py` asks "is there a row
    # at this exact path?" once per affected file, and without an index each of
    # those is a full scan of `images`. The videos twin is `ix_videos_file_path`.
    file_path: Mapped[str] = mapped_column(String(1024), nullable=False, index=True)
    thumbnail_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    is_auto_named: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")

    # Dimensions
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    file_size_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    format: Mapped[str | None] = mapped_column(String(16), nullable=True)

    # Dedup
    phash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)

    # Timestamps
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    # Quality scores
    nsfw_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    aesthetic_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Which model produced `aesthetic_score`: "laion" (CLIP ViT-L/14 + LAION's
    # sac+logos+ava1 MLP) or "v2_5" (SigLIP-so400m + Aesthetic Predictor V2.5).
    # The two produce non-comparable distributions, and two consumers act
    # destructively on the score — `aesthetic_min` omits images at export and
    # `rankForKeepBest` *deletes* them — so the marker is a safety device, not
    # bookkeeping.
    #
    # NULL is load-bearing: the invariant is `aesthetic_score IS NOT NULL` ⟺
    # `aesthetic_model IS NOT NULL`, established by migration a5e1b7c3d9f0's
    # backfill and maintained by the single write site in `routers/quality.py`.
    # Hence no `default=""` (an empty string recreates exactly the ambiguity the
    # backfill removed), and no Enum or CHECK — a future learned head writes
    # `head:{uuid}` here.
    #
    # `info["qualifies"]` enrols it in the rebuild-path guards of
    # `backend/tests/test_video_lineage_mirrors.py`, which are otherwise derived
    # by the `*_score` suffix and so cannot see a column named like this one.
    aesthetic_model: Mapped[str | None] = mapped_column(
        String(64), nullable=True, info={"qualifies": "aesthetic_score"}
    )
    blur_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    noise_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    uniformity_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    watermark_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    color_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    saturation_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    luminance_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    style_similarity_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    clip_embedding: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True, deferred=True)
    dino_embedding: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True, deferred=True)
    dino_layer_embeddings: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True, deferred=True)
    dino_layer_scores: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    quality_flags: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    # Which threshold value produced each score-derived flag in `quality_flags`
    # (Decision 25 Step 15): e.g. {"blur_threshold": 100.0, "noise_threshold": 15.0,
    # "uniformity_threshold": 12.0, "watermark_threshold": 0.6, "nsfw_threshold": 0.5}.
    # Optional "watermark_source": "detection" marks a watermark flag written by
    # detection grounding rather than CLIP `watermark_score`. NULL on unscored or
    # pre-migration rows. Mirrored on `VersionImageState` and carried on every
    # rebuild path; deliberately excluded from snapshot diff comparisons so
    # re-flagging does not list images whose flags did not change.
    flag_thresholds: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)

    # AI generation metadata (PNG text chunks from SD/ComfyUI/Flux)
    generation_metadata: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    # Source & license provenance. All nullable: NULL/"" means "inherit the
    # dataset default" (resolved at read time by licenses.resolve_provenance).
    # Materialize concrete values on cross-dataset copy/move, or the image
    # silently re-inherits the destination dataset's unrelated default.
    source_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    source_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    license: Mapped[str | None] = mapped_column(String(64), nullable=True)
    attribution: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Long tail from scraper sidecars: scrape date, post id, uploader, raw payload.
    # Deferred like the embedding blobs — it can be several KB per row and only the
    # single-image endpoints and snapshot creation read it. Every reader must
    # `undefer` it: a lazy load on an async session raises MissingGreenlet.
    source_meta: Mapped[dict | None] = mapped_column(JSON, nullable=True, deferred=True)

    # Frame lineage: set only on images produced by video frame extraction.
    # Plain indexed columns rather than keys inside `source_meta`, which is
    # deferred=True (the MissingGreenlet trap) and unindexable — the
    # "frames from video X" filter and group-by-video both need real queries.
    # FK is SET NULL: deleting a source video must never destroy curated frames,
    # so a frame outlives its video with the timestamp and shot index intact.
    #
    # Derivatives do NOT inherit lineage: crop/upscale/LUT/detection-crop copy
    # only the five provenance keys via `licenses.copy_provenance`, so a *new*
    # derived image has all three NULL. The hazard is the **replace** mode of
    # those same operations, which mutates the row in place and therefore keeps
    # its lineage while the pixels are no longer the extracted frame. Any
    # re-extraction pass must skip or warn on a frame with a non-empty
    # `processing_history`.
    source_video_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("videos.id", ondelete="SET NULL"), nullable=True, index=True
    )
    source_timestamp_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source_shot_index: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Log of destructive replace operations: [{op, params..., at}]
    processing_history: Mapped[list | None] = mapped_column(JSON, nullable=True)

    # Set by every path that rewrites this image's pixels in place (resize,
    # crop, LUT, upscale, detection crop, frame re-extraction) — the scores above
    # were measured against pixels that no longer exist. `blur_score` is Laplacian
    # variance against a fixed threshold, so it is resolution-dependent and a
    # score from a 1024px triage frame is systematically wrong for the 4K frame
    # that replaced it. Cleared only by a scoring run that refreshes every score
    # the row actually carries (`routers/quality.py`).
    #
    # Deliberately NOT named `*_score`: `SCORE_COLUMNS` in
    # `backend/tests/test_video_lineage_mirrors.py` is suffix-derived and would
    # enrol a boolean in the float-seeding guards.
    scores_stale: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")

    # Opaque token rotated purely in memory inside `utils.record_in_place` whenever
    # an image's pixels are rewritten in place (M13 Phase 3). `image_attributes` rows
    # stamp this value on write so staleness is a pure SQL comparison with zero SQL
    # inside `record_in_place` (PM-013). Nullable so pre-migration rows need no backfill;
    # new rows receive a fresh token on creation so copy-mode derivatives diverge from
    # their parent's copied attributes automatically.
    pixel_tag: Mapped[str | None] = mapped_column(
        String(16).evaluates_none(), nullable=True, default=lambda: secrets.token_hex(8)
    )

    # Manual sort order (NULL = no custom order set; NULLS LAST when sorting)
    sort_order: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)

    # Caption
    caption_text: Mapped[str] = mapped_column(Text, default="")
    # GPT-2 BPE token count of caption_text, kept in sync by the attribute listener below.
    # Removes caption tokenization from Stats/gallery hot paths. NULL only for legacy rows
    # not yet backfilled; consumers coalesce NULL to 0.
    caption_token_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # `utils.caption_hash` of caption_text, kept by the same listener. A caption-check
    # verdict is stale when the hash it was given (`caption_match_hash`) is not this one.
    # NULL only on a row built without a caption_text assignment, which has no caption.
    caption_hash: Mapped[str | None] = mapped_column(String(16), nullable=True)
    caption_style: Mapped[str] = mapped_column(String(32), default="")
    captioned_by: Mapped[str] = mapped_column(String(128), default="")
    captioned_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    # Caption check (M12 5b, `docs/dev/analyst/caption-check.md`): a vision model asked
    # "does this image show: {caption}?". Deliberately NOT named `*_score`, so they stay out
    # of `utils.score_columns` and the quality job's `scores_stale` clear predicate, which
    # could never refresh them. Stale is a comparison, never a flag:
    # `caption_match_hash IS NOT caption_hash` (`utils.caption_match_clause`). A pixel rewrite
    # NULLs `caption_match_hash` in `utils.record_in_place`. Mirrored on snapshots as the one
    # JSON column `VersionImageState.caption_match`.
    caption_match_logodds: Mapped[float | None] = mapped_column(Float, nullable=True)
    caption_match_verdict: Mapped[str | None] = mapped_column(String(8), nullable=True)  # "yes" | "no"
    # The configuration asked: the provider's model, thinking off or on, the image side.
    caption_match_model: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # `caption_hash` of the caption as sent, so an edit made while the question was in
    # flight reads as stale.
    caption_match_hash: Mapped[str | None] = mapped_column(String(16), nullable=True)
    caption_match_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    @property
    def has_dino_layer_embeddings(self) -> bool:
        return self.dino_layer_embeddings is not None

    dataset: Mapped["Dataset"] = relationship("Dataset", back_populates="images")  # noqa: F821 — SQLAlchemy resolves the string forward ref via its registry

    __table_args__ = (
        Index("ix_images_dataset_aesthetic", "dataset_id", "aesthetic_score"),
        Index("ix_images_dataset_blur", "dataset_id", "blur_score"),
        Index("ix_images_dataset_similarity", "dataset_id", "style_similarity_score"),
        Index("ix_images_dataset_subfolder", "dataset_id", "subfolder"),
        Index("ix_images_dataset_sort_order", "dataset_id", "sort_order"),
        Index("ix_images_dataset_caption_tokens", "dataset_id", "caption_token_count"),
        Index("ix_images_dataset_created_at", "dataset_id", "created_at"),
        Index("ix_images_dataset_caption", "dataset_id", "caption_text"),
        # The Stats cache check, `dataset_service._image_validator`: count and
        # newest `updated_at` both come off this index with no table row (M9
        # stage 11). It also serves the gallery's `updated_at` sort.
        Index("ix_images_dataset_updated_at", "dataset_id", "updated_at"),
        # Serves `similar_captions_service.by_recent` (`ORDER BY captioned_at DESC LIMIT N`)
        # without a full-dataset TEMP B-TREE sort (Scale pass 2).
        Index("ix_images_dataset_captioned_at", "dataset_id", "captioned_at"),
        # Frame lineage in video order. Covers the filter-then-order shape
        # ("frames from video X", sorted by timeline — the dominant use). It
        # does not cover the unfiltered whole-dataset lineage sort, which an
        # earlier comment here claimed: the index leads with `source_video_id`,
        # so that sort is a full sort (`backend/tests/test_image_sort_plan.py`).
        # `ix_images_source_video_id` is now a redundant prefix of this; dropping
        # it would touch the delete-video NULLing UPDATE and `frames-summary`, so
        # it stays for now.
        Index("ix_images_source_video_timeline", "source_video_id", "source_timestamp_ms"),
        # No index on (dataset_id, license): every license filter runs on the
        # *effective* license, COALESCE(images.license, datasets.license), which is
        # not sargable against one. See migration b5e8d2a7c9f4.
        UniqueConstraint("dataset_id", "filename", name="uq_dataset_filename"),
    )


@event.listens_for(Image.caption_text, "set")
def _sync_token_count(target, value, oldvalue, initiator):
    """Keep caption_hash and caption_token_count in sync on every ORM assignment to caption_text.

    Covers all 12+ write sites (manual edits, captioning jobs, bulk edit, find/replace,
    import/rescan, tag consolidation, version restore) and the Image(caption_text=...)
    constructor. Raw SQL / update(Image) writes to caption_text bypass this and leave
    both derived columns stale, silently — so captions must always be written via ORM
    attribute assignment. No such bulk-update write exists today, and
    `backend/tests/test_caption_match.py` fails CI on one.

    The hash comes first: it cannot fail, and a caption-check verdict reads its staleness
    from it.
    """
    target.caption_hash = caption_hash(value)
    target.caption_token_count = count_caption_tokens(value)
