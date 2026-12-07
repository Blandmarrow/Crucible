"""The caption check's request (M12 phase 5b). See services/caption_check.py."""
from datetime import datetime, timezone

from pydantic import BaseModel, Field, field_validator


class CaptionCheckRequest(BaseModel):
    """Start a caption check. Deliberately not `extra="forbid"`: the job's stored config is
    this request plus keys the caller adds (`retry_of`, the analyst's action id), and a
    retry validates that config back into this model."""

    dataset_id: str
    provider_id: str
    model: str = Field(min_length=1)
    # None checks the dataset; a list checks those images only, and an empty list checks
    # nothing (it never widens to the dataset).
    image_ids: list[str] | None = None
    # Ask again about captions whose verdict is current; off, only unchecked and stale
    # ones are asked.
    recheck_all: bool = False
    # With `recheck_all`: skip images whose verdict was made at or after this time (naive
    # UTC). Set by a retry of a stopped re-check, to the stopped job's start, so the retry
    # asks only what that job did not reach.
    checked_before: datetime | None = None
    label: str | None = Field(default=None, max_length=200)

    @field_validator("checked_before")
    @classmethod
    def _naive_utc(cls, value: datetime | None) -> datetime | None:
        # `caption_match_at` is stored naive UTC; an aware time compares against it as UTC.
        if value is not None and value.tzinfo is not None:
            return value.astimezone(timezone.utc).replace(tzinfo=None)
        return value
