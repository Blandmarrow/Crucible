"""The caption check job (M12 phase 5b): ask a vision model "does this image show: <caption>?"
for each captioned image, and store the answer's log-odds as the image's verdict.

The question and its read are `backend/ml/yes_no_logprobs.py`, the call is
`services/yes_no_call.py` (shared with the logprobs probe). Where a verdict is stored and how
it goes stale is in docs/dev/analyst/caption-check.md; this module fills those columns.

- **One start path.** `start_caption_check` serves the route, the retry handler and the
  analyst's action. It refuses a provider whose send-images switch is off, or whose model
  has a stored vision/logprobs failure or is `capped_by_probe` (`check_start_eligible`),
  while allowing unchecked models that auto-probe at Step 0; the job enforces the strict
  `eligibility_error` check right after Step 0 and before each image, since the queue is
  one at a time and any setting may have changed meanwhile.
- **Scope.** Captioned images (`caption_text != ""`) that need a check (no verdict, or a
  stale one), or every captioned image with `recheck_all`, less those answered since
  `checked_before` when a retry resumes a re-check. `image_ids` narrows it; an empty list is
  nothing, never the dataset.
- **The image sent** is made via `encode_data_url` with long side `provider.max_image_px`
  (falling back to `MEASURED_SIDE` when missing/invalid), and only from a path the
  containment gate proves inside the datasets folder: the bytes leave the machine.
- **Asking** is `services/yes_no_image.py`'s, shared with the look-for job: thinking off
  or on as the probe found the model, the thinking-off fields dropped for a server that
  rejects them, and a cut-off answer asked once more at `RETRY_CAP_FACTOR` times the cap
  (the user's ruling 10); still cut off, the image stays unchecked and counts as failed, so
  a re-run asks it.
- **The write is conditional** on the row's `updated_at` as read just before the question
  was sent, so an answer never lands on a row written meanwhile (a caption edit, a pixel
  rewrite, or anything else): that image is left as it was and counted as `changed`.
- **Billing (M13 Phase 3 unified ledger):** every call records an `LlmUsage` row via
  `chat_runner.record_llm_usage` with `source="batch_job"` and `job_id`, so billed daily
  totals include caption checks while `chat_runner.billed_used(chat_id=...)` keeps
  interactive chat budgets isolated to `source == "chat"`. `done_items` is images done,
  not calls; `calls` in `result_data` counts the requests (an image takes 0 to 3).
- **The caption goes into the question as written**, outside `analyst_context.build_context`
  on purpose: this is a job sending one caption about one image, as captioning sends its
  prompt, not the analyst describing a dataset.
"""
import asyncio
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import urlparse

from fastapi import HTTPException
from sqlalchemy import case, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.config import settings
from backend.ml import openai_compat_captioner, yes_no_logprobs
from backend.models import BackgroundJob, Dataset, Image, OpenAIProvider
from backend.schemas.caption_check import (
    CaptionCheckPreviewOut,
    CaptionCheckRequest,
    CaptionCheckScope,
    CheckModelOut,
    CheckOptionsOut,
    CheckProviderOut,
)
from backend.schemas.openai_provider import (
    _is_remote,
    logprobs_entries,
    logprobs_ok,
    logprobs_verdict,
    provider_is_billed,
    provider_sends_images,
    vision_capped_error,
    vision_entries,
    vision_probe_capped_px,
    vision_verdict,
)
from backend.services import chat_runner, llm_limiter, llm_server, model_probes, yes_no_call, yes_no_image
from backend.services.yes_no_image import RETRY_CAP_FACTOR  # noqa: F401 (re-exported for tests)
from backend.services.image_scope import flag_exclusions
from backend.utils import (
    OUT_OF_TREE_SEND_MSG,
    InOrderCalls,
    caption_hash,
    caption_match_clause,
    chunked,
    contained_path,
    normalize_subfolder,
)
from backend.workers.job_queue import job_queue

logger = logging.getLogger(__name__)

JOB_TYPE = "caption_check"
# The image side the recommended configuration was measured at (caption-agreement.md).
MEASURED_SIDE = 768
# Per-file failure details kept in result_data; failed_count keeps the full tally.
_MAX_FAILED_DETAILS = 50
_LABEL_MAX = 200


