"""Retry a stopped background job by resubmitting its stored config (M9 stage 8).

A job type joins `_HANDLERS` only once its stored `BackgroundJob.config` has been checked to
rebuild its request completely. `quality_score` stores `body.model_dump()`, so it was first.
There is no checkpoint: since M9 stage 3 a scoring job commits chunk by chunk, so the rows
themselves record what is done, and a retry that turns on `only_unscored` resumes from them
(docs/dev/backend-infrastructure.md § Retrying a stopped job).
"""

from collections.abc import Awaitable, Callable

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import BackgroundJob, Dataset

# Interrupted is stored as `failed` with `job_queue.INTERRUPTED_MSG`, so `failed` covers it.
RETRYABLE_STATUSES = ("failed", "cancelled")

# Keys a retry must not carry forward: run/plan tags (those jobs are refused anyway) and
# the previous retry's back-link, which the new job replaces with its own.
_DROPPED_KEYS = ("run_id", "run_stage", "analyst_plan_id", "analyst_plan_step_id", "retry_of")


def _carried(job: BackgroundJob) -> dict:
    """The new job's extra config: its back-link, and the analyst action that queued the
    first job, if one did. Without it the retried work would no longer read as that
    action's, and a second card for the same finding could run beside it
    (`analyst_actions._in_flight`)."""
    extra: dict = {"retry_of": job.id}
    action_id = (job.config or {}).get("analyst_action_id")
    if action_id is not None:
        extra["analyst_action_id"] = action_id
    return extra


