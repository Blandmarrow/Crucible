"""Look-for runs (M12 batch G). See services/look_for_service.py."""
from pydantic import BaseModel, Field, field_validator

from backend.models.look_for import PHRASE_MAX
from backend.schemas import UtcDatetime

# The trial asks this many images first (ruling 13); the dialog and the card offer it.
TRIAL_SIZE = 25
TRIAL_MAX = 200


def clean_phrase(value: str | None, *, field: str) -> str | None:
    """One line, trimmed, at most `PHRASE_MAX` characters, no double quote: the question puts
    the phrase between double quotes, and the chat's quoted argument already holds none."""
    if value is None:
        return None
    text = " ".join(value.split())
    if '"' in text:
        raise ValueError(f"The {field} cannot contain a double quote.")
    if len(text) > PHRASE_MAX:
        raise ValueError(f"The {field} cannot be longer than {PHRASE_MAX} characters.")
    return text


class LookForScope(BaseModel):
    """Which images a run covers: a dataset, or those of its images in `image_ids` (the
    gallery's selection, or its filters' ids; an empty list is nothing, never the dataset).
    Ids outside `dataset_id` are dropped: a run belongs to one dataset."""

    dataset_id: str
    image_ids: list[str] | None = None
    # The words the dialog or the card showed for the scope, kept on the run for its list.
    description: str | None = Field(default=None, max_length=200)


class LookForRequest(LookForScope):
    """Start a run. Not `extra="forbid"`, as the caption check's request is not."""

    phrase: str
    exclude: str | None = None
    provider_id: str
    model: str = Field(min_length=1)
    # The trial's size; 0 asks every image at once.
    trial_size: int = Field(default=TRIAL_SIZE, ge=0, le=TRIAL_MAX)
    label: str | None = Field(default=None, max_length=200)

    @field_validator("phrase")
    @classmethod
    def _phrase(cls, value: str) -> str:
        text = clean_phrase(value, field="phrase")
        if not text:
            raise ValueError("Say what to look for.")
        return text

    @field_validator("exclude")
    @classmethod
    def _exclude(cls, value: str | None) -> str | None:
        return clean_phrase(value, field='"not this"') or None


class LookForPreviewOut(BaseModel):
    images: int
    # Images with a stored CLIP vector; the rest go last (ruling 18).
    with_vector: int
    # Whether this server can encode the phrase (torch and open_clip installed).
    clip_available: bool


class LookForRunOut(BaseModel):
    id: str
    dataset_id: str
    phrase: str
    exclude: str | None
    provider_id: str | None
    model: str
    config: str | None
    scope_description: str | None
    trial_size: int
    ordered: bool
    created_at: UtcDatetime
    total: int
    yes: int
    no: int
    failed: int
    # Not asked yet: what "Run the rest" asks, with the failures.
    unasked: int
    # The run's newest job, and whether it is still queued or running.
    last_job_id: str | None
    running: bool
    # The first yeses in the run's order, for the thumbnails.
    sample_yes_ids: list[str]


class LookForStartOut(BaseModel):
    run_id: str | None
    job_id: str | None
    # How many images this job asks.
    total: int = 0
    message: str | None = None


class LookForLabelRequest(BaseModel):
    name: str = Field(min_length=1, max_length=64)


class LookForLabelOut(BaseModel):
    label_id: str
    name: str
    created: bool
    # Images that newly carry the label; the rest had it already.
    added: int
    images: int

