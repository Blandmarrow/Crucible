from pydantic import BaseModel, Field, field_validator

from backend.licenses import FIELD_MAX_LEN, normalize_license_input
from backend.schemas import UtcDatetime


class ProvenanceDefaults(BaseModel):
    """Dataset-level provenance defaults. "" means unset; images with a NULL
    field of the same name inherit these (see backend/licenses.py)."""
    source_name: str = Field("", max_length=FIELD_MAX_LEN["source_name"])
    source_url: str = Field("", max_length=FIELD_MAX_LEN["source_url"])
    # No max_length: normalization adds the `other:` prefix after Pydantic would
    # have checked, so the cap has to run after it — see normalize_license_input.
    license: str = ""
    attribution: str = Field("", max_length=FIELD_MAX_LEN["attribution"])

    _norm_license = field_validator("license")(normalize_license_input)


# What a dataset is for (M12). Free text read by the analyst; capped so it fits a
# small model's context beside the findings and notes.
GOAL_MAX_LEN = 2000
# The short side a dataset trains at. Bounds are sanity limits, not training advice.
TARGET_RESOLUTION_MIN = 64
TARGET_RESOLUTION_MAX = 16384
# The most caption tokens the model a dataset trains reads (NULL = CLIP's 77). Sanity
# limits again: CLIP reads 77, T5-based models 256 or 512.
CAPTION_TOKEN_LIMIT_MIN = 16
CAPTION_TOKEN_LIMIT_MAX = 4096


class DatasetCreate(ProvenanceDefaults):
    name: str = Field(..., min_length=1, max_length=255)
    description: str = ""
    category: str = ""
    goal: str = Field("", max_length=GOAL_MAX_LEN)
    target_resolution: int | None = Field(None, ge=TARGET_RESOLUTION_MIN, le=TARGET_RESOLUTION_MAX)
    caption_token_limit: int | None = Field(None, ge=CAPTION_TOKEN_LIMIT_MIN, le=CAPTION_TOKEN_LIMIT_MAX)


class DatasetUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=255)
    description: str | None = None
    category: str | None = None
    # None = leave unchanged; "" = clear the goal.
    goal: str | None = Field(None, max_length=GOAL_MAX_LEN)
    # These two: absent = leave unchanged; an explicit null clears it (read via
    # model_fields_set, since None cannot mean both).
    target_resolution: int | None = Field(None, ge=TARGET_RESOLUTION_MIN, le=TARGET_RESOLUTION_MAX)
    caption_token_limit: int | None = Field(None, ge=CAPTION_TOKEN_LIMIT_MIN, le=CAPTION_TOKEN_LIMIT_MAX)
    # None = leave unchanged; "" = clear the default.
    source_name: str | None = Field(None, max_length=FIELD_MAX_LEN["source_name"])
    source_url: str | None = Field(None, max_length=FIELD_MAX_LEN["source_url"])
    license: str | None = None
    attribution: str | None = Field(None, max_length=FIELD_MAX_LEN["attribution"])

    _norm_license = field_validator("license")(normalize_license_input)


class DatasetImport(BaseModel):
    folder_path: str


class DatasetImportWithOptions(ProvenanceDefaults):
    """Import options. The provenance fields apply to every imported image and
    take precedence over sidecar/EXIF capture."""
    folder_path: str
    subfolder: str = ""
    preserve_structure: bool = False
    import_captions: bool = True
    # Opt-in: a video is orders of magnitude larger than the images beside it,
    # so a mixed folder imported into an image dataset must not silently pull
    # gigabytes in. Videos land flat in videos/, ignoring subfolder/preserve_structure.
    include_videos: bool = False


class DatasetRescanRequest(BaseModel):
    import_captions: bool = True


class CaptionImportRequest(BaseModel):
    folder_path: str


class SubfolderInfo(BaseModel):
    path: str
    image_count: int


class SubfolderCreate(BaseModel):
    path: str


