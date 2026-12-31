"""Look-for runs (M12 batch G, rulings 13 to 19): ask a vision model "does this image show
<phrase>?" about every image in a scope, and keep the answers with the run.

- **One start path.** `start_run` serves the gallery's dialog and the analyst's `look_for`
  action (G2c). It checks the provider as the caption check does (`check_start_eligible`:
  send images on, no stored vision/logprobs failure, and not `capped_by_probe`; unchecked
  models auto-probe at Step 0), pins the run's images and their order
  in `look_for_results`, and queues the trial: the first `trial_size` rows (ruling 13).
  `queue_answers` asks the rows with no answer yet, or a failed one: "Run the rest", and a
  retry of a stopped job, which keeps that job's limit.
- **The order** is a CLIP text search over the stored vectors (`order_rows`), images
  without one after, in a shuffle fixed by the run's id so a trial of an unordered run is
  still a fair sample (ruling 18). CLIP orders and never cuts: every image is asked once
  the rest is run (ruling 12). No vector in scope, or no CLIP on the server, and the run
  is simply unordered; CLIP is loaded only to encode the phrase (`ml/clip_text.py`).
- **Asking** is `services/yes_no_image.py`'s, shared with the caption check: the same
  question G1 measured (`yes_no_logprobs.look_for_question`), the same image side, thinking
  as the probe found it. An answer leaning yes is a yes; an even one is a no.
- **The phrase goes into the question as written**, outside `analyst_context.build_context`
  on purpose, as the caption check sends its caption: it is the user's own words, or the
  line they confirmed on the card.
- **Billing (M13 Phase 3 unified ledger):** every call records an `LlmUsage` row via
  `chat_runner.record_llm_usage` with `source="batch_job"` and `job_id`, counting toward
  daily billed totals while keeping interactive chat budgets isolated to `source == "chat"`.

Config keys are `look_for_run_id`, never `run_id`: `job_retry` reads `run_id` as an
automated ComfyUI run and refuses a retry. See docs/dev/analyst/look-for.md.
"""
import asyncio
import hashlib
import importlib.util
import logging
import time
from datetime import datetime, timezone
from uuid import uuid4

import numpy as np
from fastapi import HTTPException
from sqlalchemy import and_, case, delete, func, insert, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.config import settings
from backend.ml import openai_compat_captioner, yes_no_logprobs
from backend.models import BackgroundJob, Dataset, Image, LookForResult, LookForRun, OpenAIProvider
from backend.schemas.look_for import (
    LookForLabelOut,
    LookForPreviewOut,
    LookForRequest,
    LookForRunOut,
    LookForScope,
)
from backend.services import caption_check, chat_runner, llm_limiter, llm_server, model_probes, yes_no_call, yes_no_image
from backend.utils import OUT_OF_TREE_SEND_MSG, InOrderCalls, chunked, contained_path
from backend.workers.job_queue import job_queue

logger = logging.getLogger(__name__)

JOB_TYPE = "look_for"
# A stored CLIP ViT-L/14 vector: 768 float16 values.
VECTOR_BYTES = 768 * 2
_MAX_FAILED_DETAILS = 50
_LABEL_MAX = 200
_INSERT_ROWS = 2000
SAMPLE_YES = 24
_ACTIVE = ("pending", "running")


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def clip_available() -> bool:
    """Whether this server could encode a phrase: torch and open_clip are installed. Says
    nothing of the weights, which a first encode downloads."""
    return all(importlib.util.find_spec(m) is not None for m in ("torch", "open_clip"))


def answer_of(logodds: float) -> str:
    """A match must lean yes: an even answer is not one."""
    return "yes" if logodds > 0 else "no"


def _shuffle_key(seed: str, image_id: str) -> str:
    return hashlib.sha1(f"{seed}:{image_id}".encode()).hexdigest()


