from typing import Any, Literal
from pydantic import BaseModel, Field, computed_field, field_validator

from backend.licenses import FIELD_MAX_LEN, normalize_license_input
from backend.schemas import UtcDatetime
from backend.schemas.detection import DetectionOut


class ImageAttributeEntryOut(BaseModel):
    value_key: str
    source: str
    confidence: float | None = None
    model: str | None = None
    stale: bool = False
    stale_reason: Literal["pixel_edited", "rubric_changed", "both"] | None = None
    updated_at: UtcDatetime


class ImageOut(BaseModel):
    id: str
    dataset_id: str
    filename: str
    original_filename: str
    subfolder: str = ""
    width: int | None
    height: int | None
    file_size_bytes: int | None
    format: str | None
    phash: str | None
    created_at: UtcDatetime
    aesthetic_score: float | None
    blur_score: float | None
    noise_score: float | None
    uniformity_score: float | None = None
    watermark_score: float | None = None
    nsfw_score: float | None = None
    color_score: float | None = None
    saturation_score: float | None = None
    luminance_score: float | None = None
    style_similarity_score: float | None = None
    # True when the pixels were rewritten in place after the scores above were
    # measured — see `backend/utils.py::record_in_place`.
    scores_stale: bool = False
    dino_layer_scores: dict | None = None
    has_dino_layer_embeddings: bool = False
    quality_flags: dict[str, Any]
    generation_metadata: dict | None = None
    caption_text: str
    caption_style: str
    captioned_by: str
    captioned_at: UtcDatetime | None
    is_auto_named: bool = False
    sort_order: int | None = None
    updated_at: UtcDatetime
    detections: list[DetectionOut] = []

    # Raw provenance as stored: NULL/"" means the value is inherited from the
    # dataset. Sent alongside `provenance` (the resolved view) so the UI can
    # distinguish "inherited from dataset" from "overridden on this image".
    source_name: str | None = None
    source_url: str | None = None
    license: str | None = None
    attribution: str | None = None
    # Deliberately no top-level `source_meta`: it is a scraper's raw payload (up
    # to the 256 KB sidecar cap), it is already carried by `provenance.source_meta`,
    # and this response is refetched on every arrow-key navigation.
    # Resolved values + an `inherited` list of field names — see
    # backend.licenses.resolve_provenance. Populated by the router.
    provenance: dict | None = None

    # Frame lineage. Set only on images produced by video frame extraction;
    # `source_video_id` goes NULL when the source video is deleted, while the
    # timestamp and shot index survive it.
    source_video_id: str | None = None
    source_timestamp_ms: int | None = None
    source_shot_index: int | None = None

    # Label ids attached to this image. Filled by the router from an explicit
    # `select(ImageLabel...)` — there is no `Image.labels` relationship, because a
    # lazy load on an async session raises `MissingGreenlet` only on the live path.
    label_ids: list[str] = []

    # First-class dataset attributes (M13 Phase 3): `{axis_key: [ImageAttributeEntryOut]}`.
    # Filled explicitly by the router (`attribute_service.image_attributes_detail`).
    attributes: dict[str, list[ImageAttributeEntryOut]] = {}

    # The caption check's verdict (M12 5b), NULL until one runs. The two hashes are read
    # only to work out `caption_match_stale` and never sent.
    caption_match_verdict: str | None = None
    caption_match_logodds: float | None = None
    caption_match_model: str | None = None
    caption_match_at: UtcDatetime | None = None
    caption_hash: str | None = Field(default=None, exclude=True)
    caption_match_hash: str | None = Field(default=None, exclude=True)

    @computed_field
    @property
    def caption_match_stale(self) -> bool:
        """`utils.caption_match_clause("stale")`'s test: a captioned image whose verdict's
        caption hash no longer matches (a caption edit, or pixels rewritten since). A caption
        cleared since is not stale, as the clause has it: no check asks an empty caption."""
        return (self.caption_text != "" and self.caption_match_verdict is not None
                and self.caption_match_hash != self.caption_hash)

    model_config = {"from_attributes": True}


class SimilarCaptionItem(BaseModel):
    id: str
    filename: str
    subfolder: str = ""
    updated_at: UtcDatetime
    captioned_at: UtcDatetime | None = None
    caption_text: str
    score: float
    shared: list[str] = []


class SimilarCaptionsOut(BaseModel):
    by: Literal["tags", "objects", "clip", "recent"]
    available: bool
    reason: str | None = None
    items: list[SimilarCaptionItem]


