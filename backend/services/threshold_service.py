from decimal import Decimal
import math

from sqlalchemy.ext.asyncio import AsyncSession

from backend.models.threshold_settings import ThresholdSettings


def format_threshold_value(val: float) -> str:
    """Format a finite numeric threshold keeping every significant digit and never
    using scientific notation (e.g. 1234.567 -> '1234.567', 150.0 -> '150',
    1000000.0 -> '1000000', 0.00001 -> '0.00001', 100.0 -> '100')."""
    v = float(val)
    if not math.isfinite(v):
        return str(v)
    if v == 0.0:
        return "0"
    text = format(Decimal(repr(v)), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


DEFAULTS = dict(
    id=1,
    blur_threshold=100.0,
    noise_threshold=15.0,
    uniformity_threshold=12.0,
    duplicate_threshold=8.0,
    watermark_threshold=0.6,
    nsfw_threshold=0.5,
    gdino_threshold=0.35,
    sam3_threshold=0.5,
    versioning_mode="off",
    auto_rescan_on_open=False,
    auto_unload_after_scoring=True,
    comfyui_url="",
    comfy_workflow_dir="",
    llm_gpu_handoff=False,
    ollama_max_concurrent=1,
    ollama_image_max_px=None,
    ollama_timeout_s=None,
    analyst_chat_budget_tokens=200_000,
    analyst_daily_budget_tokens=1_000_000,
    analyst_dataset_notes_chars=4000,
    analyst_app_notes_chars=2000,
    analyst_billed_history_chars=24_000,
    analyst_local_history_chars=96_000,
    analyst_local_max_tool_rounds=12,
    analyst_local_max_calls_per_round=10,
    analyst_local_max_images_per_reply=16,
    analyst_billed_max_tool_rounds=4,
    analyst_billed_max_calls_per_round=5,
    analyst_billed_max_images_per_reply=8,
    analyst_snapshot_before_action=True,
    analyst_plan_allow_tier1=False,
    analyst_plan_budget_tokens=500_000,
    clip_text_on_cpu=False,
    comfy_metadata_swept=0,
    # Secrets: "" means "no DB override, inherit the .env/OS-env value". These belong in
    # DEFAULTS even though "" is also the server_default, because get_thresholds builds a
    # *transient* ThresholdSettings(**DEFAULTS) when no row exists, and an unset attribute
    # on a transient object reads None rather than "".
    hf_token="",
    gelbooru_api_key="",
    gelbooru_user_id="",
)


OLLAMA_IMAGE_MAX_PX_MIN = 128
OLLAMA_TIMEOUT_S_MIN = 10
OLLAMA_TIMEOUT_S_MAX = 3600


def resolve_ollama_image_max_px(row: ThresholdSettings | None) -> int:
    """Effective Ollama max image long-edge px: DB override when set, else `.env` / config."""
    from backend.config import settings

    val = getattr(row, "ollama_image_max_px", None) if row is not None else None
    if val is not None:
        return max(OLLAMA_IMAGE_MAX_PX_MIN, int(val))
    return max(OLLAMA_IMAGE_MAX_PX_MIN, int(settings.ollama_image_max_px))


def resolve_ollama_timeout_s(row: ThresholdSettings | None) -> int:
    """Effective Ollama per-request timeout in seconds: DB override when set, else default."""
    from backend.ml.ollama_captioner import CAPTION_TIMEOUT_S

    val = getattr(row, "ollama_timeout_s", None) if row is not None else None
    if val is not None:
        return max(OLLAMA_TIMEOUT_S_MIN, min(OLLAMA_TIMEOUT_S_MAX, int(val)))
    return int(CAPTION_TIMEOUT_S)


async def get_thresholds(session: AsyncSession) -> ThresholdSettings:
    row = await session.get(ThresholdSettings, 1)
    return row if row is not None else ThresholdSettings(**DEFAULTS)
