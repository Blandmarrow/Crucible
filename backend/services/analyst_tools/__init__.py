"""The analyst's read-only tools (M12 phase 3c).

A model that passed the tool-call probe (`services/tool_probe.py`) can look things up
during a reply: a finding in detail, captions behind a finding or a filter, how many
images a filter selects, one image in full, tag counts, image counts by source and
license, the snapshots, and what changed since one. Each tool is a `Tool` in `TOOLS`:

- **A hand-written JSON schema** for its arguments, plain types only (no `anyOf`, no
  `null`), since servers differ in how much JSON Schema they accept; and a pydantic model
  (`extra="forbid"`, bounded numbers) that validates what the model sent.
  `test_analyst_tools.py` checks the two name the same fields.
- **The categories it needs.** A tool is offered only while every one is on
  (`tool_specs`), and its result goes through `analyst_context.render_tool_result`, the
  tools' privacy filter, all the same. Two layers: not offered, and filtered anyway. A
  `vision` tool (`view_images`, batch F3) also needs every image gate open.
- **A handler** returning `ContextItem`s or an error, never a string and never an
  exception for a bad argument. It reads the dataset and writes nothing but numbers.

`run_tool` is the one entry point: it finds the tool, checks it is offered, parses and
validates the arguments, runs the handler and renders the result. Whatever goes wrong,
the model gets a short error it can act on. **The one thing a tool writes is the chat's
numbering** (`analyst_refs`): an image or a filter a result shows gets a number the model
cites, `[[image:N]]` or `[[filter:N]]`. The loop that calls it is phase 3d. See
docs/dev/analyst/tools.md and docs/dev/analyst/refs.md.
"""

# Plan drafting (`propose_plan` + `get_guide("plan")`) is enabled by default now that
# M13 Phase 4 PR 3 ships the Plan Card UI; tests can still monkeypatch it False.
PLAN_DRAFTING_ENABLED = True

from backend.schemas.health import SCORE_FIELDS
from backend.services.analyst_tools.contracts import (
    _ASC_DEFAULT_SORT_FIELDS as _ASC_DEFAULT_SORT_FIELDS,
    _SCORE_COLUMNS as _SCORE_COLUMNS,
    ANALYST_SORT_FIELDS,
    DIFF_EXAMPLES,
    IMAGE_NUMBER_MAX,
    LIST_IMAGES_DEFAULT,
    LIST_IMAGES_MAX,
    LIST_OFFSET_MAX,
    SAMPLE_MAX,
    SNAPSHOTS_MAX,
    SOURCES_MAX,
    TAGS_MAX,
    Handler,
    Outcome,
    Tool,
    ToolCtx,
    _Args as _Args,
    _default_sort_order as _default_sort_order,
    _effective_sort_order as _effective_sort_order,
    _fail as _fail,
    _fmt_score as _fmt_score,
    _object as _object,
    _sort_privacy_refusal as _sort_privacy_refusal,
    _unscored_note as _unscored_note,
    finding_key,
    plan_drafting_enabled,
)
from backend.services.analyst_tools.dispatch import offered, run_tool, tool_specs
from backend.services.analyst_tools.filter_models import (
    _ATTR_OPS as _ATTR_OPS,
    _BIG as _BIG,
    _DETECTION_EXISTS_KEYS as _DETECTION_EXISTS_KEYS,
    _MAX_FILE_BYTES as _MAX_FILE_BYTES,
    _TOOL_FILTER_KEY_NAMES as _TOOL_FILTER_KEY_NAMES,
    LABELS_MAX,
    AttrClause,
    ScoreBound,
    ToolFilter,
    _has_custom_license as _has_custom_license,
    _merge_filters as _merge_filters,
    _normalize_license_entry as _normalize_license_entry,
    _validation_message as _validation_message,
)
from backend.services.analyst_tools.filter_resolve import (
    _filter_params as _filter_params,
    _filter_refusal as _filter_refusal,
    _finding_spec as _finding_spec,
    _group_privacy_category as _group_privacy_category,
    _is_constant_content_group as _is_constant_content_group,
    _load_stored_filter as _load_stored_filter,
    _stored_refusal as _stored_refusal,
    resolve_filter,
    stratified_page,
)
from backend.services.analyst_tools.image_browse import (
    _PROMPT_KEYS as _PROMPT_KEYS,
    GetImageArgs,
    ListImagesArgs,
    _edits as _edits,
    _format_list_sort_value as _format_list_sort_value,
    _get_image as _get_image,
    _list_images as _list_images,
    _size as _size,
)
from backend.services.analyst_tools.near_duplicates import (
    _KEEP_BY_NOTES as _KEEP_BY_NOTES,
    NEAR_DUPES_SAMPLE_EXTRAS,
    NEAR_DUPES_SAMPLE_GROUPS,
    FindNearDuplicatesArgs,
    _find_near_duplicates as _find_near_duplicates,
    _missing_vector_note as _missing_vector_note,
    _near_dup_keep_note as _near_dup_keep_note,
    _near_dup_metric as _near_dup_metric,
)
from backend.services.analyst_tools.planning import (
    GetGuideArgs,
    PlanStepArg,
    ProposePlanArgs,
    QuotaConstraintArg,
    ReadDocArgs,
    SearchDocsArgs,
    SolveQuotaArgs,
    _get_guide as _get_guide,
    _get_guide_parameters as _get_guide_parameters,
    _propose_plan as _propose_plan,
    _read_doc as _read_doc,
    _search_docs as _search_docs,
    _solve_quota as _solve_quota,
)
from backend.services.analyst_tools.sampling import (
    PAGES_MAX,
    CountImagesArgs,
    SampleCaptionsArgs,
    ViewImagesArgs,
    _count_images as _count_images,
    _Page as _Page,
    _paged as _paged,
    _sample_captions as _sample_captions,
    _sample_page as _sample_page,
    _view_images as _view_images,
)
from backend.services.analyst_tools.schemas import (
    _FILTER_SCHEMA as _FILTER_SCHEMA,
    _SORT_BY_SCHEMA as _SORT_BY_SCHEMA,
    _SORT_ORDER_SCHEMA as _SORT_ORDER_SCHEMA,
    TOOLS,
    _view_images_description as _view_images_description,
    _view_images_parameters as _view_images_parameters,
)
from backend.services.analyst_tools.sets import (
    _PER_NOUNS as _PER_NOUNS,
    MakeSetArgs,
    RankTerm,
    _make_set as _make_set,
)
from backend.services.analyst_tools.stats import (
    BREAKDOWN_MAX,
    BreakdownArgs,
    CompareSnapshotArgs,
    GetFindingArgs,
    ListSnapshotsArgs,
    SourceStatsArgs,
    TagStatsArgs,
    _append_diff_details as _append_diff_details,
    _breakdown as _breakdown,
    _compare_snapshot as _compare_snapshot,
    _get_finding as _get_finding,
    _list_snapshots as _list_snapshots,
    _ranked as _ranked,
    _source_license_stmt as _source_license_stmt,
    _source_stats as _source_stats,
    _tag_stats as _tag_stats,
    _tail as _tail,
)
from backend.services.analyst_tools.training import (
    TRAINING_RUNS_MAX,
    TRAINING_SAMPLE_PAGES_MAX,
    TRAINING_SHEET_SAMPLES_MAX,
    TRAINING_STEPS_MAX,
    TRAINING_TOOLS,
    CompareTrainingRunsArgs,
    ListTrainingRunsArgs,
    ViewTrainingSamplesArgs,
    _compare_training_runs as _compare_training_runs,
    _list_training_runs as _list_training_runs,
    _view_training_samples as _view_training_samples,
    _view_training_samples_description as _view_training_samples_description,
    _view_training_samples_parameters as _view_training_samples_parameters,
)
from backend.services.analyst_tools.visual_search import (
    SEARCH_VISUAL_BORDERLINE_MAX,
    SEARCH_VISUAL_EXAMPLES_MAX,
    SEARCH_VISUAL_LIMIT_MAX,
    SEARCH_VISUAL_PHRASE_CHARS,
    SEARCH_VISUAL_PHRASES_MAX,
    SearchVisualArgs,
    _clean_search_phrases as _clean_search_phrases,
    _search_visual as _search_visual,
)