class ImageListItem(BaseModel):
    id: str
    dataset_id: str
    filename: str
    subfolder: str = ""
    width: int | None
    height: int | None
    file_size_bytes: int | None
    format: str | None
    aesthetic_score: float | None
    blur_score: float | None
    uniformity_score: float | None = None
    watermark_score: float | None = None
    color_score: float | None = None
    saturation_score: float | None = None
    luminance_score: float | None = None
    style_similarity_score: float | None = None
    # True when the pixels were rewritten in place after the scores above were
    # measured — drives the gallery card's warning badge.
    scores_stale: bool = False
    dino_layer_scores: dict | None = None
    quality_flags: dict[str, Any]
    # Not the JSON: about 55 KB a row on ComfyUI output, and the card only asks
    # whether there is any. Filled by the router from SQL; the gallery's modal
    # fetches the JSON from `GET /images/{id}` (M9 stage 11).
    has_generation_metadata: bool = False
    caption_text: str
    captioned_by: str
    is_auto_named: bool = False
    sort_order: int | None = None
    updated_at: UtcDatetime
    # Effective license (own value coalesced over the dataset default), for the
    # gallery badge. Nullable because validation reads the *raw* Image.license,
    # which is NULL whenever the image inherits; the router overwrites it with
    # the resolved value before responding. "" when neither level records one.
    license: str | None = ""
    # Lineage marker only — the gallery card needs no timestamp or shot index,
    # and this payload is paid per row on every page.
    source_video_id: str | None = None
    # Drives the coloured dots on `ImageCard`. Filled by the router from one
    # bucketed query for the whole page, not per row.
    label_ids: list[str] = []
    # Compact `{axis_key: [value_keys]}` map when the dataset has attribute axes
    # (M13 Phase 3); empty dict after one lightweight axis-existence check on datasets without axes.
    attr_summary: dict[str, list[str]] = {}
    attr_stale: bool = False

    model_config = {"from_attributes": True}


class CompareImage(ImageListItem):
    """A list row plus what the Compare page shows beside it. Separate from
    `ImageListItem` so the gallery's payload, paid per row, does not grow."""
    aesthetic_model: str | None = None
    # Filled by the router: rows come from several datasets, so each carries its own.
    dataset_name: str = ""


class ImagesByIdsRequest(BaseModel):
    image_ids: list[str] = Field(min_length=1, max_length=100)


class ContactSheetRequest(BaseModel):
    """`POST /images/contact-sheet`: what to draw. Nothing here names a path."""
    image_ids: list[str] = Field(min_length=1, max_length=100)
    columns: int | None = Field(default=None, ge=1, le=12)
    cell_px: int = Field(default=256, ge=128, le=1024)
    fields: list[Literal["header", "filename", "size", "score", "caption"]] = Field(
        default_factory=lambda: ["header", "filename", "size", "score"]
    )
    background: Literal["dark", "light"] = "dark"
    format: Literal["png", "jpeg"] = "png"
    # Enlarge with nearest-neighbour, as the Compare page draws with Pixelated on.
    pixelated: bool = False
    # x0, y0, x1, y1 as fractions of each image, 0..1, with x0 < x1 and y0 < y1.
    region: tuple[float, float, float, float] | None = None

    @field_validator("region")
    @classmethod
    def _region_in_bounds(cls, v):
        if v is None:
            return v
        x0, y0, x1, y1 = v
        if not all(0.0 <= c <= 1.0 for c in v) or not (x0 < x1 and y0 < y1):
            raise ValueError("region must be x0,y0,x1,y1 within 0..1 with x0 < x1 and y0 < y1")
        return v


