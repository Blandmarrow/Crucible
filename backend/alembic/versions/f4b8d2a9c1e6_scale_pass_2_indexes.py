"""scale pass 2 indexes

Adds three targeted indexes backed by Pass 2 scaling benchmarks:
- `ix_images_dataset_captioned_at` on `images(dataset_id, captioned_at)` for
  `similar_captions_service.by_recent`
- `ix_look_for_results_run_answer_rank` on `look_for_results(run_id, answer, rank)`
  for `sample_yes`, `matched_ids`, and selective `look_for_run` filters
- `ix_background_jobs_type_status` on `background_jobs(job_type, status)` for
  in-flight job lookups

Revision ID: f4b8d2a9c1e6
Revises: e9a3c5f1b8d2
Create Date: 2026-12-20

"""
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f4b8d2a9c1e6"
down_revision: str | Sequence[str] | None = "e9a3c5f1b8d2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_images_dataset_captioned_at",
        "images",
        ["dataset_id", "captioned_at"],
    )
    op.create_index(
        "ix_look_for_results_run_answer_rank",
        "look_for_results",
        ["run_id", "answer", "rank"],
    )
    op.create_index(
        "ix_background_jobs_type_status",
        "background_jobs",
        ["job_type", "status"],
    )


def downgrade() -> None:
    op.drop_index("ix_background_jobs_type_status", table_name="background_jobs")
    op.drop_index("ix_look_for_results_run_answer_rank", table_name="look_for_results")
    op.drop_index("ix_images_dataset_captioned_at", table_name="images")