def order_rows(rows: list[tuple[str, bytes | None]], text_vec: np.ndarray | None,
               seed: str) -> list[tuple[str, float | None]]:
    """The run's order: images with a stored vector by their cosine with `text_vec`, best
    first (ties by id), then the rest in a shuffle fixed by `seed`. Without `text_vec` every
    image is in the shuffle. Pure and CPU-bound: the caller runs it off the event loop."""
    ranked: list[tuple[str, float | None]] = []
    rest: list[tuple[str, float | None]] = []
    for image_id, emb in rows:
        if text_vec is not None and emb is not None and len(emb) == VECTOR_BYTES:
            vec = np.frombuffer(emb, dtype=np.float16).astype(np.float32)
            ranked.append((image_id, float(vec @ text_vec)))
        else:
            rest.append((image_id, None))
    ranked.sort(key=lambda r: (-r[1], r[0]))
    rest.sort(key=lambda r: _shuffle_key(seed, r[0]))
    return ranked + rest


async def _require_dataset(db: AsyncSession, dataset_id: str) -> None:
    if await db.get(Dataset, dataset_id) is None:
        raise HTTPException(status_code=404, detail="Dataset not found")


def _id_chunks(scope: LookForScope) -> list[list[str] | None]:
    """`[None]` for the whole dataset, the ids in chunks otherwise, `[]` for an empty list."""
    if scope.image_ids is None:
        return [None]
    return list(chunked(list(dict.fromkeys(scope.image_ids))))


def _scope_query(scope: LookForScope, *cols, ids: list[str] | None = None):
    query = select(*cols).where(Image.dataset_id == scope.dataset_id)
    if ids is not None:
        query = query.where(Image.id.in_(ids))
    return query


_HAS_VECTOR = and_(Image.clip_embedding.is_not(None), func.length(Image.clip_embedding) == VECTOR_BYTES)


async def preview(db: AsyncSession, scope: LookForScope) -> LookForPreviewOut:
    """How many images a scope holds and how many of them CLIP can order."""
    await _require_dataset(db, scope.dataset_id)
    images = with_vector = 0
    for chunk in _id_chunks(scope):
        row = (await db.execute(_scope_query(
            scope, func.count(Image.id),
            func.coalesce(func.sum(case((_HAS_VECTOR, 1), else_=0)), 0), ids=chunk,
        ))).one()
        images += row[0]
        with_vector += row[1]
    return LookForPreviewOut(images=images, with_vector=with_vector, clip_available=clip_available())


async def _encode(phrase: str, *, on_cpu: bool = False) -> np.ndarray | None:
    from backend.ml import clip_text

    try:
        return await clip_text.encode_text(phrase, on_cpu=on_cpu)
    except Exception:  # noqa: BLE001 — no CLIP means an unordered run, never a refusal
        logger.warning("Look for: could not encode %r with CLIP; the run is unordered", phrase, exc_info=True)
        return None


async def _in_flight(db: AsyncSession, run_id: str) -> str | None:
    return await db.scalar(
        select(BackgroundJob.id).where(
            BackgroundJob.job_type == JOB_TYPE,
            func.json_extract(BackgroundJob.config, "$.look_for_run_id") == run_id,
            BackgroundJob.status.in_(_ACTIVE),
        ).limit(1)
    )


