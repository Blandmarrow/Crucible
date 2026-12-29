import asyncio
import contextlib
import logging
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, field_validator
from sqlalchemy import func, select, update as sa_update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.config import settings
from backend.database import get_db
from backend.ml import ollama_captioner, yes_no_logprobs
from backend.ml.model_manager import model_manager
from backend.ml.openai_compat_captioner import CaptionResult
from backend.models import BackgroundJob, Dataset, Image
from backend.models.openai_provider import OpenAIProvider
from backend.services import llm_limiter
from backend.services.caption_check import check_options, preview_caption_check, start_caption_check
from backend.services.image_scope import flag_exclusions
from backend.schemas.caption_check import (
    CaptionCheckPreviewOut,
    CaptionCheckRequest,
    CaptionCheckScope,
    CheckOptionsOut,
)
from backend.schemas.openai_provider import (
    MAX_CONCURRENT_REQUESTS,
    provider_is_billed,
    provider_sends_images,
)
from backend.utils import (
    ALLOWED_FLAG_KEYS,
    OUT_OF_TREE_MSG,
    InOrderCalls,
    chunked,
    contained_path,
    normalize_subfolder,
    subsume_tags,
)
from backend.workers.job_queue import job_queue, run_job_config, run_job_label

router = APIRouter(prefix="/captioning", tags=["captioning"])
logger = logging.getLogger(__name__)

# Cap on how many per-file error details a caption job's result_data retains
# (failed_count keeps the full tally). Twin of the constant in
# backend/services/dataset_service.py — a cap, not shared logic, so it is
# restated rather than imported across modules.
_MAX_FAILED_DETAILS = 50

try:
    from openai import APITimeoutError
except ImportError:  # pragma: no cover - `openai` is not in requirements-ci.txt
    # A stand-in so the narrow `except` branches below stay well-formed on an
    # install without the SDK. Nothing raises it, so they simply never match.
    class APITimeoutError(Exception):  # type: ignore[no-redef]
        pass


_SEND_IMAGES_OFF_MSG = (
    "This provider is not set to receive images. Turn on Send images for it in "
    "Settings \u2192 LLM Providers."
)


class _BudgetReached(Exception):
    """Sentinel raised inside `_call` when the daily billed token budget is exhausted."""


def _openai_provider_id(model: str) -> str | None:
    if not model.startswith("openai_compat:"):
        return None
    parts = model.split(":", 2)
    return parts[1] if len(parts) > 1 and parts[1] else None


async def _daily_budget_exceeded_msg(session: AsyncSession) -> str | None:
    from backend.services import chat_runner
    from backend.services.threshold_service import get_thresholds

    thresholds = await get_thresholds(session)
    daily_budget = int(thresholds.analyst_daily_budget_tokens)
    daily_used = await chat_runner.billed_used(session)
    if daily_used >= daily_budget:
        return (
            f"Daily billed token budget reached ({daily_used:,} / {daily_budget:,} tokens). "
            "Raise the daily budget in Settings \u2192 Analyst or try again tomorrow."
        )
    return None


async def _preflight_openai_providers(db: AsyncSession, models: list[str]) -> None:
    """Refuse start when an existing OpenAI-compat provider has Send images off,
    or when a billed OpenAI-compat provider is already at/over the daily token budget."""
    seen: set[str] = set()
    has_billed = False
    for model in models:
        pid = _openai_provider_id(model)
        if not pid or pid in seen:
            continue
        seen.add(pid)
        provider = await db.get(OpenAIProvider, pid)
        if provider is None:
            continue
        if not provider_sends_images(provider):
            raise HTTPException(status_code=409, detail=_SEND_IMAGES_OFF_MSG)
        if provider_is_billed(provider):
            has_billed = True

    if has_billed:
        budget_msg = await _daily_budget_exceeded_msg(db)
        if budget_msg is not None:
            raise HTTPException(status_code=409, detail=budget_msg)


def _failure_headline(
    timed_out: int,
    timeout_provider: object,
    empty: int = 0,
    stripped: int = 0,
    empty_provider: object | None = None,
    *,
    rate_limited: int = 0,
    rate_limit_provider: object | None = None,
    budget_message: str | None = None,
) -> str | None:
    """One sentence per diagnosis naming *why* images failed, for the badge and Logs row.

    None when every tally is zero, so the caller's badge keeps its existing generic
    wording — only a failure we can name is worth stating. The three tallies are
    independent: a run can time some images out, get nothing back for others and
    post-process a third group down to nothing.

    The two provider arguments are **separate on purpose**: a pipeline can time out
    on one step's provider and come back empty on another's, and only the step that
    actually produced each kind can say whether a remote provider was involved. A
    single-model run passes the same object for both. `empty_provider` defaults to
    None — i.e. *no* Max-tokens advice — so a caller that forgets it understates the
    diagnosis rather than inventing a setting the run does not have.
    """
    parts: list[str] = []
    if timed_out:
        parts.append(
            f"{timed_out} image(s) timed out: provider "
            f"'{getattr(timeout_provider, 'name', '?')}' did not respond within "
            f"{getattr(timeout_provider, 'timeout_s', '?')}s. "
            "Raise Timeout in Settings \u2192 LLM Providers."
        )
    if rate_limited:
        parts.append(
            f"{rate_limited} image(s) were refused by provider "
            f"'{getattr(rate_limit_provider, 'name', '?')}' for too many requests (HTTP 429). "
            "Lower Max concurrent requests in Settings \u2192 LLM Providers, or run again later."
        )
    if empty:
        sentence = (
            f"{empty} image(s) returned no caption text."
        )
        if empty_provider is not None:
            # Only a remote provider has a Max tokens setting; the advice is
            # meaningless for a local Florence-2/WD14 run.
            sentence += " Raise Max tokens in Settings \u2192 LLM Providers."
        parts.append(sentence)
    if stripped:
        parts.append(
            f"{stripped} image(s) had their entire caption removed by post-processing. "
            "Try turning off Strip thinking blocks or Strip refusals."
        )
    if budget_message:
        parts.append(budget_message)
    return " ".join(parts) if parts else None


# ── Requests in flight (M10 T2) ───────────────────────────────────────────────
# Both caption loops send a remote captioner up to `bound` requests at once and
# finish each image serially, in input order (`utils.InOrderCalls`). See
# docs/dev/captioning/jobs.md § Requests in flight.


# Added to Ollama's timeout error detail when requests run several at once.
_OLLAMA_QUEUED_HINT = (
    " (with Max concurrent requests above 1, a request Ollama queued may have timed out:"
    " lower it in Settings → LLM Providers)"
)


def _is_rate_limited(exc: BaseException) -> bool:
    """An HTTP 429, read by status code as `prompt_generator._status` does, so a
    stand-in exception in a test (no `openai` in CI) is read the same way."""
    if getattr(exc, "status_code", None) == 429:
        return True
    resp = getattr(exc, "response", None)
    return getattr(resp, "status_code", None) == 429


def _clamp_bound(n: object) -> int:
    """A stored concurrency setting as a usable bound: 1 to MAX_CONCURRENT_REQUESTS."""
    try:
        value = int(n or 1)
    except (TypeError, ValueError):
        value = 1
    return max(1, min(MAX_CONCURRENT_REQUESTS, value))


async def _ollama_settings() -> tuple[int, int, int]:
    """App-wide Ollama settings `(max_concurrent, image_max_px, timeout_s)`, read once
    per job or pipeline step with `.env`/default fallbacks."""
    from backend.database import AsyncSessionLocal
    from backend.services.threshold_service import (
        get_thresholds,
        resolve_ollama_image_max_px,
        resolve_ollama_timeout_s,
    )

    async with AsyncSessionLocal() as s:
        row = await get_thresholds(s)
        return (
            row.ollama_max_concurrent,
            resolve_ollama_image_max_px(row),
            resolve_ollama_timeout_s(row),
        )


async def _open_remote_client(
    stack: contextlib.AsyncExitStack,
    *,
    is_ollama: bool,
    provider: object | None,
    ollama_timeout_s: float | None = None,
) -> object | None:
    """The one client a job (or pipeline step) sends every request on, closed by
    `stack` after the requests have settled. None for a local backend, and for an
    install without the `openai` package, where `caption_image` returns "" as before.
    """
    if is_ollama:
        client = ollama_captioner.make_client(
            ollama_captioner.CAPTION_TIMEOUT_S if ollama_timeout_s is None else ollama_timeout_s
        )
        stack.push_async_callback(client.aclose)
        return client
    if provider is not None:
        from backend.ml import openai_compat_captioner

        client = openai_compat_captioner.make_client(
            provider.base_url, provider.api_key, provider.timeout_s
        )
        if client is not None:
            stack.push_async_callback(client.close)
        return client
    return None


async def _record_calls_started(job_id: str, started: int) -> None:
    """Count every request the job sent when it ends early (decision 16).

    `done_items` normally moves one finished image at a time, in input order. When a
    save fails the job or a hard cancel stops it, the requests still in flight were
    sent, and may be billed, without reaching that write. This raises the count to
    every request started, so an automated run's paid-call cap (`run_service._spent`)
    never under-counts what this job did. It only ever raises the count, and a
    failure here is logged rather than hiding the error that ended the job.
    """
    try:
        from backend.database import AsyncSessionLocal

        async with AsyncSessionLocal() as s:
            await s.execute(
                sa_update(BackgroundJob)
                .where(BackgroundJob.id == job_id, BackgroundJob.done_items < started)
                .values(done_items=started)
            )
            await s.commit()
    except Exception:
        logger.error("Could not record %d caption requests for job %s", started, job_id, exc_info=True)