class SubfolderRepath(BaseModel):
    """Rename or re-nest a gallery subfolder — the same subtree prefix rewrite either way.

    Gallery subfolders are virtual (`Image.subfolder` + `Dataset.declared_subfolders`),
    so `new_path` is a whole path, not a name: `a/b` -> `a/c` renames, `a` -> `b/a`
    re-nests. Moving to the top level is `new_path = "<basename>"`, never `""` —
    `""` is the root pseudo-folder and cannot hold a rename.
    """
    path: str
    new_path: str


class SubfolderRepathResult(BaseModel):
    path: str
    previous_path: str
    images_updated: int


class LicenseUsage(BaseModel):
    """One distinct effective license in a dataset. `""` = no license recorded."""
    license: str
    count: int


class DatasetDuplicateRequest(BaseModel):
    new_name: str = Field(..., min_length=1, max_length=255)
    source_version_id: str | None = None  # None = duplicate current on-disk state
    # Opt-in for the same reason as DatasetImportWithOptions.include_videos: the
    # footage dwarfs the images beside it, so doubling it is a visible, costed
    # choice rather than a default. Rejected (400) alongside source_version_id —
    # snapshots never capture videos.
    include_videos: bool = False


class DatasetOut(BaseModel):
    id: str
    name: str
    description: str
    category: str = ""
    folder_path: str
    created_at: UtcDatetime
    updated_at: UtcDatetime
    image_count: int
    captioned_count: int
    total_size_bytes: int
    # Videos are counted apart from image_count/total_size_bytes on purpose —
    # see backend/models/dataset.py and docs/dev/video.md.
    video_count: int = 0
    video_size_bytes: int = 0
    preview_image_ids: list[str] = []
    current_branch_id: str | None = None
    source_name: str = ""
    source_url: str = ""
    license: str = ""
    attribution: str = ""
    goal: str = ""
    target_resolution: int | None = None
    caption_token_limit: int | None = None
    # The last health report's severity counts, for the card badge; None = never
    # computed. See backend/services/health_service.py.
    health_summary: dict | None = None

    model_config = {"from_attributes": True}


class DatasetStats(BaseModel):
    id: str
    name: str
    image_count: int
    captioned_count: int
    caption_coverage_pct: float
    total_size_bytes: int
    total_size_mb: float
    avg_width: float | None
    avg_height: float | None
    aspect_ratio_distribution: dict[str, int]
    format_distribution: dict[str, int]
    score_distribution: dict[str, int]
    # Extended distributions
    blur_distribution: dict[str, int] = {}
    noise_distribution: dict[str, int] = {}
    uniformity_distribution: dict[str, int] = {}
    watermark_distribution: dict[str, int] = {}
    color_distribution: dict[str, int] = {}
    saturation_distribution: dict[str, int] = {}
    luminance_distribution: dict[str, int] = {}
    megapixel_distribution: dict[str, int] = {}
    file_size_distribution: dict[str, int] = {}
    file_size_summary: dict[str, float] = {}
    aspect_ratio_fine: dict[str, int] = {}
    caption_length_distribution: dict[str, int] = {}
    caption_token_distribution: dict[str, int] = {}
    # The token histogram's lower edges, the last being the dataset's caption token
    # limit (`dataset_service.caption_token_edges`): the buckets follow the limit.
    caption_token_edges: list[int] = []
    style_similarity_distribution: dict[str, int] = {}
    quality_flag_counts: dict[str, int] = {}
    score_coverage: dict[str, int] = {}
    # Score column -> mean of its non-NULL values; a column with none is absent.
    score_means: dict[str, float] = {}
    # Score column -> {n, min, p10, median, p90, max}; a column with none is absent.
    score_spread: dict[str, dict[str, float | int]] = {}
    # Caption check breakdown over captioned images: {yes, no, stale, unchecked}.
    caption_check_counts: dict[str, int] = {}
    # Effective license (image value coalesced over the dataset default) → count.
    # "" is the bucket for images with no license recorded anywhere.
    license_breakdown: dict[str, int] = {}


class TagCooccurrence(BaseModel):
    tags: list[str]
    matrix: list[list[int]]
