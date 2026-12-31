"""Analyst chats (M12 phase 2). See docs/dev/analyst/chat.md."""
from typing import Annotated, Literal

from pydantic import BaseModel, Field, computed_field, field_validator, model_serializer

from backend.schemas import UtcDatetime
from backend.schemas.analyst_plan import AnalystPlanOut
from backend.schemas.health import FilterSpec

# What the analyst's context can carry, each behind its own toggle. `images` is pixels
# from the dataset (batch F): the box is the user's word, and `analyst_images.image_gate`
# adds the provider's `send_images` switch and the model's vision check on top of it.
# `sources` is image source names and custom license text, sent only by `source_stats` and
# `get_image`. `prompts` is the generation prompts stored with an image, sent only by
# `get_image`.
PrivacyCategory = Literal[
    "numbers", "identity", "notes", "tags", "captions", "file_names", "sources", "prompts", "images"
]
PRIVACY_CATEGORIES: tuple[str, ...] = (
    "numbers", "identity", "notes", "tags", "captions", "file_names", "sources", "prompts", "images",
)
# A category added after users had saved their own sets, and the one its value follows in
# a set saved without it. A saved set is the user's word: one narrowed to numbers only
# before Sources existed must stay narrowed, not take the free provider's "everything"
# default for the newcomer. The UI saves the whole set, so the next toggle stores it.
# `images` was reserved until batch F and the UI left it out of every set it saved, so a
# set saved before F lacks it and it follows Captions: an image says as much as a caption.
LATER_CATEGORIES: dict[str, str] = {"sources": "file_names", "prompts": "captions", "images": "captions"}
# Later categories a set saved without them may narrow but never widen: they follow their
# kin only where the layer beneath allowed them too. Pixels are the most a chat can send,
# so a chat's set from before batch F must not turn Images back on over the provider's
# own "Images off" (the F1 review), nor a billed provider's old set over its default.
NARROW_ONLY: frozenset[str] = frozenset({"images"})


def lay_override(base: dict[str, bool], override: dict | None) -> None:
    """Lay a saved privacy set over `base` in place: its known categories win, and a
    `LATER_CATEGORIES` entry it lacks follows its kin's value in the result (for a
    `NARROW_ONLY` one, only where `base` already had it on)."""
    if not override:
        return
    beneath = dict(base)
    base.update({k: bool(v) for k, v in override.items() if k in PRIVACY_CATEGORIES})
    for later, kin in LATER_CATEGORIES.items():
        if later not in override:
            base[later] = base[kin] and (later not in NARROW_ONLY or beneath.get(later, False))


def check_privacy(value: dict[str, bool] | None) -> dict[str, bool] | None:
    """Validate a privacy override: known categories only."""
    if value is None:
        return None
    unknown = set(value) - set(PRIVACY_CATEGORIES)
    if unknown:
        raise ValueError(f"Unknown privacy categories: {', '.join(sorted(unknown))}")
    return value


class ChatOut(BaseModel):
    id: str
    dataset_id: str
    title: str
    provider_id: str | None
    model: str
    privacy: dict[str, bool] | None
    created_at: UtcDatetime
    updated_at: UtcDatetime
    message_count: int = 0

    model_config = {"from_attributes": True}


class ProposalOut(BaseModel):
    """One change a reply proposed: to the notes, to a dataset field (`set`), or a
    finding's dismissal (docs/dev/analyst/proposals.md)."""

    id: int
    seq: int
    op: Literal["add", "edit", "remove", "set", "dismiss"]
    section: str
    target_item_id: str | None = None
    target_text: str | None = None
    new_text: str | None = None
    finding_id: str | None = None
    count_at_proposal: int | None = None
    status: Literal["pending", "accepted", "rejected", "stale"]
    applied_item_id: str | None = None

    model_config = {"from_attributes": True}


ActionStatus = Literal["pending", "rejected", "running", "done", "partial", "failed", "stale", "undone"]