_REFUSAL_RE = re.compile(
    r"(I(?:'m| am) (?:sorry|unable|not able)|I cannot|As an AI|I apologize|"
    r"I can't|I won't be able to|[Ss]he (?:is|appears to be) (?:a |an )?(?:fictional|animated|2D|cartoon)|"
    r"This (?:image |photo )?(?:appears|seems) to (?:be depicting|depict)|"
    r"(?:The person|They) (?:appears|seems) to be (?:a |an )?(?:fictional|animated|2D|cartoon|real|identifiable))[^.!?]*[.!?]?",
    re.IGNORECASE,
)


def _strip_refusals(text: str) -> str:
    return _REFUSAL_RE.sub("", text).strip()


# ── Thinking-block detection & stripping ──────────────────────────────────────

# Matches a thinking preamble at the very start of the text (first line only)
_THINKING_PREAMBLE_RE = re.compile(
    r"^(?:Let me (?:think|analyze|consider|examine|look at)"
    r"|I(?:'ll| will) (?:analyze|examine|describe|look at)"
    r"|Alright[,.]?\s+(?:let(?:'s| me)|I(?:'ll| will)))",
    re.IGNORECASE,
)


def _has_thinking(text: str) -> bool:
    after = yes_no_logprobs.answer_after_thinking(text)
    if after is None or after != text.strip():
        return True
    if "\n" in text:
        preamble = text[: text.index("\n")].strip()
        if _THINKING_PREAMBLE_RE.match(preamble):
            return True
    return False


def _strip_thinking(text: str) -> str:
    after = yes_no_logprobs.answer_after_thinking(text)
    if after is None:
        return ""
    text = after
    if "\n" in text:
        preamble, _, rest = text.partition("\n")
        if rest.strip() and _THINKING_PREAMBLE_RE.match(preamble.strip()):
            text = rest.strip()
    return text


# ── Underscore normalisation (word_word → word word in prose) ─────────────────

_UNDERSCORE_RE = re.compile(r"(?<=\w)_(?=\w)")


def _has_underscores(text: str) -> bool:
    return bool(_UNDERSCORE_RE.search(text))


def _normalize_underscores(text: str) -> str:
    return _UNDERSCORE_RE.sub(" ", text)


# ── Hedging-phrase detection & stripping (phrase-level) ───────────────────────

_HEDGE_PREFIX_RE = re.compile(
    r"^(?:"
    r"It (?:appears|seems)(?: to \w+\s*)?"
    r"|It (?:looks|comes across) (?:like |as (?:if |though ))?"
    r"|This (?:appears|seems)(?: to \w+\s*)?"
    r"|This (?:looks|comes across) (?:like |as (?:if |though ))?"
    r"|The (?:image|photo|picture|photograph) (?:appears|seems|looks)(?: to \w+\s*)?"
    r"|(?:Possibly|Likely|Perhaps|Maybe|Presumably),?\s+"
    r"|I (?:believe|think|would say),?\s+"
    r"|It (?:could|might|may) be(?: that)?,?\s+"
    r"|Looking at (?:this image|the image|this),?\s+"
    r"|Upon (?:closer )?(?:inspection|examination),?\s+"
    r")",
    re.IGNORECASE,
)


def _has_hedges(text: str) -> bool:
    for sentence in re.split(r"(?<=[.!?])\s+", text):
        if _HEDGE_PREFIX_RE.match(sentence):
            return True
    return False


def _strip_hedges(text: str) -> str:
    def _process(sentence: str) -> str:
        m = _HEDGE_PREFIX_RE.match(sentence)
        if not m:
            return sentence
        remainder = sentence[m.end():].lstrip()
        if not remainder:
            return ""
        return remainder[0].upper() + remainder[1:]

    parts = re.split(r"(?<=[.!?])\s+", text)
    return " ".join(s for s in (_process(p) for p in parts) if s)


class CaptionJobRequest(BaseModel):
    dataset_id: str
    image_ids: list[str] | None = None
    subfolder: str | None = None
    # Accepted ids are exactly the prefixes `_caption_backend` recognises — see there.
    model: str
    style: str = "detailed"
    overwrite: bool = False
    custom_prompt: str = ""
    target_width: int | None = None
    target_height: int | None = None
    append_tags: bool = True
    strip_refusals: bool = True
    strip_thinking: bool = False
    strip_underscores: bool = False
    strip_hedges: bool = False
    dedupe_tags: bool = False
    save_backup: bool = False
    rename_on_caption: bool = False
    min_aesthetic_score: float | None = None
    exclude_flags: list[str] | None = None
    wd14_threshold: float = 0.35
    label: str | None = None
    delimiter_mode: Literal["overwrite", "append", "prepend"] = "overwrite"
    delimiter: str = ", "

    @field_validator("exclude_flags")
    @classmethod
    def _validate_flags(cls, v: list[str] | None) -> list[str] | None:
        if v is not None:
            invalid = [f for f in v if f not in ALLOWED_FLAG_KEYS]
            if invalid:
                raise ValueError(f"Unknown flag keys: {invalid}")
        return v

    @field_validator("model")
    @classmethod
    def _validate_model(cls, v: str) -> str:
        if _caption_backend(v) is None:
            raise ValueError(f"'{v}' is not a captioning model")
        return v


_TAG_STYLES = frozenset({"tags", "booru", "danbooru", "e621", "rule34", "booru_like"})

PREVIOUS_CAPTION = "{previous_caption}"


def _resolve_prompt(template: str, previous: str) -> str:
    """Fill `{previous_caption}` in a custom prompt with the image's caption.

    The one rule both `/run` and every `/pipeline` step use: the placeholder becomes
    the caption the image held when the job (or step) took its snapshot, and `""`
    for an uncaptioned image. Only the prompt-taking backends (JoyCaption, Ollama,
    OpenAI-compatible) receive the result; the others ignore custom prompts.
    """
    return template.replace(PREVIOUS_CAPTION, previous)


def _backup_sidecar(image_path: str) -> None:
    """Copy an image's caption sidecar to `.txt.bak` before it is overwritten.

    Sync, so the caller can run it in one executor hop — the captioning loop is
    GPU-dominated, so a hop per image costs nothing next to the inference it sits
    between, and keeps two blocking file operations off the event loop.
    """
    txt_path = Path(image_path).with_suffix(".txt")
    if txt_path.exists():
        bak_path = txt_path.with_suffix(".txt.bak")
        bak_path.write_text(txt_path.read_text(encoding="utf-8"), encoding="utf-8")


def _model_short_label(model: str) -> str:
    if model.startswith("florence2"):
        variant = model.removeprefix("florence2_")
        return f"Florence-2 ({variant})"
    if model == "paligemma2":
        return "PaliGemma-2"
    if model.startswith("joycaption_"):
        variant = model.removeprefix("joycaption_")
        return f"JoyCaption ({variant})"
    if model.startswith("ollama:"):
        return f"Ollama ({model.removeprefix('ollama:')})"
    if model.startswith("openai_compat:"):
        parts = model.split(":", 2)
        model_name = parts[2] if len(parts) > 2 and parts[2] else "default"
        return f"OpenAI-compat ({model_name})"
    if model.startswith("wd14:"):
        return f"WD14 ({model.removeprefix('wd14:')})"
    return model


def _caption_backend(model: str) -> str | None:
    """The dispatch chain's single source of truth: which branch runs for this id.

    Returns the branch name, or None if no branch would run. The per-image loops in
    `/run` and `/pipeline` are if/elif chains on these same prefixes with `caption = ""`
    as the starting value, so an id matching nothing here falls through every branch,
    fails the `if caption:` save and finishes the job green having written nothing.
    The validators below reject that at the door; keep this in step with the chains.
    """
    if model.startswith("florence2"):
        return "florence2"
    if model == "paligemma2":
        return "paligemma2"
    if model.startswith("joycaption_"):
        return "joycaption_"
    if model.startswith("ollama:"):
        return "ollama:"
    if model.startswith("openai_compat:"):
        return "openai_compat:"
    if model.startswith("wd14:"):
        return "wd14:"
    return None


@router.get("/models")
async def list_models(db: AsyncSession = Depends(get_db)):
    from backend.ml import wd14_tagger
    from backend.schemas.openai_provider import OpenAIProviderOut
    # Only captioners: the registry also holds scorers, embedders and detectors, and
    # selecting one here used to produce a green job that wrote nothing. Filtering on
    # the registry's own `kind` rather than an id allowlist keeps this from becoming a
    # second list of model ids that drifts from the registry.
    static = [m for m in model_manager.list_models() if m["kind"] == "caption"]
    ollama_models = await ollama_captioner.list_vision_models()
    wd14_models = wd14_tagger.list_wd14_models()
    result = await db.execute(select(OpenAIProvider).order_by(OpenAIProvider.created_at))
    provider_rows = result.scalars().all()
    openai_compat_models = [OpenAIProviderOut.from_orm_row(r) for r in provider_rows]
    return {
        "local_models": static,
        "ollama_models": ollama_models,
        "wd14_models": wd14_models,
        "openai_compat_models": [m.model_dump() for m in openai_compat_models],
    }