class ImageFilterParams(BaseModel):
    """Every filter `GET /images/` accepts — `dataset_id` plus the whole tail —
    minus paging (`page`/`limit`) and ordering (`sort`/`order`).

    One declaration shared by the three endpoints that have to agree on what
    "the current view" means: `GET /images/` (the grid), `GET /images/count`
    (the total behind the pagination row and the select-all offer) and
    `GET /images/ids` (what select-all actually grabs). A filter added here
    reaches all three at once; a filter added to one signature only is exactly
    the drift that makes select-all quietly disagree with the grid it was
    offered from. `backend/tests/test_image_select_all_scope.py` asserts the
    three param sets still match, so that drift fails CI.

    Deliberately **not** `extra="forbid"`: unknown query params have always been
    ignored on this route, and forbidding them would turn a stale bookmarked
    gallery URL — or a param added to the frontend ahead of the backend — into a
    422 across all three endpoints at once.
    """
    dataset_id: str
    captioned: bool | None = None
    search: str | None = None
    min_score: float | None = None
    max_score: float | None = None
    # Exclusive twin of `max_score` (`score < max_score_lt`), for histogram
    # click-through: the stats buckets are half-open, so sending a bucket's upper
    # edge as the inclusive `max_score` also matched every value sitting exactly
    # on that edge — which the stats put in the *next* bucket (GPT-018).
    # `max_score` stays inclusive; users type it by hand.
    max_score_lt: float | None = None
    score_field: str | None = None
    score_is_null: bool | None = None
    quality_flag: str | None = None
    file_size_min: int | None = None
    file_size_max: int | None = None
    mp_min: float | None = None
    mp_max: float | None = None
    ar_min: float | None = None
    ar_max: float | None = None
    # Exclusive: `min(width, height) < short_side_max`. The health report's
    # "below the target resolution" finding links through it.
    short_side_max: int | None = None
    # True = only images whose scores predate an in-place pixel rewrite; False =
    # only fresh ones (see docs/dev/quality/scores-stale.md).
    scores_stale: bool | None = None
    # True = only images filed under a `rejects` folder at any depth; False = leave them
    # out. The health report's flag findings link through `false` (M12 4c).
    in_rejects: bool | None = None
    format_filter: str | None = None
    score_filters: str | None = None
    subfolder: str | None = None
    source_video_id: str | None = None
    detection_label: str | None = None
    detection_label_exact: str | None = None
    detection_score_min: float | None = None
    detection_score_max: float | None = None
    detection_score_null: bool | None = None
    mask_coverage_min: float | None = None
    mask_coverage_max: float | None = None
    detection_count_min: int | None = None
    detection_count_max: int | None = None
    caption_words_min: int | None = None
    caption_words_max: int | None = None
    caption_tokens_min: int | None = None
    caption_tokens_max: int | None = None
    license_filter: str | None = Field(
        None, description="JSON array of effective license ids; empty = no filter"
    )
    license_missing: bool | None = None
    label_filter: str | None = Field(
        None, description="JSON array of label ids; empty = no filter"
    )
    # A plain `str`, deliberately not a `Literal["any", "all"]`: a bad value must
    # be a **400 from the shared filter validator** (identical across the three
    # endpoints), not a 422 raised by per-route query parsing before that
    # validator ever runs. `test_bad_input_is_rejected_identically_by_all_three`
    # pins that contract.
    label_match: str | None = None
    label_missing: bool | None = None
    # The caption check: `no`, `unchecked`, `stale` or `needs_check`. A plain `str`
    # for the reason `label_match` is one — a bad value is a 400 from
    # `utils.caption_match_clause`, identical across the three endpoints.
    caption_match: str | None = None
    # A look-for run's answers (M12 batch G): the images run `look_for_run` answered
    # `look_for_answer` (`yes` by default, or `no`). A plain `str` for the reason
    # `caption_match` is one: a bad value is a 400 from the shared filter builder.
    look_for_run: str | None = None
    look_for_answer: str | None = None
    # A content group (M12 batch H): the images of group `content_group`, or with
    # `content_typical` its quarter nearest the centre (`most`) or farthest (`least`).
    # Plain `str`s for the same reason as above.
    content_group: str | None = None
    content_typical: str | None = None
    # A fixed image set built by an analyst tool (Decision 25 Step 6): `image_set` is
    # the set id; optional `image_set_part` narrows to `keep`, `extra`, or `runner_up`
    # (omitted = all). Plain `str`s so bad values return 400 identically across `/`, `/count`, and `/ids`.
    image_set: str | None = None
    image_set_part: str | None = None
    # First-class dataset attributes (M13 Phase 3): JSON array of
    # `{"axis", "op"?, "values"?}` clauses and boolean staleness filter.
    attr_filter: str | None = Field(
        None, description="JSON array of attribute filter clauses; empty = no filter"
    )
    attr_stale: bool | None = None


class ImageIdsParams(ImageFilterParams):
    """The filters plus the grid's ordering — `GET /images/ids`.

    Paging and ordering are separate models rather than fields on
    `ImageFilterParams` because only the filters define *which* images the view
    means; `/count` must not care how they are ordered. Subclassing rather than
    a second flat declaration is what keeps the three param sets provably
    nested.

    They are models at all — rather than plain function args beside
    `Annotated[ImageFilterParams, Query()]` — because FastAPI unpacks a Pydantic
    query model only when it is the route's *sole* query parameter
    (`dependencies/utils.py::request_params_to_args`, the `len(fields) == 1`
    branch). One scalar `sort: str = "created_at"` beside it silently turns the
    model back into a single required query param literally named `f`.
    """
    sort: str = "created_at"
    order: str = "desc"


class ImageListParams(ImageIdsParams):
    """The filters, the ordering and one page of them — `GET /images/`."""
    page: int = Field(1, ge=1)
    limit: int = Field(50, ge=1, le=500)


class RenameImageRequest(BaseModel):
    new_stem: str


class ImageResizeRequest(BaseModel):
    # gt=0: a zero or negative size is a 422 before the route's versioning hook
    # runs, not a 500 from Pillow after it (GPT-020). allow_inf_nan=False: pydantic
    # takes "inf", and JSON's 1e309 parses to inf, which would overflow int().
    width: int | None = Field(None, gt=0)
    height: int | None = Field(None, gt=0)
    scale: float | None = Field(None, gt=0, allow_inf_nan=False)
    maintain_ar: bool = True
    resample: str = "LANCZOS"


