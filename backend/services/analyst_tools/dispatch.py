"""Tool offering, per-request spec generation, and `run_tool` dispatch."""
import json
import logging

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import Dataset
from backend.services.analyst_context import ToolRender, render_tool_result
from backend.services.analyst_images import VIEW_PER_REPLY
from backend.services.analyst_tools.contracts import (
    Tool,
    ToolCtx,
    plan_drafting_enabled,
)
from backend.services.analyst_tools.filter_models import _validation_message
from backend.services.analyst_tools.planning import _get_guide_parameters
from backend.services.analyst_tools.schemas import (
    TOOLS,
    _view_images_description,
    _view_images_parameters,
)
from backend.services.analyst_tools.training import (
    _view_training_samples_description,
    _view_training_samples_parameters,
)

logger = logging.getLogger(__name__)


def offered(
    privacy: dict[str, bool],
    vision: bool = False,
    *,
    has_attributes: bool = False,
    has_training_runs: bool = False,
    has_attachments: bool = False,
) -> list[Tool]:
    """The tools this chat's privacy allows, in registry order. `vision` is whether every
    image gate is open (`analyst_images.image_gate`); a `vision` tool needs it.
    `has_attributes`, `has_training_runs`, and `has_attachments` gate optional tools so
    datasets without them pay zero schema overhead."""
    from backend.services import analyst_guides

    has_guides = bool(analyst_guides.offered_guides(privacy, has_training_runs=has_training_runs))
    return [
        t for t in TOOLS.values()
        if all(privacy.get(c) for c in t.needs)
        and (vision or not t.vision)
        and (has_attributes or not t.requires_attributes)
        and (has_training_runs or not t.requires_training_runs)
        and (has_attachments or not t.requires_attachments)
        and (plan_drafting_enabled() or t.name != "propose_plan")
        and (t.name != "get_guide" or has_guides)
    ]


def tool_specs(
    privacy: dict[str, bool],
    vision: bool = False,
    *,
    max_images: int | None = None,
    has_attributes: bool = False,
    has_training_runs: bool = False,
    has_attachments: bool = False,
) -> list[dict]:
    """The `tools` a request offers under this privacy. A tool's description and schema
    are Crucible's own text; nothing about the dataset is in them. `max_images` sizes
    `view_images` and `view_training_samples`'s per-send schemas without mutating the registry."""
    from backend.services import analyst_guides

    cap = max_images if max_images is not None else VIEW_PER_REPLY
    guide_topics = [
        g.topic for g in analyst_guides.offered_guides(privacy, has_training_runs=has_training_runs)
    ]
    out: list[dict] = []
    for t in offered(
        privacy,
        vision,
        has_attributes=has_attributes,
        has_training_runs=has_training_runs,
        has_attachments=has_attachments,
    ):
        if t.name == "view_images":
            out.append({"type": "function", "function": {
                "name": t.name,
                "description": _view_images_description(cap),
                "parameters": _view_images_parameters(cap),
            }})
        elif t.name == "view_training_samples":
            out.append({"type": "function", "function": {
                "name": t.name,
                "description": _view_training_samples_description(cap),
                "parameters": _view_training_samples_parameters(cap),
            }})
        elif t.name == "get_guide":
            out.append({"type": "function", "function": {
                "name": t.name,
                "description": t.description,
                "parameters": _get_guide_parameters(guide_topics),
            }})
        else:
            out.append(t.spec())
    return out


