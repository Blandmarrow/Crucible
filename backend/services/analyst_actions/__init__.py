"""Analyst actions (M12 phase 4): the `crucible-actions` block at the end of a reply,
parsed into actions the user confirms one by one. A confirmed action takes a snapshot
first, so a bad one is a restore away, unless the user turned that off in Settings ->
Analyst; the one that deletes files always does. See docs/dev/analyst/actions.md and
docs/dev/analyst/action-lifecycle.md.

The model names an action and a finding, nothing else: never a path, a filter or SQL
(decision 21). The action's scope is the finding's own `filter_spec`, and the action
calls the service the UI's own route calls, never a parallel path.

The block is written by a model that may be small, so parsing is forgiving about form
(case, list markers, a colon, `[[finding:id]]` around the id) and strict about meaning:
an unknown action or finding, or a finding the action does not take, is dropped.
"""
from __future__ import annotations

from backend.services.analyst_actions.caption_actions import (
    _caption_execute as _caption_execute,
    _option_warning as _option_warning,
    _recaption_execute as _recaption_execute,
)
from backend.services.analyst_actions.contracts import (
    _FINDING as _FINDING,
    BLOCK_RE,
    CHANGED_MSG,
    CONTINUE_STOPPED_EARLY_MSG,
    CONTINUE_STOPPED_MSG,
    CONTINUE_STOPPED_NO_SNAPSHOT_MSG,
    IN_FLIGHT_MSG,
    INTERRUPTED_EARLY_MSG,
    INTERRUPTED_NO_SNAPSHOT_MSG,
    JOB_TYPE,
    MAX_ACTIONS,
    MAX_DROPPED_ACTIONS,
    MAX_SCOPE_IMAGES,
    SAMPLE_IDS,
    SNAPSHOT_CHANGED_MSG,
    STOPPED_EARLY_MSG,
    STOPPED_MSG,
    STOPPED_NO_SNAPSHOT_MSG,
    VERSIONING_OFF_ALWAYS_MSG,
    VERSIONING_OFF_MSG,
    Action,
    Outcome,
    Scope,
    _cap as _cap,
    _filter_count as _filter_count,
    _filter_ids as _filter_ids,
    _filtered as _filtered,
    _params as _params,
    _scope_note as _scope_note,
    logger,
)
from backend.services.analyst_actions.file_actions import (
    ANALYST_REJECT_REASON,
    _folder_scope_data as _folder_scope_data,
    _rejects_detail as _rejects_detail,
)
from backend.services.analyst_actions.jobs import (
    _in_flight as _in_flight,
    _is_this_jobs as _is_this_jobs,
    _snapshot_plan as _snapshot_plan,
    mark_interrupted,
    settle_after_job,
)
from backend.services.analyst_actions.lifecycle import (
    _run_inline as _run_inline,
    _sample_ids as _sample_ids,
    confirm,
    preview,
    reject,
    undo,
)
from backend.services.analyst_actions.parser import (
    ParsedAction,
    _active as _active,
    parse,
    parse_with_dropped,
    store,
)
from backend.services.analyst_actions.plan_execution import (
    PLAN_TIER1_ACTIONS,
    execute_plan_tier1_action,
    start_plan_score_job,
)
from backend.services.analyst_actions.quality_actions import (
    AESTHETIC_OPTIONS,
    SCORE_CHECK_OPTIONS,
    _dup_shortfall as _dup_shortfall,
)
from backend.services.analyst_actions.recaption_continuation import (
    continue_recaption,
    continue_recaption_preview,
)
from backend.services.analyst_actions.registry import (
    ACTIONS,
    action_title,
    offered,
    prompt_section,
)
from backend.services.analyst_actions.threshold_actions import (
    _parse_threshold_spec as _parse_threshold_spec,
)
from backend.services.analyst_actions.vision_actions import (
    _check_execute as _check_execute,
    _check_options as _check_options,
    _check_scope_data as _check_scope_data,
    _no_check_option_refusal as _no_check_option_refusal,
)

__all__ = [
    "ACTIONS",
    "AESTHETIC_OPTIONS",
    "ANALYST_REJECT_REASON",
    "Action",
    "BLOCK_RE",
    "CHANGED_MSG",
    "CONTINUE_STOPPED_EARLY_MSG",
    "CONTINUE_STOPPED_MSG",
    "CONTINUE_STOPPED_NO_SNAPSHOT_MSG",
    "IN_FLIGHT_MSG",
    "INTERRUPTED_EARLY_MSG",
    "INTERRUPTED_NO_SNAPSHOT_MSG",
    "JOB_TYPE",
    "MAX_ACTIONS",
    "MAX_DROPPED_ACTIONS",
    "MAX_SCOPE_IMAGES",
    "Outcome",
    "PLAN_TIER1_ACTIONS",
    "ParsedAction",
    "SAMPLE_IDS",
    "SCORE_CHECK_OPTIONS",
    "SNAPSHOT_CHANGED_MSG",
    "STOPPED_EARLY_MSG",
    "STOPPED_MSG",
    "STOPPED_NO_SNAPSHOT_MSG",
    "Scope",
    "VERSIONING_OFF_ALWAYS_MSG",
    "VERSIONING_OFF_MSG",
    "action_title",
    "confirm",
    "continue_recaption",
    "continue_recaption_preview",
    "execute_plan_tier1_action",
    "logger",
    "mark_interrupted",
    "offered",
    "parse",
    "parse_with_dropped",
    "preview",
    "prompt_section",
    "reject",
    "settle_after_job",
    "start_plan_score_job",
    "store",
    "undo",
]
