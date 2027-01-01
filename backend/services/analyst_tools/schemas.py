"""Hand-written JSON Schemas and the closed `TOOLS` registry for analyst tools."""
from backend.schemas.health import MAX_SCORE_FILTERS, SCORE_FIELDS
from backend.services.analyst_breakdown import VIEWS as _VIEWS
from backend.services.analyst_images import VIEW_PER_CALL, VIEW_PER_REPLY
from backend.services.analyst_tools.attachments import (
    ReadAttachmentArgs,
    SearchAttachmentsArgs,
    _read_attachment,
    _search_attachments,
)
from backend.services.analyst_tools.contracts import (
    ANALYST_SORT_FIELDS, IMAGE_NUMBER_MAX, LIST_IMAGES_DEFAULT, LIST_IMAGES_MAX,
    LIST_OFFSET_MAX, SAMPLE_MAX, SNAPSHOTS_MAX, SOURCES_MAX, TAGS_MAX, Tool, _object,
)
from backend.services.analyst_tools.filter_models import _ATTR_OPS, _BIG, _MAX_FILE_BYTES, LABELS_MAX
from backend.services.analyst_tools.image_browse import GetImageArgs, ListImagesArgs, _get_image, _list_images
from backend.services.analyst_tools.near_duplicates import FindNearDuplicatesArgs, _find_near_duplicates
from backend.services.analyst_tools.planning import (
    _QUOTA_CONSTRAINTS_MAX, GetGuideArgs, ProposePlanArgs, ReadDocArgs, SearchDocsArgs,
    SolveQuotaArgs, _get_guide, _get_guide_parameters, _propose_plan, _read_doc,
    _search_docs, _solve_quota,
)
from backend.services.analyst_tools.sampling import (
    PAGES_MAX, CountImagesArgs, SampleCaptionsArgs, ViewImagesArgs,
    _count_images, _sample_captions, _view_images,
)
from backend.services.analyst_tools.sets import (
    _MAKE_SET_FILTER_MAX, _MAKE_SET_RANK_MAX, _MAKE_SET_TAKE_MAX, MakeSetArgs, _make_set,
)
from backend.services.analyst_tools.stats import (
    BREAKDOWN_MAX, BreakdownArgs, CompareSnapshotArgs, GetFindingArgs, ListSnapshotsArgs,
    SourceStatsArgs, TagStatsArgs, _breakdown, _compare_snapshot, _get_finding,
    _list_snapshots, _source_stats, _tag_stats,
)
from backend.services.analyst_tools.training import TRAINING_TOOLS
from backend.services.analyst_tools.visual_search import (
    SEARCH_VISUAL_EXAMPLES_MAX, SEARCH_VISUAL_LIMIT_MAX, SEARCH_VISUAL_PHRASE_CHARS,
    SEARCH_VISUAL_PHRASES_MAX, SearchVisualArgs, _search_visual,
)
from backend.utils import ALLOWED_FLAG_KEYS, CAPTION_MATCH_VALUES