@router.post("/run")
async def run_captioning(body: CaptionJobRequest, db: AsyncSession = Depends(get_db)):
    return await start_caption_job(db, body)


@router.post("/check")
async def run_caption_check(body: CaptionCheckRequest, db: AsyncSession = Depends(get_db)):
    """Ask a vision model whether each caption describes its image (M12 phase 5b). The job
    lives in services/caption_check.py."""
    return await start_caption_check(db, body)


@router.post("/check/preview", response_model=CaptionCheckPreviewOut)
async def caption_check_preview(body: CaptionCheckScope, db: AsyncSession = Depends(get_db)):
    """What a scope holds, and what each start mode would ask (`preview_caption_check`)."""
    return await preview_caption_check(db, body)


@router.get("/check/options", response_model=CheckOptionsOut)
async def caption_check_options(db: AsyncSession = Depends(get_db)):
    """The providers a caption check may send images to, with their models' logprobs
    verdicts and warnings: the Captioning page's Check captions panel."""
    return await check_options(db)


def _caption_scope_stmt(
    *columns,
    dataset_id: str,
    image_ids: list[str] | None,
    subfolder: str | None,
    min_aesthetic_score: float | None,
    exclude_flags: list[str] | None,
    only_empty: bool,
):
    """The one scope query `/run`, `/pipeline` and `/preview` share, so a preview's count is
    what a start queues. The id filter itself is applied per chunk by the caller
    (`_caption_id_chunks`). **Falsy `image_ids` (`None` or `[]`) means the whole dataset**;
    `subfolder` applies only then; `only_empty` keeps images with no caption."""
    query = select(*columns).where(Image.dataset_id == dataset_id)
    if not image_ids and subfolder is not None:
        query = query.where(Image.subfolder == normalize_subfolder(subfolder))
    if only_empty:
        query = query.where(Image.caption_text == "")
    if min_aesthetic_score is not None:
        query = query.where(Image.aesthetic_score >= min_aesthetic_score)
    for clause in flag_exclusions(exclude_flags):
        query = query.where(clause)
    return query


def _caption_id_chunks(image_ids: list[str] | None) -> list[list[str] | None]:
    """`[None]` (no id filter) for falsy ids, else the ids in chunks: a run can pass up to
    100k, past SQLite's bind-parameter limit."""
    if not image_ids:
        return [None]
    return list(chunked(list(dict.fromkeys(image_ids))))


class CaptionPreviewRequest(BaseModel):
    """`POST /captioning/preview`: a caption job's scope, as `/run` (or `/pipeline`, with
    step 1's `delimiter_mode`) reads it. `[]` for `image_ids` widens to the dataset, as there."""

    dataset_id: str
    image_ids: list[str] | None = None
    subfolder: str | None = None
    min_aesthetic_score: float | None = None
    exclude_flags: list[str] | None = None
    overwrite: bool = False
    delimiter_mode: Literal["overwrite", "append", "prepend"] = "overwrite"

    @field_validator("exclude_flags")
    @classmethod
    def _validate_flags(cls, v: list[str] | None) -> list[str] | None:
        if v is not None:
            invalid = [f for f in v if f not in ALLOWED_FLAG_KEYS]
            if invalid:
                raise ValueError(f"Unknown flag keys: {invalid}")
        return v


class CaptionPreviewOut(BaseModel):
    images: int  # the scope, whatever its captions
    uncaptioned: int  # of those, the ones with no caption
    queued: int  # what a start with the same fields would queue


@router.post("/preview", response_model=CaptionPreviewOut)
async def caption_preview(body: CaptionPreviewRequest, db: AsyncSession = Depends(get_db)):
    """Counts for a caption job's scope, through the builder a start uses (SQL `count`)."""
    if await db.get(Dataset, body.dataset_id) is None:
        raise HTTPException(status_code=404, detail="Dataset not found")
    out = {"images": 0, "uncaptioned": 0}
    for key, only_empty in (("images", False), ("uncaptioned", True)):
        query = _caption_scope_stmt(
            func.count(Image.id),
            dataset_id=body.dataset_id,
            image_ids=body.image_ids,
            subfolder=body.subfolder,
            min_aesthetic_score=body.min_aesthetic_score,
            exclude_flags=body.exclude_flags,
            only_empty=only_empty,
        )
        for chunk in _caption_id_chunks(body.image_ids):
            out[key] += (await db.execute(query if chunk is None else query.where(Image.id.in_(chunk)))).scalar_one()
    only_empty = not body.overwrite and body.delimiter_mode == "overwrite"
    return CaptionPreviewOut(**out, queued=out["uncaptioned"] if only_empty else out["images"])