async def start_run(db: AsyncSession, body: LookForRequest, *, chat_action_id: int | None = None,
                    extra_config: dict | None = None) -> dict:
    """Make a run and queue its trial (or every image, with `trial_size` 0). Answers
    `{"run_id", "job_id", "total"}`, or `{"run_id": None, "job_id": None, "message"}` when
    the scope is empty; raises HTTPException 404 (dataset, provider), 422 (no model) or 409
    (provider not eligible)."""
    await _require_dataset(db, body.dataset_id)
    model = body.model.strip()
    provider = await caption_check.check_start_eligible(db, body.provider_id, model)

    rows: list[tuple[str, bytes | None]] = []
    from backend.database import indexed_by
    from backend.services.dataset_service import STATS_SCAN_INDEX
    for chunk in _id_chunks(body):
        q = _scope_query(body, Image.id, Image.clip_embedding, ids=chunk)
        if chunk is None:
            q = indexed_by(q, Image, STATS_SCAN_INDEX)
        rows.extend((await db.execute(q)).all())
    if not rows:
        return {"run_id": None, "job_id": None, "total": 0, "message": "There are no images to look at."}

    run_id = str(uuid4())
    text_vec = None
    if clip_available() and any(e is not None and len(e) == VECTOR_BYTES for _, e in rows):
        from backend.services.threshold_service import get_thresholds

        on_cpu = bool((await get_thresholds(db)).clip_text_on_cpu)
        text_vec = await _encode(body.phrase, on_cpu=on_cpu)
    order = await asyncio.get_running_loop().run_in_executor(None, order_rows, rows, text_vec, run_id)
    del rows

    thinking = caption_check.needs_thinking(provider, model)
    scope: dict = {"description": body.description}
    if body.image_ids is not None:
        scope["image_count"] = len(order)
    run = LookForRun(
        id=run_id, dataset_id=body.dataset_id, phrase=body.phrase, exclude=body.exclude,
        provider_id=provider.id, model=model,
        config=caption_check.config_label(model, thinking, caption_check.image_side(provider))[:255],
        scope=scope, trial_size=body.trial_size if 0 < body.trial_size < len(order) else 0,
        ordered=text_vec is not None, chat_action_id=chat_action_id,
    )
    db.add(run)
    await db.flush()
    for start in range(0, len(order), _INSERT_ROWS):
        await db.execute(insert(LookForResult), [
            {"run_id": run_id, "image_id": image_id, "rank": start + n, "clip_score": score}
            for n, (image_id, score) in enumerate(order[start:start + _INSERT_ROWS])
        ])
    await db.commit()
    limit = run.trial_size or None
    return await queue_answers(db, run, limit=limit, label=body.label, extra_config=extra_config)


def _unasked(run_id: str, limit: int | None):
    """The rows a job asks: no answer yet, or a failed one, within `limit` of the order."""
    cond = and_(LookForResult.run_id == run_id,
                or_(LookForResult.answer.is_(None), LookForResult.answer == "failed"))
    if limit is not None:
        cond = and_(cond, LookForResult.rank < limit)
    return cond


async def queue_answers(db: AsyncSession, run: LookForRun, *, limit: int | None,
                        label: str | None = None, label_prefix: str = "",
                        extra_config: dict | None = None) -> dict:
    """Queue a job over the run's unasked rows within `limit` (None: all of them). Raises
    409 while another job of the run is queued or running, or when the provider can no
    longer be sent images."""
    if await _in_flight(db, run.id):
        raise HTTPException(status_code=409, detail="This run is already looking. Wait for it, or stop it first.")
    # A run an analyst action started tags every job of it as that action's, "Run the rest"
    # included, so the action's `_in_flight` sees the work while it runs (the G2c review):
    # otherwise the same line confirmed again would ask the same images twice.
    if run.chat_action_id is not None and "analyst_action_id" not in (extra_config or {}):
        extra_config = {**(extra_config or {}), "analyst_action_id": run.chat_action_id}
    if run.provider_id is None:
        raise HTTPException(status_code=409, detail="This run's provider was deleted. Start a new run.")
    await caption_check.check_start_eligible(db, run.provider_id, run.model)
    items = (await db.execute(
        select(LookForResult.image_id, Image.filename)
        .join(Image, Image.id == LookForResult.image_id)
        .where(_unasked(run.id, limit), Image.dataset_id == run.dataset_id)
        .order_by(LookForResult.rank)
    )).all()
    if not items:
        return {"run_id": run.id, "job_id": None, "total": 0, "message": "Every image in this run has an answer."}

    n = len(items)
    phase = "trial" if limit is not None else "rest"
    auto = f'Look for "{run.phrase}": {run.model} — {n} image{"s" if n != 1 else ""}'
    job = BackgroundJob(
        job_type=JOB_TYPE,
        label=(label_prefix + (label or auto))[:_LABEL_MAX],
        dataset_id=run.dataset_id,
        total_items=n,
        config={"look_for_run_id": run.id, "phase": phase, "limit": limit, **(extra_config or {})},
    )
    db.add(job)
    await db.flush()
    run.last_job_id = job.id
    await db.commit()

    run_id, items = run.id, [(i, f) for i, f in items]

    async def _run(job_id: str) -> None:
        await _run_job(job_id, run_id, items)

    await job_queue.enqueue(job, _run)
    return {"run_id": run.id, "job_id": job.id, "total": n}


