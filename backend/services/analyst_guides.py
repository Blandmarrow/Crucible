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
) -> list[Guide]:
    """Guides available under `privacy` (and optionally restricted to `action_names`)."""
    allowed_actions = set(action_names) if action_names is not None else None
    out: list[Guide] = []
    for g in GUIDES.values():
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
) -> str:
    """Compact system-prompt index pointing the model at `get_guide(topic)` when tools are on."""
    guides = offered_guides(privacy, action_names=action_names)
    if not guides:
        return ""
    lines = [
        "For these specialized actions, call get_guide(topic) first to get the exact block format "
        "before proposing them (they are actions, not tools — never call them as tools):",
    ]
    for g in guides:
        lines.append(f"- {g.topic}: {g.summary}")
    return "\n".join(lines)