async def start_caption_job(
    db: AsyncSession,
    body: CaptionJobRequest,
    *,
    run_id: str | None = None,
    run_stage: str | None = None,
    label_prefix: str = "",
    extra_config: dict | None = None,
) -> dict:
    """Queue a caption job; the `/run` route, an automated run and the analyst's
    `caption_uncaptioned` and `recaption` actions (`extra_config={"analyst_action_id": ...}`)
    all start here.

    Answers `{"job_id": None, ...}` when nothing is in scope. **`image_ids: []` widens
    to the whole dataset** (`if body.image_ids:`), so a caller from code must not pass
    an empty list — the automated run skips the stage instead.
    """
    await _preflight_openai_providers(db, [body.model])

    query = _caption_scope_stmt(
        Image.id, Image.file_path, Image.filename, Image.subfolder, Image.caption_text,
        dataset_id=body.dataset_id,
        image_ids=body.image_ids,
        subfolder=body.subfolder,
        min_aesthetic_score=body.min_aesthetic_score,
        exclude_flags=body.exclude_flags,
        only_empty=not body.overwrite and body.delimiter_mode == "overwrite",
    )
    rows = []
    for chunk in _caption_id_chunks(body.image_ids):
        rows.extend((await db.execute(query if chunk is None else query.where(Image.id.in_(chunk)))).all())

    if not rows:
        return {"job_id": None, "message": "No images to caption"}

    auto_label = f"{_model_short_label(body.model)} — {len(rows)} image{'s' if len(rows) != 1 else ''}"
    job = BackgroundJob(
        job_type="caption",
        label=run_job_label(label_prefix, body.label or auto_label),
        dataset_id=body.dataset_id,
        total_items=len(rows),
        config=run_job_config({**body.model_dump(), **(extra_config or {})}, run_id, run_stage),
    )
    db.add(job)
    await db.commit()

    image_data = [(r.id, r.file_path, r.filename, r.subfolder or "", r.caption_text or "") for r in rows]

    async def _run_body(job_id: str, held: contextlib.ExitStack) -> None:
        """The caption job. `held` owns the model lease (see `_run`)."""
        import time
        from backend.database import AsyncSessionLocal
        from backend.services.caption_service import set_caption
        from backend.workers.progress import broadcaster
        try:
            from backend.ml.device import memory_reserved_mb as _vram_mb
        except Exception:
            _vram_mb = lambda: 0

        is_ollama = body.model.startswith("ollama:")
        is_florence = body.model.startswith("florence2")
        is_paligemma = body.model == "paligemma2"
        is_joycaption = body.model.startswith("joycaption_")
        is_openai_compat = body.model.startswith("openai_compat:")
        is_wd14 = body.model.startswith("wd14:")

        # Load model upfront
        florence_entry = None
        paligemma_entry = None
        joycaption_entry = None
        ollama_model_name = None
        openai_provider = None
        openai_model_name = None
        wd14_variant = None
        model_label = body.model

        _loop = asyncio.get_running_loop()

        if is_florence:
            variant = "promptgen" if "promptgen" in body.model else "large"
            florence_entry = await model_manager.load_florence2(
                variant, job_id=job_id, loop=_loop, dataset_id=body.dataset_id
            )
            # No await between the load and the lease: an unload landing there
            # would release the weights the loop is about to read (GPT-032).
            held.enter_context(model_manager.lease(florence_entry))
            model_label = f"Florence-2 ({variant})"
        elif is_paligemma:
            paligemma_entry = await model_manager.load_paligemma2(
                job_id=job_id, loop=_loop, dataset_id=body.dataset_id
            )
            held.enter_context(model_manager.lease(paligemma_entry))
            model_label = "PaliGemma-2"
        elif is_joycaption:
            jc_variant = body.model.removeprefix("joycaption_")
            joycaption_entry = await model_manager.load_joycaption(
                variant=jc_variant, job_id=job_id, loop=_loop, dataset_id=body.dataset_id
            )
            held.enter_context(model_manager.lease(joycaption_entry))
            model_label = f"JoyCaption ({jc_variant})"
        elif is_ollama:
            ollama_model_name = body.model.removeprefix("ollama:")
            model_label = f"Ollama ({ollama_model_name})"
        elif is_openai_compat:
            # Format: openai_compat:{provider_id}:{model_name}
            parts = body.model.split(":", 2)
            provider_id = parts[1] if len(parts) > 1 else ""
            openai_model_name = parts[2] if len(parts) > 2 else ""
            async with AsyncSessionLocal() as _ps:
                openai_provider = await _ps.get(OpenAIProvider, provider_id)
            if openai_provider is None:
                raise RuntimeError(f"OpenAI-compat provider '{provider_id}' not found")
            if not provider_sends_images(openai_provider):
                raise RuntimeError(f"Captioning did not start: {_SEND_IMAGES_OFF_MSG}")
            if not openai_model_name:
                openai_model_name = openai_provider.default_model
            model_label = f"{openai_provider.name} ({openai_model_name})"
        elif is_wd14:
            from backend.ml import wd14_tagger
            wd14_variant = body.model.removeprefix("wd14:")
            await _loop.run_in_executor(
                None, wd14_tagger.ensure_loaded, wd14_variant, job_id, _loop, body.dataset_id
            )
            model_label = f"WD14 ({wd14_variant})"

        total = len(image_data)
        start_time = time.monotonic()
        failed_image_ids: list[str] = []
        # Per-file diagnoses for the durable job row (capped) and the tallies the
        # headline is built from. See the result_data write at the tail.
        failed_details: list[dict] = []
        timed_out = 0
        rate_limited = 0
        empty_count = 0
        stripped_count = 0
        truncated_count = 0

        def _record_empty(img_id: str, file_path: str, reason: str, *, stripped: bool = False) -> None:
            """Count an image that finished with no caption text as a named failure.

            An empty caption used to fall through `if caption:` with no exception:
            no tally, no log, no sidecar, job green. Routing it here puts it on the
            same failed_image_ids → caption_summary → result_data path as a timeout,
            so the user gets a count and a reason. See the matching closure in
            /pipeline's loop.
            """
            nonlocal empty_count, stripped_count
            if stripped:
                stripped_count += 1
            else:
                empty_count += 1
            logger.warning("Caption empty for %s: %s", file_path, reason)
            failed_image_ids.append(img_id)
            if len(failed_details) < _MAX_FAILED_DETAILS:
                failed_details.append({"file": Path(file_path).name, "error": reason})

        if is_wd14:
            _empty_reason = "no tags above the confidence threshold"
        elif is_ollama:
            _empty_reason = "the Ollama request returned no caption text"
        else:
            _empty_reason = "provider returned an empty caption"

        # Cache VRAM reading every 10 images to avoid per-image GPU calls
        cached_vram_mb = 0

        _rename_db_names: set[str] = set()
        _occupied_thumb_stems: set[str] = set()
        _planned_thumb_stems: set[str] = set()
        if body.rename_on_caption:
            from backend.utils import rename_with_sidecar, slugify_filename, thumbnail_path_for, unique_filename_with_thumb
            async with AsyncSessionLocal() as _ns:
                _r = await _ns.execute(select(Image.filename).where(Image.dataset_id == body.dataset_id))
                _rename_db_names = {r[0] for r in _r.all()}
            if image_data:
                _thumb_dir = Path(image_data[0][1]).parent.parent / "thumbnails"
                if _thumb_dir.exists():
                    _occupied_thumb_stems = {p.stem for p in _thumb_dir.glob("*.webp")}

        # The requests run up to `bound` at once (M10 T2); everything after each
        # one, from the done_items write to the progress event, stays serial and
        # in input order on the one session. See docs/dev/captioning/jobs.md
        # § Requests in flight.
        ollama_max_px: int | None = None
        ollama_timeout_s: int | None = None
        ollama_timeout_info: object | None = None
        if is_openai_compat:
            from backend.services import llm_server

            await llm_server.prepare_gpu_for_local_llm(openai_provider.base_url)
            bound = _clamp_bound(openai_provider.max_concurrent)
        elif is_ollama:
            from backend.config import settings as _app_settings
            from backend.services import llm_server

            await llm_server.prepare_gpu_for_local_llm(_app_settings.ollama_base_url)
            ollama_max_concurrent, ollama_max_px, ollama_timeout_s = await _ollama_settings()
            bound = _clamp_bound(ollama_max_concurrent)
            ollama_timeout_info = SimpleNamespace(name="Ollama", timeout_s=ollama_timeout_s)
        else:
            bound = 1

        timeout_provider_info = ollama_timeout_info if is_ollama else openai_provider
        openai_billed = bool(is_openai_compat and provider_is_billed(openai_provider))
        budget_halt: str | None = None
        if openai_billed:
            async with AsyncSessionLocal() as _bs:
                budget_halt = await _daily_budget_exceeded_msg(_bs)

        async with contextlib.AsyncExitStack() as clients:
            remote = await _open_remote_client(
                clients,
                is_ollama=is_ollama,
                provider=openai_provider,
                ollama_timeout_s=ollama_timeout_s,
            )

            async def _call(item):
                nonlocal budget_halt
                img_id, file_path, img_filename, img_subfolder, existing_caption = item
                safe = contained_path(file_path, settings.datasets_dir, context="captioning", ident=img_id)
                if safe is None:
                    raise PermissionError(OUT_OF_TREE_MSG)
                safe_path = str(safe)
                # The caption as the job's start query read it — see `_resolve_prompt`.
                resolved_prompt = _resolve_prompt(body.custom_prompt, existing_caption)
                if is_florence:
                    from backend.ml.florence_captioner import caption_image as _fi
                    return await _fi(safe_path, florence_entry, body.style,
                                        body.target_width, body.target_height)
                elif is_paligemma:
                    from backend.ml.paligemma_captioner import caption_image as _pi
                    return await _pi(safe_path, paligemma_entry, body.style,
                                        body.target_width, body.target_height)
                elif is_joycaption:
                    from backend.ml.joycaption_captioner import caption_image as _ji
                    return await _ji(safe_path, joycaption_entry, body.style,
                                        custom_prompt=resolved_prompt,
                                        target_w=body.target_width, target_h=body.target_height)
                elif is_ollama:
                    return await ollama_captioner.caption_image(
                        safe_path, ollama_model_name, body.style, resolved_prompt,
                        body.target_width, body.target_height,
                        client=remote,
                        max_px=ollama_max_px,
                        timeout_s=ollama_timeout_s,
                    )
                elif is_openai_compat:
                    from backend.ml.openai_compat_captioner import caption_image as _oi
                    if openai_billed:
                        if budget_halt is not None:
                            raise _BudgetReached(budget_halt)
                        async with AsyncSessionLocal() as _bs:
                            b_msg = await _daily_budget_exceeded_msg(_bs)
                        if b_msg is not None:
                            budget_halt = b_msg
                            raise _BudgetReached(b_msg)
                    # The provider's slots are shared with other jobs and chats
                    # (services/llm_limiter.py); `bound` above stays this job's window.
                    async with llm_limiter.slot(
                        openai_provider.id, openai_provider.max_concurrent,
                        base_url=openai_provider.base_url,
                        priority=llm_limiter.BACKGROUND,
                        stop=lambda: job_queue.cancel_requested(job_id) or budget_halt is not None,
                    ):
                        return await _oi(
                            safe_path,
                            base_url=openai_provider.base_url,
                            api_key=openai_provider.api_key,
                            model_name=openai_model_name,
                            style=body.style,
                            custom_prompt=resolved_prompt,
                            max_px=openai_provider.max_image_px,
                            max_tokens=openai_provider.max_tokens,
                            timeout_s=openai_provider.timeout_s,
                            target_w=body.target_width,
                            target_h=body.target_height,
                            client=remote,
                            provider_id=openai_provider.id,
                            billed=openai_billed,
                            record_usage=True,
                            usage_source="batch_job",
                            job_id=job_id,
                        )
                elif is_wd14:
                    from backend.ml import wd14_tagger
                    return await asyncio.get_running_loop().run_in_executor(
                        None, wd14_tagger.tag_image_sync, safe_path, wd14_variant, body.wd14_threshold
                    )
                else:
                    # Unreachable: the model validator rejects anything _caption_backend
                    # does not know. Here so a *future* prefix mistake surfaces as a
                    # per-image failure with a traceback rather than a green empty job.
                    raise RuntimeError(f"No captioning backend for model '{body.model}'")

            # The captions as they are now, not as the request read them: the queue runs
            # one job at a time, so a job queued behind another caption job (a dataset-wide
            # run, then a Fix on one of its images) would otherwise refine and merge text
            # that job has since replaced, and overwrite its output. Re-read only when the
            # caption is used — the `{previous_caption}` placeholder or an append/prepend
            # merge — the same condition as `/pipeline`'s per-step `prev_captions` load.
            items = image_data
            if PREVIOUS_CAPTION in body.custom_prompt or body.delimiter_mode != "overwrite":
                current: dict[str, str] = {}
                async with AsyncSessionLocal() as _cs:
                    for chunk in chunked([r[0] for r in image_data]):
                        current.update({
                            row.id: (row.caption_text or "")
                            for row in await _cs.execute(
                                select(Image.id, Image.caption_text).where(Image.id.in_(chunk))
                            )
                        })
                items = [(*r[:4], current.get(r[0], r[4])) for r in image_data]

            # Stop sends no new request; the ones in flight are still saved and
            # counted below, and the job ends cancelled after the loop (or stops
            # cleanly if halted by the daily billed token budget).
            calls = InOrderCalls(
                items, _call, bound,
                stop=lambda: job_queue.cancel_requested(job_id) or budget_halt is not None,
            )
            # A request dropped at the provider's slot. Kept beside `calls.stopped`, which
            # is False when every call had already started: with only this the job knows
            # it did not finish its list, as `caption_check` notes with the same flag.
            stop_skipped = False
            calls_done = 0
            try:
                async with AsyncSessionLocal() as session, calls:
                    async for i, item, call_result, call_exc in calls:
                        # A request still waiting for the provider's slot when Stop came was never
                        # sent (llm_limiter.SlotSkipped): nothing to save or count as a failure.
                        if isinstance(call_exc, (llm_limiter.SlotSkipped, _BudgetReached)):
                            if isinstance(call_exc, llm_limiter.SlotSkipped):
                                stop_skipped = True
                            continue
                        img_id, file_path, img_filename, img_subfolder, existing_caption = item
                        caption = ""
                        caption_truncated = False
                        # Set by both except branches so an already-counted exception is
                        # not counted a second time as an empty caption below.
                        errored = False
                        try:
                            if call_exc is not None:
                                raise call_exc
                            if isinstance(call_result, CaptionResult):
                                caption = call_result.text
                                caption_truncated = call_result.truncated
                            else:
                                caption = call_result
                        except (APITimeoutError, httpx.TimeoutException) as exc:
                            # Ahead of the broad handler because this is the one failure with
                            # an obvious user-side fix, and a bare traceback for it is what
                            # made the original report read as "nothing happened". The image
                            # still fails — only the diagnosis changes.
                            logger.error(
                                "Caption timed out for %s: provider '%s' did not respond within its "
                                "configured %ss timeout. Raise Timeout in Settings \u2192 LLM Providers.",
                                file_path, getattr(timeout_provider_info, "name", "?"),
                                getattr(timeout_provider_info, "timeout_s", "?"),
                            )
                            timed_out += 1
                            errored = True
                            failed_image_ids.append(img_id)
                            if len(failed_details) < _MAX_FAILED_DETAILS:
                                err_msg = str(exc) or type(exc).__name__
                                if is_ollama and bound > 1:
                                    err_msg += _OLLAMA_QUEUED_HINT
                                failed_details.append({"file": Path(file_path).name, "error": err_msg})
                        except Exception as exc:
                            logger.error("Caption failed for %s", file_path, exc_info=True)
                            errored = True
                            if _is_rate_limited(exc):
                                rate_limited += 1
                            failed_image_ids.append(img_id)
                            if len(failed_details) < _MAX_FAILED_DETAILS:
                                failed_details.append({"file": Path(file_path).name, "error": str(exc) or type(exc).__name__})

                        # The durable count of calls made, written as soon as this one is over
                        # and whatever it returned: an automated run's paid-call cap sums it
                        # (`run_service._spent`), and a failed call was still billed. Before the
                        # save, so a save that fails the job keeps the call; committed here, so a
                        # cancel, a failure or a restart keeps every call before it. It equals
                        # the `done` the progress event below carries (PM-008: one unit).
                        calls_done += 1
                        await session.execute(
                            sa_update(BackgroundJob).where(BackgroundJob.id == job_id).values(done_items=calls_done)
                        )
                        await session.commit()

                        # Reason A — nothing came back at all, without an exception to explain it.
                        if not caption and not errored:
                            _record_empty(img_id, file_path, _empty_reason)

                        # Save immediately if a caption was produced
                        if caption:
                            if body.strip_refusals:
                                caption = _strip_refusals(caption)
                            if caption:
                                # Artifact detection always runs; stripping is optional per checkbox.
                                is_prose_style = body.style not in _TAG_STYLES and not is_wd14
                                artifact_detected = caption_truncated

                                if _has_thinking(caption):
                                    artifact_detected = True
                                    if body.strip_thinking:
                                        caption = _strip_thinking(caption)

                                if caption and body.strip_underscores and is_prose_style:
                                    caption = _normalize_underscores(caption)

                                if caption and _has_hedges(caption):
                                    artifact_detected = True
                                    if body.strip_hedges:
                                        caption = _strip_hedges(caption)

                                tags_merged = False
                                if body.style in _TAG_STYLES or is_wd14:
                                    new_tags = [t.strip() for t in caption.split(",") if t.strip()]
                                    if body.dedupe_tags:
                                        new_tags = subsume_tags(new_tags)
                                    if new_tags and body.append_tags and existing_caption and body.delimiter_mode != "overwrite":
                                        existing_tags = [t.strip() for t in existing_caption.split(",") if t.strip()]
                                        if body.delimiter_mode == "append":
                                            seen = set(existing_tags)
                                            merged = list(existing_tags)
                                            for t in new_tags:
                                                if t not in seen:
                                                    seen.add(t)
                                                    merged.append(t)
                                            new_tags = merged
                                        else:
                                            seen = set(new_tags)
                                            merged = list(new_tags)
                                            for t in existing_tags:
                                                if t not in seen:
                                                    seen.add(t)
                                                    merged.append(t)
                                            new_tags = merged
                                        tags_merged = True
                                    caption = ", ".join(new_tags)

                                # Reason C — post-processing (thinking/refusal/hedge stripping,
                                # tag dedupe) removed every word. Guarded here rather than at the
                                # save because the delimiter merge below would otherwise write
                                # "existing, " and set_caption would blank a good caption and its
                                # .txt sidecar; skipping the write leaves both untouched.
                                if not caption:
                                    _record_empty(
                                        img_id, file_path,
                                        "post-processing removed the entire caption",
                                        stripped=True,
                                    )
                                else:
                                    if caption_truncated:
                                        truncated_count += 1
                                    if not tags_merged:
                                        if body.delimiter_mode == "append" and existing_caption:
                                            caption = existing_caption + body.delimiter + caption
                                        elif body.delimiter_mode == "prepend" and existing_caption:
                                            caption = caption + body.delimiter + existing_caption

                                    if body.save_backup:
                                        await asyncio.get_running_loop().run_in_executor(
                                            None, _backup_sidecar, file_path
                                        )

                                    await set_caption(session, img_id, caption, body.style, body.model,
                                                      has_ai_artifacts=artifact_detected)

                                    if body.rename_on_caption:
                                        try:
                                            new_stem = slugify_filename(img_subfolder.replace("/", "_")) if img_subfolder else "image"
                                            old_path = Path(file_path)
                                            suf = old_path.suffix.lower()
                                            _rename_db_names.discard(img_filename)
                                            new_filename = unique_filename_with_thumb(
                                                old_path.parent, new_stem, suf,
                                                _rename_db_names, _occupied_thumb_stems, _planned_thumb_stems,
                                            )
                                            new_path = old_path.parent / new_filename
                                            old_thumb = Path(thumbnail_path_for(str(old_path)))
                                            new_thumb = Path(thumbnail_path_for(str(new_path)))
                                            db_values: dict = dict(filename=new_filename, file_path=str(new_path))
                                            if new_path != old_path:
                                                db_values["is_auto_named"] = True
                                                db_values["thumbnail_path"] = str(new_thumb)
                                            # UPDATE staged *before* the rename: renamed
                                            # first, a failing UPDATE left the image at its
                                            # new name behind a row naming the old one. Now
                                            # only the commit follows the rename (PM-013).
                                            await session.execute(
                                                sa_update(Image).where(Image.id == img_id).values(**db_values)
                                            )
                                            if new_path != old_path:
                                                rename_with_sidecar(old_path, new_path)
                                            await session.commit()
                                            # Epilogue, after the commit (PM-013): a failed
                                            # thumbnail move must not roll back the row of a
                                            # file that has already been renamed.
                                            if new_path != old_path and old_thumb != new_thumb:
                                                try:
                                                    if old_thumb.exists():
                                                        old_thumb.replace(new_thumb)
                                                except OSError:
                                                    logger.warning(
                                                        "Thumbnail move failed for %s; it will be regenerated",
                                                        new_path.name, exc_info=True,
                                                    )
                                        except Exception:
                                            # The caption itself is already committed by
                                            # `set_caption`; this discards only the rename's
                                            # staged UPDATE, so the next image does not start
                                            # on a session left mid-transaction.
                                            await session.rollback()
                                            logger.error("Rename failed for %s", file_path, exc_info=True)
                            else:
                                # Reason B — the whole reply was a refusal and Strip refusals
                                # removed it, leaving nothing to save.
                                _record_empty(
                                    img_id, file_path,
                                    "the reply was entirely a refusal, removed by Strip refusals",
                                    stripped=True,
                                )

                        # Check daily billed token budget before dispatching the next image.
                        if openai_billed and budget_halt is None:
                            b_msg = await _daily_budget_exceeded_msg(session)
                            if b_msg is not None:
                                budget_halt = b_msg

                        # Refresh VRAM reading only every 10 images (GPU call is not free)
                        if i % 10 == 0:
                            cached_vram_mb = _vram_mb()

                        elapsed = time.monotonic() - start_time
                        throughput = round(calls_done / elapsed, 2) if elapsed > 0 else 0
                        filename = Path(file_path).name
                        await broadcaster.emit(job_id, {
                            "type": "progress",
                            "job_id": job_id,
                            "job_type": "caption",
                            "status": "running",
                            "done": calls_done,
                            "total": total,
                            "percent": round(calls_done / total * 100, 1),
                            "current_item": filename,
                            "image_id": img_id,
                            "message": f"{model_label}: {calls_done}/{total}",
                            "throughput_ips": throughput,
                            "vram_used_mb": cached_vram_mb,
                        })
            except BaseException:
                # A save that fails the job, or a hard cancel: the requests already
                # sent are counted, the ones in flight included (decision 16).
                await _record_calls_started(job_id, calls.started)
                raise
        if calls.stopped or stop_skipped:
            job_queue.raise_if_cancelled(job_id)

        # One model for the whole run: `timeout_provider_info` covers Ollama and
        # OpenAI-compat alike, while `openai_provider` stays None for Ollama/local
        # so Max-tokens advice is never attached to a backend without Max tokens.
        headline = _failure_headline(
            timed_out, timeout_provider_info, empty_count, stripped_count, openai_provider,
            rate_limited=rate_limited, rate_limit_provider=timeout_provider_info,
            budget_message=budget_halt,
        )

        # Emit a summary event so the frontend can surface any failures or budget stops
        if failed_image_ids or budget_halt:
            await broadcaster.emit(job_id, {
                "type": "caption_summary",
                "job_id": job_id,
                "job_type": "caption",
                "failed_count": len(failed_image_ids),
                "failed_image_ids": failed_image_ids,
                "failure_summary": headline,
            })

        from backend.services.dataset_service import refresh_stats
        async with AsyncSessionLocal() as session:
            # Durable copy of the diagnosis: the job row returns normally and so is
            # marked `completed` with error_msg unset, which is why the Logs page
            # needs result_data to show anything at all. Written before refresh_stats
            # and committed explicitly — that function committing internally is an
            # implementation detail of a different module.
            # Known gap: a *cancelled* run reaches neither tail (raise_if_cancelled
            # propagates out), so it writes no result_data and emits no summary —
            # already true of the SSE event. Surviving cancellation needs a
            # try/finally around the whole loop, a larger change than this warrants.
            # What does survive it is `done_items`, written per image in the loop.
            if failed_image_ids or truncated_count or budget_halt:
                job_row = await session.get(BackgroundJob, job_id)
                if job_row:
                    result_payload = {
                        "failed_count": len(failed_image_ids),
                        "timed_out": timed_out,
                        "rate_limited": rate_limited,
                        "empty": empty_count,
                        "stripped": stripped_count,
                        "truncated": truncated_count,
                        "failure_summary": headline,
                        "failed": failed_details,
                    }
                    if budget_halt:
                        result_payload["budget_stopped"] = True
                        result_payload["budget_message"] = budget_halt
                    job_row.result_data = result_payload
                await session.commit()
            await refresh_stats(session, body.dataset_id)

    async def _run(job_id: str) -> None:
        # The local model's lease lives for the whole body, so an unload while
        # the loop runs answers 409 instead of failing every image left
        # (GPT-032); the stack releases it however the body ends, cancel included.
        with contextlib.ExitStack() as held:
            await _run_body(job_id, held)

    await job_queue.enqueue(job, _run)
    return {"job_id": job.id, "total": len(rows)}