def config_label(model: str, thinking: bool, side: int) -> str:
    """The configuration a verdict was made with, stored in `caption_match_model`: the
    model, whether it thought, and the image side. One format, so the start screen can
    tell a measured configuration from another."""
    return f"{model} · thinking {'on' if thinking else 'off'} · {side}px"


def verdict_of(logodds: float) -> str:
    """A mismatch must lean no: an even answer is not one."""
    return "no" if logodds < 0 else "yes"


def hard_eligibility_error(row: OpenAIProvider, model: str) -> str | None:
    """Hard blockers that auto-probing cannot fix: Send images off, a stored fail verdict,
    or a capped vision check at the current `max_image_px`. Unchecked models return None
    so the job can auto-probe them at Step 0."""
    if not provider_sends_images(row):
        return ("This provider is not set to receive images. Turn on Send images for it in "
                "Settings → LLM Providers.")
    if logprobs_verdict(row, model) is False:
        return (f"{model} failed the logprobs check on this provider. "
                "Choose a model that returns logprobs, or re-check it in Settings → LLM Providers.")
    verdict = vision_verdict(row, model)
    if verdict is False:
        return (f"{model} failed Crucible's vision check on this provider. "
                "Choose a model that passed Check vision.")
    capped = vision_probe_capped_px(row, model)
    if capped is not None:
        return vision_capped_error(model, capped[0], capped[1])
    return None


def eligibility_error(row: OpenAIProvider, model: str) -> str | None:
    """Why this provider and model may not run a caption check, or None."""
    hard = hard_eligibility_error(row, model)
    if hard:
        return hard
    if not logprobs_ok(row, model):
        return (f"{model} has not passed the logprobs check on this provider. Run Check "
                "logprobs for it in the Captioning page's Check captions panel.")
    if vision_verdict(row, model) is None:
        return (f"{model} has not passed Crucible's vision check on this provider. "
                "Run Check vision for it in Settings → LLM Providers.")
    return None