class ActionOut(BaseModel):
    """One action a reply proposed (docs/dev/analyst/actions.md)."""

    id: int
    seq: int
    action: str
    # What it acts on (batch D): a finding, a filter number or image numbers, or `all`
    # (batch E), with a label action's name in `arg`, and a caption edit's two texts in
    # `arg` and `arg2` (docs/dev/analyst/actions.md § Scopes).
    scope_kind: str = "finding"
    finding_id: str | None = None
    scope_refs: dict | None = None
    arg: str | None = None
    arg2: str | None = None
    count_at_proposal: int
    choice: dict | None = None
    status: ActionStatus
    job_id: str | None = None
    version_id: str | None = None
    result: dict | None = None
    error: str | None = None
    # Whether confirm planned a snapshot; None until confirmed, and on rows confirmed
    # before the setting existed, which all took one.
    snapshot: bool | None = None

    model_config = {"from_attributes": True}

    @computed_field
    @property
    def title(self) -> str:
        """The card's heading at the count the reply proposed, so a card that is not
        pending needs no preview to name itself. The preview's own `title` uses the
        count as it is now."""
        from backend.services.analyst_actions import Scope, action_title

        scope = Scope(self.scope_kind, finding_id=self.finding_id, refs=self.scope_refs, arg=self.arg,
                      arg2=self.arg2)
        return action_title(self.action, self.finding_id, self.count_at_proposal, scope)

    @computed_field
    @property
    def undoable(self) -> bool:
        """Done (or partial with saved changes), by an action with its own Undo."""
        from backend.services.analyst_actions import ACTIONS

        action = ACTIONS.get(self.action)
        return self.status in ("done", "partial") and action is not None and action.undo is not None

    @computed_field
    @property
    def changes_images(self) -> bool:
        """False for an action that changes no image (`look_for`): its card says that is
        why there is no snapshot."""
        from backend.services.analyst_actions import ACTIONS

        action = ACTIONS.get(self.action)
        return action is None or action.changes_images

    @computed_field
    @property
    def invalidates(self) -> str | None:
        """What the card refreshes after an action with no job runs or is undone:
        "labels", "captions", "subfolders", "content_groups", or "thresholds", else None (a job's end refreshes the rest)."""
        from backend.services.analyst_actions import ACTIONS

        action = ACTIONS.get(self.action)
        return action.invalidates if action is not None else None


class ChoiceOptionOut(BaseModel):
    value: str
    label: str
    # Crucible's words for this option, shown while it is the one picked: the style a
    # captioning model will use. `warning` is shown the same way, in warning colour: a
    # model that sends the images off the machine, or bills each call.
    note: str | None = None
    warning: str | None = None


class ChoiceOut(BaseModel):
    """A choice the card asks the user for, from options the server gives, never the
    model. Confirm refuses a value outside `options`."""

    key: str
    label: str
    options: list[ChoiceOptionOut]
    # Pre-selected, or None to make the user pick. For a `multiple` choice, a
    # comma-separated list of option values, or None for nothing ticked.
    default: str | None = None
    # Crucible's own words under the choice (a stale scope's model split).
    note: str | None = None
    # True for a checkbox group where the user picks one or more options, sent as
    # comma-separated values in `ActionConfirm.choice[key]`.
    multiple: bool = False
    # When set, shown and required only while choice `when_key` includes `when_value`.
    when_key: str | None = None
    when_value: str | None = None