@router.delete("/model/{model_id}/unload", status_code=204)
async def unload_model(model_id: str):
    """Unload one caption model. A no-op (204) for a model that is not resident.

    A model a running caption or pipeline job holds a lease on answers 409 —
    `ModelInUseError`, mapped by the app-level handler in `main.py` — rather than
    being pulled out from under the job (GPT-032). Retry once the job finishes.
    """
    await model_manager.unload(model_id)


# ---------------------------------------------------------------------------
# Caption pipeline
# ---------------------------------------------------------------------------

class PipelineStep(BaseModel):
    model: str
    style: str = "detailed"
    custom_prompt: str = ""
    # No `overwrite` here: which images a pipeline takes is decided once, by
    # `CaptionPipelineRequest.overwrite`. A per-step copy existed that nothing read, and
    # the page filled it differently from /run's, so Uncaptioned only recaptioned
    # everything (PM-038). An old client that still sends it is ignored, not refused.
    append_tags: bool = False
    strip_refusals: bool = True
    strip_thinking: bool = False
    strip_underscores: bool = False
    strip_hedges: bool = False
    dedupe_tags: bool = False
    wd14_threshold: float = 0.35
    target_width: int | None = None
    target_height: int | None = None
    delimiter_mode: Literal["overwrite", "append", "prepend"] = "overwrite"
    delimiter: str = ", "

    # On the step rather than on CaptionPipelineRequest, so every step is covered for free.
    @field_validator("model")
    @classmethod
    def _validate_model(cls, v: str) -> str:
        if _caption_backend(v) is None:
            raise ValueError(f"'{v}' is not a captioning model")
        return v


