"""Everything the analyst LLM sees, built in one place (M12 phase 2).

**`build_context` is the only function that assembles what an LLM is sent about a
dataset, and the privacy toggles are applied here and nowhere else.** The send path and
`POST /chats/{id}/preview-context` both call it, so "what gets sent" cannot drift from
what is sent. A later tool (phase 3) returns items that pass through the same filter.

The categories, each behind a toggle (`schemas.chat.PRIVACY_CATEGORIES`):

- **numbers**: the active findings by id, the dismissed ones by id and count, the
  distributions, and what changed since the previous reply. A finding's `numbers` dict is
  copied through an allowlist (`_numbers_text`), because two findings carry tag names
  there, and tag names belong to **tags**.
- **identity**: the dataset's name and goal.
- **notes**: dataset notes and About me, numbered per section (the numbers a proposal
  uses, recorded in the manifest); a dismissal is a preference naming its finding.
- **tags**, **captions**, **file names**: data from scrapers, sidecars and captioners,
  so untrusted. They go inside one `<dataset-data>` block that the system prompt calls
  data. A file name is only ever the base name; no absolute path is sent under any
  setting.
- **sources**: image source names and custom (`other:`) license text, from the same
  untrusted places, so inside the data block too. Only the `source_stats` and `get_image`
  tools send them; the context has no section for them. Source URLs and attributions are
  never sent.
- **prompts**: the generation prompts stored with an image, which can describe the
  dataset as closely as its captions. Only the `get_image` tool sends them, inside the
  data block.
- **images**: pixels from the dataset (batch F). The context carries none; whether an
  image may go at all is `analyst_images.image_gate`, which adds the provider's
  `send_images` and the model's vision check to this box.

Every string Crucible did not write passes through `_clean`, which keeps it on one line
and unable to close or fake the data block. The history obeys the toggles too: an
earlier reply written while a category now off was shared is withheld (`_history`).

Captions are a seeded sample stratified by length, so the same dataset state gives the
same sample, and each is cut to `CAPTION_MAX_CHARS`. See docs/dev/analyst/chat.md.
"""

from backend.schemas.chat import PRIVACY_CATEGORIES
from backend.services.analyst_context.activity_sections import (
    LOOK_FOR_RUNS_SHOWN,
    PAST_ACTIONS_SHOWN,
    RECENT_PLANS_SHOWN,
    _format_past_action as _format_past_action,
    _past_actions_section as _past_actions_section,
)
from backend.services.analyst_context.builder import build_context
from backend.services.analyst_context.contracts import (
    BILLED_HISTORY_DEFAULT_CHARS,
    BILLED_MAX_CALLS_PER_ROUND,
    BILLED_MAX_IMAGES_PER_REPLY,
    BILLED_MAX_TOOL_ROUNDS,
    CAPTION_MAX_CHARS,
    CAPTION_SAMPLE_SIZE,
    CHARS_PER_TOKEN,
    DATA_CATEGORIES,
    DATA_CLOSE,
    DATA_OPEN,
    DOCS_TOOLS_PROMPT,
    HISTORY_FLOOR_MESSAGES,
    HISTORY_MAX_CHARS,
    HISTORY_SETTING_MAX_CHARS,
    HISTORY_SETTING_MIN_CHARS,
    HISTORY_STEP_SHARE,
    LOCAL_HISTORY_DEFAULT_CHARS,
    LOCAL_MAX_CALLS_PER_ROUND,
    LOCAL_MAX_IMAGES_PER_REPLY,
    LOCAL_MAX_TOOL_ROUNDS,
    OTHER_PAGES,
    SYSTEM_PROMPT,
    TOOL_ITEM_MAX_CHARS,
    TOOL_LOOP_LIMIT_MAX,
    TOOL_LOOP_LIMIT_MIN,
    TOOL_RESULT_MAX_CHARS,
    TOOL_RESULT_MIN_CHARS,
    TOOL_TURN_MAX_CHARS,
    TOOL_TURN_MIN_CHARS,
    TOOLS_PROMPT,
    TOP_TAGS_SENT,
    USABLE_WINDOW_SHARE,
    VIEW_PROMPT,
    WITHHELD_REPLY,
    ContextBuild,
    ContextItem,
    ImageItem,
    SampleImageItem,
    Sizing,
    ToolRender,
    _clean as _clean,
    _sent_then as _sent_then,
    base_name,
    default_sizing,
    effective_privacy,
    resolve_loop_limits,
    settings_prompt,
    size_budgets,
)
from backend.services.analyst_context.dataset_sections import (
    _stratified_positions as _stratified_positions,
    finding_line,
    summary_changes,
    summary_of,
)
from backend.services.analyst_context.history import (
    _filter_attachments as _filter_attachments,
    _history as _history,
)
from backend.services.analyst_context.tool_rendering import (
    TOOL_DIGEST_MAX_CHARS,
    _format_reply_feedback as _format_reply_feedback,
    format_tool_digest,
    format_tool_item,
    render_tool_result,
    tool_result_budget,
)

__all__ = [
    "BILLED_HISTORY_DEFAULT_CHARS",
    "BILLED_MAX_CALLS_PER_ROUND",
    "BILLED_MAX_IMAGES_PER_REPLY",
    "BILLED_MAX_TOOL_ROUNDS",
    "CAPTION_MAX_CHARS",
    "CAPTION_SAMPLE_SIZE",
    "CHARS_PER_TOKEN",
    "ContextBuild",
    "ContextItem",
    "DATA_CATEGORIES",
    "DATA_CLOSE",
    "DATA_OPEN",
    "DOCS_TOOLS_PROMPT",
    "HISTORY_FLOOR_MESSAGES",
    "HISTORY_MAX_CHARS",
    "HISTORY_SETTING_MAX_CHARS",
    "HISTORY_SETTING_MIN_CHARS",
    "HISTORY_STEP_SHARE",
    "ImageItem",
    "LOCAL_HISTORY_DEFAULT_CHARS",
    "LOCAL_MAX_CALLS_PER_ROUND",
    "LOCAL_MAX_IMAGES_PER_REPLY",
    "LOCAL_MAX_TOOL_ROUNDS",
    "LOOK_FOR_RUNS_SHOWN",
    "OTHER_PAGES",
    "PAST_ACTIONS_SHOWN",
    "PRIVACY_CATEGORIES",
    "RECENT_PLANS_SHOWN",
    "SYSTEM_PROMPT",
    "SampleImageItem",
    "Sizing",
    "TOOLS_PROMPT",
    "TOOL_DIGEST_MAX_CHARS",
    "TOOL_ITEM_MAX_CHARS",
    "TOOL_LOOP_LIMIT_MAX",
    "TOOL_LOOP_LIMIT_MIN",
    "TOOL_RESULT_MAX_CHARS",
    "TOOL_RESULT_MIN_CHARS",
    "TOOL_TURN_MAX_CHARS",
    "TOOL_TURN_MIN_CHARS",
    "TOP_TAGS_SENT",
    "ToolRender",
    "USABLE_WINDOW_SHARE",
    "VIEW_PROMPT",
    "WITHHELD_REPLY",
    "base_name",
    "build_context",
    "default_sizing",
    "effective_privacy",
    "finding_line",
    "format_tool_digest",
    "format_tool_item",
    "render_tool_result",
    "resolve_loop_limits",
    "settings_prompt",
    "size_budgets",
    "summary_changes",
    "summary_of",
    "tool_result_budget",
]