class ActionPreviewOut(BaseModel):
    """What confirming would do now: the card's count, choices and refusals. Read-only:
    the row is not changed by a preview."""

    action: ActionOut
    title: str
    # The scope as it is now, by the action's own count.
    count: int
    # The images, for "Show images": the finding's own filter, or the chat's filter / `all`
    # scope (narrowed by `Action.preview_filter` where defined); None for an image list.
    filter_spec: dict | None = None
    choices: list[ChoiceOut] = Field(default_factory=list)
    # Action-specific facts for the card, e.g. `{"checks": ["technical", "aesthetic"]}`.
    detail: dict = Field(default_factory=dict)
    # The card's thumbnails: the first few images, or every one of an image scope.
    sample_ids: list[str] = Field(default_factory=list)
    # Crucible's words for a filter or image scope ("filter 3"); None for a finding.
    scope_words: str | None = None
    # The action has its own Undo on the card, so it takes no snapshot.
    undo: bool = False
    # False for an action that changes no image (`look_for`): no snapshot, for that reason.
    changes_images: bool = True
    # An action that asks about the snapshot (an in-place upscale with the setting off):
    # the choice key it depends on, and per value of it the plans Confirm may send, two
    # meaning the card shows both buttons. `snapshot_refusal` is the versioning-off
    # message for a value whose one plan is a snapshot.
    snapshot_key: str | None = None
    # The value of that choice that overwrites the originals ("replace").
    snapshot_asks: str | None = None
    snapshot_plans: dict[str, list[bool]] | None = None
    # Unconditional snapshot asking (`Action.asks = True`, e.g. `recaption`): always asks
    # when the setting is off, independent of any choice value.
    snapshot_asks_always: bool = False
    snapshot_options: list[bool] | None = None
    snapshot_refusal: str | None = None
    versioning_mode: str
    # Whether confirming now would take a snapshot first: the user's setting, or always
    # for the action that deletes files. The card says which, and sends it back.
    snapshot: bool = True
    # Why Confirm would be refused now; empty when it would go ahead.
    refusals: list[str] = Field(default_factory=list)
    # The finding has gone since the reply (fixed, dismissed or no longer computed).
    stale: bool = False


class RecaptionTrialSampleOut(BaseModel):
    """One image from a `recaption` 5-image trial, with its current caption for review."""
    id: str
    filename: str
    caption_text: str
    captioned: bool = True


class RecaptionContinuePreviewOut(BaseModel):
    """Preview for continuing a completed `recaption` 5-image trial onto the remaining
    images (`GET /chats/{id}/actions/{aid}/continue-preview`)."""
    trial_samples: list[RecaptionTrialSampleOut] = Field(default_factory=list)
    remaining_count: int
    model_label: str
    model_warning: str | None = None
    detail: dict = Field(default_factory=dict)
    versioning_mode: str
    snapshot: bool = True
    snapshot_asks_always: bool = True
    snapshot_options: list[bool] = Field(default_factory=lambda: [True])
    snapshot_refusal: str | None = None
    refusals: list[str] = Field(default_factory=list)
    trial_job_status: str | None = None


class ActionContinue(BaseModel):
    """Request body for `POST /chats/{id}/actions/{aid}/continue`."""
    expected_count: int = Field(..., ge=0)
    detail: dict | None = None
    snapshot: bool | None = None
    label: str | None = Field(default=None, max_length=200)


class ActionConfirm(BaseModel):
    # The count the card showed: a scope that changed since is refused, not run.
    expected_count: int = Field(..., ge=0)
    choice: dict[str, str] = Field(default_factory=dict)
    # The `detail` the card showed (the checks a score runs). Confirm refuses when it has
    # changed since, so a check the card did not list never runs. The card always sends it.
    detail: dict | None = None
    # The `snapshot` the card showed. Confirm refuses when the plan has changed since (the
    # setting turned on or off), so an action never runs with or without a snapshot the
    # card did not say. Optional, like `detail`; the card always sends it.
    snapshot: bool | None = None
    # The job's label, in place of "Analyst: <the card's title>", as every route that
    # starts a job takes one (CLAUDE.md § Data flow). The card sends none.
    label: str | None = Field(default=None, max_length=200)


class ToolCallOut(BaseModel):
    """One tool call a reply made and exactly what its result sent (phase 3d)."""
    id: int
    round: int
    call_id: str
    name: str
    arguments: str
    status: str
    result_text: str
    categories: list[str] | None = None
    chars: int = 0
    # The images whose pixels went with the call, by the chat's numbers (batch F3).
    images: list[int] | None = None

    model_config = {"from_attributes": True}


