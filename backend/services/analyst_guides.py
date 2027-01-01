"""On-demand documentation guides for the dataset analyst (`get_guide` tool).

Instead of embedding every specialized block grammar or multi-step workflow into every
turn's system prompt, infrequent syntax-heavy workflows register here. When tools are
offered (`tools=True`), the system prompt carries only a one-line topic index and the
model calls `get_guide(topic)` on demand; when tools are not offered (`tools=False`),
`analyst_actions.prompt_section` keeps the full inline instructions.

Every guide renders Crucible's own static text (`ContextItem("numbers", ..., own=True)`)
split into compact sections so the full guide fits inside `TOOL_RESULT_MIN_CHARS` (1,500)
without truncation even on a tight round. Future M13/M14 workflows (attributes, quotas,
plan-and-run, training runs) register here rather than growing `SYSTEM_PROMPT`.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from backend.services import analyst_content_groups as content_group_actions
from backend.services import analyst_recaption as recaption_actions


@dataclass(frozen=True)
class Guide:
    topic: str
    title: str
    summary: str
    needs: frozenset[str]
    action: str | None
    render: Callable[[bool], list[str]]
    requires_training_runs: bool = False


def _split_sections(topic: str, title: str, text: str) -> list[str]:
    """Prefix with Crucible's own topic header (read by `format_tool_digest`) and split on
    blank lines while keeping any fenced code block intact inside one section."""
    paragraphs: list[str] = []
    buf: list[str] = []
    in_fence = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            buf.append(line)
            continue
        if not in_fence and not line.strip():
            if buf:
                paragraphs.append("\n".join(buf))
                buf = []
        else:
            buf.append(line)
    if buf:
        paragraphs.append("\n".join(buf))
    return [f"Guide: {topic} — {title}", *paragraphs]


def _render_recaption(tools: bool) -> list[str]:
    return _split_sections(
        "recaption",
        "Recaptioning (crucible-recaption block)",
        recaption_actions.prompt_section(tools=tools),
    )


def _render_content_groups(tools: bool) -> list[str]:
    return _split_sections(
        "content_groups",
        "Custom CLIP content groups (crucible-content-groups block)",
        content_group_actions.prompt_section(tools=tools),
    )


_ATTRIBUTES_GUIDE_TEXT = """\
Dataset-scoped enum axes (`single` or `multi`) with allowed values and optional rubrics.

Inspect & filter:
- `breakdown(by="attributes")`: axis counts, untagged, stale (opt `filter_number`).
- `get_image`: an image's values and stale flags.
- `count_images(filter={"attributes": [{"axis": "k", "op": "in", "values": ["v"]}], "attr_stale": true})` (`op`: `in`, `all`, `not_in`, `missing`, `present`).

Tagging (Health -> Attributes):
- Give `single` axes an `unclear`/`other` fallback.
- Run 30-image Calibration first, fix mistakes in its disagreement matrix, adjust rubric if needed, then run Full.
- Pixel or rubric edits mark model tags stale; re-runs tag only missing/stale axes.

Balanced sets (`solve_quota`, once axes exist):
- Pass `target_total`, `constraints` (`axis`, `value`, min/max count or percent), opt `balance_axes`, `filter_number`, `dedupe_similarity` (0.96).
- Returns `[[filter:N]]` for `keep` and `runner_up` plus shortfalls. Gallery has Save as Label and Export this Set."""


_ATTRIBUTES_PLAN_NOTE = (
    'Create/tag via plan: call `get_guide("plan")`, then `propose_plan` with '
    '`create_axes` (additive) and `tag_attributes` (>60 imgs calibrates 30).'
)


def _render_attributes(tools: bool) -> list[str]:
    from backend.services import analyst_tools

    text = _ATTRIBUTES_GUIDE_TEXT
    if analyst_tools.PLAN_DRAFTING_ENABLED:
        text = f"{text}\n\n{_ATTRIBUTES_PLAN_NOTE}"
    return _split_sections(
        "attributes",
        "Dataset attributes, batch tagging & quota solver",
        text,
    )


_PLAN_GUIDE_TEXT = """\
`propose_plan`: 1-12 step plan (Plan Card approval). Call `get_guide("plan")` in Round 1.

VRAM: `ensure_scores` BEFORE vision (`tag_attributes`, `visual_audit`). Chain via `from_step` (0-based).

Tier 0:
- `ensure_scores`: `checks` (technical|aesthetic|watermark|embeddings|dino|nsfw), `aesthetic_model`, `only_unscored`.
- `create_axes`: `axes` ([{key, display_name, kind: single|multi, allowed_values: [{key, label, desc}], rubric}]); additive.
- `tag_attributes`: `axes`, opt `from_step`/`filter_number` (>60 calibrates 30 first).
- `find_near_duplicates`: opt `from_step`, `similarity_min`, `across_videos`, `keep_by` (`from_step` targets extra copies).
- `solve_quota`: `target_total`, `constraints`, `balance_axes`, opt `from_step`.
- `visual_audit`: `audit_goal`, `from_step`/`filter_number`, `batch_mode` (auto|1x1|multi_part).
- `backfill_quota`: `from_step`, `audit_step` (max 2; new set).
- `make_set`: `all_of`/`any_of`/`none_of`, `from_step`, `rank_by`, `take`/`take_percent`, `per`.

