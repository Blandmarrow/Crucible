"""Analyst chats (M12 phase 2): a dataset's conversations, their messages, and the token
usage every LLM call records.

- **A chat belongs to one dataset** and cascades with it (decision 21). Its provider is
  `SET NULL` on delete, so removing a provider keeps the history and asks for a new one.
- **`privacy` on a chat is an override** of the provider's defaults, NULL meaning "follow
  the provider". It is cleared whenever the chat's provider changes, so a toggle chosen
  for a local server never carries over to a paid remote one
  (`backend/services/analyst_context.py`).
- **`llm_usage` is the budget's only source**: one row per call, summed when a budget is
  checked, never a running counter. Its `chat_id` is `SET NULL`, so deleting a chat does
  not hand its tokens back to the daily budget.

See docs/dev/analyst/chat.md.
"""
from datetime import datetime
from typing import TYPE_CHECKING
from uuid import uuid4

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.database import Base

if TYPE_CHECKING:
    from backend.models.analyst_plan import AnalystPlan

CHAT_ROLES = ("user", "assistant")
MESSAGE_STATUSES = ("complete", "partial", "cancelled", "error")
PROPOSAL_OPS = ("add", "edit", "remove", "set", "dismiss")
PROPOSAL_STATUSES = ("pending", "accepted", "rejected", "stale")
ACTION_STATUSES = ("pending", "rejected", "running", "done", "partial", "failed", "stale")
REF_KINDS = ("image", "filter")
IMAGE_SET_KINDS = ("visual_search", "near_duplicates", "make_set", "quota_set")
IMAGE_SET_PARTS = ("keep", "extra", "runner_up")
LLM_USAGE_SOURCES = ("chat", "plan_job", "batch_job")


class Chat(Base):
    __tablename__ = "chats"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    dataset_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("datasets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False, default="", server_default="")
    provider_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("openai_providers.id", ondelete="SET NULL"), nullable=True
    )
    model: Mapped[str] = mapped_column(String(255), nullable=False, default="", server_default="")
    # {category: bool} over the provider's defaults; NULL follows the provider.
    privacy: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )


class ChatMessage(Base):
    __tablename__ = "chat_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chat_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("chats.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Order within the chat, 0-based; unique per chat.
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="complete", server_default="complete")
    # Set on `error`: a short machine kind (`transient`, `fatal`, `rejected`, `timeout`,
    # `interrupted`, `budget`) and the message shown to the user. Never the API key.
    error_kind: Mapped[str | None] = mapped_column(String(32), nullable=True)
    error_detail: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # The model that wrote an assistant reply, kept because the chat's model can change.
    model: Mapped[str | None] = mapped_column(String(255), nullable=True)
    tokens_in: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tokens_out: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # True when the server reported no usage and the counts are a character estimate.
    tokens_estimated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    # How many of `tokens_in` the server read from its prompt cache, summed over the
    # turn's calls that said; NULL when none did (`chat_stream.cached_tokens`).
    tokens_cached: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # On an assistant row: which categories the context sent and how big each was, and
    # the note numbers the model was shown (what a proposal's "remove open_item 3" means).
    context_manifest: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    # On an assistant row: the findings and image count its context showed, so the next
    # message can say what changed since ("Blurry 30 -> 0").
    findings_summary: Mapped[list | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    image_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # On an assistant row: the finding ids Crucible shows under the reply, chosen by
    # Crucible rather than the model.
    related_findings: Mapped[list | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    # On a user row: the chat's numbers (`chat_refs`) for the images attached to it, in the
    # order attached (batch F2). Numbers, not ids, and no foreign key, so a restored image
    # keeps its number. See docs/dev/analyst/images-chat.md § Attachments.
    attachments: Mapped[list | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    # On a user row: the chat's filter number (`chat_refs`, kind="filter") for a gallery
    # filter attached to the message. Number, not spec, so `chat_refs` resolves it once.
    attached_filter: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # On an assistant row (Decision 25 Step 3): why action lines in the reply's block were
    # dropped (`[{"action": str | None, "reason": str}]`), made-up ref citations in prose
    # (`["filter:8", "image:40"]`), and the highest committed `ChatRef.n` per kind when the
    # reply finished (`{"image": int, "filter": int}`) so chips never bind retroactively.
    dropped_actions: Mapped[list | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    invalid_refs: Mapped[list | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    refs_ceiling: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )

    # A reply's note proposals (phase 2d), always loaded with the message: every
    # `ChatMessageOut` carries them, and a lazy load on an async session would raise.
    proposals: Mapped[list["ChatProposal"]] = relationship(
        "ChatProposal", order_by="ChatProposal.seq", lazy="selectin",
        cascade="all, delete-orphan", passive_deletes=True,
    )
    # The tool calls the reply made (phase 3d), loaded with it for the same reason.
    tool_calls: Mapped[list["ChatToolCall"]] = relationship(
        "ChatToolCall", order_by="ChatToolCall.id", lazy="selectin",
        cascade="all, delete-orphan", passive_deletes=True,
    )
    # The actions the reply proposed (phase 4), loaded with it for the same reason.
    actions: Mapped[list["ChatAction"]] = relationship(
        "ChatAction", order_by="ChatAction.seq", lazy="selectin",
        cascade="all, delete-orphan", passive_deletes=True,
    )
    # The curation plans the reply drafted (M13 phase 4), loaded with it for the same reason.
    plans: Mapped[list["AnalystPlan"]] = relationship(
        "AnalystPlan", order_by="AnalystPlan.created_at", lazy="selectin",
        cascade="all, delete-orphan", passive_deletes=True,
    )

    __table_args__ = (UniqueConstraint("chat_id", "seq", name="uq_chat_messages_chat_seq"),)


class ChatToolCall(Base):
    """One tool call a reply made, and exactly what its result sent the model (M12
    phase 3d, docs/dev/analyst/tool-loop.md).

    Hung off the reply's row rather than stored as `role=tool` messages, so a turn keeps
    one reply row (the user's ruling of 2026-11-19). Later turns do not resend these:
    history carries the reply text only. `arguments` is the raw text the model sent,
    valid JSON or not; `categories` are the privacy categories `result_text` carries.
    """

    __tablename__ = "chat_tool_calls"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    message_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("chat_messages.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # 0 for the first call to the model in the turn, 1 for the second, and so on.
    round: Mapped[int] = mapped_column(Integer, nullable=False)
    call_id: Mapped[str] = mapped_column(String(128), nullable=False, default="", server_default="")
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    arguments: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    # `ok` or `error`: whether the tool ran, not whether it found anything.
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    result_text: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    categories: Mapped[list | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    chars: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    # `view_images` (batch F3): the chat's numbers for the images whose pixels went with
    # this call, in order; NULL for a call that sent none. An image whose file could not
    # be read is not in it.
    images: Mapped[list | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)


class ChatRef(Base):
    """A number the chat gave an image or a filter, so the model can name either without
    a path, an id or a filter of its own (M12 follow-up batch B, docs/dev/analyst/refs.md).

    **Numbered per chat, not per reply**: history carries a reply's text but never its
    tool results, so "image 12" from two turns back must still mean the same image. A tool
    numbers an image the first time it shows it, and the same image keeps its number.

    `key` is the image id, or for a filter its spec as canonical JSON, so a repeat gets the
    same number. **No foreign key to the image**: a restore re-inserts a deleted image
    under its old id, and the number then works again; until then it resolves to "no
    longer in this dataset". The chat cascades.
    """

    __tablename__ = "chat_refs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chat_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("chats.id", ondelete="CASCADE"), nullable=False
    )
    # `image` or `filter` (`REF_KINDS`); each kind counts from 1 on its own.
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    n: Mapped[int] = mapped_column(Integer, nullable=False)
    key: Mapped[str] = mapped_column(Text, nullable=False)
    # A filter's `FilterSpec`, as stored; NULL for an image.
    filter_spec: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint("chat_id", "kind", "n", name="uq_chat_refs_number"),
        UniqueConstraint("chat_id", "kind", "key", name="uq_chat_refs_key"),
    )


class ChatProposal(Base):
    """One change that a reply proposed in its `crucible-notes` block, waiting for the
    user: to the notes, to the dataset's goal, target resolution or default licence, or a
    finding's dismissal (docs/dev/analyst/proposals.md).

    `target_item_id` has no foreign key: it names an item in either note table, and an
    item gone since is exactly what makes a proposal `stale`. `applied_item_id` and
    `applied_before` are what an accepted proposal's undo needs.
    """

    __tablename__ = "chat_proposals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    message_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("chat_messages.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Order within the reply's block.
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    op: Mapped[str] = mapped_column(String(16), nullable=False)
    # A dataset section (`preference`, `decision`, `open_item`) or `about_me`; for `set`,
    # the dataset field (`PROPOSAL_FIELDS`); for `dismiss`, `dismissal`.
    section: Mapped[str] = mapped_column(String(32), nullable=False)
    # Edit and remove: the item the reply's numbering pointed at, and its text then.
    # Set: the field's value when the reply was stored ("" when unset).
    target_item_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    target_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Add and edit: the proposed text. Set: the proposed value. Dismiss: the reason.
    new_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Dismiss: the finding it dismisses.
    finding_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Set on the licence: images using the dataset's default when the reply was stored,
    # which the card shows, as an action's `count_at_proposal`.
    count_at_proposal: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending", server_default="pending")
    # Once accepted: the item it added or changed, and an edit's or removal's text before.
    # Set: the field's value before. Dismiss: the dismissal note it added, and the live
    # dismissal it replaced (a resurfaced finding's), which undo restores.
    applied_item_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    applied_before: Mapped[str | None] = mapped_column(Text, nullable=True)
    replaced_item_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )


class ChatAction(Base):
    """One action a reply proposed in its `crucible-actions` block, run only once the
    user confirms it, after a snapshot unless the user's setting says not
    (docs/dev/analyst/actions.md and docs/dev/analyst/action-lifecycle.md).

    The row is the idempotency key: confirming claims it `pending` to `running` with a
    conditional update, so a double click runs it once. `count_at_proposal` is the
    scope's size when the reply was stored, from the action's own count and never the
    finding's (a duplicates finding counts groups). `choice` is what the user picked on
    the card, from a list the server gave. `job_id` is the `analyst_action` job;
    `result` holds what it did, including the id of a job it queued in turn.
    """

    __tablename__ = "chat_actions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    message_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("chat_messages.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Order within the reply's block.
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    # What the action acts on: a finding (`finding_id`), a filter the chat numbered
    # (`scope_refs={"filter": n}`), images it numbered (`scope_refs={"images": [n, ...]}`),
    # every image (`all`), custom content groups (`content_groups`, `scope_refs={"ops": [...]}`),
    # or a global quality flag threshold (`threshold`, `scope_refs={"setting_key", "value"}`).
    # `finding_id` is NULL for every non-finding scope.
    scope_kind: Mapped[str] = mapped_column(String(16), nullable=False, default="finding", server_default="finding")
    finding_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    scope_refs: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    # The action's arguments from the reply, cleaned: a label action's label name, a folder
    # path, or `set_threshold`'s setting key in `arg`; a caption edit's text to find and
    # replacement (`""` deletes), the tag to merge and tag to keep, or `set_threshold`'s
    # formatted value in `arg2`.
    arg: Mapped[str | None] = mapped_column(String(64), nullable=True)
    arg2: Mapped[str | None] = mapped_column(String(64), nullable=True)
    count_at_proposal: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    choice: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending", server_default="pending")
    # Pruned jobs and snapshots leave the action's record standing.
    job_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("background_jobs.id", ondelete="SET NULL"), nullable=True
    )
    version_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("dataset_versions.id", ondelete="SET NULL"), nullable=True
    )
    result: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # Whether confirm planned a snapshot (follow-up batch D): NULL before it was
    # confirmed, and on every row confirmed before the setting existed, which all took one.
    snapshot: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )


class LlmUsage(Base):
    """One LLM call's tokens. Budgets sum these rows (see the module docstring)."""

    __tablename__ = "llm_usage"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # The local calendar date of the call, `YYYY-MM-DD`: the daily budget's key.
    day: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    chat_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("chats.id", ondelete="SET NULL"), nullable=True, index=True
    )
    message_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("chat_messages.id", ondelete="SET NULL"), nullable=True
    )
    provider_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("openai_providers.id", ondelete="SET NULL"), nullable=True
    )
    tokens_in: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    tokens_out: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    # The part of `tokens_in` read from the server's prompt cache; NULL when the server
    # did not say. Shown, never subtracted: a budget counts `tokens_in` in full.
    tokens_cached: Mapped[int | None] = mapped_column(Integer, nullable=True)
    estimated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    # Whether the provider counted as billed at call time; only billed calls meet a budget.
    billed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    # Origin of the call (`chat`, `plan_job`, `batch_job`): `chat_runner.billed_used`
    # scopes interactive chat budgets to `source == "chat"` while daily budgets sum all
    # billed calls and `billed_used_for_plan` sums `plan_id`.
    source: Mapped[str] = mapped_column(
        String(24), nullable=False, default="chat", server_default="chat", index=True
    )
    job_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("background_jobs.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # Links to `analyst_plans.id` (migration `d4e9a1b7c3f2`); intentionally no FK so
    # deleting a plan never refunds daily-budget usage. Written with `source="plan_job"`
    # by `visual_audit_service.py` and Phase 4 plan jobs/wakeups.
    plan_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)