_LIMIT = {"type": "integer", "minimum": 1}
_FILTER_SCHEMA = _object({
    "captioned": {"type": "boolean", "description": "true = captioned only; false = uncaptioned."},
    "search": {"type": "string", "maxLength": 200,
               "description": "Case-insensitive text in caption or filename (% and _ wildcards)."},
    "caption_tokens_min": {"type": "integer", "minimum": 0, "maximum": _BIG, "description": "Min caption tokens (>=)."},
    "caption_tokens_max": {"type": "integer", "minimum": 1, "maximum": _BIG, "description": "Max caption tokens (<)."},
    "caption_words_min": {"type": "integer", "minimum": 0, "maximum": _BIG, "description": "Min caption words (>=)."},
    "caption_words_max": {"type": "integer", "minimum": 1, "maximum": _BIG, "description": "Max caption words (<)."},
    "short_side_max": {"type": "integer", "minimum": 1, "maximum": _BIG, "description": "Short side below px (<)."},
    "file_size_min": {"type": "integer", "minimum": 0, "maximum": _MAX_FILE_BYTES, "description": "Min bytes (>=)."},
    "file_size_max": {"type": "integer", "minimum": 0, "maximum": _MAX_FILE_BYTES, "description": "Max bytes (<=)."},
    "mp_min": {"type": "number", "minimum": 0, "maximum": 10_000, "description": "Min megapixels (>=)."},
    "mp_max": {"type": "number", "minimum": 0, "maximum": 10_000, "description": "Max megapixels (<)."},
    "ar_min": {"type": "number", "exclusiveMinimum": 0, "maximum": 1_000, "description": "Min aspect ratio w/h (>=)."},
    "ar_max": {"type": "number", "exclusiveMinimum": 0, "maximum": 1_000, "description": "Max aspect ratio w/h (<)."},
    "format_filter": {"type": "string", "maxLength": 16, "description": "Format, e.g. PNG, JPEG, WEBP."},
    "quality_flag": {"type": "string", "enum": sorted(ALLOWED_FLAG_KEYS), "description": "Quality flag set."},
    "score_field": {"type": "string", "enum": list(SCORE_FIELDS),
                    "description": "Column for min_score/max_score/max_score_lt/score_is_null (default aesthetic_score)."},
    "score_is_null": {"type": "boolean", "description": "true = unscored on score_field."},
    "min_score": {"type": "number", "minimum": -_BIG, "maximum": _BIG, "description": "score_field >= value."},
    "max_score": {"type": "number", "minimum": -_BIG, "maximum": _BIG, "description": "score_field <= value."},
    "max_score_lt": {"type": "number", "minimum": -_BIG, "maximum": _BIG, "description": "score_field < value."},
    "scores": {
        "type": "array",
        "minItems": 1,
        "maxItems": MAX_SCORE_FILTERS,
        "items": _object({
            "field": {"type": "string", "enum": list(SCORE_FIELDS)},
            "min": {"type": "number", "minimum": -_BIG, "maximum": _BIG},
            "max": {"type": "number", "minimum": -_BIG, "maximum": _BIG},
        }, ("field",)),
        "description": "Multiple inclusive score bounds (all must hold). Use for 2+ score columns.",
    },
    "scores_stale": {"type": "boolean", "description": "true = scores predate an edit."},
    "licenses": {"type": "array", "items": {"type": "string", "maxLength": 120}, "minItems": 1,
                 "maxItems": LABELS_MAX, "description": "Effective license ids (e.g. CC-BY-4.0, owned, other:...)."},
    "license_missing": {"type": "boolean", "description": "true = no license; false = has one."},
    "in_rejects": {"type": "boolean", "description": "true = only rejects/; false = exclude rejects/."},
    "subfolder": {"type": "string", "maxLength": 500,
                  "description": "Subfolder and descendants, exact case (\"\" = top level only)."},
    "labels": {"type": "array", "items": {"type": "string", "maxLength": 64}, "minItems": 1,
               "maxItems": LABELS_MAX, "description": "Label names."},
    "label_match": {"type": "string", "enum": ["any", "all"], "description": "Match any (default) or all labels."},
    "label_missing": {"type": "boolean", "description": "true = unlabeled; false = has any label."},
    "detection_class": {"type": "string", "maxLength": 256, "description": "Exact detected class."},
    "detection_label": {"type": "string", "maxLength": 256, "description": "Case-insensitive substring in class."},
    "detection_score_min": {"type": "number", "minimum": 0, "maximum": 1, "description": "Min detection score (0-1, >=)."},
    "detection_score_max": {"type": "number", "minimum": 0, "maximum": 1, "description": "Max detection score (0-1, <)."},
    "detection_score_null": {"type": "boolean", "description": "true = detection has no score."},
    "detection_count_min": {"type": "integer", "minimum": 0, "maximum": 10_000, "description": "Min detections (>=)."},
    "detection_count_max": {"type": "integer", "minimum": 0, "maximum": 10_000, "description": "Max detections (<=)."},
    "mask_coverage_min": {"type": "number", "minimum": 0, "maximum": 1, "description": "Min mask coverage (0-1, >=)."},
    "mask_coverage_max": {"type": "number", "minimum": 0, "maximum": 1, "description": "Max mask coverage (0-1, <)."},
    "caption_match": {"type": "string", "enum": list(CAPTION_MATCH_VALUES),
                      "description": "Caption check (captioned only): no, unchecked, stale, or needs_check."},
    "content_group": {"type": "string", "minLength": 1, "maxLength": 120,
                      "description": "Active content group name (case-insensitive), 'Other / Unmatched', or 'Group N' (never raw ID)."},
    "content_group_filter": {"type": "integer", "minimum": 1, "maximum": IMAGE_NUMBER_MAX,
                             "description": "[[filter:N]] from breakdown(by='content') to combine with other filters."},
    "content_typical": {"type": "string", "enum": ["most", "least"],
                        "description": "Restrict content_group(_filter) to most or least typical 25%."},
    "attributes": {
        "type": "array",
        "minItems": 1,
        "maxItems": 20,
        "items": _object({
            "axis": {"type": "string", "minLength": 1, "maxLength": 64},
            "op": {"type": "string", "enum": list(_ATTR_OPS)},
            "values": {"type": "array", "items": {"type": "string", "maxLength": 64}, "maxItems": 64},
        }, ("axis",)),
        "description": "Attribute clauses (op: in, all, not_in, missing, present).",
    },
    "attr_stale": {"type": "boolean", "description": "Stale attributes filter."},
})

