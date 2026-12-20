"""Look-for runs (M12 batch G, rulings 13 to 19): a vision model asked "does this image
show <phrase>?" about every image in a scope, its answers kept with the run.

- **A run pins its images and their order when it is made**: one `look_for_results` row per
  image, ranked by a CLIP text search over the stored vectors, images without a vector
  last (ruling 18). A trial asks the first rows; "Run the rest" asks the rows with no
  answer yet. Rewording makes a new run, never an edit of this one.
- **The answers are not mirrored on `VersionImageState`** (ruling 19): they record what a
  run found, as a job's `result_data` does, not something about the image, so a restore
  neither reads nor writes them. CLAUDE.md's join-table rule is about rows that *are* image
  data (labels, detections) and does not reach these, so `look_for_results` needs no mirror
  and no entry in a mirror guard.
- **No foreign key to the image**, as `chat_refs`: a restore re-inserts a deleted image
  under its old id, and its answer applies again. Every read joins `images`, so a deleted
  image simply drops out. The run cascades with its dataset; its results with the run.

See docs/dev/analyst/look-for.md.
"""
from datetime import datetime
from uuid import uuid4

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base

# The longest phrase or "not this": the chat's quoted argument holds 64 (`chat_actions.arg`).
PHRASE_MAX = 64
ANSWERS = ("yes", "no", "failed")


class LookForRun(Base):
    __tablename__ = "look_for_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    dataset_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("datasets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    phrase: Mapped[str] = mapped_column(String(PHRASE_MAX), nullable=False)
    # The optional "not this" (ruling 14); NULL when none was given.
    exclude: Mapped[str | None] = mapped_column(String(PHRASE_MAX), nullable=True)
    # SET NULL, so deleting a provider keeps the run's answers; `model` stays as asked.
    provider_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("openai_providers.id", ondelete="SET NULL"), nullable=True
    )
    model: Mapped[str] = mapped_column(String(255), nullable=False)
    # The configuration the answers were made with, as the caption check's
    # `config_label` writes it: the model, thinking on or off, the image side.
    config: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # The scope as it was given: `{"image_ids": [...]}` or `{}` for the whole dataset,
    # plus `"description"`, the words the dialog or card showed. For the record only:
    # the results rows are the scope.
    scope: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    # How many images the trial asks; 0 when the run started on every image.
    trial_size: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Whether a CLIP text search ordered the images; False when CLIP was unavailable.
    ordered: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # The analyst action that started the run, if one did (G2c). No foreign key: the
    # run outlives its chat.
    chat_action_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # The run's newest job (the trial, then the rest), for the dialog's progress.
    last_job_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)


class LookForResult(Base):
    __tablename__ = "look_for_results"

    run_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("look_for_runs.id", ondelete="CASCADE"), primary_key=True
    )
    image_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # 0-based place in the run's order: CLIP rank first, unranked images after.
    rank: Mapped[int] = mapped_column(Integer, nullable=False)
    # The CLIP cosine the order came from; NULL for an image without a vector.
    clip_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    # NULL until asked, then `yes`, `no` or `failed` (a failure is asked again by "Run
    # the rest").
    answer: Mapped[str | None] = mapped_column(String(8), nullable=True)
    logodds: Mapped[float | None] = mapped_column(Float, nullable=True)
    answered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (
        # The gallery filter's EXISTS looks a run's answers up by image.
        Index("ix_look_for_results_image", "image_id"),
        Index("ix_look_for_results_run_rank", "run_id", "rank"),
        # Serves `sample_yes`, `matched_ids`, and selective `look_for_run` filters
        # without scanning every non-matching row in the run (Scale pass 2).
        Index("ix_look_for_results_run_answer_rank", "run_id", "answer", "rank"),
    )