class DroppedActionOut(BaseModel):
    """Why one suggested action line in a reply could not be used or was adjusted
    (Decision 25 Step 3). Both fields are Crucible's own fixed words and never carry
    dataset or user text. `partial` is omitted when False so full drops keep their
    compact `{action, reason}` shape."""
    action: str | None = None
    reason: str
    partial: bool = False

    @model_serializer(mode="wrap")
    def _serialize(self, handler):
        data = handler(self)
        if not self.partial:
            data.pop("partial", None)
        return data


class RefsCeilingOut(BaseModel):
    """The highest committed `ChatRef.n` per kind when an assistant reply finished."""
    image: int = 0
    filter: int = 0


class ChatMessageOut(BaseModel):
    id: int
    seq: int
    role: str
    content: str
    status: str
    error_kind: str | None = None
    error_detail: str | None = None
    model: str | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    tokens_estimated: bool = False
    # The part of `tokens_in` the server read from its prompt cache; None when it did
    # not say.
    tokens_cached: int | None = None
    context_manifest: dict | None = None
    related_findings: list | None = None
    # A user message's attached images, by the chat's numbers (batch F2).
    attachments: list[int] | None = None
    # A user message's attached gallery filter, by its chat filter number.
    attached_filter: int | None = None
    # Decision 25 Step 3: dropped action lines, unissued ref citations, and ref ceiling.
    dropped_actions: list[DroppedActionOut] | None = None
    invalid_refs: list[str] | None = None
    refs_ceiling: RefsCeilingOut | None = None
    proposals: list[ProposalOut] = Field(default_factory=list)
    tool_calls: list[ToolCallOut] = Field(default_factory=list)
    actions: list[ActionOut] = Field(default_factory=list)
    plans: list[AnalystPlanOut] = Field(default_factory=list)
    created_at: UtcDatetime

    model_config = {"from_attributes": True}


class ImageRefOut(BaseModel):
    """An image number the chat gave out (docs/dev/analyst/refs.md). `image_id` and
    `file_name` are None once the image has left the dataset."""
    n: int
    image_id: str | None = None
    file_name: str | None = None


class FilterRefOut(BaseModel):
    """A filter number the chat gave out: the spec the gallery link opens, and
    Crucible's own words for it (`analyst_refs.describe_filter`). `replaced` is True when
    it names a content group that a later regroup replaced; `is_set` marks a fixed image
    set, and `gone` is True when that image set has been deleted."""
    n: int
    spec: dict
    label: str
    replaced: bool = False
    is_set: bool = False
    gone: bool = False


class ImageSetInfoOut(BaseModel):
    """Lightweight lookup of a fixed image set for the gallery chip
    (`GET /datasets/{dataset_id}/image-sets/{set_id}`). Returns `exists=False` when the
    set was deleted (e.g. with its chat) so the gallery chip says it is gone."""
    id: str
    exists: bool
    kind: str | None = None
    label: str
    part: str | None = None
    member_count: int = 0
    part_counts: dict[str, int] = Field(default_factory=dict)


class SaveSetAsLabelRequest(BaseModel):
    """Create (or reuse) a global label and attach it to every live image in an image set."""
    name: str = Field(..., min_length=1, max_length=64)
    part: Literal["keep", "extra", "runner_up"] | None = None
    color: str | None = Field(default=None, max_length=16)


class SaveSetAsLabelOut(BaseModel):
    label_id: str
    label_name: str
    created: bool
    assigned_count: int
    total_in_set: int


class ChatRefsOut(BaseModel):
    images: list[ImageRefOut] = Field(default_factory=list)
    filters: list[FilterRefOut] = Field(default_factory=list)


class ChatDetail(ChatOut):
    messages: list[ChatMessageOut]
    # Every image and filter number the chat gave out, for the reply's chips.
    refs: ChatRefsOut = Field(default_factory=ChatRefsOut)


class ChatCreate(BaseModel):
    title: str = Field("", max_length=200)
    provider_id: str | None = Field(None, max_length=36)
    model: str = Field("", max_length=255)

    @field_validator("model")
    @classmethod
    def _strip_model(cls, v: str) -> str:
        return v.strip()