__all__ = [
    "ANALYST_SORT_FIELDS",
    "AttrClause",
    "BREAKDOWN_MAX",
    "BreakdownArgs",
    "CompareSnapshotArgs",
    "CompareTrainingRunsArgs",
    "CountImagesArgs",
    "DIFF_EXAMPLES",
    "FindNearDuplicatesArgs",
    "GetFindingArgs",
    "GetGuideArgs",
    "GetImageArgs",
    "Handler",
    "IMAGE_NUMBER_MAX",
    "LABELS_MAX",
    "LIST_IMAGES_DEFAULT",
    "LIST_IMAGES_MAX",
    "LIST_OFFSET_MAX",
    "ListImagesArgs",
    "ListSnapshotsArgs",
    "ListTrainingRunsArgs",
    "MakeSetArgs",
    "NEAR_DUPES_SAMPLE_EXTRAS",
    "NEAR_DUPES_SAMPLE_GROUPS",
    "Outcome",
    "PAGES_MAX",
    "PLAN_DRAFTING_ENABLED",
    "PlanStepArg",
    "ProposePlanArgs",
    "QuotaConstraintArg",
    "RankTerm",
    "ReadDocArgs",
    "SAMPLE_MAX",
    "SCORE_FIELDS",
    "SEARCH_VISUAL_BORDERLINE_MAX",
    "SEARCH_VISUAL_EXAMPLES_MAX",
    "SEARCH_VISUAL_LIMIT_MAX",
    "SEARCH_VISUAL_PHRASE_CHARS",
    "SEARCH_VISUAL_PHRASES_MAX",
    "SNAPSHOTS_MAX",
    "SOURCES_MAX",
    "SampleCaptionsArgs",
    "ScoreBound",
    "SearchDocsArgs",
    "SearchVisualArgs",
    "SolveQuotaArgs",
    "SourceStatsArgs",
    "TAGS_MAX",
    "TOOLS",
    "TRAINING_RUNS_MAX",
    "TRAINING_SAMPLE_PAGES_MAX",
    "TRAINING_SHEET_SAMPLES_MAX",
    "TRAINING_STEPS_MAX",
    "TRAINING_TOOLS",
    "TagStatsArgs",
    "Tool",
    "ToolCtx",
    "ToolFilter",
    "ViewImagesArgs",
    "ViewTrainingSamplesArgs",
    "finding_key",
    "offered",
    "plan_drafting_enabled",
    "resolve_filter",
    "run_tool",
    "stratified_page",
    "tool_specs",
]