async def _run_job(job_id: str, run_id: str, items: list[tuple[str, str]]) -> None:
    from backend.database import AsyncSessionLocal
    from backend.workers.progress import broadcaster

    # The queue may have held this job while the user changed the provider: check again.
    async with AsyncSessionLocal() as s:
        run = await s.get(LookForRun, run_id)
        if run is None:
            raise RuntimeError("The run was deleted before it started.")
        provider_id, model, dataset_id = run.provider_id, run.model, run.dataset_id
        question = yes_no_logprobs.look_for_question(run.phrase, run.exclude)
        phrase = run.phrase

    if not provider_id:
        raise RuntimeError("The provider was deleted before the run started.")
    probe_issue = await model_probes.ensure_for_job(
        provider_id, model, need_vision=True, need_logprobs=True,
        job_id=job_id, job_type=JOB_TYPE, dataset_id=dataset_id,
        total=len(items), broadcaster=broadcaster,
    )
    if probe_issue:
        raise RuntimeError(f"The run did not start: {probe_issue.message}")

    async with AsyncSessionLocal() as s:
        run = await s.get(LookForRun, run_id)
        if run is None:
            raise RuntimeError("The run was deleted before it started.")
        row = await s.get(OpenAIProvider, provider_id)
        if row is None:
            raise RuntimeError("The provider was deleted before the run started.")
        error = caption_check.eligibility_error(row, model)
        if error:
            raise RuntimeError(f"The run did not start: {error}")
        cfg = chat_runner.provider_snapshot(row)
        provider_name = row.name
        thinking = caption_check.needs_thinking(row, model)
        side = caption_check.image_side(row)
        live_config = caption_check.config_label(model, thinking, side)[:255]
        if run.config != live_config:
            run.config = live_config
            await s.commit()
    current_config = live_config

    await llm_server.prepare_gpu_for_local_llm(cfg.base_url)
    client = openai_compat_captioner.make_client(cfg.base_url, cfg.api_key, cfg.timeout_s)
    if client is None:
        raise RuntimeError("The openai package is not installed on this server.")

    state: dict = {"halt": None}
    stop = lambda: job_queue.cancel_requested(job_id) or state["halt"] is not None  # noqa: E731
    asker = yes_no_image.ImageAsker(
        cfg, model, client=client, stop=stop, thinking=thinking,
        record_usage=True, usage_source="batch_job", job_id=job_id,
    )
    tally = {"asked": 0, "yes": 0, "no": 0, "skipped": 0, "calls": 0,
             "cut_off": 0, "rate_limited": 0, "timed_out": 0, "out_of_tree": 0}
    failed: list[dict] = []
    failed_count = 0

    async def _call(item: tuple[str, str]):
        img_id = item[0]
        async with AsyncSessionLocal() as s:
            path_row = (await s.execute(
                select(Image.file_path).where(Image.id == img_id, Image.dataset_id == dataset_id)
            )).one_or_none()
            # Answered since this job was queued: a second job of the run passed the
            # in-flight check at the same moment (a double click, Retry beside Run the
            # rest), and the queue runs it after the first. Asking again would pay twice.
            answered = await s.scalar(select(LookForResult.answer).where(
                LookForResult.run_id == run_id, LookForResult.image_id == img_id))
            provider = await s.get(OpenAIProvider, provider_id)
            halt = "The provider was deleted." if provider is None else caption_check.eligibility_error(provider, model)
        if halt:
            state["halt"] = state["halt"] or halt
            return ("halted", None)
        if path_row is None or answered in ("yes", "no"):
            return ("skipped", None)
        path = contained_path(path_row.file_path, settings.datasets_dir, context="look for", ident=img_id)
        if path is None:
            return ("failed", yes_no_image.Answer(None, reason=OUT_OF_TREE_SEND_MSG, tally="out_of_tree"))
        url = await asyncio.get_running_loop().run_in_executor(
            None, openai_compat_captioner.encode_data_url, str(path), side)
        answer = await asker.answer(url, phrase, question)
        return ("failed" if answer.reading is None else "answer", answer)

    def _fail(img_id: str, filename: str, reason: str) -> None:
        nonlocal failed_count
        failed_count += 1
        if len(failed) < _MAX_FAILED_DETAILS:
            failed.append({"file": filename, "image_id": img_id, "error": reason})

    async def _write(session, img_id: str, answer: str, logodds: float | None) -> None:
        await session.execute(
            update(LookForResult)
            .where(LookForResult.run_id == run_id, LookForResult.image_id == img_id)
            .values(answer=answer, logodds=logodds, answered_at=_now())
            .execution_options(synchronize_session=False)
        )

    total = len(items)
    start_time = time.monotonic()
    calls = InOrderCalls(items, _call, llm_limiter.clamp(cfg.max_concurrent), stop=stop)
    stop_skipped = False
    try:
        async with AsyncSessionLocal() as session, calls:
            async for i, item, out, exc in calls:
                if isinstance(exc, llm_limiter.SlotSkipped):
                    stop_skipped = True
                    continue
                if exc is None and out[0] == "halted":
                    continue
                img_id, filename = item
                if exc is not None:
                    if isinstance(exc, yes_no_call.CallFailed) and exc.kind == "timeout":
                        tally["timed_out"] += 1
                    elif isinstance(exc, yes_no_call.CallFailed) and exc.status == 429:
                        tally["rate_limited"] += 1
                    if isinstance(exc, yes_no_call.Rejected):
                        reason = f"The server rejected the request: {exc}"
                    else:
                        reason = str(exc) or type(exc).__name__
                    logger.error("Look for failed for image %s: %s", img_id, reason)
                    _fail(img_id, filename, reason)
                    await _write(session, img_id, "failed", None)
                elif out[0] == "skipped":
                    tally["skipped"] += 1
                elif out[0] == "failed":
                    if out[1].tally:
                        tally[out[1].tally] += 1
                    _fail(img_id, filename, out[1].reason)
                    await _write(session, img_id, "failed", None)
                else:
                    logodds = out[1].reading.logodds
                    answer = answer_of(logodds)
                    await _write(session, img_id, answer, logodds)
                    if out[1].thought:
                        observed_config = caption_check.config_label(model, True, side)[:255]
                        if observed_config != current_config:
                            await session.execute(
                                update(LookForRun).where(LookForRun.id == run_id).values(config=observed_config)
                            )
                            current_config = observed_config
                    tally["asked"] += 1
                    tally[answer] += 1
                await session.execute(
                    update(BackgroundJob).where(BackgroundJob.id == job_id).values(done_items=i + 1))
                await session.commit()
                elapsed = time.monotonic() - start_time
                await broadcaster.emit(job_id, {
                    "type": "progress",
                    "job_id": job_id,
                    "job_type": JOB_TYPE,
                    "dataset_id": dataset_id,
                    "status": "running",
                    "done": i + 1,
                    "total": total,
                    "percent": round((i + 1) / total * 100, 1),
                    "current_item": filename,
                    "image_id": img_id,
                    "message": f"Looking for \"{phrase}\": {i + 1}/{total}",
                    "throughput_ips": round((i + 1) / elapsed, 2) if elapsed > 0 else 0,
                })
    finally:
        await client.close()

    # The counts are written before a Stop is honoured, so a cancelled run keeps them.
    async with AsyncSessionLocal() as session:
        job_row = await session.get(BackgroundJob, job_id)
        if job_row is not None:
            tally["calls"] = asker.calls
            job_row.result_data = {
                "look_for_run_id": run_id,
                **tally,
                "failed_count": failed_count,
                "failure_summary": caption_check.failure_headline(
                    tally, provider_name, cfg.timeout_s, asker.retry_cap,
                    cut_hit_ceiling=asker.cut_hit_ceiling,
                ),
                "failed": failed,
            }
            await session.commit()
    if calls.stopped or stop_skipped:
        job_queue.raise_if_cancelled(job_id)
    if state["halt"]:
        raise RuntimeError(f"The run stopped part-way: {state['halt']} The images it reached "
                           "keep their answers; Run the rest asks the others.")