class RetryRefused(Exception):
    """A retry that cannot go ahead. The router maps it to an HTTP status."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


async def _retry_quality_score(db: AsyncSession, job: BackgroundJob) -> dict:
    # Imported here: a service must not import a router at module load.
    from backend.routers.quality import ScoreRequest, start_score_job

    config = {k: v for k, v in (job.config or {}).items() if k not in _DROPPED_KEYS}
    try:
        body = ScoreRequest.model_validate(config)
    except ValidationError as exc:
        raise RetryRefused(409, "This job's settings can no longer be replayed.") from exc
    if await db.get(Dataset, body.dataset_id) is None:
        raise RetryRefused(404, "This job's dataset no longer exists.")
    if not body.only_mismatched:
        # Resume rather than redo (the user's ruling, 2026-11-08). `only_mismatched` cannot
        # take `only_unscored` (a 422), and needs no help: rows the first run finished now
        # match the model, so a re-run skips them anyway.
        body = body.model_copy(update={"only_unscored": True})
    return await start_score_job(
        db, body, label_prefix="Retry: ", extra_config=_carried(job)
    )


async def _retry_caption_check(db: AsyncSession, job: BackgroundJob) -> dict:
    from backend.schemas.caption_check import CaptionCheckRequest
    from backend.services.caption_check import start_caption_check

    config = {k: v for k, v in (job.config or {}).items() if k not in _DROPPED_KEYS}
    try:
        body = CaptionCheckRequest.model_validate(config)
    except ValidationError as exc:
        raise RetryRefused(409, "This job's settings can no longer be replayed.") from exc
    if await db.get(Dataset, body.dataset_id) is None:
        raise RetryRefused(404, "This job's dataset no longer exists.")
    # Resume rather than redo. A plain check needs nothing: verdicts the first run wrote are
    # current, so only what it did not reach is asked. A re-check keeps `recheck_all` and
    # skips what was answered since the stopped job began (as does `answered_no`; the user's ruling of
    # 2026-12-07); a retry of a retry keeps the first start. The start function checks the
    # provider's switch and its logprobs probe again, so a retry cannot reach a provider
    # switched off since.
    if body.recheck_all or body.answered_no:
        began = job.started_at or job.created_at
        if body.checked_before is not None and began is not None:
            began = min(began, body.checked_before)
        body = body.model_copy(update={"checked_before": began})
    return await start_caption_check(
        db, body, label_prefix="Retry: ", extra_config=_carried(job)
    )


async def _retry_look_for(db: AsyncSession, job: BackgroundJob) -> dict:
    from backend.models import LookForRun
    from backend.services.look_for_service import queue_answers

    config = job.config or {}
    run = await db.get(LookForRun, config.get("look_for_run_id") or "")
    if run is None:
        raise RetryRefused(404, "This job's look-for run no longer exists.")
    if await db.get(Dataset, run.dataset_id) is None:
        raise RetryRefused(404, "This job's dataset no longer exists.")
    limit = config.get("limit")
    if limit is not None and not isinstance(limit, int):
        raise RetryRefused(409, "This job's settings can no longer be replayed.")
    # Resume rather than redo: the rows record what is answered, so the retry asks the
    # unanswered and failed rows within the stopped job's own limit (a stopped trial stays
    # a trial). `queue_answers` checks the provider again.
    return await queue_answers(db, run, limit=limit, label_prefix="Retry: ", extra_config=_carried(job))


async def _retry_attribute_tag(db: AsyncSession, job: BackgroundJob) -> dict:
    from backend.models.attributes import AttributeTagRun
    from backend.services.attribute_tagger import resume_run

    config = job.config or {}
    tag_run_id = config.get("tag_run_id")
    if not isinstance(tag_run_id, str) or not tag_run_id:
        raise RetryRefused(409, "This job's settings can no longer be replayed.")
    run = await db.get(AttributeTagRun, tag_run_id)
    if run is None:
        raise RetryRefused(404, "This job's attribute tag run no longer exists.")
    if await db.get(Dataset, run.dataset_id) is None:
        raise RetryRefused(404, "This job's dataset no longer exists.")
    if config.get("phase") == "calibration" and (
        run.mode != "calibration" or run.status == "calibration_ready"
    ):
        raise RetryRefused(
            409,
            "This calibration has already finished or moved past calibration; review it and "
            "resume from the tagger instead of retrying an older calibration job.",
        )
    include_uncertain = bool(config.get("include_uncertain", False))
    custom_label = config.get("custom_label")
    return await resume_run(
        db,
        run,
        include_uncertain=include_uncertain,
        label=custom_label if isinstance(custom_label, str) and custom_label.strip() else None,
        label_prefix="Retry: ",
        allow_promote=False,
        extra_config=_carried(job),
    )


async def _retry_visual_audit(db: AsyncSession, job: BackgroundJob) -> dict:
    from backend.models import VisualAuditRun
    from backend.services.visual_audit_service import VisualAuditError, resume_run

    config = job.config or {}
    audit_run_id = config.get("audit_run_id")
    if not isinstance(audit_run_id, str) or not audit_run_id:
        raise RetryRefused(409, "This job's settings can no longer be replayed.")
    run = await db.get(VisualAuditRun, audit_run_id)
    if run is None:
        raise RetryRefused(404, "This job's visual audit run no longer exists.")
    if await db.get(Dataset, run.dataset_id) is None:
        raise RetryRefused(404, "This job's dataset no longer exists.")
    custom_label = config.get("custom_label")
    try:
        return await resume_run(
            db,
            run,
            label=custom_label if isinstance(custom_label, str) and custom_label.strip() else None,
            label_prefix="Retry: ",
            extra_config=_carried(job),
        )
    except VisualAuditError as exc:
        raise RetryRefused(exc.status_code, str(exc)) from exc


_HANDLERS: dict[str, Callable[[AsyncSession, BackgroundJob], Awaitable[dict]]] = {
    "quality_score": _retry_quality_score,
    "caption_check": _retry_caption_check,
    "look_for": _retry_look_for,
    "attribute_tag": _retry_attribute_tag,
    "visual_audit": _retry_visual_audit,
}


def _refusal(job: BackgroundJob) -> RetryRefused | None:
    if job.status not in RETRYABLE_STATUSES:
        return RetryRefused(
            409, f"Only a failed or cancelled job can be retried; this one is {job.status}."
        )
    if job.job_type not in _HANDLERS:
        return RetryRefused(409, f"Retry is not available for {job.job_type} jobs.")
    cfg = job.config or {}
    if cfg.get("run_id"):
        # The run's own Resume is the way back, so a retry never steps a run twice.
        return RetryRefused(409, "This job belongs to an automated run; resume the run instead.")
    if cfg.get("analyst_plan_id"):
        return RetryRefused(409, "This job belongs to an analyst plan; resume the plan instead.")
    if job.dataset_id is None:
        # Every type in `_HANDLERS` is dataset-scoped, and the FK is `SET NULL`, so a
        # NULL here means the dataset was deleted: hide the button rather than offer a
        # 404. The handler still checks, for a delete that lands after the list loads.
        return RetryRefused(404, "This job's dataset no longer exists.")
    return None


def is_retryable(job: BackgroundJob) -> bool:
    """Whether the Logs page shows Retry. Pure: no DB read, so the list stays one query.

    The one condition it cannot see, a retry of this job still queued or running, is
    refused by `retry_job` instead.
    """
    return _refusal(job) is None


async def retry_job(db: AsyncSession, job: BackgroundJob) -> dict:
    """Resubmit `job`. Answers what the job type's start function answers:
    `{"job_id", "total"}`, or `{"job_id": None, "message"}` when nothing is left.

    The in-flight check and the new job's commit are two steps, so two POSTs at the same
    moment can both pass it. That is accepted rather than locked: the worker is serial,
    and under `only_unscored` each chunk re-reads its filter, so the second job finds
    nothing left to visit.
    """
    refusal = _refusal(job)
    if refusal:
        raise refusal
    in_flight = await db.scalar(
        select(BackgroundJob.id)
        .where(
            func.json_extract(BackgroundJob.config, "$.retry_of") == job.id,
            BackgroundJob.status.in_(("pending", "running")),
        )
        .limit(1)
    )
    if in_flight:
        raise RetryRefused(409, "A retry of this job is already queued or running.")
    return await _HANDLERS[job.job_type](db, job)