class CaptionPipelineRequest(BaseModel):
    dataset_id: str
    image_ids: list[str] | None = None
    subfolder: str | None = None
    steps: list[PipelineStep]
    # /run's rule, with step 1's `delimiter_mode` standing in for the request's: False
    # with an overwriting step 1 takes only images whose caption is empty; an append or
    # prepend step 1 needs the captioned ones, so it takes every image. True by default
    # so a caller that omits it keeps the old take-everything behaviour.
    overwrite: bool = True
    save_backup: bool = False
    rename_on_caption: bool = False
    min_aesthetic_score: float | None = None
    exclude_flags: list[str] | None = None
    label: str | None = None

    @field_validator("exclude_flags")
    @classmethod
    def _validate_flags(cls, v: list[str] | None) -> list[str] | None:
        if v is not None:
            invalid = [f for f in v if f not in ALLOWED_FLAG_KEYS]
            if invalid:
                raise ValueError(f"Unknown flag keys: {invalid}")
        return v

    @field_validator("steps")
    @classmethod
    def _validate_steps(cls, v: list[PipelineStep]) -> list[PipelineStep]:
        if len(v) < 2:
            raise ValueError("Pipeline requires at least 2 steps")
        return v

    @field_validator("save_backup", "rename_on_caption")
    @classmethod
    def _not_in_a_pipeline_yet(cls, v: bool, info) -> bool:
        """Refused rather than ignored: the pipeline loop never read either flag,
        so a run that asked for a backup or a rename silently got neither. The
        page disables both boxes in pipeline mode; this answers anything else
        that still sends them (an older tab, a script). Wiring them up is parked:
        the backup goes before each image's first write, and the rename needs a
        pass after the last step, through a helper shared with /run's loop."""
        if v:
            raise ValueError(
                f"{info.field_name} is not supported for a captioning pipeline yet; "
                "use a single-model run, or leave it off"
            )
        return v


