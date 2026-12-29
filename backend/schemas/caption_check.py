"""The caption check's request (M12 phase 5b). See services/caption_check.py."""
from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from backend.schemas.openai_provider import VisionProbeEntry
from backend.utils import ALLOWED_FLAG_KEYS


class CaptionCheckScope(BaseModel):
    """Which images a caption check covers, as captioning scopes a caption job: the preview
    counts it and a start (`CaptionCheckRequest`) adds what to ask about on top. Every field
    here is applied by one query builder in `services/caption_check.py`, so a preview's count
    is what the same scope starts."""

    dataset_id: str
    # None checks the dataset; a list checks those images only, and an empty list checks
    # nothing (it never widens to the dataset). Ids stay held to `dataset_id`.
    image_ids: list[str] | None = None
    # An exact subfolder match, as captioning's; ignored when `image_ids` is given.
    subfolder: str | None = None
    # Skip images with any of these quality flags set; applies with ids too.
    exclude_flags: list[str] | None = None
    # Only images scored at least this; an unscored image is left out. Applies with ids too.
    min_aesthetic_score: float | None = None

    @field_validator("exclude_flags")
    @classmethod
    def _validate_flags(cls, v: list[str] | None) -> list[str] | None:
        if v is not None:
            invalid = [f for f in v if f not in ALLOWED_FLAG_KEYS]
            if invalid:
                raise ValueError(f"Unknown flag keys: {invalid}")
        return v


class CaptionCheckRequest(CaptionCheckScope):
    """Start a caption check. Deliberately not `extra="forbid"`: the job's stored config is
    this request plus keys the caller adds (`retry_of`, the analyst's action id), and a
    retry validates that config back into this model. So every field has a default."""

    provider_id: str
    model: str = Field(min_length=1)
    # Ask again about captions whose verdict is current; off, only unchecked and stale
    # ones are asked.
    recheck_all: bool = False
    # Ask only about captions answered "no": a current "no" only, since a stale one is
    # unchecked-or-changed (the 2026-12-07 ruling). A scope of its own, so not with
    # `recheck_all`.
    answered_no: bool = False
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

    @model_validator(mode="after")
    def _one_mode(self) -> "CaptionCheckRequest":
        if self.recheck_all and self.answered_no:
            raise ValueError("Pick recheck_all or answered_no, not both.")
        return self


class CaptionCheckPreviewOut(BaseModel):
    """How many captioned images a scope holds, and how many of them each start would ask:
    `needs_check` (unchecked or stale) by default, `answered_no` (a current "no") with
    `answered_no`, `captioned` with `recheck_all`."""

    captioned: int
    needs_check: int
    answered_no: int


class CheckModelOut(BaseModel):
    """One model's logprobs-probe verdict on a provider."""

    model: str
    ok: bool
    vision_ok: bool | None = None
    thinking: Literal["off", "on"] | None = None
    checked_at: str
    detail: str
    # The configuration the check was measured with (ruling 11): see `caption_check.is_measured`.
    measured: bool = False


class CheckProviderOut(BaseModel):
    """A provider the caption check may send images to."""

    id: str
    name: str
    host: str
    default_model: str
    is_remote: bool
    is_billed: bool
    # The image's long side as sent: the measured side, or the provider's smaller cap.
    side: int
    max_image_px: int = 1024
    warning: str | None = None
    vision_probe: dict[str, VisionProbeEntry] = Field(default_factory=dict)
    models: list[CheckModelOut]


class CheckOptionsOut(BaseModel):
    providers: list[CheckProviderOut]
    # How many providers exist with Send images off, so an empty list can say why.
    images_off: int