async def run_tool(
    db: AsyncSession, ds: Dataset, name: str, arguments: str, privacy: dict[str, bool],
    max_chars: int | None = None, *, chat_id: str, vision: bool = False, images_left: int = 0,
    images_window_capped: bool = False, max_images: int = VIEW_PER_REPLY,
    has_attributes: bool = False, has_training_runs: bool = False,
    has_attachments: bool = False, recommended_batch_mode: str = "1x1", in_wakeup: bool = False,
) -> ToolRender:
    """Run one tool call and render its result through the privacy filter, at most
    `max_chars` (the send's `Sizing.tool_result_chars`). Never raises for anything the
    model sent; an unexpected failure is logged and reported as one. A tool may number
    images and filters in `chat_id`'s numbering (`analyst_refs`): flushed here, committed
    by the caller with the call's row. `vision` is whether every image gate was open at
    the send, and `images_left` how many more images the reply may be shown (batch F3):
    the images a result may carry come back in `ToolRender.images`."""
    title = f"Result of {name}" if name in TOOLS else "Result of the tool call"
    tool = TOOLS.get(name)
    if tool is None:
        # An action called as a tool (G2d's trials: Gemma 4 12B called `look_for` so in
        # five of eight runs, read "There is no tool" as "it cannot be done", and wrote no
        # block): say what it is and how to write it, as the prompt does.
        from backend.services import analyst_actions, analyst_guides

        if privacy.get("numbers") and name in analyst_actions.offered(privacy):
            block = (
                "crucible-content-groups" if name == "update_content_groups"
                else "crucible-recaption" if name == "recaption"
                else "crucible-actions"
            )
            topic = analyst_guides.action_to_guide_topic(name)
            if topic is not None and any(
                g.topic == topic
                for g in analyst_guides.offered_guides(privacy, has_training_runs=has_training_runs)
            ):
                return render_tool_result(title, [], privacy, error=(
                    f"{name} is an action, not a tool. Call get_guide(topic={topic!r}) for the exact "
                    f"{block} block format, then write that block at the end of your reply; "
                    "it runs only once the user confirms it."))
            return render_tool_result(title, [], privacy, error=(
                f"{name} is an action, not a tool. Write it in a {block} block at the "
                "end of your reply, as your instructions show; it runs only once the user confirms it."))
        return render_tool_result(title, [], privacy, error=(
            f"There is no tool called {name[:60]!r}. The tools are: "
            + ", ".join(
                t.name for t in offered(
                    privacy,
                    vision,
                    has_attributes=has_attributes,
                    has_training_runs=has_training_runs,
                    has_attachments=has_attachments,
                )
            ) + "."))
    if tool not in offered(
        privacy,
        vision,
        has_attributes=has_attributes,
        has_training_runs=has_training_runs,
        has_attachments=has_attachments,
    ):
        if tool.name == "propose_plan" and not plan_drafting_enabled():
            return render_tool_result(title, [], privacy, error=(
                "Plan drafting is not enabled in this chat yet."))
        if tool.requires_attributes and not has_attributes and tool in offered(
            privacy, vision, has_attributes=True, has_training_runs=has_training_runs,
            has_attachments=has_attachments,
        ):
            return render_tool_result(title, [], privacy, error=(
                "This tool is not available yet: this dataset has no attribute axes defined."))
        if tool.requires_training_runs and not has_training_runs and tool in offered(
            privacy, True, has_attributes=has_attributes, has_training_runs=True,
            has_attachments=has_attachments,
        ):
            return render_tool_result(title, [], privacy, error=(
                "This tool is not available yet: this dataset has no training runs."))
        if tool.requires_attachments and not has_attachments and tool in offered(
            privacy, vision, has_attributes=has_attributes, has_training_runs=has_training_runs,
            has_attachments=True,
        ):
            return render_tool_result(title, [], privacy, error=(
                "This tool is not available yet: this dataset has no attached reference documents."))
        if tool in offered(
            privacy, True, has_attributes=has_attributes, has_training_runs=has_training_runs,
            has_attachments=has_attachments,
        ):
            return render_tool_result(title, [], privacy, error=(
                "This tool is not available in this chat: images cannot be sent to this model now."))
        return render_tool_result(title, [], privacy, error=(
            "This tool is not available in this chat: the user does not share what it reads."))
    try:
        raw = json.loads(arguments) if (arguments or "").strip() else {}
    except (ValueError, RecursionError):  # deeply nested JSON exhausts the parser's stack
        return render_tool_result(title, [], privacy, error="The arguments were not valid JSON.")
    if not isinstance(raw, dict):
        return render_tool_result(title, [], privacy, error="The arguments must be a JSON object.")
    try:
        args = tool.args.model_validate(
            raw,
            context={"max_images": max_images, "recommended_batch_mode": recommended_batch_mode},
        )
    except ValidationError as exc:
        return render_tool_result(
            title, [], privacy, error="Invalid arguments: " + _validation_message(exc, tool_name=name)
        )
    try:
        outcome = await tool.handler(
            db, ds, args,
            ToolCtx(privacy=privacy, chat_id=chat_id, images_left=images_left,
                    images_window_capped=images_window_capped, max_images_per_reply=max_images,
                    max_chars=max_chars, has_training_runs=has_training_runs,
                    recommended_batch_mode=recommended_batch_mode, in_wakeup=in_wakeup),
        )
    except Exception:  # noqa: BLE001 — the model gets an error, the log gets the detail
        logger.error("Analyst tool %s failed for dataset %s", name, ds.id, exc_info=True)
        return render_tool_result(title, [], privacy, error="The tool failed inside Crucible; see the log.")
    return render_tool_result(title, outcome.items, privacy, error=outcome.error, max_chars=max_chars,
                              images_ok=vision, staged_plan=outcome.staged_plan)
