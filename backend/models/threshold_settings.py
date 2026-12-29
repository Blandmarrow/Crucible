from sqlalchemy import JSON, Boolean, Float, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base


class ThresholdSettings(Base):
    __tablename__ = "threshold_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    blur_threshold: Mapped[float] = mapped_column(Float, nullable=False, server_default="100.0")
    noise_threshold: Mapped[float] = mapped_column(Float, nullable=False, server_default="15.0")
    uniformity_threshold: Mapped[float] = mapped_column(Float, nullable=False, server_default="12.0")
    duplicate_threshold: Mapped[float] = mapped_column(Float, nullable=False, server_default="8.0")
    watermark_threshold: Mapped[float] = mapped_column(Float, nullable=False, server_default="0.6")
    nsfw_threshold: Mapped[float] = mapped_column(Float, nullable=False, server_default="0.5")
    gdino_threshold: Mapped[float] = mapped_column(Float, nullable=False, server_default="0.35")
    sam3_threshold: Mapped[float] = mapped_column(Float, nullable=False, server_default="0.5")
    versioning_mode: Mapped[str] = mapped_column(String(16), nullable=False, server_default="off")
    auto_rescan_on_open: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="0")
    auto_unload_after_scoring: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="1")
    comfyui_url: Mapped[str] = mapped_column(String(500), nullable=False, server_default="")
    comfy_workflow_dir: Mapped[str] = mapped_column(String(1000), nullable=False, server_default="")
    # Unload a local Strata LLM server before ComfyUI generates (M6 §9,
    # backend/services/llm_server.py). Off by default: only a card too small for both needs it.
    llm_gpu_handoff: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="0")
    # How many caption requests a job sends Ollama at once (M10 T2). Ollama has no
    # provider row, so these three columns are its app-wide equivalents of a provider's
    # `max_concurrent`, `max_image_px`, and `timeout_s`. NULL on max_px / timeout_s means
    # "inherit `.env` (`OLLAMA_IMAGE_MAX_PX`) / code default (`CAPTION_TIMEOUT_S`)".
    ollama_max_concurrent: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    ollama_image_max_px: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ollama_timeout_s: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # The analyst chat's token budgets (M12 phase 2), met only by billed providers: per
    # chat over its whole life, and per local calendar day across every chat.
    analyst_chat_budget_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default="200000")
    analyst_daily_budget_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1000000")
    # Characters of live notes per scope (the M12 review pass): one dataset's notes, and the
    # app-wide "About me". Read by notes_service.cap_for, bounded by its NOTES_CAP_MIN/MAX.
    analyst_dataset_notes_chars: Mapped[int] = mapped_column(Integer, nullable=False, server_default="4000")
    analyst_app_notes_chars: Mapped[int] = mapped_column(Integer, nullable=False, server_default="2000")
    # The most chat history, and tool results in one turn, sent to a billed provider, in
    # characters (follow-up batch A), and to a free one whose context window is known (the
    # window can hold it lower). Settings shows both in tokens, characters ÷ 4. Read by
    # analyst_context.size_budgets, bounded by its HISTORY_SETTING_MIN/MAX_CHARS.
    analyst_billed_history_chars: Mapped[int] = mapped_column(Integer, nullable=False, server_default="24000")
    analyst_local_history_chars: Mapped[int] = mapped_column(Integer, nullable=False, server_default="96000")
    # Tool-loop limits per reply (Decision 25 Step 4), resolved per send by provider
    # billing status: local/free defaults (12, 10, 16) vs. billed defaults (4, 5, 8).
    analyst_local_max_tool_rounds: Mapped[int] = mapped_column(Integer, nullable=False, server_default="12")
    analyst_local_max_calls_per_round: Mapped[int] = mapped_column(Integer, nullable=False, server_default="10")
    analyst_local_max_images_per_reply: Mapped[int] = mapped_column(Integer, nullable=False, server_default="16")
    analyst_billed_max_tool_rounds: Mapped[int] = mapped_column(Integer, nullable=False, server_default="4")
    analyst_billed_max_calls_per_round: Mapped[int] = mapped_column(Integer, nullable=False, server_default="5")
    analyst_billed_max_images_per_reply: Mapped[int] = mapped_column(Integer, nullable=False, server_default="8")
    # Whether an analyst action takes a snapshot first (follow-up batch D, ruling 5
    # of 2026-12-10). Read and pinned at confirm by analyst_actions._snapshot_plan;
    # `delete_duplicate_copies` snapshots whatever it says.
    analyst_snapshot_before_action: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="1")
    # Plan-and-Run Auto Mode settings (M13 Phase 4, Decision 27): opt-in global gate for
    # Tier 1 reversible inline edits (OFF by default; each Plan Card also requires its own
    # unchecked confirmation box) and default per-plan token budget for billed providers.
    analyst_plan_allow_tier1: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="0")
    analyst_plan_budget_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default="500000")
    # Opt-in CPU CLIP text encoding (Decision 24): runs QuickGELU ViT-L/14 text queries on
    # CPU (0 VRAM, never touches CUDA) across visual search, custom content groups, and Look For.
    clip_text_on_cpu: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="0")
    # Not a setting: the ComfyUI parser version the startup metadata sweep last finished
    # at (services/generation_metadata_sweep.py). The sweep reads every ComfyUI row's JSON,
    # ~55 KB each, so it runs once per parser version rather than on every launch.
    comfy_metadata_swept: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")

    # Secrets, editable from Settings -> API Keys. The column names MUST equal the
    # backend.config.Settings field names of the same secrets: secrets_service uses one
    # `field` string for both getattr(row, field) and getattr(settings, field). ""
    # is the not-set sentinel (never NULL) and means "inherit the .env/OS-env value".
    hf_token: Mapped[str] = mapped_column(String(500), nullable=False, server_default="")
    gelbooru_api_key: Mapped[str] = mapped_column(String(500), nullable=False, server_default="")
    gelbooru_user_id: Mapped[str] = mapped_column(String(500), nullable=False, server_default="")

    # The Captioning page's remembered setup, its shape owned by the frontend. NULL means
    # never saved, which is what lets Settings' caption defaults apply; none_as_null keeps
    # a Python None from being stored as JSON `null`, which is not NULL.
    captioning_workflow: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    # The Runs page's start form as last left (M6 §6), its shape owned by the frontend.
    # NULL means never saved: the form starts from its defaults.
    run_form: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    # The gallery selection bar's chosen actions and their order, one choice for every
    # dataset (review pass ruling 6). NULL means never saved: the bar shows its defaults.
    selection_bar: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