_SORT_BY_SCHEMA = {
    "type": "string",
    "enum": list(ANALYST_SORT_FIELDS),
    "description": "Sort field (e.g. video_order for chronological frames, blur_score, aesthetic_score, filename).",
}
_SORT_ORDER_SCHEMA = {
    "type": "string",
    "enum": ["asc", "desc"],
    "description": "Direction (requires sort_by; default asc for video_order/filename/timestamps, desc for scores/dates).",
}


def _view_images_description(max_images: int) -> str:
    return (
        f"Show up to {max_images} images (pixels follow in the next message). Pass images ([[image:N]]), "
        "filter_number, finding_id, or none (whole dataset). Pass sort_by (e.g. video_order) to view in order."
    )


def _view_images_parameters(max_images: int) -> dict:
    default_limit = min(VIEW_PER_CALL, max_images)
    return _object({
        "images": {"type": "array", "items": {"type": "integer", "minimum": 1, "maximum": IMAGE_NUMBER_MAX},
                   "minItems": 1, "maxItems": max_images, "description": "[[image:N]] numbers."},
        "filter_number": {"type": "integer", "minimum": 1, "maximum": IMAGE_NUMBER_MAX, "description": "[[filter:N]] number."},
        "finding_id": {"type": "string", "maxLength": 64, "description": "[[finding:id]]."},
        "sort_by": _SORT_BY_SCHEMA,
        "sort_order": _SORT_ORDER_SCHEMA,
        "limit": {**_LIMIT, "maximum": max_images, "description": f"Page size (default {default_limit}, max {max_images})."},
        "page": {**_LIMIT, "maximum": PAGES_MAX, "description": "Page (default 1)."},
    })