class ChatUpdate(BaseModel):
    """Absent fields are left alone. `privacy: null` clears the override (read through
    `model_fields_set`), and a provider change clears it too; sending `privacy` in the
    same request as a provider change is a 422, so a form that resends its toggles
    cannot carry them over."""

    title: str | None = Field(None, max_length=200)
    provider_id: str | None = Field(None, max_length=36)
    model: str | None = Field(None, max_length=255)
    privacy: dict[str, bool] | None = None

    @field_validator("model")
    @classmethod
    def _strip_model(cls, v: str | None) -> str | None:
        return v.strip() if v is not None else None

    @field_validator("privacy")
    @classmethod
    def _check_privacy(cls, v: dict[str, bool] | None) -> dict[str, bool] | None:
        return check_privacy(v)


# The most images one message may carry (decision 21's batch F amendment, ruling 8).
MAX_ATTACHED_IMAGES = 8


class PreviewRequest(BaseModel):
    # The message being typed; the preview then shows exactly what sending it would send.
    draft: str = Field("", max_length=20_000)
    # The images attached to it, by id (batch F2).
    image_ids: list[str] = Field(default_factory=list, max_length=MAX_ATTACHED_IMAGES)
    # An optional gallery filter attached to the message.
    filter_spec: FilterSpec | None = None


class TextPart(BaseModel):
    type: Literal["text"] = "text"
    text: str


class ImagePart(BaseModel):
    """An image the message carries, named by the chat's number and its id. Its pixels
    are made only at send time (`analyst_images.materialize`), so the preview stays small
    and `build_context` stays the one place that decides what goes."""
    type: Literal["image"] = "image"
    number: int
    image_id: str


ContentPart = Annotated[TextPart | ImagePart, Field(discriminator="type")]


class ContextMessage(BaseModel):
    role: Literal["system", "user", "assistant"]
    # Text, or, for the message whose images go (batch F2), text and image parts.
    content: str | list[ContentPart]

    def text(self) -> str:
        """The message's text alone: its image parts carry none."""
        if isinstance(self.content, str):
            return self.content
        return "".join(p.text for p in self.content if isinstance(p, TextPart))


class CategoryManifest(BaseModel):
    sent: bool
    chars: int = 0
    items: int = 0


class ContextManifest(BaseModel):
    categories: dict[str, CategoryManifest]
    # Where each category's on/off came from: the chat's override or the provider default.
    privacy_source: Literal["chat", "provider", "none"]
    history_messages: int = 0
    history_dropped: int = 0
    # Earlier replies sent as a placeholder, because their context shared a category
    # that is off now (`analyst_context._history`).
    history_withheld: int = 0
    # The categories of the earlier replies this context carried as written. A reply may
    # restate what one of them quoted, so it is withheld on these too
    # (`analyst_context._sent_then`).
    history_categories: list[str] = Field(default_factory=list)
    total_chars: int = 0
    # A character estimate (chars / 4); the real count comes from the server's usage.
    estimated_tokens: int = 0
    # How much this send may carry, in characters (`analyst_context.size_budgets`): the
    # history budget, and with tools a turn's results and one result; `sizing` says what
    # set them: "default" (window unknown), "window", "billed cap" or "local ceiling".
    # None on a manifest stored before batch A.
    history_budget_chars: int | None = None
    tool_turn_chars: int | None = None
    tool_result_chars: int | None = None
    max_tool_rounds: int | None = None
    max_calls_per_round: int | None = None
    max_images_per_reply: int | None = None
    sizing: str | None = None
    # Section -> the note item ids in the order the context numbered them (1-based).
    note_numbers: dict[str, list[str]] = Field(default_factory=dict)
    # The dataset fields a `set` proposal may change, as the context showed them ("" when
    # unset), only for the categories that showed them: what the reply saw, which a
    # proposal's accept compares against (docs/dev/analyst/proposals.md).
    field_values: dict[str, str] = Field(default_factory=dict)
    # The tools offered with this context (phase 3), by name; empty when the chat's model
    # has not passed the tool-call probe, its privacy offers none, or tools did not fit
    # the model's context window.
    tools_offered: list[str] = Field(default_factory=list)
    # Why tools were omitted when eligible: "context_window" when the window could not fit
    # the prompt, tool schemas, reply reserve, and a minimal tool result.
    tools_omitted_reason: Literal["context_window"] | None = None
    # The actions the system prompt offered (phase 4), by name; empty when `numbers` is
    # off, since the model then saw no findings to act on.
    actions_offered: list[str] = Field(default_factory=list)
    # The chat's numbers of the images whose pixels this send carried (batch F2).
    images_sent: list[int] = Field(default_factory=list)
    # The tool calls the reply made, counted when it is stored. Each one's categories are
    # merged into `categories`, so the history rule sees what a tool sent.
    tool_calls: int = 0