def _in_flight_run_ids_stmt():
    return select(func.json_extract(BackgroundJob.config, "$.look_for_run_id")).where(
        BackgroundJob.job_type == JOB_TYPE,
        BackgroundJob.status.in_(_ACTIVE),
    )


async def _in_flight_run_ids(db: AsyncSession, run_ids: list[str]) -> set[str]:
    if not run_ids:
        return set()
    wanted = set(run_ids)
    rows = (await db.execute(_in_flight_run_ids_stmt())).scalars().all()
    return {rid for rid in rows if rid in wanted}


def _sample_yes_stmt(run_id: str, dataset_id: str):
    return (
        select(LookForResult.image_id)
        .join(Image, Image.id == LookForResult.image_id)
        .where(
            LookForResult.run_id == run_id,
            LookForResult.answer == "yes",
            Image.dataset_id == dataset_id,
        )
        .order_by(LookForResult.rank)
        .limit(SAMPLE_YES)
    )


async def runs_out(
    db: AsyncSession, runs: list[LookForRun], *, include_sample: bool = True,
) -> list[LookForRunOut]:
    """Build `LookForRunOut` for a batch of runs in one counts query and one active-job
    query instead of N+1 per-run queries. `include_sample=False` skips `sample_yes_ids`
    for callers (analyst context, `breakdown(by="look_for")`) that discard them."""
    if not runs:
        return []
    run_ids = [r.id for r in runs]
    dataset_ids = {r.dataset_id for r in runs}
    if len(dataset_ids) == 1:
        # Single-dataset fast path (every caller today): GROUP BY `run_id` alone streams
        # directly off `ix_look_for_results_run_rank` with zero `TEMP B-TREE`.
        only_ds = next(iter(dataset_ids))
        count_rows = (await db.execute(
            select(
                LookForResult.run_id,
                func.count(),
                func.coalesce(func.sum(case((LookForResult.answer == "yes", 1), else_=0)), 0),
                func.coalesce(func.sum(case((LookForResult.answer == "no", 1), else_=0)), 0),
                func.coalesce(func.sum(case((LookForResult.answer == "failed", 1), else_=0)), 0),
            )
            .select_from(LookForResult)
            .join(Image, Image.id == LookForResult.image_id)
            .where(LookForResult.run_id.in_(run_ids), Image.dataset_id == only_ds)
            .group_by(LookForResult.run_id)
        )).all()
        counts_map = {
            (rid, only_ds): (int(tot), int(yes), int(no), int(failed))
            for rid, tot, yes, no, failed in count_rows
        }
    else:
        count_rows = (await db.execute(
            select(
                LookForResult.run_id,
                Image.dataset_id,
                func.count(),
                func.coalesce(func.sum(case((LookForResult.answer == "yes", 1), else_=0)), 0),
                func.coalesce(func.sum(case((LookForResult.answer == "no", 1), else_=0)), 0),
                func.coalesce(func.sum(case((LookForResult.answer == "failed", 1), else_=0)), 0),
            )
            .select_from(LookForResult)
            .join(Image, Image.id == LookForResult.image_id)
            .where(LookForResult.run_id.in_(run_ids), Image.dataset_id.in_(dataset_ids))
            .group_by(LookForResult.run_id, Image.dataset_id)
        )).all()
        counts_map = {
            (rid, ds_id): (int(tot), int(yes), int(no), int(failed))
            for rid, ds_id, tot, yes, no, failed in count_rows
        }
    running_ids = await _in_flight_run_ids(db, run_ids)

    out: list[LookForRunOut] = []
    for run in runs:
        total, yes, no, failed = counts_map.get((run.id, run.dataset_id), (0, 0, 0, 0))
        sample: list[str] = []
        if include_sample and yes > 0:
            sample = list((await db.execute(_sample_yes_stmt(run.id, run.dataset_id))).scalars().all())
        out.append(LookForRunOut(
            id=run.id, dataset_id=run.dataset_id, phrase=run.phrase, exclude=run.exclude,
            provider_id=run.provider_id, model=run.model, config=run.config,
            scope_description=(run.scope or {}).get("description"), trial_size=run.trial_size,
            ordered=run.ordered, created_at=run.created_at, total=total, yes=yes, no=no,
            failed=failed, unasked=total - yes - no, last_job_id=run.last_job_id,
            running=run.id in running_ids, sample_yes_ids=sample,
        ))
    return out


