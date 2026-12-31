"""Resumable vision-LLM visual audit job (`job_type = "visual_audit"`, M13 Phase 4).

Evaluates a curated image set (typically the `keep` part of a `quota_set`) against
the user's curation goal using the shared Phase 1 vision batching contract
(`vision_batching.py`, `task="visual_audit"`):
- Uses `1x1` or `multi_part` (`N×1`) only — never low-res contact sheets (Phase 1
  finding: subtle quality defects like blur/artifacts vanish inside contact-sheet cells).
- Stores resumable per-image verdicts (`keep` | `drop` | `flag_retag` + short reason)
  in `visual_audit_results` keyed by `(audit_run_id, image_id)`.
- Records every billed/completed call in `LlmUsage` (`source="plan_job"` when owned by
  an `AnalystPlan`, else `"batch_job"`), enforcing per-run, per-plan, and global daily
  token budgets with clean `paused_budget` / `paused_error` pausing and resumability.
- Supports `human_override` edits before/after immutable child-set backfill.
"""
from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
import json
import logging
from pathlib import Path
from typing import Any

from fastapi import HTTPException
import openai
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.config import settings
from backend.database import utcnow
from backend.ml import openai_compat_captioner, yes_no_logprobs
from backend.ml.chat_stream import cached_tokens, usage_tokens
from backend.models import (
    AnalystPlan,
    BackgroundJob,
    ChatImageSet,
    ChatImageSetMember,
    Dataset,
    Image,
    OpenAIProvider,
    VisualAuditResult,
    VisualAuditRun,
)
from backend.models.analyst_plan import VISUAL_AUDIT_VERDICTS
from backend.schemas.openai_provider import provider_is_billed
from backend.services import (
    analyst_images,
    attribute_tagger,
    chat_runner,
    llm_limiter,
    llm_server,
    model_probes,
    vision_batching,
)
from backend.services.threshold_service import get_thresholds
from backend.utils import OUT_OF_TREE_SEND_MSG, contained_path
from backend.workers.job_queue import job_queue, run_job_label

logger = logging.getLogger(__name__)

JOB_TYPE = "visual_audit"
AUDIT_BATCH_MODES = ("auto", "1x1", "multi_part")
_ACTIVE_JOB_STATUSES = ("pending", "running")
MIN_IMAGE_PX = 128

RETRY_CAP_FACTOR = 4
MAX_429_RETRIES = 4
BACKOFF_BASE_S = 2.0
BACKOFF_MAX_S = 30.0
MAX_CONSECUTIVE_ERRORS = 5
PER_ITEM_OUT_TOKENS = 48
MIN_COMPLETION_CAP = 128
MAX_SUMMARY_BYTES = 1536
_SUMMARY_REASON_CHARS = 80

_resuming_runs: set[str] = set()