class BudgetOut(BaseModel):
    """Where a chat and today stand against the token budgets. Only a billed provider
    meets them, so `would_exceed` is always False for a free one."""

    billed: bool
    # The most the next send could use: its context plus a full-length reply.
    estimate: int
    chat_used: int
    chat_budget: int
    day_used: int
    # What billed replies still being written hold of the day's budget: their usage is
    # recorded only when each ends, and `would_exceed` counts it beside `day_used`.
    day_held: int = 0
    day_budget: int
    would_exceed: bool


class ContextOut(BaseModel):
    """How the next send sits in the model's context window, for the composer's meter.
    A warning only: nothing here refuses a send (the user's ruling of 2026-12-08)."""

    # The window, or None when neither the user nor the server gave one.
    window: int | None
    source: Literal["typed", "server", "not_loaded", "unknown"]
    detail: str
    # The request's estimate (characters ÷ 4), as `manifest.estimated_tokens`.
    prompt: int
    # Room the reply needs: the provider's Max tokens.
    reply_reserve: int
    # What a reply that uses tools may add to its later requests (0 with no tools). Shown,
    # not counted in `state` (chat_runner.context_status says why).
    tool_reserve: int = 0
    # ok; tight (prompt + reply_reserve > window: the reply may be cut off); over (prompt >
    # window: the server will refuse it or cut it); unknown (no window).
    state: Literal["ok", "tight", "over", "unknown"]


class ImagesOut(BaseModel):
    """Whether an image may go to this chat's model, and if not, the first gate that is
    shut (`analyst_images.image_gate`). `reason` is None exactly when `sendable`."""
    sendable: bool
    reason: Literal["no_provider", "privacy", "send_images", "unchecked", "failed", "capped_by_probe"] | None = None
    # `view_images`' caps (batch F3), so the page states them without keeping a copy.
    view_per_call: int
    view_per_reply: int


class PreviewOut(BaseModel):
    messages: list[ContextMessage]
    manifest: ContextManifest
    privacy: dict[str, bool]
    budget: BudgetOut
    # None when the chat has no provider yet.
    context: ContextOut | None = None
    images: ImagesOut
    # True when chat auto-probing is currently held off after a model-side inconclusive
    # probe (cut off at Max tokens or timed out), until edited or manually re-checked.
    tools_probe_held_off: bool = False
    vision_probe_held_off: bool = False
    # Attached ids left out because they are not images of the chat's dataset (deleted or
    # moved since): the page takes them out of the draft (batch F2).
    dropped_images: list[str] = Field(default_factory=list)
    # True when the attached gallery filter was dropped (e.g. replaced content group or
    # deleted video/run): the page clears it and toasts.
    dropped_filter: bool = False
    # Disabled privacy categories whose words appear in the attached gallery filter.
    filter_privacy_warnings: list[str] = Field(default_factory=list)


class SendRequest(BaseModel):
    content: str = Field(..., min_length=1, max_length=20_000)
    # The images attached to the message, by id: all from the chat's dataset (batch F2).
    image_ids: list[str] = Field(default_factory=list, max_length=MAX_ATTACHED_IMAGES)
    # An optional gallery filter attached to the message.
    filter_spec: FilterSpec | None = None

    @field_validator("content")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("A message cannot be empty")
        return v