TOOLS: dict[str, Tool] = {t.name: t for t in (
    # First and argument-free, so the e2e suite's `[[fake:tool]]` (which calls the first
    # tool offered with `{}`) exercises a real tool.
    Tool(
        name="list_snapshots",
        description="List branches and snapshots (newest first) with ids, counts, and branch heads for compare_snapshot.",
        parameters=_object({"limit": {**_LIMIT, "maximum": SNAPSHOTS_MAX, "description": "Max rows (default 10)."}}),
        args=ListSnapshotsArgs, needs=frozenset({"numbers"}), handler=_list_snapshots,
    ),
    Tool(
        name="get_finding",
        description="Details for one finding (including dismissed): numbers, fix, dismissal reason, and tags.",
        parameters=_object({"finding_id": {"type": "string", "description": "Finding id, as in [[finding:id]]."}},
                           ("finding_id",)),
        args=GetFindingArgs, needs=frozenset({"numbers"}), handler=_get_finding,
    ),
    Tool(
        name="sample_captions",
        description="Sample up to 20 captions for finding_id, filter_number (call count_images or make_set first), or whole dataset.",
        parameters=_object({
            "finding_id": {"type": "string", "description": "[[finding:id]]."},
            "filter_number": {"type": "integer", "minimum": 1, "maximum": IMAGE_NUMBER_MAX, "description": "[[filter:N]] number."},
            "limit": {**_LIMIT, "maximum": SAMPLE_MAX, "description": "Count (default 20)."},
            "page": {**_LIMIT, "maximum": PAGES_MAX, "description": "Page (default 1)."},
        }),
        args=SampleCaptionsArgs, needs=frozenset({"captions"}), handler=_sample_captions,
    ),
    Tool(
        name="count_images",
        description="Count images matching filter, or narrow an existing [[filter:N]] (filter_number) with filter — "
                    'e.g. {"filter_number": 2, "filter": {"subfolder": "...", "scores": [...]}}. '
                    "Returns a numbered gallery link [[filter:N]].",
        parameters=_object({
            "filter": _FILTER_SCHEMA,
            "filter_number": {"type": "integer", "minimum": 1, "maximum": IMAGE_NUMBER_MAX,
                              "description": "Existing [[filter:N]] to narrow with filter."},
        }),
        args=CountImagesArgs, needs=frozenset({"numbers"}), handler=_count_images,
    ),
    # Needs numbers only: each detail goes out under its own category, and the filter
    # leaves out and counts what the chat does not share.
    Tool(
        name="get_image",
        description="Full details for one image (size, caption, scores, flags, edits, labels, detections, source, prompts) by [[image:N]] or exact file_name.",
        parameters=_object({
            "image": {"type": "integer", "minimum": 1, "maximum": IMAGE_NUMBER_MAX, "description": "[[image:N]] number."},
            "file_name": {"type": "string", "maxLength": 255, "description": "Exact file name."},
        }),
        args=GetImageArgs, needs=frozenset({"numbers"}), handler=_get_image,
    ),
    # Offered only while every image gate is open too (`vision`, batch F3): the Images
    # category, the provider's Send images, and the model's vision check.
    Tool(
        name="view_images",
        description=_view_images_description(VIEW_PER_REPLY),
        parameters=_view_images_parameters(VIEW_PER_REPLY),
        args=ViewImagesArgs, needs=frozenset({"numbers", "images"}), handler=_view_images, vision=True,
    ),
    Tool(
        name="list_images",
        description="Compact ordered list of images (number, filename, size, video time/shot, sort value) for filter_number, "
                    "finding_id, or whole dataset. Pass sort_by (e.g. video_order, blur_score, aesthetic_score, filename) "
                    "and offset (use returned Next offset to continue).",
        parameters=_object({
            "filter_number": {"type": "integer", "minimum": 1, "maximum": IMAGE_NUMBER_MAX, "description": "[[filter:N]] number."},
            "finding_id": {"type": "string", "maxLength": 64, "description": "[[finding:id]]."},
            "sort_by": _SORT_BY_SCHEMA,
            "sort_order": _SORT_ORDER_SCHEMA,
            "limit": {**_LIMIT, "maximum": LIST_IMAGES_MAX,
                      "description": f"Max rows (default {LIST_IMAGES_DEFAULT}, max {LIST_IMAGES_MAX}; may cap to fit)."},
            "offset": {"type": "integer", "minimum": 0, "maximum": LIST_OFFSET_MAX,
                       "description": "0-based offset (default 0; pass returned Next offset)."},
        }),
        args=ListImagesArgs, needs=frozenset({"numbers"}), handler=_list_images,
    ),
    Tool(
        name="tag_stats",
        description="Tag counts over tag-style captions (most used or containing text).",
        parameters=_object({
            "contains": {"type": "string", "description": "Case-insensitive substring."},
            "limit": {**_LIMIT, "maximum": TAGS_MAX, "description": "Max tags (default 30)."},
        }),
        args=TagStatsArgs, needs=frozenset({"tags"}), handler=_tag_stats,
    ),
    Tool(
        name="compare_snapshot",
        description="Diff snapshot version_id against the live dataset (or against other_version_id).",
        parameters=_object({
            "version_id": {"type": "string", "description": "Snapshot id from list_snapshots."},
            "other_version_id": {"type": "string", "description": "Optional second snapshot id (omit for live diff)."},
        }, ("version_id",)),
        args=CompareSnapshotArgs, needs=frozenset({"numbers"}), handler=_compare_snapshot,
    ),
    # Needs numbers only, as get_image: each name goes out under its own category.
    Tool(
        name="breakdown",
        description="Counts/summaries by: subfolder, label, detection_class, edits, captioned_by, video_frames "
                    "(with [[filter:N]]), generated, content (CLIP groups + custom configs, with [[filter:N]]), "
                    "look_for (with [[filter:N]]), scores, duplicates (with [[image:N]]), or attributes. "
                    "Pass filter_number to count matches alongside totals.",
        parameters=_object({
            "by": {"type": "string", "enum": list(_VIEWS), "description": "Breakdown view."},
            "limit": {**_LIMIT, "maximum": BREAKDOWN_MAX, "description": "Max groups (default 20; duplicates default 10)."},
            "filter_number": {"type": "integer", "minimum": 1, "maximum": IMAGE_NUMBER_MAX,
                              "description": "Optional [[filter:N]] to count matches per group."},
        }, ("by",)),
        args=BreakdownArgs, needs=frozenset({"numbers"}), handler=_breakdown,
    ),
    # Needs numbers only: licenses from Crucible's vocabulary are its own words. Source
    # names and custom license text are `sources` items, left out and counted when that
    # toggle is off. Source URLs and attributions are never read.
    Tool(
        name="source_stats",
        description="Image counts by source and effective license (includes rejects/; omits URLs/attributions).",
        parameters=_object({"limit": {**_LIMIT, "maximum": SOURCES_MAX, "description": "Max entries (default 20)."}}),
        args=SourceStatsArgs, needs=frozenset({"numbers"}), handler=_source_stats,
    ),
    Tool(
        name="search_visual",
        description="Fast read-only approximate CLIP search over stored vectors (phrases, exclude_phrases, and/or "
                    "example_images). Returns fixed set [[filter:N]] plus top and borderline hits.",
        parameters=_object({
            "phrases": {
                "type": "array",
                "items": {"type": "string", "minLength": 1, "maxLength": SEARCH_VISUAL_PHRASE_CHARS},
                "maxItems": SEARCH_VISUAL_PHRASES_MAX,
                "description": "Visual match phrases (max 20).",
            },
            "exclude_phrases": {
                "type": "array",
                "items": {"type": "string", "minLength": 1, "maxLength": SEARCH_VISUAL_PHRASE_CHARS},
                "maxItems": SEARCH_VISUAL_PHRASES_MAX,
                "description": "Visual traits to exclude (max 20).",
            },
            "example_images": {
                "type": "array",
                "items": {"type": "integer", "minimum": 1, "maximum": IMAGE_NUMBER_MAX},
                "maxItems": SEARCH_VISUAL_EXAMPLES_MAX,
                "description": "[[image:N]] visual examples (max 20).",
            },
            "strictness": {
                "type": "string",
                "enum": ["loose", "balanced", "strict"],
                "description": "loose, balanced (default), or strict.",
            },
            "filter_number": {
                "type": "integer",
                "minimum": 1,
                "maximum": IMAGE_NUMBER_MAX,
                "description": "Optional [[filter:N]] scope (call count_images first if needed).",
            },
            "limit": {**_LIMIT, "maximum": SEARCH_VISUAL_LIMIT_MAX, "description": "Top matches shown (default 12, max 30)."},
        }),
        args=SearchVisualArgs, needs=frozenset({"numbers"}), handler=_search_visual,
    ),
    Tool(
        name="find_near_duplicates",
        description="Read-only CPU CLIP near-duplicate search (does not write flags; within each video unless "
                    "across_videos=true). Returns fixed sets [[filter:N]] for extras and all members plus sample groups.",
        parameters=_object({
            "filter_number": {
                "type": "integer",
                "minimum": 1,
                "maximum": IMAGE_NUMBER_MAX,
                "description": "Optional [[filter:N]] scope (call count_images first if needed).",
            },
            "similarity_min": {
                "type": "number",
                "minimum": 0.50,
                "maximum": 1.0,
                "description": "Min CLIP cosine (default 0.96).",
            },
            "include_flagged": {"type": "boolean", "description": "Include already-flagged duplicates (default false)."},
            "across_videos": {"type": "boolean", "description": "Compare across different videos (default false)."},
            "keep_by": {
                "type": "string",
                "enum": ["blur_score", "aesthetic_score", "resolution", "earliest"],
                "description": "Kept image per group (default blur_score = sharpest).",
            },
        }),
        args=FindNearDuplicatesArgs, needs=frozenset({"numbers"}), handler=_find_near_duplicates,
    ),
    Tool(
        name="make_set",
        description="Combine [[filter:N]] numbers (call count_images in parallel first) with all_of (AND), any_of (OR), "
                    "none_of (NOT), optional rank_by or random, and take/take_percent (overall or per group). "
                    "To exclude a flag (e.g. watermark), count it first and pass it in none_of. For look-for runs, "
                    "put 'noes' in all_of OR 'yeses' in none_of (leaves unanswered out; never put 'noes' in none_of "
                    "to keep 'no'). Returns a live filter or fixed set [[filter:N]].",
        parameters=_object({
            "all_of": {
                "type": "array",
                "items": {"type": "integer", "minimum": 1, "maximum": IMAGE_NUMBER_MAX},
                "minItems": 1,
                "maxItems": _MAKE_SET_FILTER_MAX,
                "description": "AND filter numbers (put look-for 'noes' here to keep 'no').",
            },
            "any_of": {
                "type": "array",
                "items": {"type": "integer", "minimum": 1, "maximum": IMAGE_NUMBER_MAX},
                "minItems": 1,
                "maxItems": _MAKE_SET_FILTER_MAX,
                "description": "OR filter numbers (intersected with all_of if both set).",
            },
            "none_of": {
                "type": "array",
                "items": {"type": "integer", "minimum": 1, "maximum": IMAGE_NUMBER_MAX},
                "minItems": 1,
                "maxItems": _MAKE_SET_FILTER_MAX,
                "description": "NOT filter numbers to exclude (e.g. watermark or look-for 'yeses', never 'noes' to keep 'no').",
            },
            "rank_by": {
                "type": "array",
                "minItems": 1,
                "maxItems": _MAKE_SET_RANK_MAX,
                "items": _object({
                    "field": {"type": "string", "enum": list(SCORE_FIELDS),
                              "description": "Higher blur/aesthetic = better; lower noise/watermark = cleaner."},
                    "direction": {"type": "string", "enum": ["desc", "asc"],
                                  "description": "desc (default, highest) or asc (lowest)."},
                }, ("field",)),
                "description": "1-3 score columns averaged by percentile (unscored dropped).",
            },
            "random": {"type": "boolean", "description": "Deterministic shuffle (cannot combine with rank_by)."},
            "take": {"type": "integer", "minimum": 1, "maximum": _MAKE_SET_TAKE_MAX, "description": "Max images to keep."},
            "take_percent": {"type": "number", "exclusiveMinimum": 0, "maximum": 100,
                             "description": "Percent to keep (cannot combine with take)."},
            "per": {"type": "string", "enum": ["folder", "video", "label", "content_group"],
                    "description": "Apply take/take_percent separately per group."},
        }),
        args=MakeSetArgs, needs=frozenset({"numbers"}), handler=_make_set,
    ),
    Tool(
        name="solve_quota",
        description="Build a balanced, deduplicated, diverse fixed set [[filter:N]] meeting multi-axis attribute quotas "
                    "plus ranked runner-ups (call get_guide(topic='attributes') if unsure of options).",
        parameters=_object({
            "target_total": {"type": "integer", "minimum": 1, "maximum": _MAKE_SET_TAKE_MAX,
                             "description": "Target number of images to select."},
            "constraints": {
                "type": "array",
                "maxItems": _QUOTA_CONSTRAINTS_MAX,
                "items": _object({
                    "axis": {"type": "string", "minLength": 1, "maxLength": 64},
                    "value": {"type": "string", "minLength": 1, "maxLength": 64},
                    "min_count": {"type": "integer", "minimum": 0, "maximum": _MAKE_SET_TAKE_MAX},
                    "max_count": {"type": "integer", "minimum": 0, "maximum": _MAKE_SET_TAKE_MAX},
                    "min_percent": {"type": "number", "minimum": 0, "maximum": 100},
                    "max_percent": {"type": "number", "minimum": 0, "maximum": 100},
                }, ("axis", "value")),
                "description": "Per-(axis, value) min/max count or percent quotas.",
            },
            "balance_axes": {"type": "array", "items": {"type": "string", "minLength": 1, "maxLength": 64},
                             "minItems": 1, "maxItems": 20,
                             "description": "Axes to spread picks evenly across."},
            "filter_number": {"type": "integer", "minimum": 1, "maximum": IMAGE_NUMBER_MAX,
                              "description": "Optional [[filter:N]] candidate pool."},
            "exclude_rejects": {"type": "boolean", "description": "Exclude rejects/ images (default true)."},
            "dedupe_similarity": {"type": "number", "minimum": 0.50, "maximum": 1.0,
                                  "description": "CLIP cosine threshold for <=1 pick per group (default 0.96)."},
            "no_dedupe": {"type": "boolean", "description": "Set true to skip near-duplicate grouping."},
            "dedupe_across_videos": {"type": "boolean", "description": "Dedupe across different source videos."},
            "rank_by": {
                "type": "array", "minItems": 1, "maxItems": _MAKE_SET_RANK_MAX,
                "items": _object({
                    "field": {"type": "string", "enum": list(SCORE_FIELDS)},
                    "direction": {"type": "string", "enum": ["desc", "asc"]},
                }, ("field",)),
                "description": "1-3 quality score columns (default aesthetic_score, blur_score).",
            },
            "diversity_weight": {"type": "number", "minimum": 0.0, "maximum": 1.0,
                                 "description": "CLIP diversity weight vs quality (default 0.35)."},
        }, ("target_total",)),
        args=SolveQuotaArgs, needs=frozenset({"numbers", "identity"}), handler=_solve_quota,
        requires_attributes=True,
    ),
    Tool(
        name="propose_plan",
        description="Draft and validate a 1-12 step curation plan (call get_guide(topic='plan') first in Round 1). "
                    "Stages a Plan Card attached to your reply; nothing runs until the user approves it.",
        parameters=_object({
            "title": {"type": "string", "minLength": 1, "maxLength": 120, "description": "Short plan title."},
            "goal": {"type": "string", "minLength": 1, "maxLength": 500, "description": "Curation goal."},
            "steps": {
                "type": "array",
                "minItems": 1,
                "maxItems": 12,
                "items": _object({
                    "kind": {
                        "type": "string",
                        "enum": [
                            "ensure_scores", "create_axes", "tag_attributes",
                            "find_near_duplicates", "solve_quota", "visual_audit",
                            "backfill_quota", "make_set", "apply_action",
                        ],
                    },
                    "title": {"type": "string", "minLength": 1, "maxLength": 120},
                    "params": {"type": "object", "description": "Step params per get_guide('plan')."},
                }, ("kind", "title")),
                "description": "Ordered steps (VRAM rule: ensure_scores before vision steps).",
            },
        }, ("title", "goal", "steps")),
        args=ProposePlanArgs, needs=frozenset({"numbers"}), handler=_propose_plan,
    ),
    *TRAINING_TOOLS,
    # Kept after dataset tools so `list_snapshots` stays tool #0 for e2e `[[fake:tool]]`.
    Tool(
        name="get_guide",
        description="Load syntax or workflow rules for a topic before proposing actions or running attribute workflows.",
        parameters=_get_guide_parameters(),
        args=GetGuideArgs, needs=frozenset({"numbers"}), handler=_get_guide,
    ),
    Tool(
        name="search_docs",
        description="Search Crucible's user docs for features, settings, or workflows; returns [[doc:slug#section]] matches.",
        parameters=_object({
            "query": {"type": "string", "minLength": 1, "maxLength": 200},
            "limit": {**_LIMIT, "maximum": 12},
        }, ("query",)),
        args=SearchDocsArgs, needs=frozenset(), handler=_search_docs,
    ),
    Tool(
        name="read_doc",
        description="Read a Crucible user-doc page or section (outline if long; use section='intro' for a truncated intro and offset from Next: offset=K to continue). Cite [[doc:...]].",
        parameters=_object({
            "doc": {"type": "string", "minLength": 1, "maxLength": 80, "description": "Slug, e.g. captioning."},
            "section": {"type": "string", "minLength": 1, "maxLength": 120, "description": "Optional anchor/heading (or 'intro')."},
            "offset": {"type": "integer", "minimum": 0, "maximum": 500_000, "description": "Character offset to continue a truncated section (from Next: offset=K)."},
        }, ("doc",)),
        args=ReadDocArgs, needs=frozenset(), handler=_read_doc,
    ),
    Tool(
        name="search_attachments",
        description="Search this dataset's attached reference documents (dataset-private and linked library docs); returns matching slugs, sections or offsets, and excerpts.",
        parameters=_object({
            "query": {"type": "string", "minLength": 1, "maxLength": 200, "description": "Search query."},
            "doc": {"type": "string", "minLength": 1, "maxLength": 200, "description": "Optional attachment slug, title, or filename to restrict search."},
            "limit": {**_LIMIT, "maximum": 12, "description": "Max matches (default 6, max 12)."},
        }, ("query",)),
        args=SearchAttachmentsArgs, needs=frozenset({"notes"}), handler=_search_attachments,
        requires_attachments=True,
    ),
    Tool(
        name="read_attachment",
        description="Read an attached reference document or section (outline for long Markdown, or pass offset from Next: offset=K or search_attachments for long plain text, PDFs, outlines, or sections).",
        parameters=_object({
            "doc": {"type": "string", "minLength": 1, "maxLength": 200, "description": "Attachment slug (from Notes), title, or filename."},
            "section": {"type": "string", "minLength": 1, "maxLength": 500, "description": "Optional Markdown section anchor/heading (or 'intro')."},
            "offset": {"type": "integer", "minimum": 0, "maximum": 5_000_000, "description": "Character offset to continue a long section, outline, or document (from Next: offset=K or search_attachments)."},
        }, ("doc",)),
        args=ReadAttachmentArgs, needs=frozenset({"notes"}), handler=_read_attachment,
        requires_attachments=True,
    ),
)}
