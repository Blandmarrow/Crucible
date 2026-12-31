"""Orchestrator for model capability probes (`tool_probe`, `vision_probe`, `logprobs_probe`).

Provides three entry points:
- `probe_all(...)`: powers `POST /providers/{id}/probe-all` (Settings "Check all" button).
  Runs all missing/stale applicable probes for one `(provider, model)` — in parallel when
  `max_concurrent > 1`, or sequentially (vision → logprobs → tools, short-circuiting
  logprobs when vision fails or already has a stored failure) on single-slot local
  servers. Returns HTTP 200 with per-check outcomes (`inconclusive` for checks that could
  not finish); returns 404/409/422 only for request-level refusals.
- `run_manual_probe(...)`: powers `POST /providers/{id}/probe-{tools,vision,logprobs}`,
  coalescing with concurrent auto-probes while preserving HTTP 409 on manual double-clicks.
- `ensure_for_job(...)` and `ensure_for_chat(...)`: check-on-first-use helpers. Auto-run
  only **unchecked** probes (plus capped-then-lowered vision re-verification; plain
  stale-resolution re-measurement stays on **Check all** / manual **Check vision**) while
  keeping stored failures (`ok: false`), `capped_by_probe`, and `send_images=False` as hard
  blocks that are never silently retried.

Concurrent callers for the same `(provider_id, model, kind)` coalesce onto one
waiter-counted in-flight task, cancelling the underlying probe when the last waiter leaves.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import logging
from typing import Literal

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import OpenAIProvider
from backend.schemas.openai_provider import (
    LogprobsProbeOut,
    OpenAIProviderOut,
    ProbeAllOut,
    ProbeKind,
    ProbeOutcomeOut,
    ToolProbeOut,
    VisionProbeOut,
    logprobs_entries,
    logprobs_verdict,
    provider_sends_images,
    tools_verdict,
    vision_capped_error,
    vision_entries,
    vision_is_stale_px,
    vision_probe_capped_px,
    vision_verdict,
    _probe_entries,
)
from backend.services import (
    analyst_images,
    chat_runner,
    llm_server,
    logprobs_probe,
    tool_probe,
    vision_probe,
)
from backend.services.threshold_service import get_thresholds

logger = logging.getLogger(__name__)

@dataclass
class _InFlightProbe:
    task: asyncio.Task
    waiters: int = 0
    manual: bool = False
    cancelling: bool = False


@dataclass(frozen=True)
class JobProbeIssue:
    kind: Literal["failed", "inconclusive"]
    message: str


_in_flight: dict[tuple[str, str, ProbeKind], _InFlightProbe] = {}
# In-memory hold-off for chat auto-probes that ended inconclusively (HTTP 502), so
# subsequent chat turns take the fast direct path instead of re-probing and re-billing on
# every message. Cleared on provider edit/delete, manual probe, Check all, or restart.
_chat_inconclusive: set[tuple[str, str, ProbeKind]] = set()


def is_chat_probe_held_off(provider_id: str, model: str, kind: ProbeKind) -> bool:
    """True when chat auto-probing is held off after an inconclusive probe."""
    return (provider_id, model, kind) in _chat_inconclusive


def clear_chat_holdoff(
    provider_id: str, model: str | None = None, kind: ProbeKind | None = None,
) -> None:
    """Clear chat auto-probe hold-off for one `(provider, model, kind)` or a broader match."""
    if model is not None and kind is not None:
        _chat_inconclusive.discard((provider_id, model, kind))
        return
    _chat_inconclusive.difference_update([
        k for k in _chat_inconclusive
        if k[0] == provider_id and (model is None or k[1] == model) and (kind is None or k[2] == kind)
    ])


def chat_probes_needed(
    row: OpenAIProvider,
    model: str,
    *,
    want_vision: bool,
) -> tuple[bool, bool]:
    """Single source of truth for whether a chat turn should auto-probe `(tools, vision)`,
    skipping probes currently held off after an inconclusive attempt."""
    pid = getattr(row, "id", "") or ""
    need_t = needs_tools(row, model) and not is_chat_probe_held_off(pid, model, "tools")
    need_v = (
        want_vision
        and provider_sends_images(row)
        and needs_vision(row, model, include_stale_px=False)
        and vision_probe_capped_px(row, model) is None
        and not is_chat_probe_held_off(pid, model, "vision")
    )
    return need_t, need_v


def reset_for_tests() -> None:
    """Clear in-memory probe coordination state between tests."""
    _chat_inconclusive.clear()
    for entry in list(_in_flight.values()):
        if not entry.task.done():
            try:
                entry.task.cancel()
            except RuntimeError:
                pass
    _in_flight.clear()


def needs_tools(row: object, model: str | None) -> bool:
    """True when `tools_probe` has no verdict for `model` (never auto-retries a fail)."""
    return bool(model) and tools_verdict(row, model) is None


def needs_vision(row: object, model: str | None, *, include_stale_px: bool = True) -> bool:
    """True when `vision_probe` is unchecked, lowered after a 256 px cap (unverified at the
    new resolution), or (when `include_stale_px=True`) measured at a different `max_image_px`."""
    if not model:
        return False
    v = vision_verdict(row, model)
    if v is None:
        return True
    if v is not True:
        return False
    if include_stale_px:
        return vision_is_stale_px(row, model)
    # Capped-then-lowered entries only ever passed at 256 px, so re-verify at the new px.
    vp = getattr(row, "vision_probe", None)
    entry = vp.get(model) if isinstance(vp, dict) else None
    return bool(isinstance(entry, dict) and entry.get("capped_by_probe") is True and vision_is_stale_px(row, model))


def needs_logprobs(row: object, model: str | None) -> bool:
    """True when `logprobs_probe` has no verdict for `model` (never auto-retries a fail)."""
    return bool(model) and logprobs_verdict(row, model) is None


def _estimate_probe_tokens(cfg, kind: ProbeKind) -> int:
    if kind == "tools":
        return 2 * (
            chat_runner.estimate_tokens(
                tool_probe._chars([{"content": tool_probe.PROBE_PROMPT}]) * 2
            )
            + cfg.max_tokens
        )
    if kind == "logprobs":
        off_cap, think_cap = logprobs_probe._caps(cfg)
        return 3 * logprobs_probe._IMAGE_TOKENS + 2 * off_cap + think_cap
    prompt_tokens = chat_runner.estimate_tokens(len(vision_probe.PROBE_PROMPT))
    est = cfg.image_tokens + prompt_tokens + cfg.max_tokens
    if vision_probe._probe_size(cfg.max_image_px) > vision_probe.SIZE:
        est += analyst_images.IMAGE_TOKENS + prompt_tokens + cfg.max_tokens
    return est


def _cached_outcome(row: OpenAIProvider, model: str, kind: ProbeKind) -> ProbeOutcomeOut | None:
    if kind == "tools":
        entry, out_cls = _probe_entries(row).get(model), ToolProbeOut
    elif kind == "vision":
        entry, out_cls = vision_entries(row).get(model), VisionProbeOut
    else:
        entry, out_cls = logprobs_entries(row).get(model), LogprobsProbeOut
    if entry is None:
        return None
    return ProbeOutcomeOut(status="cached", verdict=out_cls(model=model, **entry.model_dump()))


async def _run_probe_isolated(
    provider_id: str, model: str, kind: ProbeKind, *, automatic: bool = False,
) -> ToolProbeOut | VisionProbeOut | LogprobsProbeOut:
    from backend.database import AsyncSessionLocal

    async with AsyncSessionLocal() as s:
        if kind == "tools":
            return await tool_probe.probe(s, provider_id, model, automatic=automatic)
        if kind == "vision":
            return await vision_probe.probe(s, provider_id, model, automatic=automatic)
        return await logprobs_probe.probe(s, provider_id, model, automatic=automatic)


async def _run_single_probe(
    provider_id: str,
    model: str,
    kind: ProbeKind,
    *,
    manual: bool = False,
    automatic: bool = False,
    before_wait: Callable[[], Awaitable[None]] | None = None,
) -> ToolProbeOut | VisionProbeOut | LogprobsProbeOut:
    """Run one probe, coalescing concurrent callers for the same `(provider_id, model, kind)`
    and cancelling the underlying task when the last waiter leaves."""
    key = (provider_id, model, kind)
    while True:
        entry = _in_flight.get(key)
        if entry is not None and entry.cancelling and not entry.task.done():
            await asyncio.wait({entry.task})
            continue
        break

    if entry is None or entry.task.done():
        task = asyncio.create_task(_run_probe_isolated(provider_id, model, kind, automatic=automatic))
        entry = _InFlightProbe(task=task, waiters=0, manual=manual)
        _in_flight[key] = entry

        def _cleanup(
            done_task: asyncio.Task,
            k: tuple[str, str, ProbeKind] = key,
            e: _InFlightProbe = entry,
        ) -> None:
            if _in_flight.get(k) is e:
                _in_flight.pop(k, None)
            # Consume unretrieved exceptions when all waiters cancelled.
            if not done_task.cancelled():
                done_task.exception()

        task.add_done_callback(_cleanup)
    else:
        if manual and entry.manual:
            raise HTTPException(status_code=409, detail="A check of this model is already running.")
        if manual:
            entry.manual = True

    entry.waiters += 1
    try:
        if before_wait is not None:
            await before_wait()
        result = await asyncio.shield(entry.task)
        _chat_inconclusive.discard(key)
        return result
    finally:
        entry.waiters -= 1
        if manual:
            entry.manual = False
        if entry.waiters == 0 and not entry.task.done():
            entry.cancelling = True
            entry.task.cancel()
            try:
                await asyncio.wait({entry.task}, timeout=1.0)
            except BaseException:
                pass


async def _resolve_provider_model(
    db: AsyncSession, provider_id: str, model: str | None,
) -> tuple[OpenAIProvider, str]:
    row = await db.get(OpenAIProvider, provider_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Provider not found")
    clean_model = (model or row.default_model or "").strip()
    if not clean_model:
        raise HTTPException(
            status_code=422,
            detail="Choose a model to check: this provider has no default model.",
        )
    return row, clean_model


async def run_manual_probe(
    db: AsyncSession,
    provider_id: str,
    model: str | None,
    kind: ProbeKind,
) -> ToolProbeOut | VisionProbeOut | LogprobsProbeOut:
    """Run one manual capability probe (`POST /providers/{id}/probe-*`), coalescing with
    any in-flight auto-probe while preserving HTTP 409 on manual double-clicks."""
    _row, clean_model = await _resolve_provider_model(db, provider_id, model)
    clear_chat_holdoff(provider_id, clean_model, kind)
    return await _run_single_probe(
        provider_id, clean_model, kind, manual=True, before_wait=db.commit,
    )


def _outcome_from_result(
    res: ToolProbeOut | VisionProbeOut | LogprobsProbeOut | BaseException,
) -> ProbeOutcomeOut:
    if isinstance(res, HTTPException):
        return ProbeOutcomeOut(status="inconclusive", error=str(res.detail))
    if isinstance(res, BaseException):
        return ProbeOutcomeOut(status="inconclusive", error=str(res))
    return ProbeOutcomeOut(status="passed" if res.ok else "failed", verdict=res)


async def probe_all(
    db: AsyncSession,
    provider_id: str,
    model: str | None = None,
    *,
    force: bool = False,
    kinds: list[ProbeKind] | None = None,
) -> ProbeAllOut:
    """Run all applicable (or requested) capability checks for one `(provider, model)`."""
    row, clean_model = await _resolve_provider_model(db, provider_id, model)

    sends_images = provider_sends_images(row)
    if kinds is not None:
        requested: list[ProbeKind] = list(dict.fromkeys(kinds))
        if not sends_images and any(k in ("vision", "logprobs") for k in requested):
            raise HTTPException(
                status_code=409,
                detail="This provider is not set to receive images. Turn on Send images for it first.",
            )
    else:
        requested = ["vision", "logprobs", "tools"] if sends_images else ["tools"]

    outcomes: dict[ProbeKind, ProbeOutcomeOut] = {}
    to_run: list[ProbeKind] = []
    for k in requested:
        should_run = force or (
            needs_tools(row, clean_model) if k == "tools"
            else needs_vision(row, clean_model) if k == "vision"
            else needs_logprobs(row, clean_model)
        )
        if not should_run and (cached := _cached_outcome(row, clean_model, k)) is not None:
            outcomes[k] = cached
            continue
        to_run.append(k)

    if kinds is None and "vision" not in to_run and "logprobs" in to_run and vision_verdict(row, clean_model) is False:
        outcomes["logprobs"] = ProbeOutcomeOut(status="skipped", error="Skipped because the vision check failed.")
        to_run.remove("logprobs")

    if to_run:
        gpu_busy = await llm_server.active_exclusive_gpu_reason_if_enabled(row.base_url, db)
        if gpu_busy is not None:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"{row.name} is temporarily unloaded while {gpu_busy} is using the GPU. "
                    "Try again when it finishes."
                ),
            )
        cfg = chat_runner.provider_snapshot(row, clean_model)
        if cfg.billed:
            estimate = sum(_estimate_probe_tokens(cfg, k) for k in to_run)
            settings = await get_thresholds(db)
            used = await chat_runner.billed_used(db)
            if used + estimate > settings.analyst_daily_budget_tokens:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"Checking could use about {estimate:,} tokens, and {used:,} of today's "
                        f"{settings.analyst_daily_budget_tokens:,} are used. Raise the daily budget "
                        "in Settings → Analyst, or check tomorrow."
                    ),
                )
        max_concurrent = int(row.max_concurrent or 1)
        for k in to_run:
            clear_chat_holdoff(provider_id, clean_model, k)
        # Release the request's read transaction before long-running probe calls.
        await db.commit()

        if max_concurrent > 1 and len(to_run) > 1:
            results = await asyncio.gather(
                *(_run_single_probe(provider_id, clean_model, k) for k in to_run),
                return_exceptions=True,
            )
            for k, res in zip(to_run, results):
                if isinstance(res, BaseException) and not isinstance(res, Exception):
                    raise res
                outcomes[k] = _outcome_from_result(res)
        else:
            # Ordered so vision runs before logprobs: a model that cannot see images
            # skips logprobs instead of spending extra slow local calls.
            order = [k for k in ("vision", "logprobs", "tools") if k in to_run]
            vision_failed = False
            for k in order:
                if k == "logprobs" and vision_failed:
                    outcomes[k] = ProbeOutcomeOut(
                        status="skipped",
                        error="Skipped because the vision check failed.",
                    )
                    continue
                try:
                    res = await _run_single_probe(provider_id, clean_model, k)
                except Exception as exc:  # noqa: BLE001 — preserve partial probe outcomes
                    outcomes[k] = _outcome_from_result(exc)
                else:
                    outcomes[k] = _outcome_from_result(res)
                    if k == "vision" and not res.ok:
                        vision_failed = True

    refreshed = await db.get(OpenAIProvider, provider_id, populate_existing=True)
    if refreshed is None:
        raise HTTPException(status_code=404, detail="Provider was deleted while checking.")
    return ProbeAllOut(
        model=clean_model,
        tools=outcomes.get("tools"),
        vision=outcomes.get("vision"),
        logprobs=outcomes.get("logprobs"),
        provider=OpenAIProviderOut.from_orm_row(refreshed),
    )


def _job_probe_http_kind(exc: HTTPException) -> Literal["failed", "inconclusive"]:
    if exc.status_code >= 500:
        return "inconclusive"
    if exc.status_code == 409 and "not set to receive images" not in str(exc.detail).lower():
        return "inconclusive"
    return "failed"


async def ensure_for_job(
    provider_id: str,
    model: str,
    *,
    need_vision: bool = False,
    need_logprobs: bool = False,
    job_id: str,
    job_type: str,
    dataset_id: str,
    total: int,
    broadcaster,
) -> JobProbeIssue | None:
    """Step-0 auto-probe for background vision jobs (`caption_check`, `look_for`,
    `attribute_tag`, `visual_audit`). Returns `None` when all required checks pass,
    or a `JobProbeIssue` distinguishing hard failures (`failed`) from transient /
    inconclusive errors (`inconclusive`).
    Raises `asyncio.CancelledError` if the job was cancelled before or during a probe."""
    from backend.database import AsyncSessionLocal
    from backend.workers.job_queue import job_queue

    async with AsyncSessionLocal() as s:
        row = await s.get(OpenAIProvider, provider_id)
        if row is None:
            return JobProbeIssue("failed", "The provider was deleted before the job started.")
        if need_vision:
            hard = vision_hard_eligibility_error(row, model)
            if hard:
                return JobProbeIssue("failed", hard)
        elif need_logprobs and not provider_sends_images(row):
            return JobProbeIssue(
                "failed",
                "This provider is not set to receive images. "
                "Turn on Send images for it in Settings → LLM Providers.",
            )
        if need_logprobs and logprobs_verdict(row, model) is False:
            return JobProbeIssue(
                "failed",
                f"{model} failed the logprobs check on this provider. "
                "Choose a model that returns logprobs, or re-check it in Settings → LLM Providers.",
            )
        run_vision = need_vision and needs_vision(row, model, include_stale_px=False)
        run_logprobs = need_logprobs and needs_logprobs(row, model)

    if not run_vision and not run_logprobs:
        return None

    probe_seq = 0

    async def _emit(message: str, *, bump_seq: bool = False) -> None:
        nonlocal probe_seq
        payload: dict = {
            "type": "progress",
            "job_id": job_id,
            "job_type": job_type,
            "dataset_id": dataset_id,
            "status": "running",
            "done": 0,
            "total": total,
            "percent": 0.0,
            "message": message,
        }
        if bump_seq:
            probe_seq += 1
            payload["probe_seq"] = probe_seq
        await broadcaster.emit(job_id, payload)

    async def _await_cancellable(kind: ProbeKind):
        waiter = asyncio.create_task(_run_single_probe(provider_id, model, kind, automatic=True))
        try:
            while not waiter.done():
                if job_queue.cancel_requested(job_id):
                    waiter.cancel()
                    raise asyncio.CancelledError()
                await asyncio.wait({waiter}, timeout=0.25)
            return waiter.result()
        except asyncio.CancelledError:
            waiter.cancel()
            try:
                await asyncio.wait({waiter}, timeout=1.0)
            except BaseException:
                pass
            if waiter.done() and not waiter.cancelled():
                waiter.exception()
            raise

    probed_any = False
    if run_vision:
        if job_queue.cancel_requested(job_id):
            raise asyncio.CancelledError()
        await _emit(f"Checking vision support for {model}…")
        try:
            v_out = await _await_cancellable("vision")
            probed_any = True
        except HTTPException as exc:
            return JobProbeIssue(_job_probe_http_kind(exc), f"Vision check could not finish: {exc.detail}")
        if not v_out.ok:
            await _emit(f"Vision check failed for {model}", bump_seq=True)
            return JobProbeIssue("failed", f"{model} failed Crucible's vision check: {v_out.detail}")
        if isinstance(v_out, VisionProbeOut) and v_out.capped_by_probe and v_out.failed_px:
            await _emit(f"Vision check capped for {model}", bump_seq=True)
            return JobProbeIssue("failed", vision_capped_error(model, v_out.failed_px, v_out.probe_px or 256))

    if run_logprobs:
        if job_queue.cancel_requested(job_id):
            raise asyncio.CancelledError()
        await _emit(f"Checking logprobs support for {model}…", bump_seq=probed_any)
        try:
            lp_out = await _await_cancellable("logprobs")
            probed_any = True
        except HTTPException as exc:
            return JobProbeIssue(_job_probe_http_kind(exc), f"Logprobs check could not finish: {exc.detail}")
        if not lp_out.ok:
            await _emit(f"Logprobs check failed for {model}", bump_seq=True)
            return JobProbeIssue("failed", f"{model} failed the logprobs check: {lp_out.detail}")

    if job_queue.cancel_requested(job_id):
        raise asyncio.CancelledError()
    if probed_any:
        await _emit(f"Model checks passed for {model}", bump_seq=True)
    return None


async def ensure_for_chat(
    provider_id: str,
    model: str,
    *,
    need_tools: bool = False,
    need_vision: bool = False,
    on_status: Callable[[str], None] | None = None,
) -> bool:
    """Auto-probe missing tool and/or vision capabilities at the start of an Analyst Chat
    turn. Never raises on probe failure or inconclusive (502/409): definitive verdicts are
    saved, inconclusive probes hold off future chat turns, and chat degrades gracefully.
    Returns True if any probe ran."""
    from backend.database import AsyncSessionLocal

    async with AsyncSessionLocal() as s:
        row = await s.get(OpenAIProvider, provider_id)
        if row is None:
            return False
        want_tools, want_vision = chat_probes_needed(row, model, want_vision=need_vision)
        run_tools = need_tools and want_tools
        run_vision = need_vision and want_vision
        max_concurrent = int(row.max_concurrent or 1)

    if not run_tools and not run_vision:
        return False

    def _status(msg: str) -> None:
        if on_status is not None:
            on_status(msg)

    async def _safe_run(kind: ProbeKind) -> None:
        try:
            await _run_single_probe(provider_id, model, kind, automatic=True)
        except HTTPException as exc:
            if exc.status_code == 502 and getattr(exc, "hold_off", False):
                _chat_inconclusive.add((provider_id, model, kind))
            logger.info(
                "Chat auto-probe (%s) inconclusive for provider %s, model %s: %s",
                kind, provider_id, model, exc.detail,
            )
        else:
            _chat_inconclusive.discard((provider_id, model, kind))

    if run_tools and run_vision and max_concurrent > 1:
        _status("Checking tool and vision support…")
        await asyncio.gather(_safe_run("tools"), _safe_run("vision"))
        return True

    if run_tools:
        _status("Checking tool support…")
        await _safe_run("tools")
    if run_vision:
        _status("Checking vision support…")
        await _safe_run("vision")
    return True


def vision_hard_eligibility_error(row: OpenAIProvider, model: str) -> str | None:
    """Hard blockers that auto-probing cannot fix for vision-only jobs (attribute tagging,
    visual audit, plans): Send images off, stored vision fail, or capped at current px."""
    if not provider_sends_images(row):
        return (
            "This provider is not set to receive images. Turn on Send images for it in "
            "Settings → LLM Providers."
        )
    if vision_verdict(row, model) is False:
        return (
            f"{model} failed Crucible's vision check on this provider. "
            "Choose a model that passed Check vision."
        )
    capped = vision_probe_capped_px(row, model)
    if capped is not None:
        return vision_capped_error(model, capped[0], capped[1])
    return None


async def check_vision_start_eligible(
    db: AsyncSession, provider_id: str, model: str, *, empty_detail: str = "Choose a model to tag with."
) -> OpenAIProvider:
    """Start-time vision gate allowing unchecked models (auto-probed at job Step 0) while
    blocking Send images off, stored vision failures, and capped checks with HTTP 409."""
    row = await db.get(OpenAIProvider, provider_id)
    if row is None:
        raise HTTPException(404, "Provider not found")
    clean_model = (model or "").strip()
    if not clean_model:
        raise HTTPException(422, empty_detail)
    error = vision_hard_eligibility_error(row, clean_model)
    if error:
        raise HTTPException(409, error)
    return row


def build_tag_option_models(row: OpenAIProvider) -> list[dict]:
    """Build sorted model list for `attribute_tagger.tag_options`, including unchecked
    `default_model` so users can start tagging on a fresh model without manual probing."""
    models: list[dict] = []
    seen: set[str] = set()
    for m, entry in vision_entries(row).items():
        seen.add(m)
        capped = vision_probe_capped_px(row, m)
        status = "capped" if capped is not None else ("passed" if entry.ok else "failed")
        models.append({
            "model": m,
            "ok": entry.ok and capped is None,
            "vision_status": status,
            "checked_at": entry.checked_at,
            "detail": entry.detail,
            "image_tokens": entry.image_tokens,
            "image_tokens_512": entry.image_tokens_512,
            "max_image_px": entry.max_image_px,
            "vision_regime": entry.vision_regime,
            "recommended_batch_mode": entry.recommended_batch_mode,
            "capped_by_probe": capped is not None,
            "failed_px": capped[0] if capped is not None else entry.failed_px,
        })
    default_m = (row.default_model or "").strip()
    if default_m and default_m not in seen:
        models.append({
            "model": default_m,
            "ok": False,
            "vision_status": "unchecked",
            "checked_at": "",
            "detail": "",
            "image_tokens": None,
            "image_tokens_512": None,
            "max_image_px": None,
            "vision_regime": None,
            "recommended_batch_mode": None,
            "capped_by_probe": False,
            "failed_px": None,
        })
    rank = {"passed": 0, "unchecked": 1, "capped": 2, "failed": 3}
    models.sort(key=lambda item: (rank.get(item["vision_status"], 9), item["model"].lower()))
    return models


def plan_vision_warning(provider: OpenAIProvider | None, model: str | None) -> str | None:
    """Draft-time warning for an Analyst Plan with vision steps."""
    if provider is None or not model:
        return "Select a vision-capable provider and model before approving this plan."
    hard = vision_hard_eligibility_error(provider, model)
    if hard:
        return f"Vision check required before approval: {hard}"
    if vision_verdict(provider, model) is None:
        return (
            f"Vision check has not run for {model} yet; Crucible will run it automatically "
            "when the first vision step starts."
        )
    return None


async def ensure_vision_run_step0(
    provider_id: str,
    model: str,
    *,
    job_id: str,
    job_type: str,
    dataset_id: str,
    total: int,
    broadcaster,
    on_settle: Callable[[str, str], object],
    prefix: str,
) -> None:
    """Run Step-0 vision auto-probe for a persisted run job (`attribute_tag` / `visual_audit`),
    transitioning the run cleanly on hard failure (`failed`), transient/inconclusive probe
    (`paused_error`), and cooperative/shutdown cancel."""
    from backend.workers.job_queue import job_queue

    try:
        issue = await ensure_for_job(
            provider_id, model, need_vision=True, job_id=job_id,
            job_type=job_type, dataset_id=dataset_id, total=total, broadcaster=broadcaster,
        )
    except asyncio.CancelledError:
        interrupted = job_queue.interrupted_by_stop(job_id)
        await on_settle(
            "paused_error" if interrupted else "cancelled",
            "Interrupted while checking model capabilities." if interrupted else "",
        )
        raise
    if issue is not None:
        status = "paused_error" if issue.kind == "inconclusive" else "failed"
        await on_settle(status, issue.message)
        raise RuntimeError(f"{prefix}: {issue.message}")