class ImageCropRequest(BaseModel):
    # x/y are unconstrained: 0 is the common case, and Pillow pads a rect that
    # starts outside the image, which the detection remap already expects.
    x: int
    y: int
    # Every size is gt=0, as on ImageResizeRequest: a zero-sized crop or output
    # is a 422 before the versioning hook, not a 500 from Pillow after it.
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    output_width: int | None = Field(None, gt=0)
    output_height: int | None = Field(None, gt=0)
    replace: bool = False
    upscale_model: str | None = None
    upscale_target_width: int | None = Field(None, gt=0)
    upscale_target_height: int | None = Field(None, gt=0)


class BatchResizeRequest(BaseModel):
    image_ids: list[str]
    # gt=0 and finite, as on ImageResizeRequest (GPT-020).
    width: int | None = Field(None, gt=0)
    height: int | None = Field(None, gt=0)
    scale: float | None = Field(None, gt=0, allow_inf_nan=False)
    maintain_ar: bool = True
    label: str | None = None


class BatchCropRequest(BaseModel):
    image_ids: list[str]
    # A ratio of 0 divides by zero and an infinite one floors a side to 0.
    target_ar: float = Field(gt=0, allow_inf_nan=False)
    strategy: str = "center"
    label: str | None = None


class BatchMoveSubfolderRequest(BaseModel):
    image_ids: list[str]
    subfolder: str
    rename_on_move: bool = True


class BatchMoveDatasetRequest(BaseModel):
    image_ids: list[str] = []
    source_dataset_id: str | None = None
    source_subfolder: str | None = None
    target_dataset_id: str
    subfolder: str = ""


class BatchCopyDatasetResult(BaseModel):
    copied: int
    target_dataset_id: str
    attribute_conflicts: list[str] = []


class BulkFilterBase(BaseModel):
    dataset_id: str
    image_ids: list[str] | None = None
    quality_flags: list[str] | None = None
    subfolder: str | None = None


class BulkRenameRequest(BulkFilterBase):
    new_stem: str
    sort_by_sort_order: bool = False


class ImageReorderUpdate(BaseModel):
    id: str
    sort_order: int


class BatchReorderRequest(BaseModel):
    dataset_id: str
    updates: list[ImageReorderUpdate]


class BulkDeleteRequest(BulkFilterBase):
    include_flagged: bool = True


class BulkCountRequest(BulkFilterBase):
    include_flagged: bool = False


class BulkThumbnailRequest(BulkFilterBase):
    """Re-cut the thumbnails of a scope whose previews have gone stale.

    The repair for the four jobs that regenerate a thumbnail as a best-effort
    post-commit epilogue (batch LUT, batch upscale, crop+upscale, video
    re-extract): each reports a `thumbnails_stale` count, and this rebuilds them.
    A **scope**, never the affected id list — the trigger (a full volume, a
    read-only `thumbnails/`) is deterministic, so "the affected images" is
    "everything the run touched", and over-scoping costs one re-encode per image.
    """
    include_flagged: bool = False
    label: str | None = None


class ProvenanceEdit(BaseModel):
    """Provenance edit fields: None = leave unchanged, "" = clear to NULL (inherit
    the dataset default), any other string = set that value.

    JSON `null` and `""` already carry the two meanings a provenance edit needs, so
    there is no sentinel string: an earlier `"__inherit__"` sentinel was treated
    exactly like `""` by the router, which meant a source name of literally
    `__inherit__` silently cleared itself.

    Caps mirror the column widths (`licenses.FIELD_MAX_LEN`). `license` is capped by
    a validator instead, because normalization can grow the value — see
    `normalize_license_input`.
    """
    source_name: str | None = Field(None, max_length=FIELD_MAX_LEN["source_name"])
    source_url: str | None = Field(None, max_length=FIELD_MAX_LEN["source_url"])
    license: str | None = None
    attribution: str | None = Field(None, max_length=FIELD_MAX_LEN["attribution"])

    _norm_license = field_validator("license")(normalize_license_input)


class BulkProvenanceRequest(BulkFilterBase, ProvenanceEdit):
    """Set source/license on a selection — see ProvenanceEdit for the field semantics."""
    # False, matching BulkCountRequest and bulk_rename: a bulk op that silently
    # includes images the user has flagged is the surprising default, and the
    # frontend already sends the value explicitly, so nothing changes for it.
    include_flagged: bool = False


class BulkProvenanceResult(BaseModel):
    updated: int


class ImageProvenanceUpdate(ProvenanceEdit):
    """Per-image provenance edit; same semantics and caps as the bulk form."""

