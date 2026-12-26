"""Starting a batch upscale: the one path `POST /upscaling/run` and the analyst's
`upscale` action both take (decision 21's batch D amendment, ruling 6), so the chat
upscales by the Upscale page's own job. The work itself is `image_edit_job`'s loop; this
only builds its row and its `EditSpec`. See docs/dev/image-processing-models.md.
"""
from __future__ import annotations

from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import BackgroundJob
from backend.services.image_edit_job import EditSpec, run_image_edit_job


def scale_suffix(model_path: str) -> str:
    """The copy's stem suffix, from the scale the model's filename claims."""
    # Imported here so a test's patch of `upscaler._detect_scale` reaches it.
    from backend.ml.upscaler import _detect_scale
    raw_scale = _detect_scale(Path(model_path).stem)
    # Scale 1 is a restoration model (denoise / deblur / JPEG artifacts), not
    # an upscaler, so the suffix says so rather than claiming "_up1x".
    return (
        "_1x" if raw_scale == 1
        else f"_up{raw_scale}x" if raw_scale
        else "_upscale"
    )


async def start_upscale_job(
    db: AsyncSession,
    *,
    dataset_id: str,
    image_ids: list[str],
    model_path: str,
    replace: bool,
    config: dict,
    target_width: int | None = None,
    target_height: int | None = None,
    target_short_side: int | None = None,
    label: str | None = None,
) -> BackgroundJob:
    """Create the `batch_upscale` job on the resolved ids, commit it and queue it.
    `config` is what the job row records (the route's request, or the action's own with
    its `analyst_action_id`). The caller resolves the scope: an empty list here is an
    empty job, never the whole dataset."""
    from backend.workers.job_queue import job_queue

    job = BackgroundJob(
        job_type="batch_upscale",
        label=label or f"Upscale \u2014 {Path(model_path).stem}",
        dataset_id=dataset_id,
        total_items=len(image_ids),
        config=config,
    )
    db.add(job)
    await db.commit()

    def _process(src: str, dest: str) -> dict:
        # Looked up at call time, so a test's patch of the upscaler's name holds.
        from backend.ml import upscaler
        extra = {"target_short_side": target_short_side} if target_short_side else {}
        return upscaler.upscale_image_sync(src, dest, model_path, replace, target_width, target_height, **extra)

    def _scope():
        from backend.ml.model_manager import model_manager

        return model_manager.upscaler_gpu_scope(model_path)

    spec = EditSpec(
        job_type="batch_upscale",
        context="Upscale",
        start_verb="Upscaling",
        action="could not be upscaled",
        suffix=lambda: scale_suffix(model_path),
        process=_process,
        history_op="upscale",
        history_params={"model": Path(model_path).name,
                        **({"target_short_side": target_short_side} if target_short_side else {})},
        scope=_scope,
    )
    await job_queue.enqueue(job, run_image_edit_job, image_ids=image_ids, replace=replace, spec=spec)
    return job