@router.post("/pipeline")
async def run_pipeline(body: CaptionPipelineRequest, db: AsyncSession = Depends(get_db)):
    await _preflight_openai_providers(db, [s.model for s in body.steps])

    # See `CaptionPipelineRequest.overwrite`; step 1's delimiter_mode is the one /run reads.
    query = _caption_scope_stmt(
        Image.id, Image.file_path, Image.filename, Image.subfolder,
        dataset_id=body.dataset_id,
        image_ids=body.image_ids,
        subfolder=body.subfolder,
        min_aesthetic_score=body.min_aesthetic_score,
        exclude_flags=body.exclude_flags,
        only_empty=not body.overwrite and body.steps[0].delimiter_mode == "overwrite",
    )
    rows = []
    for chunk in _caption_id_chunks(body.image_ids):
        rows.extend((await db.execute(query if chunk is None else query.where(Image.id.in_(chunk)))).all())

    if not rows:
        return {"job_id": None, "message": "No images to caption"}

    n_img = len(rows)
    n_steps = len(body.steps)
    auto_label = f"Pipeline ({n_steps} steps) — {n_img} image{'s' if n_img != 1 else ''}"
    job = BackgroundJob(
        job_type="caption_pipeline",
        label=body.label or auto_label,
        dataset_id=body.dataset_id,
        total_items=n_img * n_steps,
        config=body.model_dump(),
    )
    db.add(job)
    await db.commit()

    image_data = [(r.id, r.file_path, r.filename, r.subfolder or "") for r in rows]

    async def _run_pipeline_body(job_id: str, held: contextlib.ExitStack) -> None:
        """The pipeline job. Each step's lease lives on a per-step stack entered
        into `held`, so a step that raises still releases it (see
        `_run_pipeline_job`)."""
        import time
        from backend.database import AsyncSessionLocal
        from backend.services.caption_service import set_caption
        from backend.workers.progress import broadcaster
        try:
            from backend.ml.device import memory_reserved_mb as _vram_mb
        except Exception:
            _vram_mb = lambda: 0

        total_images = len(image_data)
        num_steps = len(body.steps)
        overall_done = 0
        overall_total = total_images * num_steps
        start_time = time.monotonic()
        failed_image_ids: set[str] = set()
        # See the matching accumulators in /run's loop. The ids are a set here
        # because a pipeline can fail the same image on more than one step.
        failed_details: list[dict] = []
        timed_out = 0
        empty_count = 0
        stripped_count = 0
        truncated_count = 0
        # `openai_provider` below is a *step* variable, reset to None at the top of
        # every step, so by the tail it holds the last step's — which is nobody's
        # diagnosis. These hold the first provider that actually produced each kind
        # of failure, so a `[LM Studio, WD14]` pipeline keeps the Max-tokens advice
        # its empties earned and `[WD14, LM Studio]` does not collect advice for a
        # threshold problem. Each stays None when only local backends failed that way.
        timeout_provider: object | None = None
        empty_provider: object | None = None
        rate_limited = 0
        rate_limit_provider: object | None = None
        budget_halt: str | None = None

        def _record_empty(img_id: str, file_path: str, reason: str, *, stripped: bool = False) -> None:
            """See the matching closure in /run's loop; the ids are a set here.

            Reads `is_openai_compat`/`openai_provider` off the enclosing step the same
            way the log line reads `step_idx`, so the attribution lands on the step
            that produced the empty rather than the one running at the tail.
            """
            nonlocal empty_count, stripped_count, empty_provider
            if stripped:
                stripped_count += 1
            else:
                empty_count += 1
                if is_openai_compat and empty_provider is None:
                    empty_provider = openai_provider
            logger.warning(
                "Pipeline step %d caption empty for %s: %s", step_idx + 1, file_path, reason
            )
            failed_image_ids.add(img_id)
            if len(failed_details) < _MAX_FAILED_DETAILS:
                failed_details.append({"file": Path(file_path).name, "error": reason})

        for step_idx, step in enumerate(body.steps):
            is_ollama = step.model.startswith("ollama:")
            is_florence = step.model.startswith("florence2")
            is_paligemma = step.model == "paligemma2"
            is_joycaption = step.model.startswith("joycaption_")
            is_openai_compat = step.model.startswith("openai_compat:")
            is_wd14 = step.model.startswith("wd14:")

            # See the matching reason in /run's loop.
            if is_wd14:
                _empty_reason = "no tags above the confidence threshold"
            elif is_ollama:
                _empty_reason = "the Ollama request returned no caption text"
            else:
                _empty_reason = "provider returned an empty caption"

            florence_entry = None
            paligemma_entry = None
            joycaption_entry = None
            ollama_model_name = None
            openai_provider = None
            openai_model_name = None
            wd14_variant = None
            model_label = step.model

            _step_loop = asyncio.get_running_loop()
            # This step's lease. Closed before the between-step `evict_all` so that
            # call still unloads the step's model; entered into `held` so an
            # exception anywhere in the step releases it too.
            step_held = held.enter_context(contextlib.ExitStack())

            if is_florence:
                variant = "promptgen" if "promptgen" in step.model else "large"
                florence_entry = await model_manager.load_florence2(
                    variant, job_id=job_id, loop=_step_loop, dataset_id=body.dataset_id
                )
                # No await between the load and the lease — see /run.
                step_held.enter_context(model_manager.lease(florence_entry))
                model_label = f"Florence-2 ({variant})"
            elif is_paligemma:
                paligemma_entry = await model_manager.load_paligemma2(
                    job_id=job_id, loop=_step_loop, dataset_id=body.dataset_id
                )
                step_held.enter_context(model_manager.lease(paligemma_entry))
                model_label = "PaliGemma-2"
            elif is_joycaption:
                jc_variant = step.model.removeprefix("joycaption_")
                joycaption_entry = await model_manager.load_joycaption(
                    variant=jc_variant, job_id=job_id, loop=_step_loop, dataset_id=body.dataset_id
                )
                step_held.enter_context(model_manager.lease(joycaption_entry))
                model_label = f"JoyCaption ({jc_variant})"
            elif is_ollama:
                ollama_model_name = step.model.removeprefix("ollama:")
                model_label = f"Ollama ({ollama_model_name})"
            elif is_openai_compat:
                parts = step.model.split(":", 2)
                provider_id = parts[1] if len(parts) > 1 else ""
                openai_model_name = parts[2] if len(parts) > 2 else ""
                async with AsyncSessionLocal() as _ps:
                    openai_provider = await _ps.get(OpenAIProvider, provider_id)
                if openai_provider is None:
                    raise RuntimeError(f"OpenAI-compat provider '{provider_id}' not found")
                if not provider_sends_images(openai_provider):
                    raise RuntimeError(f"Captioning pipeline did not start: {_SEND_IMAGES_OFF_MSG}")
                if not openai_model_name:
                    openai_model_name = openai_provider.default_model
                model_label = f"{openai_provider.name} ({openai_model_name})"
            elif is_wd14:
                from backend.ml import wd14_tagger
                wd14_variant = step.model.removeprefix("wd14:")
                await _step_loop.run_in_executor(
                    None, wd14_tagger.ensure_loaded, wd14_variant, job_id, _step_loop, body.dataset_id
                )
                model_label = f"WD14 ({wd14_variant})"

            # Load current captions from DB for {previous_caption} substitution and/or
            # delimiter merge. On step 0 that is the caption the image already had, so a
            # first step can refine it (#105); on later steps, the previous step's output.
            prev_captions: dict[str, str] = {}
            needs_current = (
                PREVIOUS_CAPTION in step.custom_prompt
                or step.delimiter_mode != "overwrite"
            )
            if needs_current:
                async with AsyncSessionLocal() as _cs:
                    ids = list(dict.fromkeys(r[0] for r in image_data))
                    for chunk in chunked(ids):
                        caption_result = await _cs.execute(
                            select(Image.id, Image.caption_text).where(Image.id.in_(chunk))
                        )
                        prev_captions.update({row.id: (row.caption_text or "") for row in caption_result})

            # Up to `bound` requests at once, finished in input order: see /run's loop.
            ollama_max_px: int | None = None
            ollama_timeout_s: int | None = None
            ollama_timeout_info: object | None = None
            if is_openai_compat:
                from backend.services import llm_server

                await llm_server.prepare_gpu_for_local_llm(openai_provider.base_url)
                bound = _clamp_bound(openai_provider.max_concurrent)
            elif is_ollama:
                from backend.config import settings as _app_settings
                from backend.services import llm_server

                await llm_server.prepare_gpu_for_local_llm(_app_settings.ollama_base_url)
                ollama_max_concurrent, ollama_max_px, ollama_timeout_s = await _ollama_settings()
                bound = _clamp_bound(ollama_max_concurrent)
                ollama_timeout_info = SimpleNamespace(name="Ollama", timeout_s=ollama_timeout_s)
            else:
                bound = 1

            step_provider_info = ollama_timeout_info if is_ollama else openai_provider
            openai_billed = bool(is_openai_compat and provider_is_billed(openai_provider))
            if openai_billed and budget_halt is None:
                async with AsyncSessionLocal() as _bs:
                    budget_halt = await _daily_budget_exceeded_msg(_bs)
            if budget_halt is not None:
                step_held.close()
                break

            async with contextlib.AsyncExitStack() as clients:
                remote = await _open_remote_client(
                    clients,
                    is_ollama=is_ollama,
                    provider=openai_provider,
                    ollama_timeout_s=ollama_timeout_s,
                )

                async def _call(item):
                    nonlocal budget_halt
                    img_id, file_path, img_filename, img_subfolder = item
                    safe = contained_path(
                        file_path, settings.datasets_dir, context="captioning pipeline", ident=img_id
                    )
                    if safe is None:
                        raise PermissionError(OUT_OF_TREE_MSG)
                    safe_path = str(safe)
                    # From this step's snapshot, so a request sent ahead of the
                    # images before it reads the same previous caption.
                    prev_caption = prev_captions.get(img_id, "")
                    resolved_prompt = _resolve_prompt(step.custom_prompt, prev_caption)
                    if is_florence:
                        from backend.ml.florence_captioner import caption_image as _fi
                        return await _fi(safe_path, florence_entry, step.style, step.target_width, step.target_height)
                    elif is_paligemma:
                        from backend.ml.paligemma_captioner import caption_image as _pi
                        return await _pi(safe_path, paligemma_entry, step.style, step.target_width, step.target_height)
                    elif is_joycaption:
                        from backend.ml.joycaption_captioner import caption_image as _ji
                        return await _ji(safe_path, joycaption_entry, step.style,
                                            custom_prompt=resolved_prompt,
                                            target_w=step.target_width, target_h=step.target_height)
                    elif is_ollama:
                        return await ollama_captioner.caption_image(
                            safe_path, ollama_model_name, step.style, resolved_prompt, step.target_width, step.target_height,
                            client=remote,
                            max_px=ollama_max_px,
                            timeout_s=ollama_timeout_s,
                        )
                    elif is_openai_compat:
                        from backend.ml.openai_compat_captioner import caption_image as _oi
                        if openai_billed:
                            if budget_halt is not None:
                                raise _BudgetReached(budget_halt)
                            async with AsyncSessionLocal() as _bs:
                                b_msg = await _daily_budget_exceeded_msg(_bs)
                            if b_msg is not None:
                                budget_halt = b_msg
                                raise _BudgetReached(b_msg)
                        # The provider's slots are shared with other jobs and chats.
                        async with llm_limiter.slot(
                            openai_provider.id, openai_provider.max_concurrent,
                            base_url=openai_provider.base_url,
                            priority=llm_limiter.BACKGROUND,
                            stop=lambda: job_queue.cancel_requested(job_id) or budget_halt is not None,
                        ):
                            return await _oi(
                                safe_path,
                                base_url=openai_provider.base_url,
                                api_key=openai_provider.api_key,
                                model_name=openai_model_name,
                                style=step.style,
                                custom_prompt=resolved_prompt,
                                max_px=openai_provider.max_image_px,
                                max_tokens=openai_provider.max_tokens,
                                timeout_s=openai_provider.timeout_s,
                                target_w=step.target_width,
                                target_h=step.target_height,
                                client=remote,
                                provider_id=openai_provider.id,
                                billed=openai_billed,
                                record_usage=True,
                                usage_source="batch_job",
                                job_id=job_id,
                            )
                    elif is_wd14:
                        from backend.ml import wd14_tagger
                        return await asyncio.get_running_loop().run_in_executor(
                            None, wd14_tagger.tag_image_sync, safe_path, wd14_variant, step.wd14_threshold
                        )
                    else:
                        # Unreachable — see the matching branch in /run's loop.
                        raise RuntimeError(f"No captioning backend for model '{step.model}'")

                # Stop sends no new request; the ones in flight are still saved.
                step_base_done = overall_done
                calls = InOrderCalls(
                    image_data, _call, bound,
                    stop=lambda: job_queue.cancel_requested(job_id) or budget_halt is not None,
                )
                stop_skipped = False  # see the matching flag in /run's loop
                try:
                    async with AsyncSessionLocal() as session, calls:
                        cached_vram_mb = 0
                        async for i, item, call_result, call_exc in calls:
                            # A request still waiting for the provider's slot when Stop came was never
                            # sent (llm_limiter.SlotSkipped): nothing to save or count as a failure.
                            if isinstance(call_exc, (llm_limiter.SlotSkipped, _BudgetReached)):
                                if isinstance(call_exc, llm_limiter.SlotSkipped):
                                    stop_skipped = True
                                continue
                            img_id, file_path, img_filename, img_subfolder = item
                            caption = ""
                            caption_truncated = False
                            # See the matching flag in /run's loop.
                            errored = False
                            try:
                                if call_exc is not None:
                                    raise call_exc
                                if isinstance(call_result, CaptionResult):
                                    caption = call_result.text
                                    caption_truncated = call_result.truncated
                                else:
                                    caption = call_result
                            except (APITimeoutError, httpx.TimeoutException) as exc:
                                # See the matching branch in /run's loop.
                                logger.error(
                                    "Pipeline step %d timed out for %s: provider '%s' did not respond "
                                    "within its configured %ss timeout. Raise Timeout in "
                                    "Settings \u2192 LLM Providers.",
                                    step_idx + 1, file_path, getattr(step_provider_info, "name", "?"),
                                    getattr(step_provider_info, "timeout_s", "?"),
                                )
                                timed_out += 1
                                if timeout_provider is None:
                                    timeout_provider = step_provider_info
                                errored = True
                                failed_image_ids.add(img_id)
                                if len(failed_details) < _MAX_FAILED_DETAILS:
                                    err_msg = str(exc) or type(exc).__name__
                                    if is_ollama and bound > 1:
                                        err_msg += _OLLAMA_QUEUED_HINT
                                    failed_details.append({"file": Path(file_path).name, "error": err_msg})
                            except Exception as exc:
                                logger.error("Pipeline step %d caption failed for %s", step_idx + 1, file_path, exc_info=True)
                                errored = True
                                if _is_rate_limited(exc):
                                    rate_limited += 1
                                    if rate_limit_provider is None:
                                        rate_limit_provider = step_provider_info
                                failed_image_ids.add(img_id)
                                if len(failed_details) < _MAX_FAILED_DETAILS:
                                    failed_details.append({"file": Path(file_path).name, "error": str(exc) or type(exc).__name__})

                            overall_done += 1
                            await session.execute(
                                sa_update(BackgroundJob).where(BackgroundJob.id == job_id).values(done_items=overall_done)
                            )
                            await session.commit()

                            # Reason A — see the matching branch in /run's loop.
                            if not caption and not errored:
                                _record_empty(img_id, file_path, _empty_reason)

                            if caption:
                                if step.strip_refusals:
                                    caption = _strip_refusals(caption)
                                if caption:
                                    is_prose_style = step.style not in _TAG_STYLES and not is_wd14
                                    artifact_detected = caption_truncated

                                    if _has_thinking(caption):
                                        artifact_detected = True
                                        if step.strip_thinking:
                                            caption = _strip_thinking(caption)

                                    if caption and step.strip_underscores and is_prose_style:
                                        caption = _normalize_underscores(caption)

                                    if caption and _has_hedges(caption):
                                        artifact_detected = True
                                        if step.strip_hedges:
                                            caption = _strip_hedges(caption)

                                    tags_merged = False
                                    if step.style in _TAG_STYLES or is_wd14:
                                        new_tags = [t.strip() for t in caption.split(",") if t.strip()]
                                        if step.dedupe_tags:
                                            new_tags = subsume_tags(new_tags)
                                        existing_prev = prev_captions.get(img_id, "")
                                        if new_tags and step.append_tags and existing_prev and step.delimiter_mode != "overwrite":
                                            existing_tags = [t.strip() for t in existing_prev.split(",") if t.strip()]
                                            if step.delimiter_mode == "append":
                                                seen = set(existing_tags)
                                                merged = list(existing_tags)
                                                for t in new_tags:
                                                    if t not in seen:
                                                        seen.add(t)
                                                        merged.append(t)
                                                new_tags = merged
                                            else:
                                                seen = set(new_tags)
                                                merged = list(new_tags)
                                                for t in existing_tags:
                                                    if t not in seen:
                                                        seen.add(t)
                                                        merged.append(t)
                                                new_tags = merged
                                            tags_merged = True
                                        caption = ", ".join(new_tags)
                                    # Reason C — see the matching branch in /run's loop: guarded
                                    # before the merge so a blanked caption never reaches
                                    # set_caption or the delimiter join.
                                    if not caption:
                                        _record_empty(
                                            img_id, file_path,
                                            "post-processing removed the entire caption",
                                            stripped=True,
                                        )
                                    else:
                                        if caption_truncated:
                                            truncated_count += 1
                                        if not tags_merged:
                                            existing = prev_captions.get(img_id, "")
                                            if step.delimiter_mode == "append" and existing:
                                                caption = existing + step.delimiter + caption
                                            elif step.delimiter_mode == "prepend" and existing:
                                                caption = caption + step.delimiter + existing
                                        await set_caption(session, img_id, caption, step.style, step.model,
                                                          has_ai_artifacts=artifact_detected)
                                else:
                                    # Reason B — see the matching branch in /run's loop.
                                    _record_empty(
                                        img_id, file_path,
                                        "the reply was entirely a refusal, removed by Strip refusals",
                                        stripped=True,
                                    )

                            if openai_billed and budget_halt is None:
                                b_msg = await _daily_budget_exceeded_msg(session)
                                if b_msg is not None:
                                    budget_halt = b_msg

                            if i % 10 == 0:
                                cached_vram_mb = _vram_mb()

                            elapsed = time.monotonic() - start_time
                            throughput = round(overall_done / elapsed, 2) if elapsed > 0 else 0
                            await broadcaster.emit(job_id, {
                                "type": "progress",
                                "job_id": job_id,
                                "job_type": "caption_pipeline",
                                "status": "running",
                                "done": overall_done,
                                "total": overall_total,
                                "percent": round(overall_done / overall_total * 100, 1),
                                "current_item": Path(file_path).name,
                                "image_id": img_id,
                                "message": f"Step {step_idx + 1}/{num_steps}: {model_label} — {i + 1}/{total_images}",
                                "step_index": step_idx + 1,
                                "step_total": num_steps,
                                "throughput_ips": throughput,
                                "vram_used_mb": cached_vram_mb,
                            })
                except BaseException:
                    await _record_calls_started(job_id, step_base_done + calls.started)
                    raise
            if calls.stopped or stop_skipped:
                job_queue.raise_if_cancelled(job_id)

            # Release the step's lease first, or evict_all would skip the very
            # model it is here to free.
            step_held.close()
            # Evict local ML models between steps to free VRAM
            if is_florence or is_paligemma or is_joycaption:
                await model_manager.evict_all()
            if budget_halt is not None:
                break

        headline = _failure_headline(
            timed_out, timeout_provider, empty_count, stripped_count, empty_provider,
            rate_limited=rate_limited, rate_limit_provider=rate_limit_provider,
            budget_message=budget_halt,
        )

        if failed_image_ids or budget_halt:
            from backend.workers.progress import broadcaster
            await broadcaster.emit(job_id, {
                "type": "caption_summary",
                "job_id": job_id,
                "job_type": "caption_pipeline",
                "failed_count": len(failed_image_ids),
                "failed_image_ids": list(failed_image_ids),
                "failure_summary": headline,
            })

        from backend.services.dataset_service import refresh_stats
        async with AsyncSessionLocal() as session:
            # See the matching write in /run's tail, including the cancelled-run gap.
            if failed_image_ids or truncated_count or budget_halt:
                job_row = await session.get(BackgroundJob, job_id)
                if job_row:
                    result_payload = {
                        "failed_count": len(failed_image_ids),
                        "timed_out": timed_out,
                        "rate_limited": rate_limited,
                        "empty": empty_count,
                        "stripped": stripped_count,
                        "truncated": truncated_count,
                        "failure_summary": headline,
                        "failed": failed_details,
                    }
                    if budget_halt:
                        result_payload["budget_stopped"] = True
                        result_payload["budget_message"] = budget_halt
                    job_row.result_data = result_payload
                await session.commit()
            await refresh_stats(session, body.dataset_id)

    async def _run_pipeline_job(job_id: str) -> None:
        with contextlib.ExitStack() as held:
            await _run_pipeline_body(job_id, held)

    await job_queue.enqueue(job, _run_pipeline_job)
    return {"job_id": job.id, "total": len(rows) * len(body.steps)}