async def run_out(db: AsyncSession, run: LookForRun, *, include_sample: bool = True) -> LookForRunOut:
    return (await runs_out(db, [run], include_sample=include_sample))[0]


async def get_run(db: AsyncSession, run_id: str) -> LookForRun:
    run = await db.get(LookForRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Look-for run not found")
    return run


async def list_runs(
    db: AsyncSession, dataset_id: str, limit: int = 20, *, include_sample: bool = True,
) -> list[LookForRunOut]:
    await _require_dataset(db, dataset_id)
    runs = list((await db.execute(
        select(LookForRun).where(LookForRun.dataset_id == dataset_id)
        .order_by(LookForRun.created_at.desc()).limit(limit)
    )).scalars().all())
    return await runs_out(db, runs, include_sample=include_sample)


async def delete_run(db: AsyncSession, run_id: str) -> None:
    run = await get_run(db, run_id)
    if await _in_flight(db, run.id):
        raise HTTPException(status_code=409, detail="This run is still looking. Stop it first.")
    await db.execute(delete(LookForResult).where(LookForResult.run_id == run.id))
    await db.delete(run)
    await db.commit()


async def matched_ids(db: AsyncSession, run: LookForRun) -> list[str]:
    """The run's yeses still in its dataset, in the run's order."""
    return list((await db.execute(
        select(LookForResult.image_id)
        .join(Image, Image.id == LookForResult.image_id)
        .where(LookForResult.run_id == run.id, LookForResult.answer == "yes",
               Image.dataset_id == run.dataset_id)
        .order_by(LookForResult.rank)
    )).scalars().all())


async def label_matches(db: AsyncSession, run_id: str, name: str) -> LookForLabelOut:
    """Put a label on the run's yeses, creating it by name when there is none (ruling 15).
    No Undo, as the labels modal has none; the chat's `add_label` keeps its own."""
    from backend.services import label_service

    run = await get_run(db, run_id)
    clean = label_service.clean_label_name(name)
    ids = await matched_ids(db, run)
    if not ids:
        raise HTTPException(status_code=409, detail="This run found no images to label.")
    label = await label_service.label_by_name(db, clean)
    created = label is None
    if created:
        label = await label_service.create_label_row(db, clean)
    result = await label_service.assign(db, ids, [label.id], [])
    await db.commit()
    return LookForLabelOut(label_id=label.id, name=label.name, created=created,
                           added=result.added, images=len(result.images))


def answer_filter(run_id: str, answer: str, *, dataset_id: str | None = None):
    """The gallery filter's clause: images the run answered `answer` (`yes` or `no`). Never
    a join on the outer query, so `/images/count` counts each image once.

    When `dataset_id` is known, emits an uncorrelated `Image.id IN (SELECT ...)` so SQLite
    drives from `ix_look_for_results_run_answer_rank` instead of scanning the whole dataset."""
    if dataset_id is not None:
        return Image.id.in_(
            select(LookForResult.image_id)
            .join(LookForRun, LookForRun.id == LookForResult.run_id)
            .where(LookForResult.run_id == run_id, LookForResult.answer == answer,
                   LookForRun.dataset_id == dataset_id)
        )
    return (
        select(LookForResult.image_id)
        .join(LookForRun, LookForRun.id == LookForResult.run_id)
        .where(LookForResult.run_id == run_id, LookForResult.image_id == Image.id,
               LookForResult.answer == answer,
               # Every read ties the run to its dataset: an image moved to another
               # dataset since keeps its answer row, but not its place in the run.
               LookForRun.dataset_id == Image.dataset_id)
        .exists()
    )