Tier 1 (opt-in OFF): `apply_action` (add/remove_label, move_to_folder, replace_text, add/remove_trigger_word, merge_tags, set_threshold; `arg`/`arg2`, `from_step`/`scope`). No Tier 2."""


def _render_plan(tools: bool) -> list[str]:
    return _split_sections(
        "plan",
        "Plan-and-Run Auto Mode (propose_plan)",
        _PLAN_GUIDE_TEXT,
    )


_TRAINING_GUIDE_TEXT = """\
Workflow:
1. `list_training_runs`: runs, lineage, snapshot links, loss/pace/elapsed, sweet-spot steps, memorization.
2. `compare_training_runs(run_id, other_run_id?)`: hyperparams, frozen dataset stats, loss, verdicts (`sweet_spot`/`underfit`/`overcooked`/`artifacted`), CLIP trajectory, Hot Culprits. Call `compare_snapshot` for exact dataset edits.
3. `view_training_samples`: step progression (`steps`), v1 vs v2 (`other_run_id`), or memorization review (`flagged_only=true`, `include_nearest_neighbor=true`).

CLIP trajectories & aesthetics:
- `clip_style_mean` (style pickup), `clip_memorization_gap` (copying vs style), `clip_step0_delta`/`clip_step_delta` (drift), `clip_inter_prompt_sim` (rising = mode collapse/bleed).
- LAION and V2.5 aesthetic scores are not comparable; only compare against the dataset baseline when `aesthetic_model` matches.

Hot Culprits & grounding:
- Visually compare Hot Culprits (`cos >= 0.85` or flagged `[[image:N]]`) before diagnosing copying; recommend dedupe, variety, caption dropout, or fewer steps.
- Never describe pixels without `view_training_samples`; state when memorization is unchecked or run is `notes_only`."""


def _render_training(tools: bool) -> list[str]:
    return _split_sections(
        "training",
        "LoRA training run analysis and dataset iteration",
        _TRAINING_GUIDE_TEXT,
    )


GUIDES: dict[str, Guide] = {g.topic: g for g in (
    Guide(
        topic="recaption",
        title="Recaptioning (crucible-recaption block)",
        summary="custom multi-line captioning or rewriting with {previous_caption} (`crucible-recaption` block)",
        needs=frozenset({"numbers"}),
        action="recaption",
        render=_render_recaption,
    ),
    Guide(
        topic="content_groups",
        title="Custom CLIP content groups (crucible-content-groups block)",
        summary="creating, editing, pausing, enabling, removing, or regrouping custom CLIP content groups "
                "(`crucible-content-groups` block)",
        needs=frozenset({"numbers", "identity"}),
        action="update_content_groups",
        render=_render_content_groups,
    ),
    Guide(
        topic="attributes",
        title="Dataset attributes, batch tagging & quota solver",
        summary="dataset attributes, calibration tagging, and balanced quota sets",
        needs=frozenset({"numbers", "identity"}),
        action=None,
        render=_render_attributes,
    ),
    Guide(
        topic="plan",
        title="Plan-and-Run Auto Mode (propose_plan)",
        summary="drafting validated 1-12 step plans with `propose_plan` (creating/tagging attribute axes, quotas, visual audits, Tier 1 edits)",
        needs=frozenset({"numbers"}),
        action=None,
        render=_render_plan,
    ),
    Guide(
        topic="training",
        title="LoRA training run analysis and dataset iteration",
        summary="how to diagnose LoRA runs, compare v1 vs v2, check memorization, and plan dataset fixes",
        needs=frozenset({"numbers"}),
        action=None,
        render=_render_training,
        requires_training_runs=True,
    ),
)}

_ACTION_TO_TOPIC: dict[str, str] = {
    g.action: g.topic for g in GUIDES.values() if g.action is not None
}


def action_to_guide_topic(action_name: str) -> str | None:
    """Return the `get_guide` topic that documents `action_name`, or None."""
    return _ACTION_TO_TOPIC.get(action_name)


def offered_guides(
    privacy: dict[str, bool] | None = None,
    *,
    action_names: list[str] | set[str] | None = None,
    has_training_runs: bool = False,
) -> list[Guide]:
    """Guides available under `privacy` (and optionally restricted to `action_names`)."""
    from backend.services import analyst_tools

    allowed_actions = set(action_names) if action_names is not None else None
    out: list[Guide] = []
    for g in GUIDES.values():
        if g.topic == "plan" and not analyst_tools.PLAN_DRAFTING_ENABLED:
            continue
        if g.requires_training_runs and not has_training_runs:
            continue
        if privacy is not None and not all(privacy.get(c) for c in g.needs):
            continue
        if allowed_actions is not None and g.action is not None and g.action not in allowed_actions:
            continue
        out.append(g)
    return out


def guide_index_prompt(
    *,
    action_names: list[str] | set[str] | None = None,
    privacy: dict[str, bool] | None = None,
    has_training_runs: bool = False,
) -> str:
    """Compact system-prompt index pointing the model at `get_guide(topic)` when tools are on."""
    guides = offered_guides(privacy, action_names=action_names, has_training_runs=has_training_runs)
    if not guides:
        return ""
    action_guides = [g for g in guides if g.action is not None]
    workflow_guides = [g for g in guides if g.action is None]
    blocks: list[str] = []
    if action_guides:
        lines = [
            "For these specialized actions, call get_guide(topic) first to get the exact block format "
            "before proposing them (they are actions, not tools — never call them as tools):",
        ]
        for g in action_guides:
            lines.append(f"- {g.topic}: {g.summary}")
        blocks.append("\n".join(lines))
    if workflow_guides:
        lines = ["Workflow guides — call get_guide(topic) when needed:"]
        for g in workflow_guides:
            lines.append(f"- {g.topic}: {g.summary}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)