async def check_eligible(db: AsyncSession, provider_id: str, model: str) -> OpenAIProvider:
    """The provider row, or HTTPException: 404 no provider, 422 no model, 409 not eligible."""
    row = await db.get(OpenAIProvider, provider_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Provider not found")
    if not (model or "").strip():
        raise HTTPException(status_code=422, detail="Choose a model to check with.")
    error = eligibility_error(row, model)
    if error:
        raise HTTPException(status_code=409, detail=error)
    return row


async def check_start_eligible(db: AsyncSession, provider_id: str, model: str) -> OpenAIProvider:
    """Start-time gate allowing unchecked models (auto-probed at job Step 0) while still
    blocking Send images off, stored failures, and capped vision checks with 409."""
    row = await db.get(OpenAIProvider, provider_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Provider not found")
    if not (model or "").strip():
        raise HTTPException(status_code=422, detail="Choose a model to check with.")
    error = hard_eligibility_error(row, model)
    if error:
        raise HTTPException(status_code=409, detail=error)
    return row


# The configurations that passed the measurement's bar (ruling 11, caption-agreement.md):
# a model-name fragment, as `_name_key` spells it, and whether it answered without thinking.
MEASURED: tuple[tuple[str, str], ...] = (("gemma431b", "off"),)


def _name_key(model: str) -> str:
    """The model's name lower-cased with every separator dropped, so `gemma-4-31b-it`,
    `google/gemma-4-31B-it-Q4_K_M.gguf` and `gemma4:31b` all contain `gemma431b`."""
    return re.sub(r"[^a-z0-9]", "", model.lower())


def is_measured(model: str, thinking: str | None, side: int) -> bool:
    """Whether this is a configuration the measurement passed: the model, thinking off or
    on as measured, and an image side at least `MEASURED_SIDE`. A name heuristic: servers
    spell one model many ways, so a different model whose name holds the same fragment
    would be marked too. It only marks a recommendation; it never decides who may run."""
    if side < MEASURED_SIDE:
        return False
    key = _name_key(model)
    return any(frag in key and thinking == mode for frag, mode in MEASURED)


async def check_options(db: AsyncSession) -> CheckOptionsOut:
    """The providers a caption check may send images to, each with the models its logprobs
    probe has a verdict for (passed first) and the warning the analyst's caption card shows.
    The Captioning page's panel lists these; the analyst's `check_captions` action (5b-4)
    builds its card choice from them."""
    from backend.services.caption_setup import provider_warning

    rows = (await db.execute(select(OpenAIProvider).order_by(OpenAIProvider.name))).scalars().all()
    providers, images_off = [], 0
    for row in rows:
        if not provider_sends_images(row):
            images_off += 1
            continue
        host = urlparse(row.base_url).hostname or row.base_url
        remote, billed, side = _is_remote(row.base_url), provider_is_billed(row), image_side(row)
        v_entries = vision_entries(row)
        models = [
            CheckModelOut(
                model=m,
                ok=e.ok,
                vision_ok=False if vision_probe_capped_px(row, m) is not None else vision_verdict(row, m),
                thinking=e.thinking,
                checked_at=e.checked_at,
                detail=e.detail,
                measured=e.ok and is_measured(m, e.thinking, side),
            )
            for m, e in logprobs_entries(row).items()
        ]
        models.sort(key=lambda m: (not (m.ok and m.vision_ok is True), not m.ok, not m.measured, m.model.lower()))
        providers.append(CheckProviderOut(
            id=row.id, name=row.name, host=host, default_model=row.default_model or "",
            is_remote=remote, is_billed=billed, side=side,
            max_image_px=int(row.max_image_px or 1024),
            warning=provider_warning(remote, billed, host),
            vision_probe=v_entries,
            models=models,
        ))
    return CheckOptionsOut(providers=providers, images_off=images_off)


def needs_thinking(row: OpenAIProvider, model: str) -> bool:
    """Whether the probe found the model needs to think before it answers."""
    entry = (row.logprobs_probe or {}).get(model) if isinstance(row.logprobs_probe, dict) else None
    return isinstance(entry, dict) and entry.get("thinking") == "on"


def image_side(row: OpenAIProvider) -> int:
    raw = getattr(row, "max_image_px", None)
    try:
        max_px = int(raw) if raw is not None else MEASURED_SIDE
    except (TypeError, ValueError):
        max_px = MEASURED_SIDE
    if max_px <= 0:
        max_px = MEASURED_SIDE
    return max(1, max_px)


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


@dataclass
class _Outcome:
    kind: str  # "answer", "skipped", "failed", or "halted" (the provider changed: dropped)
    reading: yes_no_logprobs.YesNo | None = None
    text: str = ""
    updated_at: datetime | None = None
    thought: bool = False
    reason: str = ""  # a failure: what to tell the user
    tally: str = ""   # a failure: which tally it counts in ("cut_off", "out_of_tree")


def failure_headline(
    t: dict,
    provider_name: str,
    timeout_s: float,
    cut_cap: int,
    *,
    cut_hit_ceiling: bool = False,
) -> str | None:
    """One sentence per failure the user can act on, for the Logs row and the action card
    (PM-023); None when there is none to name."""
    parts = []
    if t["timed_out"]:
        parts.append(f"{t['timed_out']} image(s) timed out — provider '{provider_name}' did not "
                     f"respond within its {timeout_s:g}s timeout. Raise Timeout in Settings → LLM Providers.")
    if t["rate_limited"]:
        parts.append(f"{t['rate_limited']} image(s) were refused by provider '{provider_name}' for "
                     "too many requests (HTTP 429). Lower Max concurrent requests in Settings → "
                     "LLM Providers, or run again later.")
    if t["cut_off"]:
        if cut_hit_ceiling:
            parts.append(
                f"{t['cut_off']} answer(s) were still cut off at {cut_cap} tokens "
                "(the provider's Max tokens limit). Raise Max tokens in Settings → LLM Providers."
            )
        else:
            parts.append(f"{t['cut_off']} answer(s) were still cut off at {cut_cap} tokens. The model "
                         "thinks for too long before it answers: run Check logprobs again, or use a "
                         "model that answers without thinking.")
    if t["out_of_tree"]:
        parts.append(f"{t['out_of_tree']} file(s) resolve outside the datasets folder and were "
                     "not sent.")
    return " ".join(parts) if parts else None


async def _require_dataset(db: AsyncSession, dataset_id: str) -> None:
    if await db.get(Dataset, dataset_id) is None:
        raise HTTPException(status_code=404, detail="Dataset not found")


def _id_chunks(scope: CaptionCheckScope) -> list[list[str] | None]:
    """The id lists a scope is queried in: `[None]` (no id filter) for the whole dataset, the
    ids in chunks otherwise (past SQLite's bind limit), and `[]` for an empty list: nothing,
    never the dataset."""
    if scope.image_ids is None:
        return [None]
    return list(chunked(list(dict.fromkeys(scope.image_ids))))


def _scope_query(scope: CaptionCheckScope, *cols, ids: list[str] | None = None):
    """`select(*cols)` over the images a scope covers: captioned, in the dataset, narrowed as
    captioning narrows a caption job (subfolder only without ids; the score floor and the
    flag exclusions always). **The one builder** both the start and the preview use, so a
    preview's count is what the same scope starts. `ids` is one chunk from `_id_chunks`."""
    query = select(*cols).where(Image.dataset_id == scope.dataset_id, Image.caption_text != "")
    if ids is not None:
        query = query.where(Image.id.in_(ids))
    if scope.image_ids is None and scope.subfolder is not None:
        query = query.where(Image.subfolder == normalize_subfolder(scope.subfolder))
    if scope.min_aesthetic_score is not None:
        query = query.where(Image.aesthetic_score >= scope.min_aesthetic_score)
    for clause in flag_exclusions(scope.exclude_flags):
        query = query.where(clause)
    return query


async def preview_caption_check(db: AsyncSession, scope: CaptionCheckScope) -> CaptionCheckPreviewOut:
    """How many captioned images a scope holds and how many each start mode would ask,
    counted through the same `_scope_query` a start uses."""
    await _require_dataset(db, scope.dataset_id)
    needs, no = caption_match_clause("needs_check"), caption_match_clause("no")
    captioned = needs_check = answered_no = 0
    for chunk in _id_chunks(scope):
        row = (await db.execute(_scope_query(
            scope,
            func.count(Image.id),
            func.coalesce(func.sum(case((needs, 1), else_=0)), 0),
            func.coalesce(func.sum(case((no, 1), else_=0)), 0),
            ids=chunk,
        ))).one()
        captioned += row[0]
        needs_check += row[1]
        answered_no += row[2]
    return CaptionCheckPreviewOut(captioned=captioned, needs_check=needs_check, answered_no=answered_no)


async def start_caption_check(
    db: AsyncSession,
    body: CaptionCheckRequest,
    *,
    label_prefix: str = "",
    extra_config: dict | None = None,
) -> dict:
    """Queue a caption check. Answers `{"job_id", "total"}`, or `{"job_id": None,
    "message"}` when nothing is in scope; raises HTTPException 404 (dataset, provider),
    422 (no model) or 409 (provider not eligible)."""
    await _require_dataset(db, body.dataset_id)
    model = body.model.strip()
    await check_start_eligible(db, body.provider_id, model)

    if body.answered_no:
        # Its own scope: a current "no" only, and on a retry not one answered since it began.
        mode = caption_match_clause("no")
        if body.checked_before is not None:
            mode = mode & (Image.caption_match_at < body.checked_before)
    elif not body.recheck_all:
        mode = caption_match_clause("needs_check")
    elif body.checked_before is not None:
        # A resumed re-check: what needs a check anyway, and what was answered before it.
        mode = or_(caption_match_clause("needs_check"), Image.caption_match_at < body.checked_before)
    else:
        mode = None
    rows = []
    for chunk in _id_chunks(body):
        query = _scope_query(body, Image.id, Image.filename, ids=chunk)
        if mode is not None:
            query = query.where(mode)
        rows.extend((await db.execute(query)).all())
    if not rows:
        return {"job_id": None, "message": "No captions need checking."}

    n = len(rows)
    auto = f"Caption check: {model} — {n} image{'s' if n != 1 else ''}"
    job = BackgroundJob(
        job_type=JOB_TYPE,
        label=(label_prefix + (body.label or auto))[:_LABEL_MAX],
        dataset_id=body.dataset_id,
        total_items=n,
        config={**body.model_dump(mode="json"), **(extra_config or {})},
    )
    db.add(job)
    await db.commit()

    items = [(r.id, r.filename) for r in rows]
    dataset_id, provider_id = body.dataset_id, body.provider_id
    recheck_all, checked_before = body.recheck_all, body.checked_before
    answered_no = body.answered_no

    async def _run(job_id: str) -> None:
        await _run_check(job_id, dataset_id, provider_id, model, recheck_all, checked_before,
                         items, answered_no)

    await job_queue.enqueue(job, _run)
    return {"job_id": job.id, "total": n}


async def _run_check(job_id: str, dataset_id: str, provider_id: str, model: str,
                     recheck_all: bool, checked_before: datetime | None,
                     items: list[tuple[str, str]], answered_no: bool = False) -> None:
    from backend.database import AsyncSessionLocal
    from backend.workers.progress import broadcaster

    # The queue may have held this job while the user changed the provider: check again.
    # If the model is unchecked (or vision was capped and max_image_px changed), run Step-0 auto-probes first.
    probe_issue = await model_probes.ensure_for_job(
        provider_id, model, need_vision=True, need_logprobs=True,
        job_id=job_id, job_type=JOB_TYPE, dataset_id=dataset_id,
        total=len(items), broadcaster=broadcaster,
    )
    if probe_issue:
        raise RuntimeError(f"The check did not start: {probe_issue.message}")

    async with AsyncSessionLocal() as s:
        row = await s.get(OpenAIProvider, provider_id)
        if row is None:
            raise RuntimeError("The provider was deleted before the check started.")
        error = eligibility_error(row, model)
        if error:
            raise RuntimeError(f"The check did not start: {error}")
        cfg = chat_runner.provider_snapshot(row)
        provider_name = row.name
        probe_thinking = needs_thinking(row, model)
        side = image_side(row)

    await llm_server.prepare_gpu_for_local_llm(cfg.base_url)
    client = openai_compat_captioner.make_client(cfg.base_url, cfg.api_key, cfg.timeout_s)
    if client is None:
        raise RuntimeError("The openai package is not installed on this server.")

    # Shared by the calls in flight: why the check must stop before its end (the provider
    # changed under it).
    state: dict = {"halt": None}
    # A Stop, or a halt: no new question is sent either way.
    stop = lambda: job_queue.cancel_requested(job_id) or state["halt"] is not None  # noqa: E731
    asker = yes_no_image.ImageAsker(
        cfg, model, client=client, stop=stop, thinking=probe_thinking,
        record_usage=True, usage_source="batch_job", job_id=job_id,
    )
    tally = {"checked": 0, "yes": 0, "no": 0, "skipped": 0, "changed": 0, "calls": 0,
             "cut_off": 0, "rate_limited": 0, "timed_out": 0, "out_of_tree": 0}
    failed_count = 0
    failed: list[dict] = []

    async def _call(item: tuple[str, str]) -> _Outcome:
        img_id = item[0]
        async with AsyncSessionLocal() as s:
            row = (await s.execute(
                select(Image.file_path, Image.caption_text, Image.caption_hash,
                       Image.caption_match_verdict, Image.caption_match_hash,
                       Image.caption_match_at, Image.updated_at)
                .where(Image.id == img_id, Image.dataset_id == dataset_id)
            )).one_or_none()
            # Images go only to a provider the user lets them go to (ruling 6): a switch
            # turned off, or a probe cleared, during the check stops it here.
            provider = await s.get(OpenAIProvider, provider_id)
            halt = "The provider was deleted." if provider is None else eligibility_error(provider, model)
        if halt:
            state["halt"] = state["halt"] or halt
            return _Outcome("halted")
        if row is None or (row.caption_text or "") == "":
            return _Outcome("skipped")
        current = row.caption_match_verdict is not None and row.caption_match_hash == row.caption_hash
        if answered_no:
            # Only a "no" is asked: a "yes" written since selection is left alone. A row that
            # went stale or unchecked since is asked, which is harmless.
            if current and row.caption_match_verdict != "no":
                return _Outcome("skipped")
        elif current and not recheck_all:
            return _Outcome("skipped")
        if (current and checked_before is not None and row.caption_match_at is not None
                and row.caption_match_at >= checked_before):
            return _Outcome("skipped")  # a resumed re-check: answered since it began
        path = contained_path(row.file_path, settings.datasets_dir, context="caption check", ident=img_id)
        if path is None:
            return _Outcome("failed", reason=OUT_OF_TREE_SEND_MSG, tally="out_of_tree")
        url = await asyncio.get_running_loop().run_in_executor(
            None, openai_compat_captioner.encode_data_url, str(path), side)
        text = row.caption_text
        answer = await asker.answer(url, text)
        if answer.reading is None:
            return _Outcome("failed", reason=answer.reason, tally=answer.tally)
        return _Outcome("answer", reading=answer.reading, text=text, updated_at=row.updated_at,
                        thought=answer.thought)

    def _fail(img_id: str, filename: str, reason: str) -> None:
        nonlocal failed_count
        failed_count += 1
        if len(failed) < _MAX_FAILED_DETAILS:
            failed.append({"file": filename, "image_id": img_id, "error": reason})

    total = len(items)
    start_time = time.monotonic()
    calls = InOrderCalls(items, _call, llm_limiter.clamp(cfg.max_concurrent), stop=stop)
    stop_skipped = False
    try:
        async with AsyncSessionLocal() as session, calls:
            async for i, item, out, exc in calls:
                # Waiting for the provider's slot when Stop came: never sent, not a failure.
                # Noted, since every call may already have started: then `calls.stopped`
                # stays False and only this says the job did not finish its list.
                if isinstance(exc, llm_limiter.SlotSkipped):
                    stop_skipped = True
                    continue
                if exc is None and out.kind == "halted":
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
                    logger.error("Caption check failed for image %s: %s", img_id, reason)
                    _fail(img_id, filename, reason)
                elif out.kind == "skipped":
                    tally["skipped"] += 1
                elif out.kind == "failed":
                    if out.tally:
                        tally[out.tally] += 1
                    _fail(img_id, filename, out.reason)
                else:
                    verdict = verdict_of(out.reading.logodds)
                    result = await session.execute(
                        update(Image)
                        .where(Image.id == img_id, Image.updated_at == out.updated_at)
                        .values(
                            caption_match_verdict=verdict,
                            caption_match_logodds=out.reading.logodds,
                            caption_match_model=config_label(model, out.thought, side)[:255],
                            caption_match_hash=caption_hash(out.text),
                            caption_match_at=_now(),
                        )
                        .execution_options(synchronize_session=False)
                    )
                    if result.rowcount:
                        tally["checked"] += 1
                        tally[verdict] += 1
                    else:
                        # Written while the question was out: this answer is about a row
                        # that no longer is, so it is dropped and a re-run asks again.
                        tally["changed"] += 1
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
                    "message": f"Checking captions: {i + 1}/{total}",
                    "throughput_ips": round((i + 1) / elapsed, 2) if elapsed > 0 else 0,
                })
    finally:
        await client.close()

    # The counts are written before a Stop is honoured, so a cancelled check keeps them.
    async with AsyncSessionLocal() as session:
        job_row = await session.get(BackgroundJob, job_id)
        if job_row is not None:
            tally["calls"] = asker.calls
            job_row.result_data = {
                **tally,
                "failed_count": failed_count,
                "failure_summary": failure_headline(
                    tally, provider_name, cfg.timeout_s, asker.retry_cap,
                    cut_hit_ceiling=asker.cut_hit_ceiling,
                ),
                "failed": failed,
            }
            await session.commit()
    if calls.stopped or stop_skipped:
        job_queue.raise_if_cancelled(job_id)
    if state["halt"]:
        raise RuntimeError(f"The check stopped part-way: {state['halt']} The images it reached "
                           "keep their verdicts; the rest are unchecked.")
