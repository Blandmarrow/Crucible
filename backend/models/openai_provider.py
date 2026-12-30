from datetime import datetime
from uuid import uuid4

from sqlalchemy import JSON, Boolean, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base, utcnow


class OpenAIProvider(Base):
    __tablename__ = "openai_providers"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    name: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    base_url: Mapped[str] = mapped_column(String(1024), nullable=False)
    api_key: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    default_model: Mapped[str] = mapped_column(String(255), nullable=False, default="", server_default="")
    max_image_px: Mapped[int] = mapped_column(Integer, nullable=False, default=1024, server_default="1024")
    max_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=2048, server_default="2048")
    timeout_s: Mapped[int] = mapped_column(Integer, nullable=False, default=300, server_default="300")
    # How many caption requests a job sends this provider at once (M10 T2). 1 keeps
    # the one-at-a-time behaviour a server with a single slot needs.
    max_concurrent: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    # NULL means "follow the URL" (schemas.openai_provider._is_remote); True/False is the
    # user's word on whether this provider bills per call. See provider_is_billed.
    billed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    # What the analyst chat may send this provider, {category: bool} (M12 phase 2). NULL
    # follows `provider_is_billed`: a billed provider gets numbers only, a free one
    # everything. See backend/services/analyst_context/contracts.py.
    analyst_privacy: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    # Whether each model passed the analyst's tool-call probe (M12 phase 3),
    # {model: {"ok": bool, "checked_at": iso, "detail": str}}. Tool support belongs to a
    # model, not a server, so it is keyed by model. NULL, or no entry for a model, means
    # never probed, and the chat sends that model no tools. Cleared when the server or
    # whether it bills changes. See schemas.openai_provider.tools_ok.
    tools_probe: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    # Whether the analyst's caption check may send this provider images (M12 phase 5b).
    # NULL follows the URL: on for a local server, off for a remote one (a remote server
    # gets nothing a user did not switch on). True/False is the user's word. Reset to NULL
    # when the address changes. See schemas.openai_provider.provider_sends_images.
    send_images: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    # Whether each model returns usable logprobs for a yes/no question (M12 phase 5b),
    # {model: {"ok": bool, "checked_at": iso, "detail": str, "thinking": "off" | "on" | None}}.
    # Cleared when `tools_probe` is. See services/logprobs_probe.py.
    logprobs_probe: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    # Whether each model sees images, by the analyst's vision check (M12 batch F),
    # {model: {"ok": bool, "checked_at": iso, "detail": str}}. Cleared when `tools_probe`
    # is. One of the gates `analyst_images.image_gate` reads. See services/vision_probe.py.
    vision_probe: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    # How many tokens one request may hold, typed by the user (the analyst chat's context
    # meter). NULL means detect it from the server (services/context_window.py), which a
    # remote API cannot answer. Reset to NULL when the address changes.
    context_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