class VisualAuditError(ValueError):
    """Domain error mapped to HTTP status by routers or caught by plan steps."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


async def _check_eligible(
    db: AsyncSession, provider_id: str, model: str
) -> OpenAIProvider:
    """Wrap `attribute_tagger.check_start_eligible` so callers only catch `VisualAuditError`."""
    try:
        return await attribute_tagger.check_start_eligible(db, provider_id, model)
    except HTTPException as exc:
        raise VisualAuditError(str(exc.detail), exc.status_code) from exc


def resolve_audit_batch_mode(
    requested_mode: str, provider: OpenAIProvider | None, model: str | None
) -> str:
    """Resolve `batch_mode` for `visual_audit`: strictly `1x1` or `multi_part` (never
    low-res contact sheets, per Phase 1 measurement findings)."""
    mode = (requested_mode or "auto").strip()
    if mode in ("1x1", "multi_part"):
        return mode
    if mode != "auto":
        raise VisualAuditError(
            f"Unsupported visual_audit batch_mode {requested_mode!r}; expected one of {AUDIT_BATCH_MODES}.",
            400,
        )
    rec = vision_batching.resolve_batch_mode("auto", provider, model)
    return "multi_part" if rec in ("multi_part", "sheet_2x2", "sheet_3x3") else "1x1"


def _effective_verdict(row: VisualAuditResult) -> str | None:
    return row.human_override or row.verdict


def _extract_error_detail(exc: openai.APIStatusError, api_key: str) -> str:
    text = str(exc)
    body = getattr(exc, "body", None)
    if isinstance(body, list) and body:
        body = body[0]
    if isinstance(body, dict):
        err = body.get("error", body)
        msg = err.get("message") if isinstance(err, dict) else err
        if isinstance(msg, str) and msg.strip() and msg not in text:
            text = f"{text}: {msg.strip()[:240]}"
    return chat_runner.scrub(text, api_key)


@dataclass
class _CallOutcome:
    content: str = ""
    finish_reason: str | None = None
    tokens_in: int = 0
    tokens_out: int = 0
    tokens_cached: int = 0
    rejected_schema: bool = False
    error: str | None = None
    fatal_error: bool = False
    rate_limited: bool = False
    skip_fallback: bool = False
    payload_rejected: bool = False


class _AuditCaller:
    """Structured vision caller for `task="visual_audit"`."""

    def __init__(
        self,
        cfg: Any,
        model: str,
        *,
        client: Any,
        stop: Any,
        job_id: str,
        plan_id: str | None,
    ) -> None:
        self.cfg = cfg
        self.model = model
        self.client = client
        self.stop = stop
        self.job_id = job_id
        self.plan_id = plan_id
        self.source = "plan_job" if plan_id else "batch_job"
        raw_max_tokens = getattr(cfg, "max_tokens", None)
        self.ceiling = max(1, int(raw_max_tokens) if raw_max_tokens is not None else 1)
        self.body_off = False
        self.schema_rejected = False
        self.adaptive_concurrency = llm_limiter.clamp(cfg.max_concurrent)
        self.calls = 0
        self.tokens_in = 0
        self.tokens_out = 0
        self.tokens_cached = 0
        self.rate_limited_events = 0

    def effective_wave_size(self) -> int:
        return max(1, min(self.adaptive_concurrency, llm_limiter.clamp(self.cfg.max_concurrent)))

    async def _raw_request(
        self,
        messages: list[dict[str, Any]],
        cap: int,
        *,
        response_format: dict[str, Any] | None,
        est_in_tokens: int,
    ) -> _CallOutcome:
        extra = None if self.body_off else yes_no_logprobs.THINKING_OFF
        dropped_thinking = False
        retries_429 = 0
        backoff = BACKOFF_BASE_S

        while True:
            if self.stop():
                raise llm_limiter.SlotSkipped()
            response = None
            sent = False
            refused = False
            try:
                async with llm_limiter.slot(
                    self.cfg.id,
                    self.cfg.max_concurrent,
                    base_url=self.cfg.base_url,
                    priority=llm_limiter.BACKGROUND,
                    stop=self.stop,
                ):
                    kwargs: dict[str, Any] = {
                        "model": self.model,
                        "messages": messages,
                        "max_tokens": cap,
                    }
                    if extra:
                        kwargs["extra_body"] = extra
                    if response_format is not None:
                        kwargs["response_format"] = response_format
                    sent = True
                    self.calls += 1
                    response = await self.client.chat.completions.create(**kwargs)
            except llm_limiter.SlotSkipped:
                raise
            except openai.APIStatusError as exc:
                status = exc.status_code
                refused = 400 <= status < 500
                detail = _extract_error_detail(exc, self.cfg.api_key)
                if status == 429:
                    self.rate_limited_events += 1
                    self.adaptive_concurrency = max(1, self.adaptive_concurrency // 2)
                    if retries_429 < MAX_429_RETRIES and not self.stop():
                        retries_429 += 1
                        wait_s = min(backoff, BACKOFF_MAX_S)
                        backoff *= 2.0
                        if wait_s > 0:
                            await asyncio.sleep(wait_s)
                        continue
                    return _CallOutcome(
                        error=f"Rate limited (HTTP 429): {detail}",
                        rate_limited=True,
                        skip_fallback=True,
                    )
                if status in (400, 422):
                    if extra is not None:
                        extra = None
                        dropped_thinking = True
                        continue
                    if response_format is not None:
                        self.schema_rejected = True
                        return _CallOutcome(rejected_schema=True, error=detail)
                    return _CallOutcome(error=f"Rejected (HTTP {status}): {detail}", payload_rejected=True)
                if status == 413:
                    return _CallOutcome(error=f"Payload too large (HTTP 413): {detail}", payload_rejected=True)
                if status in (401, 403):
                    return _CallOutcome(
                        error=f"Auth error (HTTP {status}): {detail}",
                        fatal_error=True,
                        skip_fallback=True,
                    )
                return _CallOutcome(error=f"HTTP {status}: {detail}", skip_fallback=True)
            except openai.APITimeoutError as exc:
                return _CallOutcome(
                    error=f"Timeout: {chat_runner.scrub(str(exc), self.cfg.api_key)}",
                    skip_fallback=True,
                )
            except openai.APIError as exc:
                return _CallOutcome(
                    error=f"Connection error: {chat_runner.scrub(str(exc), self.cfg.api_key)}",
                    skip_fallback=True,
                )
            finally:
                if response is not None or (self.cfg.billed and sent and not refused):
                    raw_usage = getattr(response, "usage", None) if response is not None else None
                    tin, tout = usage_tokens(raw_usage) if raw_usage is not None else (None, None)
                    tcached = cached_tokens(raw_usage) if raw_usage is not None else None
                    estimated = tin is None or tout is None
                    content_len = 0
                    if response is not None and getattr(response, "choices", None):
                        msg = getattr(response.choices[0], "message", None)
                        content_len = len(getattr(msg, "content", None) or "")
                    rec_in = tin if tin is not None else max(1, est_in_tokens)
                    rec_out = tout if tout is not None else max(1, chat_runner.estimate_tokens(content_len))
                    self.tokens_in += rec_in
                    self.tokens_out += rec_out
                    if tcached:
                        self.tokens_cached += tcached
                    try:
                        await asyncio.shield(
                            chat_runner.record_llm_usage(
                                provider_id=self.cfg.id,
                                tokens_in=rec_in,
                                tokens_out=rec_out,
                                tokens_cached=tcached,
                                estimated=estimated,
                                billed=self.cfg.billed,
                                source=self.source,
                                job_id=self.job_id,
                                plan_id=self.plan_id,
                            )
                        )
                    except Exception:  # noqa: BLE001 — never mask the call outcome
                        logger.error(
                            "Visual audit: could not record LlmUsage for provider %s",
                            self.cfg.id,
                            exc_info=True,
                        )

            if dropped_thinking:
                self.body_off = True
            choices = getattr(response, "choices", None) or []
            if not choices:
                return _CallOutcome(error="Server returned no choices.")
            ch = choices[0]
            msg = getattr(ch, "message", None)
            content = getattr(msg, "content", None) or ""
            finish_reason = getattr(ch, "finish_reason", None)
            raw_usage = getattr(response, "usage", None)
            tin, tout = usage_tokens(raw_usage)
            tcached = cached_tokens(raw_usage)
            return _CallOutcome(
                content=content,
                finish_reason=finish_reason,
                tokens_in=tin or 0,
                tokens_out=tout or 0,
                tokens_cached=tcached or 0,
            )

    async def call_and_parse(
        self,
        messages: list[dict[str, Any]],
        rubric: dict[str, Any],
        cell_keys: list[str] | None,
        *,
        cap: int,
        est_in_tokens: int,
    ) -> tuple[dict[str, Any], _CallOutcome]:
        used_cap = min(max(1, cap), self.ceiling)
        outcome = await self._raw_request(
            messages, used_cap, response_format=None, est_in_tokens=est_in_tokens
        )
        if outcome.error:
            return {"valid": False, "error": outcome.error, "cells": {}, "cell_errors": {}}, outcome

        if outcome.finish_reason == "length":
            next_cap = min(used_cap * RETRY_CAP_FACTOR, self.ceiling)
            if next_cap > used_cap:
                used_cap = next_cap
                outcome = await self._raw_request(
                    messages, used_cap, response_format=None, est_in_tokens=est_in_tokens
                )
                if outcome.error:
                    return {"valid": False, "error": outcome.error, "cells": {}, "cell_errors": {}}, outcome

        parsed = vision_batching.parse_structured_response(
            outcome.content, rubric, cell_keys, task="visual_audit"
        )
        if parsed["valid"]:
            return parsed, outcome
        if outcome.finish_reason == "length" and used_cap >= self.ceiling:
            cutoff_msg = (
                f"Reply was cut off at the provider's {self.ceiling}-token limit; "
                "raise Max tokens in Settings → LLM Providers."
            )
            outcome.error = cutoff_msg
            outcome.skip_fallback = True
            return {**parsed, "valid": False, "error": cutoff_msg}, outcome
        if self.schema_rejected:
            return parsed, outcome

        schema_fmt = vision_batching.build_json_schema(rubric, cell_keys, task="visual_audit")
        outcome2 = await self._raw_request(
            messages, used_cap, response_format=schema_fmt, est_in_tokens=est_in_tokens
        )
        if outcome2.fatal_error or (outcome2.skip_fallback and not outcome2.rejected_schema):
            return parsed, outcome2
        if outcome2.rejected_schema or outcome2.error:
            return parsed, outcome
        if outcome2.finish_reason == "length":
            next_cap = min(used_cap * RETRY_CAP_FACTOR, self.ceiling)
            if next_cap > used_cap:
                used_cap = next_cap
                outcome2 = await self._raw_request(
                    messages,
                    used_cap,
                    response_format=schema_fmt,
                    est_in_tokens=est_in_tokens,
                )
                if outcome2.fatal_error or (outcome2.skip_fallback and not outcome2.rejected_schema):
                    return parsed, outcome2
                if outcome2.error:
                    return parsed, outcome

        parsed2 = vision_batching.parse_structured_response(
            outcome2.content, rubric, cell_keys, task="visual_audit"
        )
        merged_cells = dict(parsed.get("cells") or {})
        merged_cells.update(parsed2.get("cells") or {})
        valid = ("_single" in merged_cells) if cell_keys is None else all(
            k in merged_cells for k in cell_keys
        )
        merged = {**parsed2, "cells": merged_cells, "valid": valid}
        if not valid and outcome2.finish_reason == "length" and used_cap >= self.ceiling:
            cutoff_msg = (
                f"Reply was cut off at the provider's {self.ceiling}-token limit; "
                "raise Max tokens in Settings → LLM Providers."
            )
            outcome2.error = cutoff_msg
            outcome2.skip_fallback = True
            merged["error"] = cutoff_msg
        return merged, outcome2


# ── Scope loading & estimation ─────────────────────────────────────────────────


async def _load_target_image_ids(
    db: AsyncSession,
    dataset_id: str,
    *,
    source_set_id: str | None = None,
    source_set_part: str | None = "keep",
    image_ids: Sequence[str] | None = None,
) -> list[str]:
    """Resolve ordered live `Image.id`s belonging to `dataset_id` for an audit."""
    if image_ids is not None:
        deduped = list(dict.fromkeys(i for i in image_ids if isinstance(i, str) and i))
        if not deduped:
            return []
        live: set[str] = set()
        for i in range(0, len(deduped), 500):
            chunk = deduped[i:i + 500]
            rows = (
                await db.execute(
                    select(Image.id).where(Image.dataset_id == dataset_id, Image.id.in_(chunk))
                )
            ).scalars().all()
            live.update(rows)
        return [iid for iid in deduped if iid in live]

    if source_set_id:
        img_set = await db.get(ChatImageSet, source_set_id)
        if img_set is None or img_set.dataset_id != dataset_id:
            raise VisualAuditError("Source image set not found for this dataset.", 404)
        stmt = (
            select(ChatImageSetMember.image_id)
            .join(
                Image,
                (Image.id == ChatImageSetMember.image_id) & (Image.dataset_id == dataset_id),
            )
            .where(ChatImageSetMember.set_id == source_set_id)
        )
        if source_set_part:
            stmt = stmt.where(ChatImageSetMember.part == source_set_part)
        stmt = stmt.order_by(ChatImageSetMember.rank.asc(), ChatImageSetMember.image_id.asc())
        return list((await db.execute(stmt)).scalars().all())

    raise VisualAuditError("Provide either source_set_id or image_ids for visual_audit.", 400)


async def _in_flight(db: AsyncSession, audit_run_id: str) -> str | None:
    return await db.scalar(
        select(BackgroundJob.id)
        .where(
            BackgroundJob.job_type == JOB_TYPE,
            func.json_extract(BackgroundJob.config, "$.audit_run_id") == audit_run_id,
            BackgroundJob.status.in_(_ACTIVE_JOB_STATUSES),
        )
        .limit(1)
    )


def _parse_config_image_px(cfg: dict[str, Any] | None) -> int | None:
    if not isinstance(cfg, dict):
        return None
    raw = cfg.get("image_px")
    if isinstance(raw, int) and not isinstance(raw, bool) and raw >= MIN_IMAGE_PX:
        return raw
    return None


def _parse_config_lossless_images(cfg: dict[str, Any] | None) -> bool:
    if isinstance(cfg, dict) and isinstance(cfg.get("lossless_images"), bool):
        return cfg["lossless_images"]
    return True


def _validate_image_px(image_px: int | None) -> int | None:
    if image_px is None:
        return None
    if isinstance(image_px, bool) or not isinstance(image_px, int) or image_px < MIN_IMAGE_PX:
        raise VisualAuditError(f"image_px must be an integer >= {MIN_IMAGE_PX}.", 400)
    return image_px


def resolve_audit_sizing(
    provider: OpenAIProvider | None,
    resolved_arm: str,
    image_px: int | None = None,
) -> tuple[int, int, int]:
    """Return `(single_px, cell_px, effective_px)` clamped to `provider.max_image_px`.

    `1x1` mode and `multi_part` per-cell `1x1` fallback use `single_px` (following
    `provider.max_image_px` directly unless overridden via `image_px`). `multi_part`
    retains `DEFAULT_CELL_PX` (512 px) per frame unless overridden, clamped to
    `provider.max_image_px`.
    """
    prov_max_px = max(
        1,
        int(getattr(provider, "max_image_px", None) or analyst_images.DEFAULT_IMAGE_PX),
    )
    single_px = min(image_px, prov_max_px) if image_px else prov_max_px
    cell_px = min(image_px or vision_batching.DEFAULT_CELL_PX, prov_max_px)
    effective_px = cell_px if resolved_arm == "multi_part" else single_px
    return single_px, cell_px, effective_px


async def resolve_run_sent_px(
    db: AsyncSession, run: VisualAuditRun
) -> tuple[int | None, int | None]:
    """Resolve `(image_px_override, sent_image_px)` for a `VisualAuditRun` from its
    latest `BackgroundJob` config/result, returning `None` when nothing was recorded
    (legacy runs or swept job rows) so the UI never invents a size that was not sent."""
    image_px: int | None = None
    recorded_sent: int | None = None
    if run.last_job_id:
        job = await db.get(BackgroundJob, run.last_job_id)
        if job is not None:
            image_px = _parse_config_image_px(job.config)
            if isinstance(job.result_data, dict):
                raw_sent = job.result_data.get("sent_image_px")
                if isinstance(raw_sent, int) and not isinstance(raw_sent, bool) and raw_sent > 0:
                    recorded_sent = raw_sent
    return image_px, recorded_sent


async def resolve_run_lossless_images(db: AsyncSession, run: VisualAuditRun) -> bool | None:
    """Resolve `lossless_images` for a `VisualAuditRun` from its latest `BackgroundJob`
    config/result, returning `None` when nothing was recorded (legacy runs or swept job rows)."""
    if run.last_job_id:
        job = await db.get(BackgroundJob, run.last_job_id)
        if job is not None:
            if isinstance(job.config, dict) and isinstance(job.config.get("lossless_images"), bool):
                return job.config["lossless_images"]
            if isinstance(job.result_data, dict) and isinstance(
                job.result_data.get("lossless_images"), bool
            ):
                return job.result_data["lossless_images"]
    return None


async def resolve_run_jpeg_fallback_count(db: AsyncSession, run: VisualAuditRun) -> int:
    """Return how many images fell back from lossless PNG to JPEG (q=90) in the latest job."""
    if run.last_job_id:
        job = await db.get(BackgroundJob, run.last_job_id)
        if job is not None and isinstance(job.result_data, dict):
            raw = job.result_data.get("jpeg_fallback_count")
            if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0:
                return raw
    return 0


def _estimate_tokens_for_audit(
    provider: OpenAIProvider,
    model: str,
    arm: str,
    n_images: int,
    audit_goal: str,
    *,
    image_px: int | None = None,
) -> tuple[int, int, int]:
    """Return `(estimated_batches, estimated_tokens_in, estimated_tokens_out)`."""
    if n_images <= 0:
        return 0, 0, 0
    batch_size, _, _ = vision_batching.arm_geometry(arm)
    n_batches = (n_images + batch_size - 1) // batch_size
    single_px, cell_px, _effective_px = resolve_audit_sizing(provider, arm, image_px)
    tok_single = attribute_tagger._provider_image_tokens_at(provider, model, single_px)
    tok_cell = attribute_tagger._provider_image_tokens_at(provider, model, cell_px)
    rubric = {"audit_goal": audit_goal}
    sys_p, usr_p = vision_batching.build_prompt(
        rubric,
        None if (arm == "1x1" or n_images == 1) else vision_batching.grid_cell_labels(1, min(batch_size, n_images)),
        task="visual_audit",
        arm="1x1" if (arm == "1x1" or n_images == 1) else arm,
    )
    prompt_toks = chat_runner.estimate_tokens(len(sys_p) + len(usr_p))
    if arm == "multi_part":
        single_imgs = 1 if (n_images % batch_size == 1) else 0
        multi_imgs = n_images - single_imgs
        img_toks = multi_imgs * tok_cell + single_imgs * tok_single
    else:
        img_toks = n_images * tok_single
    est_in = n_batches * prompt_toks + img_toks
    est_out = n_images * PER_ITEM_OUT_TOKENS
    return n_batches, est_in, est_out


async def estimate_audit_run(
    db: AsyncSession,
    dataset_id: str,
    *,
    provider_id: str,
    model: str,
    audit_goal: str,
    source_set_id: str | None = None,
    source_set_part: str | None = "keep",
    image_ids: Sequence[str] | None = None,
    batch_mode: str = "auto",
    image_px: int | None = None,
    max_tokens_budget: int | None = None,
) -> dict[str, Any]:
    clean_image_px = _validate_image_px(image_px)
    if await db.get(Dataset, dataset_id) is None:
        raise VisualAuditError("Dataset not found.", 404)
    prov = await _check_eligible(db, provider_id, model)
    clean_model = (model or "").strip()
    arm = resolve_audit_batch_mode(batch_mode, prov, clean_model)
    _single_px, _cell_px, effective_px = resolve_audit_sizing(prov, arm, clean_image_px)
    ids = await _load_target_image_ids(
        db,
        dataset_id,
        source_set_id=source_set_id,
        source_set_part=source_set_part,
        image_ids=image_ids,
    )
    est_batches, est_in, est_out = _estimate_tokens_for_audit(
        prov, clean_model, arm, len(ids), audit_goal, image_px=clean_image_px
    )
    est_total = est_in + est_out
    billed = provider_is_billed(prov)
    thresholds = await get_thresholds(db)
    daily_budget = int(thresholds.analyst_daily_budget_tokens)
    daily_used = await chat_runner.billed_used(db) if billed else 0
    return {
        "resolved_batch_mode": arm,
        "image_px": clean_image_px,
        "effective_image_px": effective_px,
        "images_to_audit": len(ids),
        "estimated_batches": est_batches,
        "estimated_tokens_in": est_in,
        "estimated_tokens_out": est_out,
        "estimated_total_tokens": est_total,
        "billed": billed,
        "daily_used": daily_used,
        "daily_budget": daily_budget,
        "daily_remaining": max(0, daily_budget - daily_used) if billed else None,
        "exceeds_daily_budget": bool(billed and (daily_used + est_total > daily_budget)),
        "max_tokens_budget": max_tokens_budget,
        "exceeds_run_budget": bool(max_tokens_budget is not None and est_total > max_tokens_budget),
    }


# ── Start / resume / settle / reconcile ────────────────────────────────────────


async def start_run(
    db: AsyncSession,
    dataset_id: str,
    *,
    provider_id: str,
    model: str,
    audit_goal: str,
    source_set_id: str | None = None,
    source_set_part: str | None = "keep",
    image_ids: Sequence[str] | None = None,
    batch_mode: str = "auto",
    image_px: int | None = None,
    lossless_images: bool = True,
    max_tokens_budget: int | None = None,
    plan_id: str | None = None,
    label: str | None = None,
    label_prefix: str = "",
    extra_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    clean_image_px = _validate_image_px(image_px)
    if max_tokens_budget is not None and max_tokens_budget < 1:
        raise VisualAuditError("max_tokens_budget must be at least 1.", 400)
    if source_set_id and image_ids is not None:
        raise VisualAuditError("Provide either source_set_id or image_ids, not both.", 400)
    if await db.get(Dataset, dataset_id) is None:
        raise VisualAuditError("Dataset not found.", 404)
    prov = await _check_eligible(db, provider_id, model)
    clean_model = (model or "").strip()
    arm = resolve_audit_batch_mode(batch_mode, prov, clean_model)
    stored_batch_mode = "auto" if (batch_mode or "auto").strip() == "auto" and model_probes.needs_vision(prov, clean_model, include_stale_px=False) else arm
    ids = await _load_target_image_ids(
        db,
        dataset_id,
        source_set_id=source_set_id,
        source_set_part=source_set_part,
        image_ids=image_ids,
    )
    if not ids:
        return {"run_id": None, "job_id": None, "total": 0, "message": "No images to audit."}

    run = VisualAuditRun(
        dataset_id=dataset_id,
        plan_id=plan_id,
        source_set_id=source_set_id,
        source_set_part=source_set_part if source_set_id else None,
        scope_image_ids=list(ids) if not source_set_id else None,
        provider_id=prov.id,
        model=clean_model,
        audit_goal=(audit_goal or "").strip() or vision_batching._DEFAULT_AUDIT_GOAL,
        batch_mode=stored_batch_mode,
        status="running",
        max_tokens_budget=max_tokens_budget,
        total_images=len(ids),
    )
    db.add(run)
    await db.flush()

    job_id = await _enqueue_audit_job(
        db,
        run,
        ids,
        image_px=clean_image_px,
        lossless_images=bool(lossless_images),
        label=label,
        label_prefix=label_prefix,
        extra_config=extra_config,
    )
    return {"run_id": run.id, "job_id": job_id, "total": len(ids)}


async def resume_run(
    db: AsyncSession,
    run: VisualAuditRun,
    *,
    max_tokens_budget: int | None = None,
    clear_tokens_budget: bool = False,
    batch_mode: str | None = None,
    image_px: int | None = None,
    lossless_images: bool | None = None,
    label: str | None = None,
    label_prefix: str = "",
    extra_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    clean_image_px = _validate_image_px(image_px)
    if max_tokens_budget is not None and clear_tokens_budget:
        raise VisualAuditError(
            "Provide either max_tokens_budget or clear_tokens_budget, not both.", 400
        )
    if max_tokens_budget is not None and max_tokens_budget < 1:
        raise VisualAuditError("max_tokens_budget must be at least 1.", 400)
    if run.id in _resuming_runs or await _in_flight(db, run.id):
        raise VisualAuditError("This visual audit run already has a job queued or running.", 409)
    if not run.provider_id:
        raise VisualAuditError("This visual audit run's provider was deleted.", 409)

    _resuming_runs.add(run.id)
    try:
        prov = await _check_eligible(db, run.provider_id, run.model)
        clean_model = (run.model or "").strip()
        if batch_mode is not None:
            arm = resolve_audit_batch_mode(batch_mode, prov, clean_model)
            run.batch_mode = "auto" if (batch_mode or "auto").strip() == "auto" and model_probes.needs_vision(prov, clean_model, include_stale_px=False) else arm
        if clear_tokens_budget:
            run.max_tokens_budget = None
        elif max_tokens_budget is not None:
            run.max_tokens_budget = max_tokens_budget

        # Determine remaining images: from source_set_id, persisted scope_image_ids,
        # or existing result rows as a legacy fallback.
        if run.source_set_id:
            all_ids = await _load_target_image_ids(
                db,
                run.dataset_id,
                source_set_id=run.source_set_id,
                source_set_part=run.source_set_part,
            )
        elif run.scope_image_ids:
            all_ids = await _load_target_image_ids(
                db, run.dataset_id, image_ids=run.scope_image_ids
            )
        else:
            existing_ids = list(
                (
                    await db.execute(
                        select(VisualAuditResult.image_id).where(
                            VisualAuditResult.audit_run_id == run.id
                        )
                    )
                ).scalars().all()
            )
            all_ids = await _load_target_image_ids(db, run.dataset_id, image_ids=existing_ids)

        existing = {
            r.image_id: r.status
            for r in (
                await db.execute(
                    select(VisualAuditResult).where(VisualAuditResult.audit_run_id == run.id)
                )
            ).scalars().all()
        }
        untried = [iid for iid in all_ids if iid not in existing]
        prev_failed = [iid for iid in all_ids if existing.get(iid) == "failed"]
        remaining = untried + prev_failed

        if not remaining:
            run.status = "completed"
            run.pause_reason = None
            run.error_msg = None
            run.finished_at = utcnow()
            await db.commit()
            return {"run_id": run.id, "job_id": None, "total": 0, "message": "All images already audited."}

        last_job_cfg = None
        if run.last_job_id and (clean_image_px is None or lossless_images is None):
            last_job = await db.get(BackgroundJob, run.last_job_id)
            last_job_cfg = last_job.config if last_job is not None else None
        effective_image_px = (
            clean_image_px if clean_image_px is not None else _parse_config_image_px(last_job_cfg)
        )
        effective_lossless = (
            bool(lossless_images)
            if lossless_images is not None
            else _parse_config_lossless_images(last_job_cfg)
        )

        run.status = "running"
        run.pause_reason = None
        run.error_msg = None
        run.finished_at = None
        run.total_images = len(all_ids)
        job_id = await _enqueue_audit_job(
            db,
            run,
            remaining,
            image_px=effective_image_px,
            lossless_images=effective_lossless,
            label=label,
            label_prefix=label_prefix,
            extra_config=extra_config,
        )
        return {"run_id": run.id, "job_id": job_id, "total": len(remaining)}
    finally:
        _resuming_runs.discard(run.id)


async def _enqueue_audit_job(
    db: AsyncSession,
    run: VisualAuditRun,
    image_ids: list[str],
    *,
    image_px: int | None = None,
    lossless_images: bool = True,
    label: str | None = None,
    label_prefix: str = "",
    extra_config: dict[str, Any] | None = None,
) -> str:
    clean_label = label.strip()[:200] if isinstance(label, str) and label.strip() else None
    auto_label = f"Visual audit ({run.model}) — {len(image_ids)} images"
    job_cfg: dict[str, Any] = {
        "audit_run_id": run.id,
        "batch_mode": run.batch_mode,
        "lossless_images": bool(lossless_images),
        **({"image_px": image_px} if image_px is not None else {}),
        **(extra_config or {}),
    }
    if run.plan_id and "analyst_plan_id" not in job_cfg:
        job_cfg["analyst_plan_id"] = run.plan_id
    if clean_label:
        job_cfg["custom_label"] = clean_label
    job = BackgroundJob(
        job_type=JOB_TYPE,
        label=run_job_label(label_prefix, clean_label or auto_label),
        dataset_id=run.dataset_id,
        total_items=len(image_ids),
        config=job_cfg,
    )
    db.add(job)
    await db.flush()
    run.last_job_id = job.id
    await db.commit()

    await job_queue.enqueue(
        job,
        _run_audit_job,
        audit_run_id=run.id,
        image_ids=list(image_ids),
        image_px=image_px,
        lossless_images=bool(lossless_images),
    )
    return job.id


async def settle_after_job(job_id: str, job_status: str, error: str | None = None) -> None:
    """Keep `VisualAuditRun.status` from staying stranded at `running` when its job is
    cancelled while pending or fails before `_run_audit_job` writes its final status."""
    from backend.database import AsyncSessionLocal

    async with AsyncSessionLocal() as s:
        job = await s.get(BackgroundJob, job_id)
        if job is None:
            return
        audit_run_id = (job.config or {}).get("audit_run_id")
        if not isinstance(audit_run_id, str) or not audit_run_id:
            return
        run = await s.get(VisualAuditRun, audit_run_id)
        if run is None or run.status != "running":
            return
        if run.last_job_id != job_id:
            return
        if job_status == "cancelled":
            run.status = "cancelled"
            run.pause_reason = None
            run.error_msg = None
        else:
            run.status = "paused_error"
            msg = (error or "Visual audit job stopped unexpectedly.")[:500]
            run.pause_reason = msg
            run.error_msg = msg
        await s.commit()


async def reconcile_interrupted_visual_audits(db: AsyncSession) -> int:
    """On startup (right after `mark_interrupted_jobs`), move any `VisualAuditRun` left
    `running` to `paused_error` so it can be resumed cleanly."""
    rows = list(
        (
            await db.execute(
                select(VisualAuditRun).where(VisualAuditRun.status == "running")
            )
        ).scalars().all()
    )
    if not rows:
        return 0
    msg = "Interrupted by server shutdown or restart. Resume to continue."
    for run in rows:
        run.status = "paused_error"
        run.pause_reason = msg
        run.error_msg = msg
    await db.commit()
    return len(rows)


# ── Job execution loop ─────────────────────────────────────────────────────────


def _encode_image_for_audit(path: str, max_px: int, lossless_images: bool = True) -> str:
    return vision_batching.encode_multi_part_urls(
        [path], max_px=max_px, lossless=lossless_images
    )[0]


async def _refresh_run_counts(s: AsyncSession, run: VisualAuditRun) -> None:
    rows = list(
        (
            await s.execute(
                select(VisualAuditResult).where(VisualAuditResult.audit_run_id == run.id)
            )
        ).scalars().all()
    )
    keep = drop = retag = failed = ok = 0
    for r in rows:
        if r.status == "ok":
            ok += 1
            eff = _effective_verdict(r)
            if eff == "keep":
                keep += 1
            elif eff == "drop":
                drop += 1
            elif eff == "flag_retag":
                retag += 1
        else:
            failed += 1
    run.audited_images = ok
    run.keep_count = keep
    run.drop_count = drop
    run.flag_retag_count = retag
    run.failed_images = failed


async def _run_audit_job(
    job_id: str,
    audit_run_id: str,
    image_ids: list[str],
    image_px: int | None = None,
    lossless_images: bool | None = None,
) -> None:
    from backend.database import AsyncSessionLocal
    from backend.workers.progress import broadcaster

    async def _settle_early(status: str, msg: str) -> None:
        async with AsyncSessionLocal() as s:
            r = await s.get(VisualAuditRun, audit_run_id)
            if r is not None and r.status == "running":
                r.status = status
                if msg:
                    r.error_msg = msg[:500]
                    r.pause_reason = msg[:500]
                await s.commit()

    async def _fail_early(msg: str) -> None:
        await _settle_early("failed", msg)

    async def _cancel_early() -> None:
        interrupted = job_queue.interrupted_by_stop(job_id)
        await _settle_early("paused_error" if interrupted else "cancelled", "Interrupted while checking model capabilities." if interrupted else "")

    async with AsyncSessionLocal() as s:
        run = await s.get(VisualAuditRun, audit_run_id)
        if run is None or not run.provider_id:
            await _fail_early("Provider was deleted before the audit started.")
            raise RuntimeError("The visual audit run or provider was deleted before it started.")
        init_provider_id, init_model, init_dataset_id = run.provider_id, run.model, run.dataset_id

    await model_probes.ensure_vision_run_step0(
        init_provider_id, init_model, job_id=job_id, job_type=JOB_TYPE,
        dataset_id=init_dataset_id, total=len(image_ids), broadcaster=broadcaster,
        on_fail=_fail_early, on_cancel=_cancel_early, prefix="The visual audit did not start",
    )

    async with AsyncSessionLocal() as s:
        run = await s.get(VisualAuditRun, audit_run_id)
        prov = await s.get(OpenAIProvider, init_provider_id) if run is not None else None
        if run is None or prov is None:
            msg = "The visual audit run or provider was deleted before it started."
            await _fail_early(msg)
            raise RuntimeError(msg)
        elig_err = attribute_tagger.eligibility_error(prov, run.model)
        if elig_err:
            await _fail_early(elig_err)
            raise RuntimeError(f"The visual audit did not start: {elig_err}")
        cfg = chat_runner.provider_snapshot(prov, run.model)
        resolved_arm = resolve_audit_batch_mode(run.batch_mode, prov, run.model)
        if run.batch_mode == "auto":
            run.batch_mode = resolved_arm
            await s.commit()
        dataset_id = run.dataset_id
        provider_id = run.provider_id
        model = run.model
        plan_id = run.plan_id
        audit_goal = run.audit_goal
        effective_override_px = image_px
        effective_lossless = lossless_images
        if effective_override_px is None or effective_lossless is None:
            job_row_init = await s.get(BackgroundJob, job_id)
            init_cfg = job_row_init.config if job_row_init is not None else None
            if effective_override_px is None:
                effective_override_px = _parse_config_image_px(init_cfg)
            if effective_lossless is None:
                effective_lossless = _parse_config_lossless_images(init_cfg)
        effective_lossless = bool(effective_lossless)
        single_px, cell_px, sent_px = resolve_audit_sizing(
            prov, resolved_arm, effective_override_px
        )
        tok_cell = attribute_tagger._provider_image_tokens_at(prov, model, cell_px)
        tok_single = attribute_tagger._provider_image_tokens_at(prov, model, single_px)
        plan_has_budget = False
        if plan_id:
            plan_row = await s.get(AnalystPlan, plan_id)
            plan_has_budget = plan_row is not None and plan_row.max_tokens_budget is not None
        has_budget_cap = run.max_tokens_budget is not None or plan_has_budget or cfg.billed

    try:
        await llm_server.prepare_gpu_for_local_llm(cfg.base_url)
    except Exception as exc:
        await _fail_early(f"GPU preparation failed: {exc}")
        raise

    client = openai_compat_captioner.make_client(cfg.base_url, cfg.api_key, cfg.timeout_s)
    if client is None:
        await _fail_early("The openai package is not installed on this server.")
        raise RuntimeError("The openai package is not installed on this server.")

    try:
        await _execute_audit_waves(
            job_id=job_id,
            audit_run_id=audit_run_id,
            image_ids=image_ids,
            cfg=cfg,
            client=client,
            resolved_arm=resolved_arm,
            dataset_id=dataset_id,
            provider_id=provider_id,
            model=model,
            plan_id=plan_id,
            audit_goal=audit_goal,
            cell_px=cell_px,
            single_px=single_px,
            sent_px=sent_px,
            lossless_images=effective_lossless,
            tok_cell=tok_cell,
            tok_single=tok_single,
            has_budget_cap=has_budget_cap,
            broadcaster=broadcaster,
        )
    finally:
        try:
            await client.close()
        except Exception:  # noqa: BLE001
            logger.debug("Visual audit: error closing AsyncOpenAI client", exc_info=True)


async def _execute_audit_waves(
    *,
    job_id: str,
    audit_run_id: str,
    image_ids: list[str],
    cfg: Any,
    client: Any,
    resolved_arm: str,
    dataset_id: str,
    provider_id: str,
    model: str,
    plan_id: str | None,
    audit_goal: str,
    cell_px: int,
    single_px: int,
    sent_px: int,
    lossless_images: bool = True,
    tok_cell: int,
    tok_single: int,
    has_budget_cap: bool,
    broadcaster: Any,
) -> None:
    from backend.database import AsyncSessionLocal

    batch_size, _, _ = vision_batching.arm_geometry(resolved_arm)
    batches = [image_ids[i:i + batch_size] for i in range(0, len(image_ids), batch_size)]

    halt_reason: str | None = None
    paused_reason: str | None = None  # "budget" | "error"
    stop = lambda: job_queue.cancel_requested(job_id) or halt_reason is not None or paused_reason is not None  # noqa: E731
    caller = _AuditCaller(cfg, model, client=client, stop=stop, job_id=job_id, plan_id=plan_id)

    rubric = {"audit_goal": audit_goal}
    total = len(image_ids)
    done_count = 0
    audited_this_job = 0
    failed_this_job = 0
    skipped_this_job = 0
    fallback_this_job = 0
    jpeg_fallback_this_job = 0
    consecutive_errors = 0
    failed_details: list[dict[str, str]] = []
    ds_root = Path(settings.datasets_dir)
    flushed_in = 0
    flushed_out = 0
    flushed_cached = 0
    flushed_skipped = 0
    flushed_fallback = 0

    def _result_payload(run_live: VisualAuditRun) -> dict[str, Any]:
        return {
            "audit_run_id": audit_run_id,
            "run_status": run_live.status,
            "resolved_batch_mode": resolved_arm,
            "sent_image_px": sent_px,
            "lossless_images": lossless_images,
            "audited": audited_this_job,
            "keep_count": run_live.keep_count,
            "drop_count": run_live.drop_count,
            "flag_retag_count": run_live.flag_retag_count,
            "failed_count": failed_this_job,
            "skipped": skipped_this_job,
            "fallback_cells": fallback_this_job,
            "jpeg_fallback_count": jpeg_fallback_this_job,
            "calls": caller.calls,
            "rate_limited": caller.rate_limited_events,
            "tokens_in": caller.tokens_in,
            "tokens_out": caller.tokens_out,
            "tokens_cached": caller.tokens_cached,
            "paused_reason": run_live.pause_reason,
            "failed": failed_details[:20],
        }

    def _flush_deltas(run_live: VisualAuditRun) -> None:
        nonlocal flushed_in, flushed_out, flushed_cached, flushed_skipped, flushed_fallback
        run_live.tokens_in = (run_live.tokens_in or 0) + (caller.tokens_in - flushed_in)
        run_live.tokens_out = (run_live.tokens_out or 0) + (caller.tokens_out - flushed_out)
        run_live.tokens_cached = (run_live.tokens_cached or 0) + (
            caller.tokens_cached - flushed_cached
        )
        run_live.skipped_images = (run_live.skipped_images or 0) + (
            skipped_this_job - flushed_skipped
        )
        run_live.fallback_cells = (run_live.fallback_cells or 0) + (
            fallback_this_job - flushed_fallback
        )
        flushed_in = caller.tokens_in
        flushed_out = caller.tokens_out
        flushed_cached = caller.tokens_cached
        flushed_skipped = skipped_this_job
        flushed_fallback = fallback_this_job

    async def _check_wave_gates() -> tuple[str | None, str | None]:
        """Return `(paused_kind, message)` if budget/eligibility blocks the next wave."""
        async with AsyncSessionLocal() as s:
            prov_live = await s.get(OpenAIProvider, provider_id)
            if prov_live is None:
                return "error", "Provider was deleted mid-audit."
            err = attribute_tagger.eligibility_error(prov_live, model)
            if err:
                return "error", err
            run_live = await s.get(VisualAuditRun, audit_run_id)
            if run_live is None:
                return "error", "Visual audit run was deleted."
            run_tokens_used = (run_live.tokens_in or 0) + (run_live.tokens_out or 0)
            if run_live.max_tokens_budget is not None and run_tokens_used >= run_live.max_tokens_budget:
                return (
                    "budget",
                    f"Visual audit token cap reached ({run_tokens_used:,} / {run_live.max_tokens_budget:,} tokens).",
                )
            if plan_id:
                plan_live = await s.get(AnalystPlan, plan_id)
                if plan_live is not None and plan_live.max_tokens_budget is not None:
                    plan_used = await chat_runner.billed_used_for_plan(
                        s, plan_id, include_free=not cfg.billed
                    )
                    if plan_used >= plan_live.max_tokens_budget:
                        return (
                            "budget",
                            f"Plan token cap reached ({plan_used:,} / {plan_live.max_tokens_budget:,} tokens).",
                        )
            if cfg.billed:
                thresholds = await get_thresholds(s)
                daily_used = await chat_runner.billed_used(s)
                if daily_used >= thresholds.analyst_daily_budget_tokens:
                    return (
                        "budget",
                        f"Daily billed token budget reached ({daily_used:,} / {thresholds.analyst_daily_budget_tokens:,}).",
                    )
        return None, None

    async def _process_batch(batch_ids: list[str]) -> dict[str, Any]:
        # Re-read live image paths & skip images already deleted or already audited ok.
        async with AsyncSessionLocal() as s:
            imgs = {
                img.id: img
                for img in (
                    await s.execute(
                        select(Image).where(Image.dataset_id == dataset_id, Image.id.in_(batch_ids))
                    )
                ).scalars().all()
            }
            done_ok = {
                r.image_id
                for r in (
                    await s.execute(
                        select(VisualAuditResult).where(
                            VisualAuditResult.audit_run_id == audit_run_id,
                            VisualAuditResult.image_id.in_(batch_ids),
                            VisualAuditResult.status == "ok",
                        )
                    )
                ).scalars().all()
            }

        live_skipped = 0
        out_of_tree: list[str] = []
        missing_files: list[str] = []
        valid_pairs: list[tuple[str, str]] = []
        for iid in batch_ids:
            if iid in done_ok:
                live_skipped += 1
                continue
            img = imgs.get(iid)
            if img is None:
                live_skipped += 1
                continue
            safe = contained_path(img.file_path, ds_root, context="visual_audit", ident=iid)
            if safe is None:
                out_of_tree.append(iid)
                continue
            if not safe.is_file():
                missing_files.append(iid)
                continue
            valid_pairs.append((iid, str(safe)))

        resolved: dict[str, tuple[dict[str, str], bool]] = {}
        # Maps image_id -> (error_message, is_local_file_error). Local file failures
        # (out-of-tree, missing on disk, unreadable/corrupt) are recorded per item without
        # tripping the provider/model consecutive-error circuit breaker.
        item_errors: dict[str, tuple[str, bool]] = {}
        for iid in out_of_tree:
            item_errors[iid] = (OUT_OF_TREE_SEND_MSG, True)
        for iid in missing_files:
            item_errors[iid] = ("Image file is missing on disk.", True)

        fallback_count = 0
        jpeg_fallback_count = 0
        batch_fatal = False
        fatal_error: str | None = None
        cancelled = False

        if not valid_pairs:
            return {
                "live_skipped": live_skipped,
                "resolved": resolved,
                "item_errors": item_errors,
                "fallback_count": fallback_count,
                "jpeg_fallback_count": jpeg_fallback_count,
                "batch_fatal": batch_fatal,
                "fatal_error": fatal_error,
                "cancelled": cancelled,
            }

        loop = asyncio.get_running_loop()
        use_multi = resolved_arm == "multi_part" and len(valid_pairs) > 1

        if not use_multi:
            # 1x1 path
            for iid, fpath in valid_pairs:
                if stop():
                    cancelled = True
                    break
                try:
                    url = await loop.run_in_executor(
                        None, _encode_image_for_audit, fpath, single_px, lossless_images
                    )
                except Exception as exc:
                    item_errors[iid] = (f"Could not encode image: {exc}", True)
                    continue
                sys_p, usr_p = vision_batching.build_prompt(
                    rubric, None, task="visual_audit", arm="1x1"
                )
                msgs = vision_batching.build_messages([url], None, sys_p, usr_p, arm="1x1")
                cap = min(MIN_COMPLETION_CAP, caller.ceiling)
                est_in = chat_runner.estimate_tokens(len(sys_p) + len(usr_p)) + tok_single
                try:
                    parsed, outcome = await caller.call_and_parse(
                        msgs, rubric, None, cap=cap, est_in_tokens=est_in
                    )
                except llm_limiter.SlotSkipped:
                    cancelled = True
                    break
                if (
                    lossless_images
                    and outcome.payload_rejected
                    and not outcome.fatal_error
                    and not (parsed.get("valid") and "_single" in (parsed.get("cells") or {}))
                ):
                    try:
                        jpeg_url = await loop.run_in_executor(
                            None, _encode_image_for_audit, fpath, single_px, False
                        )
                        jpeg_msgs = vision_batching.build_messages(
                            [jpeg_url], None, sys_p, usr_p, arm="1x1"
                        )
                        parsed, outcome = await caller.call_and_parse(
                            jpeg_msgs, rubric, None, cap=cap, est_in_tokens=est_in
                        )
                        jpeg_fallback_count += 1
                    except llm_limiter.SlotSkipped:
                        cancelled = True
                        break
                    except Exception:
                        pass
                if outcome.fatal_error:
                    batch_fatal = True
                    fatal_error = outcome.error
                    item_errors[iid] = (outcome.error or "Auth error", False)
                    break
                if parsed.get("valid") and "_single" in (parsed.get("cells") or {}):
                    resolved[iid] = (parsed["cells"]["_single"], False)
                else:
                    err = parsed.get("error") or outcome.error or "Invalid audit JSON."
                    item_errors[iid] = (str(err)[:300], False)
        else:
            # multi_part N×1 batch + per-cell 1x1 fallback on parse/OOV/400/413/422
            labels = vision_batching.grid_cell_labels(1, len(valid_pairs))
            label_to_pair = dict(zip(labels, valid_pairs))
            urls: list[str] = []
            encode_failed = False
            try:
                urls = await loop.run_in_executor(
                    None,
                    lambda: vision_batching.encode_multi_part_urls(
                        [p for _, p in valid_pairs],
                        max_px=cell_px,
                        lossless=lossless_images,
                    ),
                )
            except Exception:
                encode_failed = True

            missing_labels: list[str] = []
            skip_fallback = False

            if encode_failed:
                missing_labels = list(labels)
            else:
                sys_p, usr_p = vision_batching.build_prompt(
                    rubric, labels, task="visual_audit", arm="multi_part"
                )
                msgs = vision_batching.build_messages(
                    urls, labels, sys_p, usr_p, arm="multi_part"
                )
                cap = min(
                    max(MIN_COMPLETION_CAP, PER_ITEM_OUT_TOKENS * len(valid_pairs) + 64),
                    caller.ceiling,
                )
                est_in = chat_runner.estimate_tokens(len(sys_p) + len(usr_p)) + tok_cell * len(valid_pairs)
                try:
                    parsed, outcome = await caller.call_and_parse(
                        msgs, rubric, labels, cap=cap, est_in_tokens=est_in
                    )
                    if (
                        lossless_images
                        and outcome.payload_rejected
                        and not outcome.fatal_error
                        and not (parsed.get("cells") or {})
                    ):
                        try:
                            jpeg_urls = await loop.run_in_executor(
                                None,
                                lambda: vision_batching.encode_multi_part_urls(
                                    [p for _, p in valid_pairs],
                                    max_px=cell_px,
                                    lossless=False,
                                ),
                            )
                            jpeg_msgs = vision_batching.build_messages(
                                jpeg_urls, labels, sys_p, usr_p, arm="multi_part"
                            )
                            parsed, outcome = await caller.call_and_parse(
                                jpeg_msgs, rubric, labels, cap=cap, est_in_tokens=est_in
                            )
                            jpeg_fallback_count += len(valid_pairs)
                        except llm_limiter.SlotSkipped:
                            raise
                        except Exception:
                            pass
                except llm_limiter.SlotSkipped:
                    cancelled = True
                    missing_labels = []
                else:
                    if outcome.fatal_error:
                        batch_fatal = True
                        fatal_error = outcome.error
                        for iid, _ in valid_pairs:
                            item_errors[iid] = (outcome.error or "Auth error", False)
                        missing_labels = []
                    else:
                        cells = parsed.get("cells") or {}
                        for lbl in labels:
                            iid, _ = label_to_pair[lbl]
                            if lbl in cells:
                                resolved[iid] = (cells[lbl], False)
                            else:
                                missing_labels.append(lbl)
                        skip_fallback = bool(outcome.skip_fallback)
                        if skip_fallback and missing_labels:
                            err = outcome.error or parsed.get("error") or "Server error"
                            for lbl in missing_labels:
                                iid, _ = label_to_pair[lbl]
                                item_errors[iid] = (str(err)[:300], False)
                            missing_labels = []

            for lbl in missing_labels:
                if stop():
                    cancelled = True
                    break
                iid, fpath = label_to_pair[lbl]
                try:
                    url = await loop.run_in_executor(
                        None, _encode_image_for_audit, fpath, single_px, lossless_images
                    )
                except Exception as exc:
                    item_errors[iid] = (f"Could not encode image: {exc}", True)
                    continue
                sys_p, usr_p = vision_batching.build_prompt(
                    rubric, None, task="visual_audit", arm="1x1"
                )
                msgs = vision_batching.build_messages([url], None, sys_p, usr_p, arm="1x1")
                fb_cap = min(MIN_COMPLETION_CAP, caller.ceiling)
                est_in = chat_runner.estimate_tokens(len(sys_p) + len(usr_p)) + tok_single
                try:
                    parsed1, outcome1 = await caller.call_and_parse(
                        msgs, rubric, None, cap=fb_cap, est_in_tokens=est_in
                    )
                except llm_limiter.SlotSkipped:
                    cancelled = True
                    break
                if (
                    lossless_images
                    and outcome1.payload_rejected
                    and not outcome1.fatal_error
                    and not (parsed1.get("valid") and "_single" in (parsed1.get("cells") or {}))
                ):
                    try:
                        jpeg_url = await loop.run_in_executor(
                            None, _encode_image_for_audit, fpath, single_px, False
                        )
                        jpeg_msgs = vision_batching.build_messages(
                            [jpeg_url], None, sys_p, usr_p, arm="1x1"
                        )
                        parsed1, outcome1 = await caller.call_and_parse(
                            jpeg_msgs, rubric, None, cap=fb_cap, est_in_tokens=est_in
                        )
                        jpeg_fallback_count += 1
                    except llm_limiter.SlotSkipped:
                        cancelled = True
                        break
                    except Exception:
                        pass
                if outcome1.fatal_error:
                    batch_fatal = True
                    fatal_error = outcome1.error
                    item_errors[iid] = (outcome1.error or "Auth error", False)
                    break
                if parsed1.get("valid") and "_single" in (parsed1.get("cells") or {}):
                    resolved[iid] = (parsed1["cells"]["_single"], True)
                    fallback_count += 1
                else:
                    err1 = parsed1.get("error") or outcome1.error or "Fallback audit failed."
                    item_errors[iid] = (str(err1)[:300], False)

        return {
            "live_skipped": live_skipped,
            "resolved": resolved,
            "item_errors": item_errors,
            "fallback_count": fallback_count,
            "jpeg_fallback_count": jpeg_fallback_count,
            "batch_fatal": batch_fatal,
            "fatal_error": fatal_error,
            "cancelled": cancelled,
        }

    batch_idx = 0
    try:
        while batch_idx < len(batches):
            job_queue.raise_if_cancelled(job_id)
            gate_kind, gate_msg = await _check_wave_gates()
            if gate_kind is not None:
                paused_reason = gate_kind
                halt_reason = gate_msg
                break

            wave_size = 1 if has_budget_cap else caller.effective_wave_size()
            wave = batches[batch_idx:batch_idx + wave_size]
            batch_idx += len(wave)

            wave_results = await asyncio.gather(
                *[_process_batch(b) for b in wave],
                return_exceptions=True,
            )

            now = utcnow()
            wave_skipped_cancel = False
            wave_hard_cancel: asyncio.CancelledError | None = None
            async with AsyncSessionLocal() as s:
                run_live = await s.get(VisualAuditRun, audit_run_id)
                for b_ids, res in zip(wave, wave_results):
                    if isinstance(res, llm_limiter.SlotSkipped):
                        wave_skipped_cancel = True
                        continue
                    if isinstance(res, asyncio.CancelledError):
                        wave_hard_cancel = res
                        continue
                    if isinstance(res, Exception):
                        consecutive_errors += 1
                        err_txt = str(res)[:300]
                        for iid in b_ids:
                            existing_row = await s.get(VisualAuditResult, (audit_run_id, iid))
                            if existing_row is None:
                                s.add(VisualAuditResult(
                                    audit_run_id=audit_run_id,
                                    image_id=iid,
                                    status="failed",
                                    error=err_txt,
                                    updated_at=now,
                                ))
                            elif existing_row.status != "ok":
                                existing_row.status = "failed"
                                existing_row.error = err_txt
                                existing_row.updated_at = now
                            failed_this_job += 1
                            done_count += 1
                            if len(failed_details) < 50:
                                failed_details.append({"image_id": iid, "error": err_txt})
                        continue

                    if res.get("cancelled"):
                        wave_skipped_cancel = True

                    skipped_this_job += res["live_skipped"]
                    done_count += res["live_skipped"]
                    fallback_this_job += res["fallback_count"]
                    jpeg_fallback_this_job += res.get("jpeg_fallback_count", 0)

                    for iid, (cell_data, used_fb) in res["resolved"].items():
                        verdict = cell_data["verdict"]
                        reason = (cell_data.get("reason") or "")[:300]
                        existing_row = await s.get(VisualAuditResult, (audit_run_id, iid))
                        if existing_row is None:
                            s.add(VisualAuditResult(
                                audit_run_id=audit_run_id,
                                image_id=iid,
                                status="ok",
                                verdict=verdict,
                                reason=reason,
                                used_fallback=used_fb,
                                error=None,
                                updated_at=now,
                            ))
                        else:
                            existing_row.status = "ok"
                            existing_row.verdict = verdict
                            existing_row.reason = reason
                            existing_row.used_fallback = used_fb
                            existing_row.error = None
                            existing_row.updated_at = now
                        audited_this_job += 1
                        done_count += 1

                    for iid, (err_txt, _is_local) in res["item_errors"].items():
                        existing_row = await s.get(VisualAuditResult, (audit_run_id, iid))
                        if existing_row is None:
                            s.add(VisualAuditResult(
                                audit_run_id=audit_run_id,
                                image_id=iid,
                                status="failed",
                                error=err_txt[:300],
                                updated_at=now,
                            ))
                        elif existing_row.status != "ok":
                            existing_row.status = "failed"
                            existing_row.error = err_txt[:300]
                            existing_row.updated_at = now
                        failed_this_job += 1
                        done_count += 1
                        if len(failed_details) < 50:
                            failed_details.append({"image_id": iid, "error": err_txt[:300]})

                    # Count consecutive_errors per batch (not per item), matching attribute_tagger,
                    # and ignore local file errors (missing, out-of-tree, corrupt) so unreadable
                    # files cannot trip the provider/model circuit breaker.
                    has_model_error = any(
                        not is_local for _, is_local in res["item_errors"].values()
                    )
                    if res["resolved"]:
                        consecutive_errors = 0
                    elif has_model_error:
                        consecutive_errors += 1

                    if res["batch_fatal"]:
                        paused_reason = "error"
                        halt_reason = res["fatal_error"] or "Fatal provider auth error."

                if run_live is not None:
                    _flush_deltas(run_live)
                    await _refresh_run_counts(s, run_live)
                job_row = await s.get(BackgroundJob, job_id)
                if job_row is not None:
                    job_row.done_items = min(done_count, total)
                await s.commit()

            await broadcaster.emit(job_id, {
                "type": "progress",
                "job_id": job_id,
                "job_type": JOB_TYPE,
                "dataset_id": dataset_id,
                "status": "running",
                "done": min(done_count, total),
                "total": total,
                "percent": round(100.0 * min(done_count, total) / max(total, 1), 1),
                "message": f"Audited {audited_this_job}/{total} images ({failed_this_job} failed)",
            })

            if wave_hard_cancel is not None:
                raise wave_hard_cancel
            if wave_skipped_cancel:
                job_queue.raise_if_cancelled(job_id)
            if paused_reason is not None:
                break
            if consecutive_errors >= MAX_CONSECUTIVE_ERRORS:
                paused_reason = "error"
                halt_reason = (
                    f"Paused after {consecutive_errors} consecutive batch errors"
                    + (f": {failed_details[-1]['error']}" if failed_details else ".")
                )
                break
    except asyncio.CancelledError:
        async with AsyncSessionLocal() as s:
            run_live = await s.get(VisualAuditRun, audit_run_id)
            if run_live is not None:
                _flush_deltas(run_live)
                if run_live.status == "running":
                    if job_queue.interrupted_by_stop(job_id):
                        run_live.status = "paused_error"
                        msg = "Interrupted by server shutdown or restart. Resume to continue."
                        run_live.pause_reason = msg
                        run_live.error_msg = msg
                    else:
                        run_live.status = "cancelled"
                        run_live.pause_reason = None
                        run_live.error_msg = None
                await _refresh_run_counts(s, run_live)
                job_row = await s.get(BackgroundJob, job_id)
                if job_row is not None:
                    job_row.done_items = min(done_count, total)
                    job_row.result_data = _result_payload(run_live)
                await s.commit()
        raise

    # Finalize run status & job result_data.
    final_status = "paused_error"
    final_err: str | None = halt_reason or "Visual audit run was deleted mid-job."
    async with AsyncSessionLocal() as s:
        run_live = await s.get(VisualAuditRun, audit_run_id)
        if run_live is not None:
            _flush_deltas(run_live)
            await _refresh_run_counts(s, run_live)
            if paused_reason == "budget":
                run_live.status = "paused_budget"
                run_live.pause_reason = (halt_reason or "Token budget reached.")[:500]
                run_live.error_msg = None
            elif paused_reason == "error" or (
                run_live.audited_images == 0 and failed_this_job > 0
            ):
                run_live.status = "paused_error"
                msg = (
                    halt_reason
                    or (failed_details[0]["error"] if failed_details else "All audit calls failed.")
                )[:500]
                run_live.pause_reason = msg
                run_live.error_msg = msg
            else:
                run_live.status = "completed"
                run_live.pause_reason = None
                run_live.error_msg = None
                run_live.finished_at = utcnow()

            job_row = await s.get(BackgroundJob, job_id)
            if job_row is not None:
                job_row.done_items = min(done_count, total)
                job_row.result_data = _result_payload(run_live)
            await s.commit()
            final_status = run_live.status
            final_err = run_live.error_msg

    # PM-023: never report a green completed job when the audit stopped with an error
    # (fatal auth, provider/run deleted, consecutive errors, or 100% failures).
    if final_status == "paused_error":
        raise RuntimeError(final_err or "Visual audit paused due to an error.")


# ── Query, override & compact wakeup summary helpers ───────────────────────────


async def get_audit_run(
    db: AsyncSession, dataset_id: str, audit_run_id: str
) -> VisualAuditRun:
    run = await db.get(VisualAuditRun, audit_run_id)
    if run is None or run.dataset_id != dataset_id:
        raise VisualAuditError("Visual audit run not found.", 404)
    return run


async def list_audit_results(
    db: AsyncSession,
    dataset_id: str,
    audit_run_id: str,
    *,
    verdict: str | None = None,
) -> list[dict[str, Any]]:
    await get_audit_run(db, dataset_id, audit_run_id)
    rows = list(
        (
            await db.execute(
                select(VisualAuditResult)
                .where(VisualAuditResult.audit_run_id == audit_run_id)
                .order_by(VisualAuditResult.image_id.asc())
            )
        ).scalars().all()
    )
    out: list[dict[str, Any]] = []
    for r in rows:
        eff = _effective_verdict(r)
        if verdict is not None and eff != verdict:
            continue
        out.append({
            "image_id": r.image_id,
            "status": r.status,
            "verdict": r.verdict,
            "human_override": r.human_override,
            "effective_verdict": eff,
            "reason": r.reason,
            "used_fallback": bool(r.used_fallback),
            "error": r.error,
        })
    return out


async def override_audit_verdict(
    db: AsyncSession,
    dataset_id: str,
    audit_run_id: str,
    *,
    image_id: str,
    verdict: str | None,
) -> VisualAuditRun:
    if verdict is not None and verdict not in VISUAL_AUDIT_VERDICTS:
        raise VisualAuditError(
            f"verdict must be one of {VISUAL_AUDIT_VERDICTS} or null.", 400
        )
    run0 = await get_audit_run(db, dataset_id, audit_run_id)
    plan_id = run0.plan_id
    from backend.services import analyst_plan_service

    async def _apply(run: VisualAuditRun) -> VisualAuditRun:
        locked, lock_reason = await analyst_plan_service.is_audit_overrides_locked(db, run)
        if locked:
            raise VisualAuditError(lock_reason or "Visual audit overrides are locked.", 409)
        row = await db.get(VisualAuditResult, (audit_run_id, image_id))
        if row is None:
            raise VisualAuditError("Audit result for this image was not found.", 404)
        if row.status != "ok":
            raise VisualAuditError(
                "Cannot override a failed audit result; resume the audit to retry it first.", 409
            )
        row.human_override = verdict
        row.updated_at = utcnow()
        await _refresh_run_counts(db, run)
        await analyst_plan_service.sync_audit_step_result(db, audit_run_id)
        await db.commit()
        await db.refresh(run)
        return run

    if plan_id:
        async with analyst_plan_service._plan_lock(plan_id):
            # Close the pre-lock read transaction so the locked check opens a fresh WAL snapshot.
            await db.rollback()
            run = await get_audit_run(db, dataset_id, audit_run_id)
            return await _apply(run)
    return await _apply(run0)


async def dropped_image_ids(db: AsyncSession, audit_run_id: str) -> list[str]:
    """Return image IDs whose effective verdict (`human_override or verdict`) is `"drop"`."""
    rows = list(
        (
            await db.execute(
                select(VisualAuditResult)
                .where(
                    VisualAuditResult.audit_run_id == audit_run_id,
                    VisualAuditResult.status == "ok",
                )
                .order_by(VisualAuditResult.image_id.asc())
            )
        ).scalars().all()
    )
    return [r.image_id for r in rows if _effective_verdict(r) == "drop"]


async def audit_summary_dict(
    db: AsyncSession, audit_run_id: str, *, max_reasons: int = 4
) -> dict[str, Any]:
    """Compact summary dict (`<= 1.5 KB` JSON) suitable for plan step results and wakeups."""
    run = await db.get(VisualAuditRun, audit_run_id)
    if run is None:
        return {}
    rows = list(
        (
            await db.execute(
                select(VisualAuditResult)
                .where(
                    VisualAuditResult.audit_run_id == audit_run_id,
                    VisualAuditResult.status == "ok",
                )
                .order_by(VisualAuditResult.image_id.asc())
            )
        ).scalars().all()
    )
    dropped_samples: list[dict[str, str]] = []
    retag_samples: list[dict[str, str]] = []
    for r in rows:
        eff = _effective_verdict(r)
        if eff == "drop" and len(dropped_samples) < max_reasons:
            dropped_samples.append(
                {"image_id": r.image_id, "reason": (r.reason or "")[:_SUMMARY_REASON_CHARS]}
            )
        elif eff == "flag_retag" and len(retag_samples) < max_reasons:
            retag_samples.append(
                {"image_id": r.image_id, "reason": (r.reason or "")[:_SUMMARY_REASON_CHARS]}
            )
    summary: dict[str, Any] = {
        "audit_run_id": run.id,
        "status": run.status,
        "total_images": run.total_images,
        "audited_images": run.audited_images,
        "keep_count": run.keep_count,
        "drop_count": run.drop_count,
        "flag_retag_count": run.flag_retag_count,
        "failed_images": run.failed_images,
        "tokens_used": (run.tokens_in or 0) + (run.tokens_out or 0),
        "dropped_samples": dropped_samples,
        "retag_samples": retag_samples,
    }
    while len(json.dumps(summary).encode("utf-8")) > MAX_SUMMARY_BYTES and (
        dropped_samples or retag_samples
    ):
        if len(retag_samples) >= len(dropped_samples):
            retag_samples.pop()
        else:
            dropped_samples.pop()
    return summary