class ChatActionChange(Base):
    """What an action that keeps its own undo changed, one row per change (follow-up batch
    D, decision 21's batch D amendment, ruling 4): the label actions record each label
    they added to or took from an image, and a label they created; E's caption edits will
    record each caption's text before and the hash of the one they wrote. Undo reads
    these and nothing else, so it reverses exactly what the action did.

    **No foreign key to the image or the label**, as the labels mirror has none: a
    snapshot restore can bring an image back under its old id, and a label deleted
    since must not take the record with it. The action cascades.
    """

    __tablename__ = "chat_action_changes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    action_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("chat_actions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # `label_added`, `label_removed`, `label_created`, `caption` (`before` is the old
    # caption text, `after_hash` the `caption_hash` of the text written),
    # `content_groups` (`before` is JSON of the prior custom config and grouping state,
    # `after_hash` the saved `config_fingerprint`), `subfolder` (`before` is the old
    # subfolder, `after_hash` the target subfolder path — not a hash), `gate_flags`
    # (`before` is JSON of the cleared `gate_rejected` and `gate_reasons` flags), or
    # `threshold` (`before` is JSON `{"setting_key", "value"}` of the prior threshold,
    # `after_hash` the formatted new value — not a hash).
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    image_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    label_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    before: Mapped[str | None] = mapped_column(Text, nullable=True)
    after_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)


class ChatImageSet(Base):
    """A fixed set of images built by an analyst tool (`search_visual`,
    `find_near_duplicates`, `make_set`) and exposed behind a normal `[[filter:N]]` ref
    (Decision 25 Step 6).

    - **Owned by its chat and tied to its dataset**: deleting the chat (or dataset)
      cascades both the set and its members.
    - **`privacy_categories`** records every privacy category that contributed to making
      this set (including categories inherited from source filters or parent sets) so
      `_stored_refusal` enforces privacy even through an opaque set UUID.
    - **`recipe`** stores structured inputs so Crucible renders its own human-readable
      words for user chips and privacy-redacted words for the model.
    """

    __tablename__ = "chat_image_sets"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    # NULL for standalone UI-created sets (e.g. Health → Attributes quota solver);
    # chat-owned sets cascade when their chat is deleted.
    chat_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("chats.id", ondelete="CASCADE"), nullable=True, index=True
    )
    dataset_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("datasets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # `visual_search`, `near_duplicates`, `make_set`, or `quota_set` (`IMAGE_SET_KINDS`).
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    recipe: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    privacy_categories: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    member_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)


class ChatImageSetMember(Base):
    """One image in a `ChatImageSet`, ordered by `rank` (Decision 25 Step 6).

    **No foreign key to `images`**, matching `chat_refs`, `look_for_results`, and
    `content_group_members`: a snapshot restore re-inserts a deleted image under its old
    id and membership recovers automatically, while every read joins `images` on the
    set's dataset so deleted or cross-dataset images drop out. Not mirrored on
    `VersionImageState` because sets record chat-scoped tool results, not image data.
    """

    __tablename__ = "chat_image_set_members"

    set_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("chat_image_sets.id", ondelete="CASCADE"), primary_key=True
    )
    image_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # Optional 0-based group index (Step 7 near-duplicate groups); NULL for flat sets.
    group_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Optional `"keep"`, `"extra"`, or `"runner_up"` (`IMAGE_SET_PARTS`); NULL for single-part sets.
    part: Mapped[str | None] = mapped_column(String(16), nullable=True)
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    rank: Mapped[int] = mapped_column(Integer, nullable=False)

    __table_args__ = (
        Index("ix_chat_image_set_members_image", "image_id"),
        Index("ix_chat_image_set_members_set_rank", "set_id", "rank"),
        Index("ix_chat_image_set_members_set_part_rank", "set_id", "part", "rank"),
    )
