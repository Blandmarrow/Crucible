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


async def get_thresholds(session: AsyncSession) -> ThresholdSettings:
    row = await session.get(ThresholdSettings, 1)
    return row if row is not None else ThresholdSettings(**DEFAULTS)
