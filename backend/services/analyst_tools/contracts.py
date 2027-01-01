"""Shared constants, dataclasses, sort/score helpers, and runtime feature gate
for `backend/services/analyst_tools/` (leaf module; zero intra-package imports)."""
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import Dataset
from backend.services.analyst_context import ContextItem
from backend.services.analyst_images import VIEW_PER_REPLY
from backend.services.image_filters import _ALLOWED_SORT_FIELDS

SAMPLE_MAX = 20
LIST_IMAGES_DEFAULT = 50
LIST_IMAGES_MAX = 200
LIST_OFFSET_MAX = 1_000_000
SNAPSHOTS_MAX = 20
TAGS_MAX = 100
SOURCES_MAX = 50
DIFF_EXAMPLES = 5
IMAGE_NUMBER_MAX = 1_000_000

# Shared sort allowlist for `view_images` and `list_images` (Decision 25 Step 14):
# reuses `image_filters._ALLOWED_SORT_FIELDS` verbatim plus `video_order`.
ANALYST_SORT_FIELDS: tuple[str, ...] = tuple(sorted(_ALLOWED_SORT_FIELDS | {"video_order"}))
_ASC_DEFAULT_SORT_FIELDS = frozenset({
    "video_order",
    "source_timestamp_ms",
    "source_shot_index",
    "filename",
    "sort_order",
    "caption_match_logodds",
})

# Every score column, `nsfw_score` included (a filter cannot name it; a reader can).
_SCORE_COLUMNS = (
    "aesthetic_score", "nsfw_score", "blur_score", "noise_score", "uniformity_score", "watermark_score",
    "color_score", "saturation_score", "luminance_score", "style_similarity_score",
)

def plan_drafting_enabled() -> bool:
    """Read `analyst_tools.PLAN_DRAFTING_ENABLED` dynamically so tests calling
    `monkeypatch.setattr(analyst_tools, "PLAN_DRAFTING_ENABLED", ...)` take effect."""
    pkg = sys.modules.get("backend.services.analyst_tools")
    return bool(getattr(pkg, "PLAN_DRAFTING_ENABLED", True))


def _default_sort_order(sort_by: str) -> str:
    return "asc" if sort_by in _ASC_DEFAULT_SORT_FIELDS else "desc"


def _effective_sort_order(sort_by: str, sort_order: str | None) -> str:
    # Custom drag-and-drop `sort_order` is ascending by definition (`_apply_image_ordering`).
    if sort_by == "sort_order":
        return "asc"
    return sort_order or _default_sort_order(sort_by)


def _sort_privacy_refusal(sort_by: str | None, privacy: dict) -> str | None:
    """Sorting by `filename` reveals alphabetical order of hidden file names (Step 14 safeguard)."""
    if sort_by == "filename" and not privacy.get("file_names"):
        return (
            "Sorting by filename needs file names, which this chat does not share. "
            "Choose another sort_by."
        )
    return None


@dataclass(frozen=True)
class Outcome:
    items: list[ContextItem]
    error: str | None = None
    staged_plan: dict | None = None


def _fail(message: str) -> Outcome:
    return Outcome(items=[], error=message)


@dataclass(frozen=True)
class ToolCtx:
    """What a handler knows besides its arguments: the chat's privacy, which is for what a
    tool may *query* by (its output goes through the filter whatever the handler does),
    and the chat, whose numbers a tool gives images and filters (`analyst_refs`).
    `images_left` is how many more images this reply may be shown (`max_images_per_reply`,
    or less when the model's context window is tight); only `view_images` reads it.
    `max_chars` is the character cap `render_tool_result` will apply (read by `list_images`
    so cap-aware offset paging never skips truncated rows).
    `in_wakeup` is True during an automated plan wakeup turn (used by `propose_plan` to
    refuse drafting a new plan without changing the offered tool list)."""
    privacy: dict
    chat_id: str
    images_left: int = 0
    images_window_capped: bool = False
    max_images_per_reply: int = VIEW_PER_REPLY
    max_chars: int | None = None
    has_training_runs: bool = False
    recommended_batch_mode: str = "1x1"
    in_wakeup: bool = False


# (db, dataset, validated args, the call's context).
Handler = Callable[[AsyncSession, Dataset, BaseModel, ToolCtx], Awaitable[Outcome]]


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: dict
    args: type[BaseModel]
    needs: frozenset[str]
    handler: Handler
    # Shows images (batch F3): offered only while every image gate is open as well.
    vision: bool = False
    # Offered only when the dataset defines at least one attribute axis (M13 Phase 3).
    requires_attributes: bool = False
    # Offered only when the dataset has at least one training run (M14 Phase 5b).
    requires_training_runs: bool = False
    # Offered only when the dataset has at least one private or linked note attachment.
    requires_attachments: bool = False

    def spec(self) -> dict:
        return {"type": "function", "function": {
            "name": self.name, "description": self.description, "parameters": self.parameters}}


def _object(properties: dict, required: tuple[str, ...] = ()) -> dict:
    return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


def finding_key(raw: str) -> str:
    """A finding id as a model may write it: the bare id, or as the reply cites it,
    `finding:low_resolution` or `[[finding:low_resolution]]`. Qwen 4 wrote the prefix in
    batch F's trials, and the call failed on it."""
    key = raw.strip()
    if key.startswith("[[") and key.endswith("]]"):
        key = key[2:-2].strip()
    return key.removeprefix("finding:").strip()


def _fmt_score(val: float) -> str:
    """Format a numeric score cleanly without scientific notation on large values
    (e.g. unbounded Laplacian variance `blur_score` >= 1,000)."""
    if val == 0:
        val = 0.0
    if abs(val) >= 100:
        return f"{val:.1f}".rstrip("0").rstrip(".")
    return f"{val:.3g}"


def _unscored_note(sort_by: str | None, unscored: int, total: int) -> str:
    if not sort_by or unscored <= 0:
        return ""
    if unscored == total:
        if total == 1:
            return f" 1 has no {sort_by}."
        return f" All {total} have no {sort_by}."
    verb = "has" if unscored == 1 else "have"
    return f" {unscored} {verb} no {sort_by} (sorted last)."
